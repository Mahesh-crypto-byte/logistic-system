"""RELAY360 Full-Stack HTTP Server, Auth & REST API."""

from __future__ import annotations

import base64
import csv
import io
import json
import mimetypes
import os
import random
import re
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from db import (
    BASE_DIR,
    create_default_telemetry_row,
    get_connection,
    hash_password,
    hash_token,
    init_db,
    utc_now_iso,
    verify_password,
)
from route_optimizer import PRIORITY_WEIGHTS, VEHICLE_SPECS, optimize_routes
from loop_matcher import (
    DEFAULT_LOOP_CONFIG,
    distance_between_hubs,
    find_replacement_legs,
    load_hub_map,
    parse_iso_dt,
    recheck_downstream_legs,
    suggest_next_and_loops,
)

SESSION_COOKIE_NAME = "relay360_session"
SESSION_TTL_DAYS = 7
STATIC_DIR = BASE_DIR / "static"

ALLOWED_SHIPMENT_STATUSES = {
    "Requested",
    "Confirmed",
    "Picked Up",
    "Pending",
    "Processing",
    "In Transit",
    "At Port",
    "Customs",
    "Delivered",
    "Disrupted",
    "Cancelled",
}
GST_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
ALLOWED_BADGE_LEVELS = {"Unverified", "Basic KYC", "Verified", "TrustSEAL"}
ALLOWED_MILESTONE_STATUSES = {"Pending", "In Progress", "Completed", "Delayed"}
CONNECT_ROLE_MATRIX = [
    {"role": "Super Admin", "scope": "Full directory verification, badge upgrades, all projects, RFQs & analytics"},
    {"role": "Business Owner", "scope": "Shipper/buyer ERP links, Multi-RFQ approvals, bookings, payments & reports"},
    {"role": "Project Manager", "scope": "End-to-end logistics projects, milestone assignment, customs & port tracking"},
    {"role": "Transporter", "scope": "Fleet capacity updates, road lane rate cards, RFQ bidding & delivery milestones"},
    {"role": "Warehouse Operator", "scope": "Rack/cold-storage capacity, cross-docking, CFS/ICD stuffing & rate cards"},
    {"role": "Freight Forwarder", "scope": "Multimodal consolidation, NVOCC bookings, door-to-port RFQs & tracking"},
    {"role": "Customs Broker", "scope": "ICEGATE shipping bills, RoDTEP/HSN clearances, customs holds & documents"},
    {"role": "Supplier", "scope": "Trade directory & electrical supplier catalog separated from core freight logistics"},
]
ALLOWED_QUOTATION_STATUSES = {"Pending", "Quoted", "Accepted", "Cancelled"}
ALLOWED_DISRUPTION_SEVERITIES = {"Low", "Medium", "High", "Critical"}
ALLOWED_DISRUPTION_STATUSES = {
    "Reported",
    "Under Review",
    "Rescue Assigned",
    "In Transit",
    "Resolved",
    "Open",
    "Rerouted",
}
ALLOWED_COMPLAINT_CATEGORIES = {
    "Shipment Delay",
    "Damaged or Missing Cargo",
    "Payment Issues",
    "Documentation Errors",
    "Customs & Clearance Issues",
    "Buyer-Seller Disputes",
    "Transporter Issues",
    "Other",
}
ALLOWED_COMPLAINT_AGAINST = {"Buyer", "Seller", "Transporter", "Customs", "Other"}
ALLOWED_COMPLAINT_PRIORITIES = {"Low", "Medium", "High"}
ALLOWED_COMPLAINT_STATUSES = {
    "Submitted",
    "Under Review",
    "In Progress",
    "Awaiting Response",
    "Resolved",
    "Rejected",
}
ALLOWED_WEATHER_CONDITIONS = {
    "Clear",
    "Light Rain",
    "Heavy Monsoon",
    "Fog / Low Visibility",
    "Gusty Winds",
    "Heatwave",
}
ALLOWED_VEHICLE_CONDITIONS = {"Optimal", "Attention Needed", "Critical"}
ALLOWED_VERIFICATION_STATUSES = {"Unverified", "Pending Review", "Verified", "Flagged"}
ALLOWED_CONNECTION_STATUSES = {"Pending", "Connected", "Accepted", "Declined", "Rejected", "Withdrawn"}
ALLOWED_COCO_TASK_STATUSES = {
    "Scheduled",
    "In Progress",
    "Handover Pending",
    "Handed Over",
    "Completed",
    "Blocked",
}
ALLOWED_COCO_APPROVALS = {"Pending", "Approved", "Rejected"}
ALLOWED_CONNECTION_TYPES = {"Partner Inquiry", "Shipment Tie-up", "Supplier Onboarding"}
ALLOWED_DOC_TYPES = {
    "LR / Consignment Note",
    "E-Way Bill",
    "GST Invoice",
    "Packing List",
    "KYC / GST Certificate",
    "POD (Proof of Delivery)",
}
ALLOWED_DOC_STATUSES = {"Draft", "Uploaded", "Verified", "Rejected"}
ALLOWED_TRACKING_MILESTONES = {
    "Booked",
    "Picked Up",
    "In Transit",
    "Hub Arrival",
    "Out for Delivery",
    "Delivered",
    "Exception / Hold",
}
MAX_DOC_UPLOAD_BYTES = 1_500_000
USD_TO_INR_RATE = 92.4
ALLOWED_FREIGHT_MODES = {"Sea", "Air", "Rail", "Truck"}
ALLOWED_RATE_TYPES = {"Live", "Estimated", "Quote Needed"}
PDF_SHIPPING_LINES = [
    "Maersk",
    "MSC",
    "CMA CGM",
    "Hapag-Lloyd",
    "COSCO",
    "OOCL",
    "Ocean Network Express (ONE)",
    "Evergreen",
    "HMM",
    "Yang Ming",
    "ZIM",
    "Wan Hai",
    "PIL",
    "Shipping Corporation of India",
]
PDF_CARGO_AIRLINES = [
    "Emirates SkyCargo",
    "Qatar Airways Cargo",
    "Etihad Cargo",
    "Air India",
    "IndiGo CarGo",
    "Blue Dart Aviation",
    "Lufthansa Cargo",
    "Cargolux",
    "Turkish Cargo",
    "Singapore Airlines Cargo",
    "FedEx",
    "UPS",
    "DHL",
]


def _evaluate_vehicle_condition(
    goods_type: str,
    cargo_temp_c: float,
    engine_temp_c: float,
    tire_pressure_psi: int,
    equipment_health_pct: int,
    visibility_km: float,
    rain_mm_hr: float,
) -> tuple[str, str]:
    """Derive vehicle condition and refrigeration status from sensor thresholds."""
    is_reefer = "refrigerated" in goods_type.lower() or "food" in goods_type.lower()
    reefer_status = "Standby"
    if is_reefer:
        reefer_status = "Alert" if cargo_temp_c > 8.0 else "Active"

    if (
        engine_temp_c >= 104.0
        or tire_pressure_psi <= 85
        or equipment_health_pct <= 65
        or (is_reefer and cargo_temp_c > 10.0)
    ):
        return "Critical", reefer_status

    if (
        engine_temp_c >= 91.0
        or tire_pressure_psi <= 98
        or equipment_health_pct <= 85
        or visibility_km <= 3.0
        or rain_mm_hr >= 12.0
        or (is_reefer and cargo_temp_c > 7.5)
    ):
        return "Attention Needed", reefer_status

    return "Optimal", reefer_status

MEDIUM_RATES: dict[str, dict[str, Any]] = {
    "Road": {"base_per_km": 30.0, "speed_kmh": 48, "label": "Road Freight"},
    "Rail": {"base_per_km": 22.0, "speed_kmh": 65, "label": "Rail Cargo"},
    "Sea": {"base_per_km": 14.0, "speed_kmh": 30, "label": "Coastal Sea"},
    "Air": {"base_per_km": 92.0, "speed_kmh": 650, "label": "Air Freight"},
}

GOODS_MULTIPLIERS: dict[str, float] = {
    "General Goods": 1.0,
    "Food Products": 1.10,
    "Textiles": 1.0,
    "Electronics": 1.18,
    "Refrigerated Goods": 1.28,
    "Industrial Machinery": 1.22,
}

# Canonical Indian freight corridors (keyed as frozenset of lowercase city names)
CORRIDOR_ROUTES: list[dict[str, Any]] = [
    {
        "origin": "Nashik",
        "destination": "JNPA",
        "distance_km": 195,
        "via": ["Igatpuri", "Bhiwandi"],
        "highway": "NH-160 / Mumbai-Nashik Expressway",
    },
    {
        "origin": "Mumbai",
        "destination": "Delhi",
        "distance_km": 1415,
        "via": ["Surat", "Vadodara", "Jaipur"],
        "highway": "NH-48 Western Freight Corridor",
    },
    {
        "origin": "Pune",
        "destination": "Bengaluru",
        "distance_km": 840,
        "via": ["Satara", "Kolhapur", "Hubballi"],
        "highway": "NH-48 Golden Quadrilateral",
    },
    {
        "origin": "Mumbai",
        "destination": "JNPA",
        "distance_km": 58,
        "via": ["Vashi", "Panvel"],
        "highway": "Atal Setu / JNPT Port Road",
    },
    {
        "origin": "Surat",
        "destination": "JNPA",
        "distance_km": 310,
        "via": ["Vapi", "Thane"],
        "highway": "NH-48 Coastal Link",
    },
    {
        "origin": "Mumbai",
        "destination": "Pune",
        "distance_km": 150,
        "via": ["Lonavala"],
        "highway": "Mumbai-Pune Expressway",
    },
    {
        "origin": "Mumbai",
        "destination": "Bengaluru",
        "distance_km": 985,
        "via": ["Pune", "Kolhapur", "Belagavi"],
        "highway": "NH-48 Southbound",
    },
    {
        "origin": "Ahmedabad",
        "destination": "Mumbai",
        "distance_km": 525,
        "via": ["Vadodara", "Bharuch", "Surat"],
        "highway": "NE-1 / NH-48",
    },
    {
        "origin": "Delhi",
        "destination": "Bengaluru",
        "distance_km": 2150,
        "via": ["Agra", "Nagpur", "Hyderabad"],
        "highway": "NH-44 North-South Corridor",
    },
    {
        "origin": "Chennai",
        "destination": "Bengaluru",
        "distance_km": 346,
        "via": ["Vellore", "Krishnagiri"],
        "highway": "NH-48 East-West",
    },
    {
        "origin": "Hyderabad",
        "destination": "Mumbai",
        "distance_km": 710,
        "via": ["Solapur", "Pune"],
        "highway": "NH-65 Corridor",
    },
]


def _lookup_corridor(origin: str, destination: str) -> Optional[dict[str, Any]]:
    o_low = origin.strip().lower()
    d_low = destination.strip().lower()
    for item in CORRIDOR_ROUTES:
        io_low = item["origin"].lower()
        id_low = item["destination"].lower()
        if o_low == io_low and d_low == id_low:
            via = " → ".join(item["via"])
            return {
                "distance_km": item["distance_km"],
                "route_path": f"{origin.strip()} → {via} → {destination.strip()} ({item['highway']})",
            }
        if o_low == id_low and d_low == io_low:
            via = " → ".join(reversed(item["via"]))
            return {
                "distance_km": item["distance_km"],
                "route_path": f"{origin.strip()} → {via} → {destination.strip()} ({item['highway']})",
            }
    return None


def _compute_freight_quote(
    goods_type: str,
    weight_tonnes: float,
    origin: str,
    destination: str,
    medium: str,
    custom_distance_km: Optional[float] = None,
) -> dict[str, Any]:
    medium_info = MEDIUM_RATES.get(medium, MEDIUM_RATES["Road"])
    goods_mult = GOODS_MULTIPLIERS.get(goods_type, 1.0)
    corridor = _lookup_corridor(origin, destination)

    if custom_distance_km and custom_distance_km > 0:
        distance_km = float(custom_distance_km)
    elif corridor:
        distance_km = float(corridor["distance_km"])
    else:
        distance_km = 450.0

    if corridor:
        route_path = corridor["route_path"]
    else:
        route_path = f"{origin.strip()} → {destination.strip()} (Direct {medium} Corridor)"

    weight_factor = round(1.0 + max(0.0, weight_tonnes - 1.0) * 0.08, 3)
    base_rate = float(medium_info["base_per_km"])
    charge_per_km = round(base_rate * goods_mult * weight_factor, 2)
    total_charge = int(round(charge_per_km * distance_km))

    hours = max(1, round(distance_km / medium_info["speed_kmh"]))
    if hours >= 24:
        days = hours // 24
        rem_h = hours % 24
        transit_str = f"{days}d {rem_h}h" if rem_h else f"{days}d"
    else:
        transit_str = f"{hours}h"

    return {
        "goodsType": goods_type,
        "weightTonnes": round(weight_tonnes, 2),
        "origin": origin.strip(),
        "destination": destination.strip(),
        "medium": medium,
        "mediumLabel": medium_info["label"],
        "routePath": route_path,
        "distanceKm": round(distance_km, 1),
        "baseRatePerKm": base_rate,
        "goodsMultiplier": goods_mult,
        "weightFactor": weight_factor,
        "chargePerKm": charge_per_km,
        "totalCharge": total_charge,
        "estimatedTransit": transit_str,
        "corridorMatched": corridor is not None,
    }

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _user_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "business_name": row["business_name"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


class Relay360Handler(BaseHTTPRequestHandler):
    """HTTP request handler serving static frontend assets and JSON REST APIs."""

    server_version = "RELAY360/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("RELAY360_QUIET") == "1":
            return
        super().log_message(format, *args)

    # ---------- Request / Response helpers ----------

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: Optional[list[tuple[str, str]]] = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json_body(self) -> Optional[dict[str, Any]]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError:
            return None
        if length <= 0:
            return {}
        if length > 1_048_576:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _extract_token(self) -> Optional[str]:
        auth_header = self.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            if token:
                return token

        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            cookie = SimpleCookie()
            try:
                cookie.load(cookie_header)
            except Exception:
                return None
            if SESSION_COOKIE_NAME in cookie:
                val = cookie[SESSION_COOKIE_NAME].value.strip()
                if val:
                    return val
        return None

    def _session_cookie_header(self, raw_token: str, max_age: int) -> tuple[str, str]:
        return (
            "Set-Cookie",
            f"{SESSION_COOKIE_NAME}={raw_token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}",
        )

    def _create_session(self, conn: sqlite3.Connection, user_id: int) -> str:
        raw_token = secrets.token_urlsafe(32)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=SESSION_TTL_DAYS)
        ).replace(microsecond=0).isoformat()
        with conn:
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (hash_token(raw_token), user_id, expires_at, utc_now_iso()),
            )
        return raw_token

    def _authenticate(self, conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
        raw_token = self._extract_token()
        if not raw_token:
            return None

        row = conn.execute(
            """
            SELECT u.*, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (hash_token(raw_token),),
        ).fetchone()
        if not row:
            return None

        try:
            expires_at = datetime.fromisoformat(row["expires_at"])
        except ValueError:
            return None
        if expires_at <= datetime.now(timezone.utc):
            with conn:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(raw_token),))
            return None
        return row

    def _require_auth(self, conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
        user = self._authenticate(conn)
        if not user:
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "Authentication required.")
            return None
        return user

    def _require_admin(self, user: sqlite3.Row) -> bool:
        if user["role"] != "admin":
            self._send_error_json(
                HTTPStatus.FORBIDDEN, "Admin role required for this action."
            )
            return False
        return True

    # ---------- Static File Serving ----------

    def _serve_file(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        mime_type, _ = mimetypes.guess_type(str(file_path))
        content = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime_type or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    # ---------- HTTP Method Dispatch ----------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._serve_file(BASE_DIR / "index.html")
            return

        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            candidate = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in candidate.parents and candidate != STATIC_DIR.resolve():
                self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
                return
            self._serve_file(candidate)
            return

        if not path.startswith("/api/"):
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        conn = get_connection()
        try:
            self._handle_api_get(conn, path, query)
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not path.startswith("/api/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "Endpoint not found")
            return

        body = self._read_json_body()
        if body is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid JSON request body.")
            return

        conn = get_connection()
        try:
            self._handle_api_post(conn, path, body)
        finally:
            conn.close()

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not path.startswith("/api/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "Endpoint not found")
            return

        body = self._read_json_body()
        if body is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid JSON request body.")
            return

        conn = get_connection()
        try:
            self._handle_api_patch(conn, path, body)
        finally:
            conn.close()

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not path.startswith("/api/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "Endpoint not found")
            return

        conn = get_connection()
        try:
            self._handle_api_delete(conn, path)
        finally:
            conn.close()

    # ---------- GET Handlers ----------

    def _handle_api_get(
        self, conn: sqlite3.Connection, path: str, query: dict[str, list[str]]
    ) -> None:
        if path == "/api/health":
            conn.execute("SELECT 1").fetchone()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "database": "connected",
                    "features": ["freight", "telemetry", "route_optimization"],
                },
            )
            return

        if path == "/api/auth/me":
            user = self._require_auth(conn)
            if user:
                self._send_json(HTTPStatus.OK, {"user": _user_dict(user)})
            return

        user = self._require_auth(conn)
        if not user:
            return

        if path == "/api/dashboard":
            self._get_dashboard(conn, user)
            return

        if path == "/api/providers":
            self._get_providers(conn, query, user)
            return

        if path.startswith("/api/providers/"):
            raw_id = path[len("/api/providers/"):]
            try:
                provider_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid provider id.")
                return
            self._get_provider_profile(conn, user, provider_id)
            return

        if path == "/api/connect/connections":
            self._get_connections(conn, user)
            return

        if path == "/api/connect/documents":
            self._get_documents(conn, user)
            return

        if path == "/api/connect/rate-cards":
            self._get_rate_cards(conn, query)
            return

        if path.startswith("/api/connect/connections/") and path.endswith("/messages"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    conn_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid connection id.")
                    return
                self._get_connection_messages(conn, user, conn_id)
                return

        if path == "/api/connect/projects":
            self._get_connect_projects(conn, user)
            return

        if path == "/api/connect/rfqs":
            self._get_connect_rfqs(conn, user)
            return

        if path == "/api/connect/analytics":
            self._get_connect_analytics(conn, user)
            return

        if path.startswith("/api/connect/documents/") and path.endswith("/download"):
            raw_id = path[len("/api/connect/documents/"):-len("/download")]
            try:
                doc_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid document id.")
                return
            self._download_document(conn, user, doc_id)
            return

        if path.startswith("/api/shipments/") and path.endswith("/tracking"):
            raw_id = path[len("/api/shipments/"):-len("/tracking")]
            try:
                shipment_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment id.")
                return
            self._get_shipment_tracking(conn, user, shipment_id)
            return

        if path == "/api/cargo":
            self._get_cargo(conn, user)
            return

        if path == "/api/quotations":
            self._get_quotations(conn, user)
            return

        if path == "/api/shipments":
            self._get_shipments(conn, user)
            return

        if path == "/api/disruptions":
            self._get_disruptions(conn, user, query)
            return

        if path.startswith("/api/disruptions/") and path.endswith("/recommendations"):
            parts = path.split("/")
            if len(parts) == 5:
                try:
                    disruption_id = int(parts[3])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption id.")
                    return
                self._get_disruption_recommendations(conn, user, disruption_id)
                return

        if path == "/api/insights":
            self._get_insights(conn, user)
            return

        if path == "/api/complaints":
            self._get_complaints(conn, user, query)
            return

        if path.startswith("/api/complaints/") and "/evidence/" in path and path.endswith("/download"):
            parts = path.split("/")
            if len(parts) == 7:
                try:
                    complaint_id = int(parts[3])
                    ev_id = int(parts[5])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint or evidence id.")
                    return
                self._download_complaint_evidence(conn, user, complaint_id, ev_id)
                return

        if path.startswith("/api/complaints/") and path.count("/") == 3:
            raw_id = path[len("/api/complaints/"):]
            try:
                complaint_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint id.")
                return
            self._get_complaint_detail(conn, user, complaint_id)
            return

        if path == "/api/freight/corridors":
            self._send_json(
                HTTPStatus.OK,
                {
                    "corridors": CORRIDOR_ROUTES,
                    "mediums": MEDIUM_RATES,
                    "goodsTypes": list(GOODS_MULTIPLIERS.keys()),
                },
            )
            return

        if path == "/api/freight/history":
            self._get_freight_history(conn, user)
            return

        if path == "/api/routes/history":
            self._get_route_history(conn, user)
            return

        if path == "/api/routes/meta":
            self._send_json(
                HTTPStatus.OK,
                {
                    "vehicles": list(VEHICLE_SPECS.keys()),
                    "priorities": list(PRIORITY_WEIGHTS.keys()),
                    "goodsTypes": list(GOODS_MULTIPLIERS.keys()),
                    "corridors": CORRIDOR_ROUTES,
                },
            )
            return

        if path == "/api/telemetry":
            self._get_telemetry(conn, user)
            return

        if path == "/api/loop/overview":
            self._get_loop_overview(conn, user)
            return

        if path == "/api/loop/suggestions":
            self._get_loop_suggestions(conn, user, query)
            return

        if path == "/api/loop/alerts":
            self._get_loop_alerts(conn, user)
            return

        if path == "/api/trucklink/nearby":
            self._get_trucklink_nearby(conn, query)
            return

        if path == "/api/trucklink/bookings":
            self._get_trucklink_bookings(conn, user)
            return

        if path == "/api/trucklink/disputes":
            self._get_trucklink_disputes(conn, user)
            return

        if path == "/api/erp/overview":
            self._get_erp_overview(conn, user)
            return

        if path == "/api/coco/coordination":
            self._get_coco_coordination(conn, user, query)
            return

        if path == "/api/coco/activity":
            self._get_coco_activity(conn, user)
            return

        if path == "/api/freight-compare/rates":
            self._get_freight_compare_rates(conn, query)
            return

        if path == "/api/freight-compare/export-pdf":
            self._export_freight_compare_pdf(conn, query)
            return

        if path == "/api/loop/collab/overview":
            self._get_collab_overview(conn, user)
            return

        if path == "/api/loadloop/space/overview":
            self._get_loadloop_space_overview(conn, user)
            return

        if path == "/api/loadloop/space/notifications":
            self._get_loadloop_space_notifications(conn, user)
            return

        if path.startswith("/api/loop/legs/") and path.count("/") == 4:
            raw_id = path.split("/")[4]
            try:
                shipment_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid leg shipment id.")
                return
            self._get_loop_leg_detail(conn, user, shipment_id)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _get_dashboard(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        is_operator = user["role"] == "operator"
        if is_admin:
            where_ship = ""
            ship_params: tuple[Any, ...] = ()
            where_user = ""
            params: tuple[Any, ...] = ()
        elif is_operator:
            where_ship = "WHERE (user_id = ? OR operator_user_id = ?)"
            ship_params = (user["id"], user["id"])
            where_user = "WHERE user_id = ?"
            params = (user["id"],)
        else:
            where_ship = "WHERE user_id = ?"
            ship_params = (user["id"],)
            where_user = "WHERE user_id = ?"
            params = (user["id"],)

        active_shipments = conn.execute(
            f"""
            SELECT COUNT(*) FROM shipments
            {where_ship + (' AND ' if where_ship else 'WHERE ')}status NOT IN ('Delivered', 'Cancelled')
            """,
            ship_params,
        ).fetchone()[0]

        logistics_partners = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]

        pending_requests = conn.execute(
            f"""
            SELECT COUNT(*) FROM quotation_requests
            {where_user + (' AND ' if where_user else 'WHERE ')}status = 'Pending'
            """,
            params,
        ).fetchone()[0]

        avg_rate_per_km = conn.execute(
            f"""
            SELECT COALESCE(AVG(NULLIF(rate_per_km, 0)), 0)
            FROM shipments
            {where_ship}
            """,
            ship_params,
        ).fetchone()[0]

        total_distance_km = conn.execute(
            f"SELECT COALESCE(SUM(distance_km), 0) FROM shipments {where_ship}",
            ship_params,
        ).fetchone()[0]

        recent_rows = conn.execute(
            f"""
            SELECT id, route, status, partner_name, goods_type, medium,
                   distance_km, rate_per_km, total_charge, loop_id, leg_order, created_at
            FROM shipments
            {where_ship}
            ORDER BY id DESC
            LIMIT 5
            """,
            ship_params,
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "stats": {
                    "activeShipments": active_shipments,
                    "logisticsPartners": logistics_partners,
                    "pendingRequests": pending_requests,
                    "avgRatePerKm": round(float(avg_rate_per_km), 2),
                    "totalDistanceKm": round(float(total_distance_km), 1),
                },
                "recentShipments": [_row_to_dict(r) for r in recent_rows],
            },
        )

    def _get_providers(
        self, conn: sqlite3.Connection, query: dict[str, list[str]], user: sqlite3.Row
    ) -> None:
        search = (query.get("search", [""])[0] or "").strip().lower()
        category = (query.get("category", ["all"])[0] or "all").strip()
        location = (query.get("location", [""])[0] or "").strip().lower()
        has_rate = (query.get("has_rate", ["all"])[0] or "all").strip().lower()
        has_rating = (query.get("has_rating", ["all"])[0] or "all").strip().lower()
        verification = (query.get("verification", ["all"])[0] or "all").strip()
        badge = (query.get("badge", ["all"])[0] or "all").strip()
        logistics_only = (query.get("logistics_only", ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
        port_filter = (query.get("port", [""])[0] or "").strip().lower()
        source = (query.get("source", [""])[0] or "").strip().lower()
        subtype = (query.get("subtype", [""])[0] or "").strip().lower()
        sort_by = (query.get("sort", ["id_asc"])[0] or "id_asc").strip()
        raw_min_rating = (query.get("min_rating", [""])[0] or "").strip()

        min_rating: Optional[float] = None
        if raw_min_rating:
            try:
                min_rating = float(raw_min_rating)
            except ValueError:
                min_rating = None

        sql = """
            SELECT
                p.*,
                ROUND(AVG(r.rating), 2) AS user_rating_avg,
                COUNT(r.id) AS user_review_count,
                (
                    SELECT c.status FROM connect_connections c
                    WHERE c.provider_id = p.id AND c.user_id = ?
                    ORDER BY c.id DESC LIMIT 1
                ) AS connection_status
            FROM providers p
            LEFT JOIN provider_reviews r ON r.provider_id = p.id
            WHERE 1=1
        """
        params: list[Any] = [user["id"]]

        if logistics_only:
            sql += " AND p.category != 'Electrical Business'"
        if category and category != "all":
            sql += " AND p.category = ?"
            params.append(category)
        if location:
            sql += " AND LOWER(p.location) LIKE ?"
            params.append(f"%{location}%")
        if has_rate == "listed":
            sql += " AND LOWER(p.price) NOT IN ('not listed', 'request quote')"
        elif has_rate == "unlisted":
            sql += " AND LOWER(p.price) IN ('not listed', 'request quote')"
        if has_rating == "rated":
            sql += " AND (p.external_rating IS NOT NULL OR EXISTS (SELECT 1 FROM provider_reviews pr WHERE pr.provider_id = p.id))"
        elif has_rating == "unrated":
            sql += " AND p.external_rating IS NULL AND NOT EXISTS (SELECT 1 FROM provider_reviews pr WHERE pr.provider_id = p.id)"
        if verification and verification != "all":
            if verification == "TrustSEAL":
                sql += " AND p.trust_indicator != ''"
            else:
                sql += " AND p.verification_status = ?"
                params.append(verification)
        if badge and badge != "all":
            sql += " AND p.badge_level = ?"
            params.append(badge)
        if port_filter:
            sql += " AND (LOWER(p.ports) LIKE ? OR LOWER(p.lanes) LIKE ?)"
            params.extend([f"%{port_filter}%", f"%{port_filter}%"])
        if source:
            sql += " AND LOWER(p.source_name) LIKE ?"
            params.append(f"%{source}%")
        if subtype:
            sql += " AND (LOWER(p.business_subtype) LIKE ? OR LOWER(p.service) LIKE ?)"
            params.extend([f"%{subtype}%", f"%{subtype}%"])
        if search:
            like = f"%{search}%"
            sql += (
                " AND (LOWER(p.name) LIKE ? OR LOWER(p.location) LIKE ? "
                "OR LOWER(p.service) LIKE ? OR LOWER(p.business_subtype) LIKE ? "
                "OR LOWER(p.price) LIKE ? OR LOWER(p.source_name) LIKE ? "
                "OR LOWER(p.ports) LIKE ? OR LOWER(p.lanes) LIKE ?)"
            )
            params.extend([like, like, like, like, like, like, like, like])

        sql += " GROUP BY p.id"

        if min_rating is not None:
            sql += " HAVING COALESCE(p.external_rating, AVG(r.rating), 0) >= ?"
            params.append(min_rating)

        order_map = {
            "id_asc": "p.id ASC",
            "name_asc": "LOWER(p.name) ASC",
            "rating_desc": "CASE WHEN COALESCE(p.external_rating, AVG(r.rating)) IS NULL THEN 1 ELSE 0 END, COALESCE(p.external_rating, AVG(r.rating)) DESC, p.id ASC",
            "rate_asc": "CASE WHEN p.listed_rate_numeric IS NULL THEN 1 ELSE 0 END, p.listed_rate_numeric ASC, p.id ASC",
            "rate_desc": "CASE WHEN p.listed_rate_numeric IS NULL THEN 1 ELSE 0 END, p.listed_rate_numeric DESC, p.id ASC",
        }
        sql += f" ORDER BY {order_map.get(sort_by, 'p.id ASC')}"

        rows = conn.execute(sql, params).fetchall()
        counts_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN category = 'Transporter' THEN 1 ELSE 0 END) AS transporters,
                SUM(CASE WHEN category = 'Electrical Business' THEN 1 ELSE 0 END) AS electrical,
                SUM(CASE WHEN category = 'Shipping Line' THEN 1 ELSE 0 END) AS shipping_lines,
                SUM(CASE WHEN category = 'Customs Broker' THEN 1 ELSE 0 END) AS customs_brokers,
                SUM(CASE WHEN category = 'Freight Forwarder' THEN 1 ELSE 0 END) AS freight_forwarders,
                SUM(CASE WHEN category = 'Warehouse' THEN 1 ELSE 0 END) AS warehouses,
                SUM(CASE WHEN category != 'Electrical Business' THEN 1 ELSE 0 END) AS logistics_partners,
                SUM(CASE WHEN LOWER(price) NOT IN ('not listed', 'request quote') THEN 1 ELSE 0 END) AS with_rate,
                SUM(CASE WHEN external_rating IS NOT NULL THEN 1 ELSE 0 END) AS with_external_rating,
                SUM(CASE WHEN verification_status = 'Verified' THEN 1 ELSE 0 END) AS verified
            FROM providers
            """
        ).fetchone()
        self._send_json(
            HTTPStatus.OK,
            {
                "providers": [_row_to_dict(r) for r in rows],
                "counts": _row_to_dict(counts_row) if counts_row else {},
            },
        )

    def _get_provider_profile(
        self, conn: sqlite3.Connection, user: sqlite3.Row, provider_id: int
    ) -> None:
        provider = conn.execute(
            """
            SELECT
                p.*,
                ROUND(AVG(r.rating), 2) AS user_rating_avg,
                COUNT(r.id) AS user_review_count
            FROM providers p
            LEFT JOIN provider_reviews r ON r.provider_id = p.id
            WHERE p.id = ?
            GROUP BY p.id
            """,
            (provider_id,),
        ).fetchone()
        if not provider:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
            return

        reviews = conn.execute(
            """
            SELECT pr.*, u.name AS reviewer_name, u.business_name AS reviewer_business
            FROM provider_reviews pr
            JOIN users u ON u.id = pr.user_id
            WHERE pr.provider_id = ?
            ORDER BY pr.id DESC
            """,
            (provider_id,),
        ).fetchall()

        connection = conn.execute(
            """
            SELECT * FROM connect_connections
            WHERE provider_id = ? AND user_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (provider_id, user["id"]),
        ).fetchone()

        is_admin = user["role"] == "admin"
        if is_admin:
            quotes = conn.execute(
                "SELECT * FROM quotation_requests WHERE provider_id = ? ORDER BY id DESC",
                (provider_id,),
            ).fetchall()
            docs = conn.execute(
                "SELECT id, user_id, provider_id, shipment_id, doc_type, title, reference_no, file_name, mime_type, file_size, status, notes, created_at FROM connect_documents WHERE provider_id = ? ORDER BY id DESC",
                (provider_id,),
            ).fetchall()
        else:
            quotes = conn.execute(
                "SELECT * FROM quotation_requests WHERE provider_id = ? AND user_id = ? ORDER BY id DESC",
                (provider_id, user["id"]),
            ).fetchall()
            docs = conn.execute(
                "SELECT id, user_id, provider_id, shipment_id, doc_type, title, reference_no, file_name, mime_type, file_size, status, notes, created_at FROM connect_documents WHERE provider_id = ? AND user_id = ? ORDER BY id DESC",
                (provider_id, user["id"]),
            ).fetchall()

        rate_cards = conn.execute(
            "SELECT * FROM rate_cards WHERE partner_id = ? ORDER BY id DESC",
            (provider_id,),
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "provider": _row_to_dict(provider),
                "reviews": [_row_to_dict(r) for r in reviews],
                "connection": _row_to_dict(connection) if connection else None,
                "quotations": [_row_to_dict(q) for q in quotes],
                "documents": [_row_to_dict(d) for d in docs],
                "rateCards": [_row_to_dict(rc) for rc in rate_cards],
            },
        )

    def _get_connections(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.price, p.verification_status, p.external_rating,
                       u.name AS requester_name, u.business_name AS requester_business
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                JOIN users u ON u.id = c.user_id
                ORDER BY c.id DESC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.price, p.verification_status, p.external_rating,
                       u.name AS requester_name, u.business_name AS requester_business
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                JOIN users u ON u.id = c.user_id
                WHERE c.user_id = ?
                ORDER BY c.id DESC
                """,
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"connections": [_row_to_dict(r) for r in rows]})

    def _get_documents(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        cols = """
            d.id, d.user_id, d.provider_id, d.shipment_id, d.doc_type, d.title,
            d.reference_no, d.file_name, d.mime_type, d.file_size, d.status, d.notes, d.created_at,
            CASE WHEN d.content_base64 != '' THEN 1 ELSE 0 END AS has_file,
            p.name AS provider_name, s.route AS shipment_route, u.business_name
        """
        if user["role"] == "admin":
            rows = conn.execute(
                f"""
                SELECT {cols}
                FROM connect_documents d
                LEFT JOIN providers p ON p.id = d.provider_id
                LEFT JOIN shipments s ON s.id = d.shipment_id
                JOIN users u ON u.id = d.user_id
                ORDER BY d.id DESC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT {cols}
                FROM connect_documents d
                LEFT JOIN providers p ON p.id = d.provider_id
                LEFT JOIN shipments s ON s.id = d.shipment_id
                JOIN users u ON u.id = d.user_id
                WHERE d.user_id = ?
                ORDER BY d.id DESC
                """,
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"documents": [_row_to_dict(r) for r in rows]})

    def _download_document(
        self, conn: sqlite3.Connection, user: sqlite3.Row, doc_id: int
    ) -> None:
        doc = conn.execute("SELECT * FROM connect_documents WHERE id = ?", (doc_id,)).fetchone()
        if not doc:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Document not found.")
            return
        if user["role"] != "admin" and doc["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to download this document.")
            return
        if not doc["content_base64"]:
            self._send_error_json(HTTPStatus.NOT_FOUND, "No binary file attached to this document record.")
            return

        try:
            raw_bytes = base64.b64decode(doc["content_base64"])
        except ValueError:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Stored document payload is corrupted.")
            return

        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", doc["file_name"] or f"document_{doc_id}.bin")
        mime = doc["mime_type"] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw_bytes)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw_bytes)

    def _get_shipment_tracking(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int
    ) -> None:
        shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()
        if not shipment:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
            return
        if user["role"] != "admin" and shipment["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to view this shipment.")
            return

        events = conn.execute(
            """
            SELECT * FROM shipment_tracking_events
            WHERE shipment_id = ?
            ORDER BY id DESC
            """,
            (shipment_id,),
        ).fetchall()
        self._send_json(
            HTTPStatus.OK,
            {
                "shipment": _row_to_dict(shipment),
                "events": [_row_to_dict(e) for e in events],
                "trackingNotice": "Manual / Demo Checkpoint Tracking (live GPS hardware not connected).",
            },
        )

    def _get_cargo(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                "SELECT * FROM cargo_requests ORDER BY id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM cargo_requests WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"cargo": [_row_to_dict(r) for r in rows]})

    def _get_quotations(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        base_select = """
            SELECT q.*, u.name AS user_name, u.business_name,
                   p.category AS provider_category, p.location AS provider_location,
                   p.price AS provider_listed_price, p.verification_status AS provider_verification,
                   p.external_rating AS provider_external_rating
            FROM quotation_requests q
            JOIN users u ON u.id = q.user_id
            LEFT JOIN providers p ON p.id = q.provider_id
        """
        if user["role"] == "admin":
            rows = conn.execute(f"{base_select} ORDER BY q.id DESC").fetchall()
        else:
            rows = conn.execute(
                f"{base_select} WHERE q.user_id = ? ORDER BY q.id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"quotations": [_row_to_dict(r) for r in rows]})

    def _get_shipments(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                """
                SELECT s.*, u.business_name
                FROM shipments s
                JOIN users u ON u.id = s.user_id
                ORDER BY s.id DESC
                """
            ).fetchall()
        elif user["role"] == "operator":
            rows = conn.execute(
                """
                SELECT s.*, u.business_name
                FROM shipments s
                JOIN users u ON u.id = s.user_id
                WHERE s.user_id = ? OR s.operator_user_id = ?
                ORDER BY s.id DESC
                """,
                (user["id"], user["id"]),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT s.*, u.business_name
                FROM shipments s
                JOIN users u ON u.id = s.user_id
                WHERE s.user_id = ?
                ORDER BY s.id DESC
                """,
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"shipments": [_row_to_dict(r) for r in rows]})

    @staticmethod
    def _parse_route_endpoints(route: str) -> tuple[str, str]:
        text = str(route or "").strip()
        for sep in ("→", "->", " to ", " - "):
            if sep in text:
                parts = [p.strip() for p in text.split(sep) if p.strip()]
                if len(parts) >= 2:
                    return parts[0], parts[-1]
        return text, ""

    @staticmethod
    def _resolve_hub_point(
        hub_map: dict[str, tuple[float, float]], place: str
    ) -> Optional[dict[str, Any]]:
        cleaned = str(place or "").strip()
        if not cleaned:
            return None
        low = cleaned.lower()
        for hub_name, coords in hub_map.items():
            if hub_name.lower() == low:
                return {"name": hub_name, "lat": coords[0], "lng": coords[1]}
        for hub_name, coords in hub_map.items():
            if hub_name.lower() in low or low in hub_name.lower():
                return {"name": hub_name, "lat": coords[0], "lng": coords[1]}
        return None

    def _find_impacted_shipments(
        self,
        conn: sqlite3.Connection,
        user: sqlite3.Row,
        primary_shipment_id: Optional[int],
        route: str,
        location_point: str,
    ) -> list[dict[str, Any]]:
        is_admin = user["role"] == "admin"
        is_operator = user["role"] == "operator"
        if is_admin:
            active_rows = conn.execute(
                "SELECT * FROM shipments WHERE status NOT IN ('Delivered', 'Cancelled') ORDER BY id DESC"
            ).fetchall()
        elif is_operator:
            active_rows = conn.execute(
                "SELECT * FROM shipments WHERE (user_id = ? OR operator_user_id = ?) AND status NOT IN ('Delivered', 'Cancelled') ORDER BY id DESC",
                (user["id"], user["id"]),
            ).fetchall()
        else:
            active_rows = conn.execute(
                "SELECT * FROM shipments WHERE user_id = ? AND status NOT IN ('Delivered', 'Cancelled') ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        orig, dest = self._parse_route_endpoints(route)
        keywords = {
            tok.lower()
            for tok in (orig, dest, location_point)
            if tok and len(tok.strip()) >= 3
        }
        impacted: list[dict[str, Any]] = []
        for s in active_rows:
            is_primary = primary_shipment_id is not None and s["id"] == primary_shipment_id
            haystack = f"{s['route']} {s['pickup_location']} {s['drop_location']}".lower()
            route_overlap = any(kw in haystack for kw in keywords)
            if is_primary or route_overlap:
                impacted.append(
                    {
                        "id": s["id"],
                        "route": s["route"],
                        "status": s["status"],
                        "goods_type": s["goods_type"],
                        "weight_tonnes": s["weight_tonnes"],
                        "partner_name": s["partner_name"],
                        "medium": s["medium"],
                        "is_primary": is_primary,
                    }
                )
        return impacted

    def _recommend_rescue_carriers(
        self,
        conn: sqlite3.Connection,
        hub_map: dict[str, tuple[float, float]],
        route: str,
        location_point: str,
        shipment: Optional[sqlite3.Row],
    ) -> list[dict[str, Any]]:
        orig, dest = self._parse_route_endpoints(route)
        target_hub = location_point or orig or dest
        req_weight = float(shipment["weight_tonnes"] or 0.0) if shipment else 3.5
        if req_weight <= 0:
            req_weight = 3.5
        req_goods = (shipment["goods_type"] if shipment else "General Goods").lower()

        candidates: list[dict[str, Any]] = []

        # 1. Active fleet vehicles from operator pools
        fleet_rows = conn.execute(
            """
            SELECT v.*, u.business_name AS company_name
            FROM vehicles v
            JOIN users u ON u.id = v.operator_id
            WHERE v.status != 'Maintenance'
            ORDER BY v.id ASC
            """
        ).fetchall()
        for v in fleet_rows:
            hub = v["current_hub"] or v["home_hub"]
            dist = distance_between_hubs(hub, target_hub, hub_map) if target_hub else 45.0
            if dist is None:
                dist = 65.0 if (hub.lower() in route.lower()) else 120.0
            cap = float(v["max_weight_tonnes"] or 10.0)
            cap_ok = cap >= req_weight
            goods_ok = (
                "all" in (v["allowed_cargo_types"] or "").lower()
                or "general" in (v["allowed_cargo_types"] or "").lower()
                or req_goods.split()[0] in (v["allowed_cargo_types"] or "").lower()
            )
            score = 88 - min(40, int(dist / 6)) + (10 if cap_ok else -20) + (6 if v["status"] == "Available" else 0) + (5 if goods_ok else 0)
            eta_min = max(25, int(round((dist / 45.0) * 60 + 20)))
            est_cost = max(4500, int(round(3800 + dist * 34 + req_weight * 650)))
            candidates.append(
                {
                    "carrier_id": None,
                    "source": "Fleet Vehicle",
                    "carrier_name": v["company_name"],
                    "category": "Fleet Operator",
                    "vehicle_code": v["vehicle_code"],
                    "vehicle_type": v["vehicle_type"],
                    "capacity_tonnes": cap,
                    "availability": v["status"],
                    "hub": hub,
                    "distance_km": round(dist, 1),
                    "route_score": max(20, min(99, score)),
                    "capacity_fit": "Capacity Verified" if cap_ok else "Partial / Split Load",
                    "eta_minutes": eta_min,
                    "estimated_cost": est_cost,
                    "verified": True,
                    "match_reason": f"{v['vehicle_type']} ({cap:g}t) stationed at {hub} ({round(dist)} km away)",
                }
            )

        # 2. Collaborative shared trucks with open capacity
        collab_rows = conn.execute(
            "SELECT * FROM transport_company_trucks WHERE status != 'Closed' AND available_capacity_tonnes > 0 ORDER BY id ASC"
        ).fetchall()
        for t in collab_rows:
            hub = t["current_location"]
            dist = distance_between_hubs(hub, target_hub, hub_map) if target_hub else 55.0
            if dist is None:
                dist = 35.0 if (hub.lower() in route.lower() or (t["destination"] or "").lower() in route.lower()) else 110.0
            cap = float(t["available_capacity_tonnes"] or 0.0)
            cap_ok = cap >= req_weight
            corridor_match = (
                orig.lower() in (t["route"] or "").lower()
                or dest.lower() in (t["route"] or "").lower()
                or (location_point and location_point.lower() in (t["route"] or "").lower())
            )
            score = 84 - min(35, int(dist / 6)) + (12 if corridor_match else 0) + (8 if cap_ok else -15)
            eta_min = max(30, int(round((dist / 45.0) * 60 + 25)))
            est_cost = max(3800, int(round(req_weight * float(t["rate_per_ton"] or 1800) + dist * 18)))
            candidates.append(
                {
                    "carrier_id": None,
                    "source": "Collab Pool",
                    "carrier_name": t["company_name"],
                    "category": "Shared Fleet",
                    "vehicle_code": t["truck_code"],
                    "vehicle_type": t["vehicle_type"],
                    "capacity_tonnes": cap,
                    "availability": f"{cap:g}t Free ({t['status']})",
                    "hub": hub,
                    "distance_km": round(dist, 1),
                    "route_score": max(20, min(99, score)),
                    "capacity_fit": "Capacity Verified" if cap_ok else "Partial Space Only",
                    "eta_minutes": eta_min,
                    "estimated_cost": est_cost,
                    "verified": True,
                    "match_reason": f"Running {t['route']} with {cap:g}t available capacity",
                }
            )

        # 3. Directory Logistics Providers (Transporters / Forwarders / Shipping Lines)
        prov_rows = conn.execute(
            """
            SELECT * FROM providers
            WHERE category IN ('Transporter', 'Freight Forwarder', 'Shipping Line')
              AND availability_status != 'Unavailable'
            ORDER BY CASE WHEN verification_status = 'Verified' THEN 0 ELSE 1 END,
                     COALESCE(external_rating, 3.8) DESC, id ASC
            LIMIT 18
            """
        ).fetchall()
        for p in prov_rows:
            loc_str = p["location"] or ""
            lanes_str = p["lanes"] or ""
            ports_str = p["ports"] or ""
            haystack = f"{loc_str} {lanes_str} {ports_str}".lower()
            route_hit = (orig and orig.lower() in haystack) or (dest and dest.lower() in haystack) or (location_point and location_point.lower() in haystack)
            dist = 42.0 if route_hit else 135.0
            for hub_name in hub_map:
                if hub_name.lower() in loc_str.lower() and target_hub:
                    d_calc = distance_between_hubs(hub_name, target_hub, hub_map)
                    if d_calc is not None:
                        dist = d_calc
                        break
            cap_est = 16.0 if "32ft" in (p["service"] or "").lower() or "container" in (p["service"] or "").lower() else 9.0
            score = 72 + (14 if route_hit else 0) + (8 if p["verification_status"] == "Verified" else 0) - min(25, int(dist / 12))
            eta_min = max(40, int(round((dist / 48.0) * 60 + 30)))
            est_cost = int(p["listed_rate_numeric"]) if p["listed_rate_numeric"] and p["listed_rate_numeric"] > 1000 else int(round(5200 + dist * 32))
            candidates.append(
                {
                    "carrier_id": p["id"],
                    "source": "CONNECT Partner",
                    "carrier_name": p["name"],
                    "category": p["category"],
                    "vehicle_code": f"RES-{p['id']:03d}",
                    "vehicle_type": "Heavy Commercial / Container" if cap_est >= 15 else "Medium 14ft-19ft Truck",
                    "capacity_tonnes": cap_est,
                    "availability": p["availability_status"] or "Available",
                    "hub": p["location"],
                    "distance_km": round(dist, 1),
                    "route_score": max(25, min(98, score)),
                    "capacity_fit": "Capacity Verified" if cap_est >= req_weight else "Check Tonnage",
                    "eta_minutes": eta_min,
                    "estimated_cost": est_cost,
                    "verified": p["verification_status"] == "Verified",
                    "match_reason": f"{p['category']} near {p['location']} · {p['capacity_note'] or p['service'][:48]}",
                }
            )

        candidates.sort(key=lambda c: (-c["route_score"], c["eta_minutes"], c["estimated_cost"]))
        if not candidates:
            candidates.append(
                {
                    "carrier_id": None,
                    "source": "Standby Network",
                    "carrier_name": "Western Transport Services",
                    "category": "Transporter",
                    "vehicle_code": "STBY-901",
                    "vehicle_type": "19ft Closed Container",
                    "capacity_tonnes": 10.0,
                    "availability": "Standby",
                    "hub": orig or "Mumbai",
                    "distance_km": 45.0,
                    "route_score": 78,
                    "capacity_fit": "Capacity Verified",
                    "eta_minutes": 65,
                    "estimated_cost": 9500,
                    "verified": True,
                    "match_reason": "Default regional standby relief carrier",
                }
            )
        return candidates[:4]

    def _emit_disruption_notification(
        self,
        conn: sqlite3.Connection,
        disruption_id: Optional[int],
        user_id: int,
        level: str,
        title: str,
        message: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO disruption_notifications (disruption_id, user_id, level, title, message, is_read, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (disruption_id, user_id, level, title, message, utc_now_iso()),
        )

    def _log_disruption_event(
        self,
        conn: sqlite3.Connection,
        disruption_id: int,
        actor_name: str,
        status: str,
        notes: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO disruption_events (disruption_id, actor_name, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (disruption_id, actor_name, status, notes, utc_now_iso()),
        )

    def _enrich_disruption_row(
        self,
        conn: sqlite3.Connection,
        user: sqlite3.Row,
        hub_map: dict[str, tuple[float, float]],
        row: sqlite3.Row,
    ) -> dict[str, Any]:
        d = _row_to_dict(row)
        shipment_row = None
        if row["shipment_id"] is not None:
            shipment_row = conn.execute(
                "SELECT * FROM shipments WHERE id = ?", (row["shipment_id"],)
            ).fetchone()
        d["shipment_details"] = _row_to_dict(shipment_row) if shipment_row else None
        d["impacted_shipments"] = self._find_impacted_shipments(
            conn, user, row["shipment_id"], row["route"], row["location_point"]
        )
        if d["status"] != "Resolved":
            d["recommendations"] = self._recommend_rescue_carriers(
                conn, hub_map, row["route"], row["location_point"], shipment_row
            )
        else:
            d["recommendations"] = []
        events = conn.execute(
            "SELECT * FROM disruption_events WHERE disruption_id = ? ORDER BY id ASC",
            (row["id"],),
        ).fetchall()
        d["events"] = [_row_to_dict(e) for e in events]

        orig, dest = self._parse_route_endpoints(row["route"])
        orig_pt = self._resolve_hub_point(hub_map, orig) or {"name": orig or "Origin", "lat": 19.0760, "lng": 72.8777}
        dest_pt = self._resolve_hub_point(hub_map, dest) or {"name": dest or "Destination", "lat": 18.5204, "lng": 73.8567}
        loc_pt = self._resolve_hub_point(hub_map, row["location_point"])
        if not loc_pt:
            loc_pt = {
                "name": row["location_point"] or f"Midpoint ({orig}→{dest})",
                "lat": round((orig_pt["lat"] + dest_pt["lat"]) / 2.0, 4),
                "lng": round((orig_pt["lng"] + dest_pt["lng"]) / 2.0, 4),
            }
        d["map_points"] = {"origin": orig_pt, "disruption": loc_pt, "destination": dest_pt}
        return d

    def _get_disruptions(
        self, conn: sqlite3.Connection, user: sqlite3.Row, query: Optional[dict[str, list[str]]] = None
    ) -> None:
        query = query or {}
        sev_filter = (query.get("severity", ["all"])[0] or "all").strip()
        status_filter = (query.get("status", ["all"])[0] or "all").strip()
        search_filter = (query.get("search", [""])[0] or "").strip().lower()

        if user["role"] == "admin":
            all_rows = conn.execute("SELECT * FROM disruptions ORDER BY id DESC").fetchall()
            notif_rows = conn.execute(
                "SELECT * FROM disruption_notifications ORDER BY id DESC LIMIT 15"
            ).fetchall()
        else:
            all_rows = conn.execute(
                "SELECT * FROM disruptions WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
            notif_rows = conn.execute(
                "SELECT * FROM disruption_notifications WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (user["id"],),
            ).fetchall()

        hub_map = load_hub_map(conn)
        enriched_all = [self._enrich_disruption_row(conn, user, hub_map, r) for r in all_rows]

        # Compute live Analytics across all visible disruptions
        active_list = [d for d in enriched_all if d["status"] != "Resolved"]
        resolved_list = [d for d in enriched_all if d["status"] == "Resolved"]
        affected_ids: set[int] = set()
        for d in active_list:
            if d.get("shipment_id"):
                affected_ids.add(int(d["shipment_id"]))
            for imp in d.get("impacted_shipments", []):
                affected_ids.add(int(imp["id"]))

        res_durations: list[float] = []
        for d in resolved_list:
            if d.get("resolved_at") and d.get("created_at"):
                try:
                    t1 = datetime.fromisoformat(d["created_at"].replace("Z", "+00:00"))
                    t2 = datetime.fromisoformat(d["resolved_at"].replace("Z", "+00:00"))
                    mins = max(1.0, (t2 - t1).total_seconds() / 60.0)
                    res_durations.append(mins)
                except ValueError:
                    pass
        avg_res_min = round(sum(res_durations) / len(res_durations), 1) if res_durations else 0.0
        if avg_res_min >= 60:
            avg_res_disp = f"{int(avg_res_min // 60)}h {int(round(avg_res_min % 60))}m"
        elif avg_res_min > 0:
            avg_res_disp = f"{int(round(avg_res_min))}m"
        else:
            avg_res_disp = "—"

        analytics = {
            "total_incidents": len(enriched_all),
            "active_disruptions": len(active_list),
            "critical_active": sum(1 for d in active_list if d["severity"] == "Critical"),
            "high_active": sum(1 for d in active_list if d["severity"] == "High"),
            "affected_shipments": len(affected_ids),
            "resolved_incidents": len(resolved_list),
            "rescue_assigned_count": sum(
                1 for d in enriched_all if d.get("assigned_carrier_name") or d["status"] in {"Rescue Assigned", "In Transit", "Resolved"}
            ),
            "avg_resolution_minutes": avg_res_min,
            "avg_resolution_display": avg_res_disp,
        }

        filtered = enriched_all
        if sev_filter and sev_filter != "all":
            filtered = [d for d in filtered if d["severity"] == sev_filter]
        if status_filter == "active":
            filtered = [d for d in filtered if d["status"] != "Resolved"]
        elif status_filter and status_filter != "all":
            filtered = [d for d in filtered if d["status"] == status_filter]
        if search_filter:
            filtered = [
                d
                for d in filtered
                if search_filter in (d.get("route") or "").lower()
                or search_filter in (d.get("issue") or "").lower()
                or search_filter in (d.get("location_point") or "").lower()
                or search_filter in (d.get("incident_code") or "").lower()
                or search_filter in (d.get("rescue_partner") or "").lower()
                or search_filter in (d.get("assigned_carrier_name") or "").lower()
            ]

        notifs = [_row_to_dict(n) for n in notif_rows]
        self._send_json(
            HTTPStatus.OK,
            {
                "disruptions": filtered,
                "analytics": analytics,
                "notifications": notifs,
                "unread_notifications": sum(1 for n in notifs if not n["is_read"]),
                "critical_unread": sum(1 for n in notifs if not n["is_read"] and n["level"] == "Critical"),
                "hub_coordinates": {
                    (k.upper() if k in {"jnpt", "jnpa"} else k.title()): [v[0], v[1]]
                    for k, v in hub_map.items()
                },
            },
        )

    def _get_disruption_recommendations(
        self, conn: sqlite3.Connection, user: sqlite3.Row, disruption_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM disruptions WHERE id = ?", (disruption_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Disruption record not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to inspect this disruption.")
            return
        hub_map = load_hub_map(conn)
        enriched = self._enrich_disruption_row(conn, user, hub_map, row)
        self._send_json(
            HTTPStatus.OK,
            {
                "disruption": enriched,
                "recommendations": enriched["recommendations"],
            },
        )

    def _get_insights(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        is_operator = user["role"] == "operator"
        if is_admin:
            where_ship = ""
            ship_params: tuple[Any, ...] = ()
            where_user = ""
            params: tuple[Any, ...] = ()
        elif is_operator:
            where_ship = "WHERE (user_id = ? OR operator_user_id = ?)"
            ship_params = (user["id"], user["id"])
            where_user = "WHERE user_id = ?"
            params = (user["id"],)
        else:
            where_ship = "WHERE user_id = ?"
            ship_params = (user["id"],)
            where_user = "WHERE user_id = ?"
            params = (user["id"],)

        total_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_ship}", ship_params
        ).fetchone()[0]
        delivered_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_ship + (' AND ' if where_ship else 'WHERE ')}status = 'Delivered'",
            ship_params,
        ).fetchone()[0]
        disrupted_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_ship + (' AND ' if where_ship else 'WHERE ')}status = 'Disrupted'",
            ship_params,
        ).fetchone()[0]
        space_cargo_weight = conn.execute(
            f"SELECT COALESCE(SUM(weight), 0) FROM cargo_requests {where_user}", params
        ).fetchone()[0]
        loop_cargo_weight = conn.execute(
            f"SELECT COALESCE(SUM(weight_tonnes), 0) FROM shipments {where_ship}", ship_params
        ).fetchone()[0]
        total_cargo_weight = float(space_cargo_weight) + float(loop_cargo_weight)
        cargo_count = conn.execute(
            f"SELECT COUNT(*) FROM cargo_requests {where_user}", params
        ).fetchone()[0]
        total_quotations = conn.execute(
            f"SELECT COUNT(*) FROM quotation_requests {where_user}", params
        ).fetchone()[0]
        total_freight_charge = conn.execute(
            f"SELECT COALESCE(SUM(total_charge), 0) FROM shipments {where_ship}",
            ship_params,
        ).fetchone()[0]
        avg_rate_per_km = conn.execute(
            f"SELECT COALESCE(AVG(NULLIF(rate_per_km, 0)), 0) FROM shipments {where_ship}",
            ship_params,
        ).fetchone()[0]
        total_distance_km = conn.execute(
            f"SELECT COALESCE(SUM(distance_km), 0) FROM shipments {where_ship}",
            ship_params,
        ).fetchone()[0]

        status_rows = conn.execute(
            f"SELECT status, COUNT(*) AS count FROM shipments {where_ship} GROUP BY status",
            ship_params,
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "insights": {
                    "totalShipments": total_shipments,
                    "deliveredShipments": delivered_shipments,
                    "disruptedShipments": disrupted_shipments,
                    "cargoCount": cargo_count,
                    "totalCargoWeight": round(float(total_cargo_weight), 2),
                    "totalQuotations": total_quotations,
                    "totalFreightCharge": int(total_freight_charge),
                    "avgRatePerKm": round(float(avg_rate_per_km), 2),
                    "totalDistanceKm": round(float(total_distance_km), 1),
                    "shipmentsByStatus": [_row_to_dict(r) for r in status_rows],
                }
            },
        )

    def _get_freight_history(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                "SELECT * FROM freight_calculations ORDER BY id DESC LIMIT 10"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM freight_calculations WHERE user_id = ? ORDER BY id DESC LIMIT 10",
                (user["id"],),
            ).fetchall()
        self._send_json(
            HTTPStatus.OK, {"calculations": [_row_to_dict(r) for r in rows]}
        )

    def _get_route_history(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                "SELECT * FROM route_plans ORDER BY id DESC LIMIT 15"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM route_plans WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (user["id"],),
            ).fetchall()

        plans = []
        for row in rows:
            item = _row_to_dict(row)
            raw_plan = item.pop("plan_json", "{}")
            try:
                item["plan"] = json.loads(raw_plan)
            except ValueError:
                item["plan"] = None
            plans.append(item)

        self._send_json(HTTPStatus.OK, {"plans": plans})

    def _get_telemetry(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                """
                SELECT t.*, s.route, s.status AS shipment_status, s.goods_type,
                       s.medium, s.partner_name, s.distance_km
                FROM shipment_telemetry t
                JOIN shipments s ON s.id = t.shipment_id
                ORDER BY t.id DESC
                """
            ).fetchall()
        elif user["role"] == "operator":
            rows = conn.execute(
                """
                SELECT t.*, s.route, s.status AS shipment_status, s.goods_type,
                       s.medium, s.partner_name, s.distance_km
                FROM shipment_telemetry t
                JOIN shipments s ON s.id = t.shipment_id
                WHERE t.user_id = ? OR s.operator_user_id = ?
                ORDER BY t.id DESC
                """,
                (user["id"], user["id"]),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT t.*, s.route, s.status AS shipment_status, s.goods_type,
                       s.medium, s.partner_name, s.distance_km
                FROM shipment_telemetry t
                JOIN shipments s ON s.id = t.shipment_id
                WHERE t.user_id = ?
                ORDER BY t.id DESC
                """,
                (user["id"],),
            ).fetchall()

        items = [_row_to_dict(r) for r in rows]
        count = len(items)
        avg_cargo_temp = (
            round(sum(float(i["cargo_temp_c"]) for i in items) / count, 1) if count else 0.0
        )
        avg_health = (
            round(sum(int(i["equipment_health_pct"]) for i in items) / count) if count else 0
        )
        avg_speed = (
            round(sum(int(i["speed_kmh"]) for i in items) / count) if count else 0
        )
        weather_alerts = sum(
            1
            for i in items
            if i["weather_condition"] != "Clear"
            or float(i["rain_mm_hr"]) >= 4.0
            or float(i["visibility_km"]) <= 4.0
            or i["vehicle_condition"] != "Optimal"
        )

        self._send_json(
            HTTPStatus.OK,
            {
                "summary": {
                    "trackedVehicles": count,
                    "avgCargoTempC": avg_cargo_temp,
                    "weatherAlerts": weather_alerts,
                    "avgEquipmentHealthPct": avg_health,
                    "avgSpeedKmh": avg_speed,
                },
                "telemetry": items,
            },
        )

    # ---------- POST Handlers ----------

    def _handle_api_post(
        self, conn: sqlite3.Connection, path: str, body: dict[str, Any]
    ) -> None:
        if path == "/api/auth/register":
            self._post_register(conn, body)
            return

        if path == "/api/auth/login":
            self._post_login(conn, body)
            return

        if path == "/api/auth/logout":
            self._post_logout(conn)
            return

        user = self._require_auth(conn)
        if not user:
            return

        if path == "/api/providers":
            if not self._require_admin(user):
                return
            self._post_provider(conn, user, body)
            return

        if path.startswith("/api/providers/") and path.endswith("/reviews"):
            raw_id = path[len("/api/providers/"):-len("/reviews")]
            try:
                provider_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid provider id.")
                return
            self._post_provider_review(conn, user, provider_id, body)
            return

        if path == "/api/connect/connections":
            self._post_connection(conn, user, body)
            return

        if path == "/api/connect/documents":
            self._post_document(conn, user, body)
            return

        if path == "/api/connect/register-partner":
            self._post_register_partner(conn, user, body)
            return

        if path == "/api/connect/rate-cards":
            self._post_rate_card(conn, user, body)
            return

        if path.startswith("/api/connect/connections/") and path.endswith("/messages"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    conn_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid connection id.")
                    return
                self._post_connection_message(conn, user, conn_id, body)
                return

        if path == "/api/connect/projects":
            self._post_connect_project(conn, user, body)
            return

        if path.startswith("/api/connect/projects/") and path.endswith("/milestones"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    proj_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid project id.")
                    return
                self._post_project_milestone(conn, user, proj_id, body)
                return

        if path.startswith("/api/connect/projects/") and path.endswith("/expenses"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    proj_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid project id.")
                    return
                self._post_project_expense(conn, user, proj_id, body)
                return

        if path == "/api/connect/rfqs":
            self._post_connect_rfq(conn, user, body)
            return

        if path.startswith("/api/connect/rfqs/quotes/") and path.endswith("/accept"):
            parts = path.split("/")
            if len(parts) == 7:
                try:
                    quote_id = int(parts[5])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quote id.")
                    return
                self._post_accept_rfq_quote(conn, user, quote_id)
                return

        if path.startswith("/api/connect/rfqs/") and path.endswith("/quote"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    rfq_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid RFQ id.")
                    return
                self._post_rfq_quote(conn, user, rfq_id, body)
                return

        if path.startswith("/api/connect/notifications/") and path.endswith("/read"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    notif_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid notification id.")
                    return
                self._post_notification_read(conn, user, notif_id)
                return

        if path.startswith("/api/shipments/") and path.endswith("/tracking"):
            raw_id = path[len("/api/shipments/"):-len("/tracking")]
            try:
                shipment_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment id.")
                return
            self._post_shipment_tracking(conn, user, shipment_id, body)
            return

        if path == "/api/quotations":
            self._post_quotation(conn, user, body)
            return

        if path == "/api/cargo":
            self._post_cargo(conn, user, body)
            return

        if path == "/api/cargo/matches":
            self._post_cargo_matches(conn, user)
            return

        if path == "/api/cargo/share":
            self._post_cargo_share(conn, user, body)
            return

        if path == "/api/shipments":
            self._post_shipment(conn, user, body)
            return

        if path == "/api/disruptions":
            self._post_disruption(conn, user, body)
            return

        if path == "/api/complaints":
            self._post_complaint(conn, user, body)
            return

        if path.startswith("/api/complaints/") and path.endswith("/messages"):
            parts = path.split("/")
            if len(parts) == 5:
                try:
                    complaint_id = int(parts[3])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint id.")
                    return
                self._post_complaint_message(conn, user, complaint_id, body)
                return

        if path.startswith("/api/complaints/") and path.endswith("/evidence"):
            parts = path.split("/")
            if len(parts) == 5:
                try:
                    complaint_id = int(parts[3])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint id.")
                    return
                self._post_complaint_evidence(conn, user, complaint_id, body)
                return

        if path.startswith("/api/complaints/") and path.endswith("/escalate"):
            parts = path.split("/")
            if len(parts) == 5:
                try:
                    complaint_id = int(parts[3])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint id.")
                    return
                self._post_complaint_escalate(conn, user, complaint_id, body)
                return

        if path == "/api/disruptions/notifications/read-all":
            self._post_disruption_notifications_read_all(conn, user)
            return

        if path.startswith("/api/disruptions/notifications/") and path.endswith("/read"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    notif_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid notification id.")
                    return
                self._post_disruption_notification_read(conn, user, notif_id)
                return

        if path.startswith("/api/disruptions/") and path.endswith("/assign"):
            parts = path.split("/")
            if len(parts) == 5:
                try:
                    disruption_id = int(parts[3])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption id.")
                    return
                self._post_disruption_assign(conn, user, disruption_id, body)
                return

        if path == "/api/freight/calculate":
            self._post_freight_calculate(conn, user, body)
            return

        if path == "/api/routes/optimize":
            self._post_route_optimize(conn, user, body)
            return

        if path == "/api/telemetry/simulate":
            self._post_telemetry_simulate(conn, user, body)
            return

        if path == "/api/loop/preview-discount":
            self._post_loop_preview_discount(body)
            return

        if path == "/api/loop/loads":
            self._post_loop_load(conn, user, body)
            return

        if path.startswith("/api/loop/loads/") and path.endswith("/book-normal"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    offer_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid load offer id.")
                    return
                self._post_loop_book_normal(conn, user, offer_id)
                return

        if path == "/api/loop/accept":
            self._post_loop_accept(conn, user, body)
            return

        if path == "/api/loop/decline":
            self._post_loop_decline(conn, user, body)
            return

        if path == "/api/coco/coordination":
            self._post_coco_coordination(conn, user, body)
            return

        if path == "/api/coco/notifications/read-all":
            self._post_coco_notifications_read_all(conn, user)
            return

        if path == "/api/freight-compare/rate-sheets":
            self._post_freight_compare_rate_sheet(conn, user, body)
            return

        if path == "/api/freight-compare/quote":
            self._post_freight_compare_quote(conn, user, body)
            return

        if path.startswith("/api/coco/notifications/") and path.endswith("/read"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    notif_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid notification id.")
                    return
                self._post_coco_notification_read(conn, user, notif_id)
                return

        if path.startswith("/api/loop/alerts/") and path.endswith("/read"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    alert_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid alert id.")
                    return
                self._post_loop_alert_read(conn, user, alert_id)
                return

        if path.startswith("/api/loop/legs/"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    shipment_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid leg shipment id.")
                    return
                action = parts[5]
                if action == "documents":
                    self._post_leg_document(conn, user, shipment_id, body)
                    return
                if action == "chat":
                    self._post_leg_chat(conn, user, shipment_id, body)
                    return
                if action == "escrow":
                    self._post_leg_escrow(conn, user, shipment_id, body)
                    return
                if action == "delay":
                    self._post_leg_delay(conn, user, shipment_id, body)
                    return
                if action == "cancel":
                    self._post_leg_cancel(conn, user, shipment_id, body)
                    return
                if action == "replace":
                    self._post_leg_replace(conn, user, shipment_id, body)
                    return

        if path == "/api/trucklink/bookings":
            self._post_trucklink_booking(conn, user, body)
            return

        if path.startswith("/api/trucklink/bookings/") and path.endswith("/verify-otp"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    booking_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid booking id.")
                    return
                self._post_trucklink_verify_otp(conn, user, booking_id, body)
                return

        if path == "/api/trucklink/disputes":
            self._post_trucklink_dispute(conn, user, body)
            return

        if path == "/api/erp/orders":
            self._post_erp_order(conn, user, body)
            return

        if path.startswith("/api/erp/orders/") and path.endswith("/dispatch"):
            parts = path.split("/")
            if len(parts) == 6:
                try:
                    order_id = int(parts[4])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid order id.")
                    return
                self._post_erp_order_dispatch(conn, user, order_id)
                return

        if path == "/api/erp/contacts":
            self._post_erp_contact(conn, user, body)
            return

        if path == "/api/erp/payments":
            self._post_erp_payment(conn, user, body)
            return

        if path == "/api/loop/collab/trucks":
            self._post_collab_truck(conn, user, body)
            return

        if path == "/api/loop/collab/match":
            self._post_collab_match(conn, user, body)
            return

        if path == "/api/loop/collab/combine":
            self._post_collab_combine(conn, user, body)
            return

        if path.startswith("/api/loop/collab/bookings/") and path.endswith("/status"):
            parts = path.split("/")
            if len(parts) == 7:
                try:
                    booking_id = int(parts[5])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid collab booking id.")
                    return
                self._post_collab_booking_status(conn, user, booking_id, body)
                return

        if path == "/api/loadloop/space/requests":
            self._post_loadloop_space_request(conn, user, body)
            return

        if path == "/api/loadloop/space/vehicles":
            self._post_loadloop_space_vehicle(conn, user, body)
            return

        if path.startswith("/api/loadloop/space/requests/") and path.endswith("/respond"):
            parts = path.split("/")
            if len(parts) == 7:
                try:
                    req_id = int(parts[5])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid space request id.")
                    return
                self._post_loadloop_space_respond(conn, user, req_id, body)
                return

        if path.startswith("/api/loadloop/space/notifications/") and path.endswith("/seen"):
            parts = path.split("/")
            if len(parts) == 7:
                try:
                    req_id = int(parts[5])
                except ValueError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid notification request id.")
                    return
                self._post_loadloop_space_seen(conn, user, req_id)
                return

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _post_register(self, conn: sqlite3.Connection, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        business_name = str(body.get("business_name", "")).strip()
        password = str(body.get("password", ""))

        if len(name) < 2:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Full name must be at least 2 characters.")
            return
        if not EMAIL_RE.match(email):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Please enter a valid email address.")
            return
        if len(business_name) < 2:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Business name is required.")
            return
        if len(password) < 8:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Password must be at least 8 characters.")
            return

        existing = conn.execute(
            "SELECT id FROM users WHERE email = ?", (email,)
        ).fetchone()
        if existing:
            self._send_error_json(HTTPStatus.CONFLICT, "An account with this email already exists.")
            return

        requested_role = str(body.get("role", "business")).strip().lower()
        # Public registration allows 'business' or 'operator', never 'admin'.
        role = requested_role if requested_role in ("business", "operator") else "business"
        now = utc_now_iso()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO users (name, email, business_name, role, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, email, business_name, role, hash_password(password), now),
            )
            user_id = cur.lastrowid
            if role == "operator":
                conn.execute(
                    """
                    INSERT INTO vehicles (
                        operator_id, vehicle_code, vehicle_type, max_weight_tonnes,
                        max_volume_cbm, allowed_cargo_types, permits, home_hub,
                        current_hub, status, created_at
                    )
                    VALUES (?, ?, 'Closed Container', 12.0, 42.0,
                            'General Goods,Textiles,Electronics,Industrial Machinery,Food Products',
                            'MH-STATE,PORT-JNPT,EWAY-OK', 'Pune', 'Pune', 'Available', ?)
                    """,
                    (user_id, f"MH-OP-{user_id:04d}", now),
                )

        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        token = self._create_session(conn, user_id)
        self._send_json(
            HTTPStatus.CREATED,
            {"user": _user_dict(user)},
            extra_headers=[self._session_cookie_header(token, SESSION_TTL_DAYS * 86400)],
        )

    def _post_login(self, conn: sqlite3.Connection, body: dict[str, Any]) -> None:
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", ""))

        if not email or not password:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Email and password are required.")
            return

        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user or not verify_password(password, user["password_hash"]):
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "Invalid email or password.")
            return

        token = self._create_session(conn, user["id"])
        self._send_json(
            HTTPStatus.OK,
            {"user": _user_dict(user)},
            extra_headers=[self._session_cookie_header(token, SESSION_TTL_DAYS * 86400)],
        )

    def _post_logout(self, conn: sqlite3.Connection) -> None:
        raw_token = self._extract_token()
        if raw_token:
            with conn:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(raw_token),))
        self._send_json(
            HTTPStatus.OK,
            {"loggedOut": True},
            extra_headers=[self._session_cookie_header("", 0)],
        )

    def _post_provider(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        name = str(body.get("name", "")).strip()
        category = str(body.get("category", "")).strip()
        location = str(body.get("location", "")).strip()
        service = str(body.get("service", "")).strip()
        price = str(body.get("price", "Request quote")).strip() or "Request quote"
        business_subtype = str(body.get("business_subtype", "")).strip()
        source_name = str(body.get("source_name", "Admin Added")).strip() or "Admin Added"

        if not name or not category or not location or not service:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Name, category, location, and service are required.",
            )
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO providers (
                    name, category, location, service, price, business_subtype,
                    source_name, verification_status, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Unverified', ?, ?)
                """,
                (name, category, location, service, price, business_subtype, source_name, user["id"], utc_now_iso()),
            )
            row = conn.execute(
                "SELECT * FROM providers WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"provider": _row_to_dict(row)})

    def _post_provider_review(
        self, conn: sqlite3.Connection, user: sqlite3.Row, provider_id: int, body: dict[str, Any]
    ) -> None:
        provider = conn.execute("SELECT id FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not provider:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
            return

        try:
            rating = int(body.get("rating", 0))
        except (TypeError, ValueError):
            rating = 0
        if rating < 1 or rating > 5:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Rating must be an integer between 1 and 5.")
            return

        comment = str(body.get("comment", "")).strip()
        if not comment:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Please enter a brief review comment.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO provider_reviews (provider_id, user_id, rating, comment, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (provider_id, user["id"], rating, comment, utc_now_iso()),
            )
            row = conn.execute(
                """
                SELECT pr.*, u.name AS reviewer_name, u.business_name AS reviewer_business
                FROM provider_reviews pr
                JOIN users u ON u.id = pr.user_id
                WHERE pr.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"review": _row_to_dict(row)})

    def _post_connection(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            provider_id = int(body.get("provider_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Valid provider_id is required.")
            return

        connection_type = str(body.get("connection_type", "Partner Inquiry")).strip() or "Partner Inquiry"
        if connection_type not in ALLOWED_CONNECTION_TYPES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid connection_type.")
            return
        message = str(body.get("message", "")).strip()

        provider = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not provider:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
            return

        existing = conn.execute(
            """
            SELECT id, status FROM connect_connections
            WHERE user_id = ? AND provider_id = ? AND status IN ('Pending', 'Connected')
            """,
            (user["id"], provider_id),
        ).fetchone()
        if existing:
            self._send_error_json(
                HTTPStatus.CONFLICT,
                f"A {existing['status']} connection already exists with {provider['name']}.",
            )
            return

        now = utc_now_iso()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_connections (
                    user_id, provider_id, provider_name, connection_type, message, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?)
                """,
                (user["id"], provider["id"], provider["name"], connection_type, message, now, now),
            )
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, 'Connection Request', ?, ?, 0, ?)
                """,
                (user["id"], f"Connection Sent: {provider['name']}", message or f"Sent {connection_type} request.", now),
            )
            row = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.price, p.verification_status, p.external_rating,
                       p.contact_email, p.contact_phone, p.capacity_note
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                WHERE c.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"connection": _row_to_dict(row)})

    def _post_document(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        doc_type = str(body.get("doc_type", "")).strip()
        title = str(body.get("title", "")).strip()
        reference_no = str(body.get("reference_no", "")).strip()
        notes = str(body.get("notes", "")).strip()
        file_name = str(body.get("file_name", "")).strip()
        mime_type = str(body.get("mime_type", "")).strip()
        content_base64 = str(body.get("content_base64", "")).strip()

        if doc_type not in ALLOWED_DOC_TYPES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported document type.")
            return
        if not title:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Document title is required.")
            return

        provider_id = None
        if body.get("provider_id") not in (None, ""):
            try:
                provider_id = int(body.get("provider_id"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid provider_id.")
                return
            if not conn.execute("SELECT id FROM providers WHERE id = ?", (provider_id,)).fetchone():
                self._send_error_json(HTTPStatus.NOT_FOUND, "Linked provider not found.")
                return

        shipment_id = None
        if body.get("shipment_id") not in (None, ""):
            try:
                shipment_id = int(body.get("shipment_id"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment_id.")
                return
            ship = conn.execute("SELECT id, user_id FROM shipments WHERE id = ?", (shipment_id,)).fetchone()
            if not ship:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Linked shipment not found.")
                return
            if user["role"] != "admin" and ship["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this shipment.")
                return

        file_size = 0
        if content_base64:
            if "," in content_base64 and content_base64.startswith("data:"):
                content_base64 = content_base64.split(",", 1)[1]
            try:
                decoded = base64.b64decode(content_base64, validate=True)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid base64 file content.")
                return
            file_size = len(decoded)
            if file_size > MAX_DOC_UPLOAD_BYTES:
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST, "Uploaded file exceeds the 1.5 MB demo limit."
                )
                return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_documents (
                    user_id, provider_id, shipment_id, doc_type, title, reference_no,
                    file_name, mime_type, file_size, content_base64, status, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Uploaded', ?, ?)
                """,
                (
                    user["id"],
                    provider_id,
                    shipment_id,
                    doc_type,
                    title,
                    reference_no,
                    file_name,
                    mime_type,
                    file_size,
                    content_base64,
                    notes,
                    utc_now_iso(),
                ),
            )
            row = conn.execute(
                """
                SELECT id, user_id, provider_id, shipment_id, doc_type, title, reference_no,
                       file_name, mime_type, file_size, status, notes, created_at,
                       CASE WHEN content_base64 != '' THEN 1 ELSE 0 END AS has_file
                FROM connect_documents WHERE id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"document": _row_to_dict(row)})

    def _post_shipment_tracking(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()
        if not shipment:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
            return
        if user["role"] != "admin" and shipment["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this shipment.")
            return

        location = str(body.get("location", "")).strip()
        milestone = str(body.get("milestone", "")).strip()
        notes = str(body.get("notes", "")).strip()
        if not location or milestone not in ALLOWED_TRACKING_MILESTONES:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Valid checkpoint location and milestone are required."
            )
            return

        status_map = {
            "Booked": "Pending",
            "Picked Up": "Processing",
            "In Transit": "In Transit",
            "Hub Arrival": "In Transit",
            "Out for Delivery": "In Transit",
            "Delivered": "Delivered",
            "Exception / Hold": "Disrupted",
        }
        new_status = status_map.get(milestone, shipment["status"])

        with conn:
            cur = conn.execute(
                """
                INSERT INTO shipment_tracking_events (
                    shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Manual / Demo Checkpoint', ?)
                """,
                (shipment_id, user["id"], location, milestone, notes, utc_now_iso()),
            )
            conn.execute("UPDATE shipments SET status = ? WHERE id = ?", (new_status, shipment_id))
            event_row = conn.execute(
                "SELECT * FROM shipment_tracking_events WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            ship_row = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()

        self._send_json(
            HTTPStatus.CREATED,
            {"event": _row_to_dict(event_row), "shipment": _row_to_dict(ship_row)},
        )

    def _post_quotation(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            provider_id = int(body.get("provider_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Valid provider_id is required.")
            return

        notes = str(body.get("notes", "")).strip()
        pickup = str(body.get("pickup", "")).strip()
        destination = str(body.get("destination", "")).strip()
        rate_details = str(body.get("rate_details", "")).strip()
        terms = str(body.get("terms", "")).strip()

        quoted_amount = None
        if body.get("quoted_amount") not in (None, ""):
            try:
                quoted_amount = int(body.get("quoted_amount"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quoted_amount.")
                return

        estimated_transit_days = None
        if body.get("estimated_transit_days") not in (None, ""):
            try:
                estimated_transit_days = int(body.get("estimated_transit_days"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid estimated_transit_days.")
                return

        provider = conn.execute(
            "SELECT * FROM providers WHERE id = ?", (provider_id,)
        ).fetchone()
        if not provider:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO quotation_requests (
                    user_id, provider_id, provider_name, service, notes, status,
                    pickup, destination, quoted_amount, rate_details, estimated_transit_days, terms, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"],
                    provider["id"],
                    provider["name"],
                    provider["service"],
                    notes,
                    pickup,
                    destination,
                    quoted_amount,
                    rate_details,
                    estimated_transit_days,
                    terms,
                    utc_now_iso(),
                ),
            )
            row = conn.execute(
                "SELECT * FROM quotation_requests WHERE id = ?", (cur.lastrowid,)
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"quotation": _row_to_dict(row)})

    def _post_cargo(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        business = str(body.get("business", "")).strip() or user["business_name"]
        pickup = str(body.get("pickup", "")).strip()
        destination = str(body.get("destination", "")).strip()
        date = str(body.get("date", "")).strip()
        cargo_type = str(body.get("type", "")).strip()
        handling = str(body.get("handling", "Standard")).strip()

        try:
            weight = float(body.get("weight", 0))
        except (TypeError, ValueError):
            weight = 0

        if not business or not pickup or not destination or not date or not cargo_type:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "All cargo fields are required.")
            return
        if weight <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Cargo weight must be greater than 0.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO cargo_requests (user_id, business, pickup, destination, weight, date, type, handling, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Available for Matching', ?)
                """,
                (user["id"], business, pickup, destination, weight, date, cargo_type, handling, utc_now_iso()),
            )
            row = conn.execute(
                "SELECT * FROM cargo_requests WHERE id = ?", (cur.lastrowid,)
            ).fetchone()

        self._send_json(HTTPStatus.CREATED, {"cargo": _row_to_dict(row)})

    def _post_cargo_matches(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            cargos = conn.execute("SELECT * FROM cargo_requests ORDER BY id DESC").fetchall()
        else:
            cargos = conn.execute(
                "SELECT * FROM cargo_requests WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        options = conn.execute("SELECT * FROM transport_options ORDER BY id ASC").fetchall()
        all_cargos = conn.execute("SELECT * FROM cargo_requests").fetchall()

        results = []
        for cargo in cargos:
            compatible_vehicles = []
            for vehicle in options:
                if (
                    vehicle["pickup"].lower() == cargo["pickup"].lower()
                    and vehicle["destination"].lower() == cargo["destination"].lower()
                    and vehicle["handling"] == cargo["handling"]
                    and float(vehicle["capacity"]) >= float(cargo["weight"])
                ):
                    # Check if other businesses have compatible cargo to share capacity with
                    co_shippers = [
                        c for c in all_cargos
                        if c["id"] != cargo["id"]
                        and c["pickup"].lower() == cargo["pickup"].lower()
                        and c["destination"].lower() == cargo["destination"].lower()
                        and c["handling"] == cargo["handling"]
                        and (float(c["weight"]) + float(cargo["weight"])) <= float(vehicle["capacity"])
                    ]
                    total_combined_weight = float(cargo["weight"]) + sum(
                        float(c["weight"]) for c in co_shippers
                    )
                    effective_weight = min(total_combined_weight, float(vehicle["capacity"]))
                    shared_cost = (
                        round(vehicle["quote"] * (float(cargo["weight"]) / effective_weight))
                        if co_shippers and effective_weight > 0
                        else vehicle["quote"]
                    )
                    compatible_vehicles.append(
                        {
                            "id": vehicle["id"],
                            "name": vehicle["name"],
                            "pickup": vehicle["pickup"],
                            "destination": vehicle["destination"],
                            "capacity": vehicle["capacity"],
                            "handling": vehicle["handling"],
                            "quote": vehicle["quote"],
                            "sharedEligible": len(co_shippers) > 0,
                            "coShipperCount": len(co_shippers),
                            "estimatedSharedCost": shared_cost,
                        }
                    )

            results.append(
                {
                    "cargo": _row_to_dict(cargo),
                    "matches": compatible_vehicles,
                }
            )

        self._send_json(HTTPStatus.OK, {"results": results})

    def _post_cargo_share(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            cargo_id = int(body.get("cargo_id"))
            vehicle_id = int(body.get("vehicle_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "cargo_id and vehicle_id are required.")
            return

        cargo = conn.execute("SELECT * FROM cargo_requests WHERE id = ?", (cargo_id,)).fetchone()
        if not cargo:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Cargo request not found.")
            return
        if user["role"] != "admin" and cargo["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to access this cargo.")
            return

        vehicle = conn.execute("SELECT * FROM transport_options WHERE id = ?", (vehicle_id,)).fetchone()
        if not vehicle:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Transport option not found.")
            return

        co_shippers = conn.execute(
            """
            SELECT * FROM cargo_requests
            WHERE id != ?
              AND LOWER(pickup) = LOWER(?)
              AND LOWER(destination) = LOWER(?)
              AND handling = ?
            """,
            (cargo["id"], cargo["pickup"], cargo["destination"], cargo["handling"]),
        ).fetchall()

        fitting_partners = []
        running_weight = float(cargo["weight"])
        for partner in co_shippers:
            if running_weight + float(partner["weight"]) <= float(vehicle["capacity"]):
                fitting_partners.append(partner)
                running_weight += float(partner["weight"])

        if fitting_partners and running_weight > 0:
            shared_cost = round(vehicle["quote"] * (float(cargo["weight"]) / running_weight))
            savings = max(0, int(vehicle["quote"]) - shared_cost)
        else:
            shared_cost = int(vehicle["quote"])
            savings = 0

        self._send_json(
            HTTPStatus.OK,
            {
                "estimate": {
                    "cargoId": cargo["id"],
                    "business": cargo["business"],
                    "transporter": vehicle["name"],
                    "individualQuote": int(vehicle["quote"]),
                    "sharedCost": shared_cost,
                    "estimatedSavings": savings,
                    "coShippersMatched": len(fitting_partners),
                    "totalUtilizedTonnes": round(running_weight, 2),
                    "vehicleCapacityTonnes": vehicle["capacity"],
                }
            },
        )

    def _post_shipment(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        route = str(body.get("route", "")).strip()
        status = str(body.get("status", "Pending")).strip()
        partner_name = str(body.get("partner_name", "")).strip()
        goods_type = str(body.get("goods_type", "General Goods")).strip() or "General Goods"
        medium = str(body.get("medium", "Road")).strip() or "Road"
        if medium not in MEDIUM_RATES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid transport medium.")
            return

        try:
            distance_km = float(body.get("distance_km", 0) or 0)
        except (TypeError, ValueError):
            distance_km = 0.0

        try:
            rate_per_km = float(body.get("rate_per_km", 0) or 0)
        except (TypeError, ValueError):
            rate_per_km = 0.0

        try:
            total_charge = int(body.get("total_charge", 0) or 0)
        except (TypeError, ValueError):
            total_charge = 0

        try:
            estimated_savings = int(body.get("estimated_savings", 0) or 0)
        except (TypeError, ValueError):
            estimated_savings = 0

        if not route:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Shipment route is required.")
            return
        if status not in ALLOWED_SHIPMENT_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment status.")
            return

        # Auto-derive rate/km & total_charge when distance is provided without explicit rate
        if distance_km > 0 and rate_per_km <= 0:
            rate_per_km = round(
                MEDIUM_RATES[medium]["base_per_km"] * GOODS_MULTIPLIERS.get(goods_type, 1.0),
                2,
            )
        if distance_km > 0 and total_charge <= 0:
            total_charge = int(round(distance_km * rate_per_km))

        with conn:
            cur = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name,
                    goods_type, medium, distance_km, rate_per_km, total_charge,
                    estimated_savings, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"],
                    route,
                    status,
                    partner_name,
                    goods_type,
                    medium,
                    max(0.0, distance_km),
                    max(0.0, rate_per_km),
                    max(0, total_charge),
                    max(0, estimated_savings),
                    utc_now_iso(),
                ),
            )
            create_default_telemetry_row(
                conn,
                cur.lastrowid,
                user["id"],
                route,
                goods_type,
                medium,
                max(0.0, distance_km),
            )
            origin_part = route.split("→")[0].strip() if "→" in route else route
            conn.execute(
                """
                INSERT INTO shipment_tracking_events (
                    shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Manual / Demo Checkpoint', ?)
                """,
                (
                    cur.lastrowid,
                    user["id"],
                    origin_part,
                    "Delivered" if status == "Delivered" else ("In Transit" if status == "In Transit" else "Booked"),
                    "Shipment created (manual/demo checkpoint tracking).",
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM shipments WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"shipment": _row_to_dict(row)})

    def _post_freight_calculate(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        goods_type = str(body.get("goods_type", "General Goods")).strip()
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        medium = str(body.get("medium", "Road")).strip()
        save_history = bool(body.get("save", True))

        try:
            weight_tonnes = float(body.get("weight_tonnes", 1.0))
        except (TypeError, ValueError):
            weight_tonnes = 0.0

        raw_distance = body.get("distance_km")
        custom_distance = None
        if raw_distance is not None and str(raw_distance).strip() != "":
            try:
                custom_distance = float(raw_distance)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid distance_km value.")
                return
            if custom_distance <= 0:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Distance must be greater than 0 km.")
                return

        if not origin or not destination:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Origin and destination are required.")
            return
        if medium not in MEDIUM_RATES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported transport medium.")
            return
        if weight_tonnes <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Weight must be greater than 0 tonnes.")
            return

        quote = _compute_freight_quote(
            goods_type=goods_type,
            weight_tonnes=weight_tonnes,
            origin=origin,
            destination=destination,
            medium=medium,
            custom_distance_km=custom_distance,
        )

        saved_id = None
        if save_history:
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO freight_calculations (
                        user_id, goods_type, weight_tonnes, origin, destination,
                        medium, route_path, distance_km, charge_per_km, total_charge, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user["id"],
                        quote["goodsType"],
                        quote["weightTonnes"],
                        quote["origin"],
                        quote["destination"],
                        quote["medium"],
                        quote["routePath"],
                        quote["distanceKm"],
                        quote["chargePerKm"],
                        quote["totalCharge"],
                        utc_now_iso(),
                    ),
                )
                saved_id = cur.lastrowid

        quote["id"] = saved_id
        self._send_json(HTTPStatus.OK, {"calculation": quote})

    def _post_route_optimize(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        vehicle_type = str(body.get("vehicle_type", "Medium Truck (16T)")).strip()
        goods_type = str(body.get("goods_type", "General Goods")).strip() or "General Goods"
        priority_mode = str(body.get("priority_mode", "balanced")).strip()
        scenario = str(body.get("scenario", "auto")).strip() or "auto"
        use_live_apis = bool(body.get("use_live_apis", True))
        save_plan = bool(body.get("save", True))

        if not origin or not destination:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Origin and destination locations are required."
            )
            return
        if origin.lower() == destination.lower():
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Origin and destination must be different locations."
            )
            return

        if vehicle_type not in VEHICLE_SPECS:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported vehicle type.")
            return
        if priority_mode not in PRIORITY_WEIGHTS:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported optimization priority.")
            return
        if scenario not in {"auto", "clear", "monsoon", "peak_traffic", "heatwave", "fog"}:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported simulation scenario.")
            return

        try:
            cargo_weight_tonnes = float(body.get("cargo_weight_tonnes", 8.0))
        except (TypeError, ValueError):
            cargo_weight_tonnes = 0.0
        if cargo_weight_tonnes <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Cargo weight must be greater than 0 tonnes."
            )
            return

        try:
            fuel_price_per_l = float(body.get("fuel_price_per_l", 94.5))
        except (TypeError, ValueError):
            fuel_price_per_l = 0.0
        if fuel_price_per_l <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "Fuel price per liter must be greater than 0."
            )
            return

        result = optimize_routes(
            origin=origin,
            destination=destination,
            vehicle_type=vehicle_type,
            cargo_weight_tonnes=cargo_weight_tonnes,
            goods_type=goods_type,
            fuel_price_per_l=fuel_price_per_l,
            priority_mode=priority_mode,
            scenario=scenario,
            use_live_apis=use_live_apis,
        )

        best = next(r for r in result["routes"] if r["isRecommended"])
        saved_id = None
        if save_plan:
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO route_plans (
                        user_id, origin, destination, vehicle_type, cargo_weight_tonnes,
                        goods_type, priority_mode, scenario, recommended_route_name,
                        recommended_route_code, distance_km, estimated_time_min,
                        fuel_liters, fuel_cost, toll_charges, total_cost,
                        estimated_savings, time_savings_min, risk_score,
                        weather_summary, traffic_summary, plan_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user["id"],
                        result["origin"]["name"],
                        result["destination"]["name"],
                        vehicle_type,
                        round(cargo_weight_tonnes, 2),
                        goods_type,
                        priority_mode,
                        scenario,
                        best["name"],
                        best["code"],
                        best["distanceKm"],
                        best["estimatedTimeMin"],
                        best["fuel"]["consumptionLiters"],
                        best["fuel"]["fuelCost"],
                        best["tollCharges"],
                        best["totalCost"],
                        result["savings"]["costSavings"],
                        result["savings"]["timeSavingsMin"],
                        best["riskScore"],
                        f"{best['weather']['condition']} ({best['weather']['tempC']}°C)",
                        f"{best['traffic']['level']} ({best['traffic']['congestionPct']}%)",
                        json.dumps(result),
                        utc_now_iso(),
                    ),
                )
                saved_id = cur.lastrowid

        result["id"] = saved_id
        self._send_json(HTTPStatus.OK, {"optimization": result})

    def _post_telemetry_simulate(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        shipment_id = body.get("shipment_id")
        preset = str(body.get("preset", "tick")).strip()

        if shipment_id is not None and str(shipment_id).strip() != "":
            try:
                sid = int(shipment_id)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment_id.")
                return
            rows = conn.execute(
                """
                SELECT t.*, s.goods_type
                FROM shipment_telemetry t
                JOIN shipments s ON s.id = t.shipment_id
                WHERE t.shipment_id = ?
                """,
                (sid,),
            ).fetchall()
            if not rows:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Telemetry record not found.")
                return
            if user["role"] != "admin" and rows[0]["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this telemetry record.")
                return
        else:
            if user["role"] == "admin":
                rows = conn.execute(
                    """
                    SELECT t.*, s.goods_type
                    FROM shipment_telemetry t
                    JOIN shipments s ON s.id = t.shipment_id
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT t.*, s.goods_type
                    FROM shipment_telemetry t
                    JOIN shipments s ON s.id = t.shipment_id
                    WHERE t.user_id = ?
                    """,
                    (user["id"],),
                ).fetchall()

        now = utc_now_iso()
        with conn:
            for row in rows:
                ambient = float(row["ambient_temp_c"])
                cargo = float(row["cargo_temp_c"])
                humidity = int(row["humidity_pct"])
                wind = int(row["wind_kmh"])
                visibility = float(row["visibility_km"])
                rain = float(row["rain_mm_hr"])
                engine = float(row["engine_temp_c"])
                fuel = int(row["fuel_level_pct"])
                tire = int(row["tire_pressure_psi"])
                battery = float(row["battery_voltage"])
                health = int(row["equipment_health_pct"])
                speed = int(row["speed_kmh"])
                eta = int(row["eta_minutes"])
                weather = str(row["weather_condition"])

                if preset == "monsoon":
                    weather = "Heavy Monsoon"
                    ambient = round(max(20.0, ambient - 3.5), 1)
                    humidity = min(98, humidity + 22)
                    wind = min(58, wind + 18)
                    visibility = 2.4
                    rain = 18.5
                    speed = max(28, speed - 16)
                    eta = eta + 45
                elif preset == "heatwave":
                    weather = "Heatwave"
                    ambient = 42.6
                    cargo = round(cargo + 4.8, 1)
                    humidity = 24
                    wind = 19
                    visibility = 9.2
                    rain = 0.0
                    engine = min(105.0, engine + 12.0)
                    health = max(70, health - 14)
                elif preset == "diagnostic":
                    weather = "Clear"
                    ambient = 28.4
                    is_reefer = "refrigerated" in row["goods_type"].lower() or "food" in row["goods_type"].lower()
                    cargo = 3.5 if is_reefer else 23.0
                    humidity = 54
                    wind = 12
                    visibility = 10.0
                    rain = 0.0
                    engine = 83.5
                    fuel = max(fuel, 78)
                    tire = 106
                    battery = 24.6
                    health = 97
                    speed = max(52, speed)
                else:
                    # Realistic incremental live telemetry poll
                    ambient = round(max(16.0, min(44.0, ambient + random.uniform(-0.8, 0.8))), 1)
                    cargo = round(max(-4.0, min(32.0, cargo + random.uniform(-0.3, 0.3))), 1)
                    humidity = max(25, min(96, humidity + random.randint(-3, 3)))
                    wind = max(4, min(48, wind + random.randint(-3, 4)))
                    visibility = round(max(1.8, min(10.0, visibility + random.uniform(-0.4, 0.4))), 1)
                    rain = round(max(0.0, rain + random.uniform(-0.5, 0.7)) if weather != "Clear" else 0.0, 1)
                    engine = round(max(76.0, min(106.0, engine + random.uniform(-1.2, 1.4))), 1)
                    fuel = max(12, fuel - random.randint(0, 1))
                    tire = max(84, min(110, tire + random.randint(-1, 1)))
                    battery = round(max(22.5, min(25.2, battery + random.uniform(-0.1, 0.1))), 1)
                    health = max(62, min(99, health + random.randint(-1, 1)))
                    speed = max(25, min(85, speed + random.randint(-4, 4)))
                    eta = max(10, eta - random.randint(2, 6))

                cond, reefer = _evaluate_vehicle_condition(
                    row["goods_type"], cargo, engine, tire, health, visibility, rain
                )
                conn.execute(
                    """
                    UPDATE shipment_telemetry
                    SET weather_condition = ?, ambient_temp_c = ?, cargo_temp_c = ?,
                        humidity_pct = ?, wind_kmh = ?, visibility_km = ?, rain_mm_hr = ?,
                        engine_temp_c = ?, fuel_level_pct = ?, tire_pressure_psi = ?,
                        battery_voltage = ?, refrigeration_status = ?, equipment_health_pct = ?,
                        vehicle_condition = ?, speed_kmh = ?, eta_minutes = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        weather, ambient, cargo, humidity, wind, visibility, rain,
                        engine, fuel, tire, battery, reefer, health, cond, speed, eta, now, row["id"]
                    ),
                )

        self._get_telemetry(conn, user)

    def _post_disruption(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        route = str(body.get("route", "")).strip()
        location_point = str(body.get("location_point", "")).strip()
        issue = str(body.get("issue", "")).strip()
        severity = str(body.get("severity", "Medium")).strip()
        shipment_id = body.get("shipment_id")

        if severity not in ALLOWED_DISRUPTION_SEVERITIES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption severity.")
            return

        verified_shipment_id: Optional[int] = None
        shipment_row: Optional[sqlite3.Row] = None
        if shipment_id is not None and str(shipment_id).strip() != "":
            try:
                sid = int(shipment_id)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment_id.")
                return
            shipment_row = conn.execute("SELECT * FROM shipments WHERE id = ?", (sid,)).fetchone()
            if not shipment_row:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
                return
            if user["role"] != "admin" and shipment_row["user_id"] != user["id"] and shipment_row["operator_user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this shipment.")
                return
            verified_shipment_id = sid
            if not route:
                route = shipment_row["route"]

        if not route or not issue:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Route and issue description are required.")
            return

        hub_map = load_hub_map(conn)
        if not location_point:
            orig, _ = self._parse_route_endpoints(route)
            location_point = orig

        recommendations = self._recommend_rescue_carriers(conn, hub_map, route, location_point, shipment_row)
        rescue_partner = recommendations[0]["carrier_name"] if recommendations else "Western Transport Services"
        impacted = self._find_impacted_shipments(conn, user, verified_shipment_id, route, location_point)
        impacted_count = len(impacted) if impacted else (1 if verified_shipment_id else 0)
        impacted_summary = (
            f"{impacted_count} active shipment(s) impacted on {route}: "
            + ", ".join(f"#{s['id']} ({s['route']})" for s in impacted[:3])
            if impacted
            else f"Corridor alert logged on {route}"
        )

        now = utc_now_iso()
        inc_code = f"RR-{datetime.now(timezone.utc).year}-{secrets.randbelow(900) + 100}"

        with conn:
            cur = conn.execute(
                """
                INSERT INTO disruptions (
                    user_id, shipment_id, incident_code, route, location_point, issue,
                    severity, status, rescue_partner, impacted_delivery_count,
                    impacted_summary, updated_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Reported', ?, ?, ?, ?, ?)
                """,
                (
                    user["id"],
                    verified_shipment_id,
                    inc_code,
                    route,
                    location_point,
                    issue,
                    severity,
                    rescue_partner,
                    impacted_count,
                    impacted_summary,
                    now,
                    now,
                ),
            )
            disruption_id = cur.lastrowid
            self._log_disruption_event(
                conn,
                disruption_id,
                user["name"],
                "Reported",
                f"{severity} incident reported at {location_point}: {issue}",
            )
            if verified_shipment_id is not None:
                conn.execute(
                    "UPDATE shipments SET status = 'Disrupted' WHERE id = ?",
                    (verified_shipment_id,),
                )
                conn.execute(
                    """
                    INSERT INTO shipment_tracking_events (
                        shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
                    )
                    VALUES (?, ?, ?, 'Exception / Hold', ?, 'ROUTERESCUE Escalation', ?)
                    """,
                    (
                        verified_shipment_id,
                        user["id"],
                        location_point,
                        f"[{inc_code}] {severity}: {issue}",
                        now,
                    ),
                )

            notif_level = "Critical" if severity == "Critical" else ("Warning" if severity == "High" else "Info")
            self._emit_disruption_notification(
                conn,
                disruption_id,
                user["id"],
                notif_level,
                f"{severity.upper()} Disruption {inc_code}: {route}",
                f"{issue} · Suggested rescue: {rescue_partner} ({impacted_count} delivery impact).",
            )
            row = conn.execute("SELECT * FROM disruptions WHERE id = ?", (disruption_id,)).fetchone()
            enriched = self._enrich_disruption_row(conn, user, hub_map, row)

        self._send_json(HTTPStatus.CREATED, {"disruption": enriched})

    def _post_disruption_assign(
        self, conn: sqlite3.Connection, user: sqlite3.Row, disruption_id: int, body: dict[str, Any]
    ) -> None:
        disruption = conn.execute("SELECT * FROM disruptions WHERE id = ?", (disruption_id,)).fetchone()
        if not disruption:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Disruption record not found.")
            return
        if user["role"] != "admin" and disruption["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to assign rescue carrier.")
            return

        carrier_name = str(body.get("carrier_name", "")).strip()
        vehicle_code = str(body.get("vehicle_code", "")).strip() or f"RSC-{disruption_id:03d}"
        notes = str(body.get("notes", "")).strip()
        raw_cid = body.get("carrier_id")
        carrier_id: Optional[int] = None
        if raw_cid is not None and str(raw_cid).strip() != "":
            try:
                carrier_id = int(raw_cid)
                prow = conn.execute("SELECT id, name FROM providers WHERE id = ?", (carrier_id,)).fetchone()
                if prow and not carrier_name:
                    carrier_name = prow["name"]
            except (TypeError, ValueError):
                carrier_id = None

        if not carrier_name:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Rescue carrier name is required.")
            return

        now = utc_now_iso()
        with conn:
            conn.execute(
                """
                UPDATE disruptions
                SET assigned_carrier_id = ?, assigned_carrier_name = ?, assigned_vehicle_code = ?,
                    rescue_partner = ?, status = 'Rescue Assigned', updated_at = ?
                WHERE id = ?
                """,
                (carrier_id, carrier_name, vehicle_code, carrier_name, now, disruption_id),
            )
            self._log_disruption_event(
                conn,
                disruption_id,
                user["name"],
                "Rescue Assigned",
                f"Confirmed rescue carrier: {carrier_name} ({vehicle_code}). {notes}".strip(),
            )
            if disruption["shipment_id"] is not None:
                conn.execute(
                    "UPDATE shipments SET partner_name = ? WHERE id = ?",
                    (carrier_name, disruption["shipment_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO shipment_tracking_events (
                        shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
                    )
                    VALUES (?, ?, ?, 'In Transit', ?, 'ROUTERESCUE Relief Dispatch', ?)
                    """,
                    (
                        disruption["shipment_id"],
                        disruption["user_id"],
                        disruption["location_point"] or disruption["route"],
                        f"Rescue carrier {carrier_name} ({vehicle_code}) assigned for handoff.",
                        now,
                    ),
                )
            self._emit_disruption_notification(
                conn,
                disruption_id,
                disruption["user_id"],
                "Info",
                f"Rescue Assigned: {disruption['incident_code'] or ('#' + str(disruption_id))}",
                f"Confirmed {carrier_name} ({vehicle_code}) on {disruption['route']}.",
            )
            row = conn.execute("SELECT * FROM disruptions WHERE id = ?", (disruption_id,)).fetchone()
            hub_map = load_hub_map(conn)
            enriched = self._enrich_disruption_row(conn, user, hub_map, row)

        self._send_json(HTTPStatus.OK, {"disruption": enriched})

    def _post_disruption_notification_read(
        self, conn: sqlite3.Connection, user: sqlite3.Row, notif_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM disruption_notifications WHERE id = ?", (notif_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Notification not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute("UPDATE disruption_notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        self._send_json(HTTPStatus.OK, {"read": True, "id": notif_id})

    def _post_disruption_notifications_read_all(
        self, conn: sqlite3.Connection, user: sqlite3.Row
    ) -> None:
        with conn:
            if user["role"] == "admin":
                conn.execute("UPDATE disruption_notifications SET is_read = 1")
            else:
                conn.execute("UPDATE disruption_notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        self._send_json(HTTPStatus.OK, {"readAll": True})

    @staticmethod
    def _pdf_escape_text(val: str) -> str:
        cleaned = str(val or "").encode("ascii", "replace").decode("ascii")
        return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _build_freight_comparison_pdf(
        self, title: str, subtitle: str, warnings: list[str], rows: list[dict[str, Any]]
    ) -> bytes:
        """Build a valid multi-page PDF 1.4 document with zero external dependencies."""
        lines: list[str] = [
            title,
            subtitle,
            "----------------------------------------------------------------------------------------------------",
        ]
        for w in warnings:
            lines.append(f"! {w[:98]}")
        if warnings:
            lines.append("----------------------------------------------------------------------------------------------------")
        lines.append(
            f"{'Provider / Carrier':<28} | {'Mode':<5} | {'Type':<12} | {'Freight USD':<18} | {'Total USD':<16} | {'Transit':<8} | {'Validity':<14}"
        )
        lines.append("-" * 112)
        for r in rows[:40]:
            tags = []
            if r.get("is_cheapest"):
                tags.append("CHEAPEST")
            if r.get("is_fastest"):
                tags.append("FASTEST")
            tag_str = f" [{'/'.join(tags)}]" if tags else ""
            prov = (r["provider_name"] + tag_str)[:28]
            t_str = f"{r['transit_days']}d" if r.get("transit_days") else "Verify"
            lines.append(
                f"{prov:<28} | {r['mode']:<5} | {r['rate_type']:<12} | {r['freight_display'][:18]:<18} | {r['total_display'][:16]:<16} | {t_str:<8} | {str(r['validity_note'])[:14]:<14}"
            )

        # Split lines into pages of 46 lines
        page_chunks = [lines[i : i + 46] for i in range(0, len(lines), 46)] or [["No rates"]]
        objects: list[bytes] = []
        # Reserve 1: Catalog, 2: Pages, 3: Font
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        page_refs = []
        next_obj_id = 4
        page_objs: list[tuple[int, bytes, int, bytes]] = []
        for idx, chunk in enumerate(page_chunks):
            page_id = next_obj_id
            content_id = next_obj_id + 1
            next_obj_id += 2
            page_refs.append(f"{page_id} 0 R")

            stream_cmds = ["BT", "/F1 8 Tf", "36 760 Td", "13 TL"]
            for li, line_txt in enumerate(chunk):
                if li == 0:
                    stream_cmds.append(f"({self._pdf_escape_text(line_txt)}) Tj")
                else:
                    stream_cmds.append(f"T* ({self._pdf_escape_text(line_txt)}) Tj")
            stream_cmds.append("ET")
            stream_bytes = "\n".join(stream_cmds).encode("ascii")
            content_obj = (
                f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream"
            )
            page_obj = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 612] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode("ascii")
            page_objs.append((page_id, page_obj, content_id, content_obj))

        pages_dict = f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(page_refs)} >>".encode("ascii")
        font_dict = b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"
        objects = [objects[0], pages_dict, font_dict]
        for _, p_obj, _, c_obj in page_objs:
            objects.extend([p_obj, c_obj])

        out = io.BytesIO()
        out.write(b"%PDF-1.4\n")
        offsets = [0]
        for idx, obj in enumerate(objects, start=1):
            offsets.append(out.tell())
            out.write(f"{idx} 0 obj\n".encode("ascii"))
            out.write(obj)
            out.write(b"\nendobj\n")
        xref_pos = out.tell()
        out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.write(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.write(f"{off:010d} 00000 n \n".encode("ascii"))
        out.write(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return out.getvalue()

    def _compute_freight_compare_payload(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> dict[str, Any]:
        orig_country = (query.get("origin_country", [""])[0] or "").strip()
        orig_city = (query.get("origin_city", [""])[0] or "").strip()
        orig_port = (query.get("origin_port", [""])[0] or "").strip()
        dest_country = (query.get("dest_country", [""])[0] or "").strip()
        dest_city = (query.get("dest_city", [""])[0] or "").strip()
        dest_port = (query.get("dest_port", [""])[0] or "").strip()
        mode = (query.get("mode", ["all"])[0] or "all").strip()
        cargo_type = (query.get("cargo_type", ["General Cargo"])[0] or "General Cargo").strip()
        container_size = (query.get("container_size", ["all"])[0] or "all").strip()
        shipping_date = (query.get("shipping_date", ["2026-12-20"])[0] or "2026-12-20").strip()
        sort_by = (query.get("sort", ["price_asc"])[0] or "price_asc").strip()
        rate_filter = (query.get("rate_filter", ["all"])[0] or "all").strip()
        include_carriers = (query.get("include_carriers", ["1"])[0] or "1").strip() in {"1", "true", "yes"}

        try:
            weight_kg = max(1.0, float(query.get("weight_kg", ["500"])[0] or 500))
        except ValueError:
            weight_kg = 500.0
        try:
            volume_cbm = max(0.5, float(query.get("volume_cbm", ["5"])[0] or 5))
        except ValueError:
            volume_cbm = 5.0

        rows = conn.execute("SELECT * FROM freight_rate_entries ORDER BY COALESCE(entry_no, 9999) ASC, id ASC").fetchall()

        def _matches_side(row_c: str, row_city: str, row_port: str, q_c: str, q_city: str, q_port: str) -> bool:
            hay = f"{row_c} {row_city} {row_port}".lower()
            for tok in (q_c, q_city, q_port):
                t = tok.lower().strip()
                if not t:
                    continue
                if t in {"dubai", "uae"} and ("dubai" in hay or "uae" in hay):
                    continue
                if t in {"uk", "united kingdom", "london"} and ("uk" in hay or "london" in hay):
                    continue
                if t in {"usa", "united states", "new york", "newark", "jfk"} and ("usa" in hay or "newark" in hay or "new york" in hay):
                    continue
                if "domestic" in hay and "india" in hay and (t == "india" or t in {"pune", "nashik", "bhiwandi", "mumbai", "delhi", "chennai", "hyderabad", "bengaluru"}):
                    continue
                if t not in hay:
                    return False
            return True

        matched: list[dict[str, Any]] = []
        for r in rows:
            if mode != "all" and r["mode"].lower() != mode.lower():
                continue
            if not _matches_side(r["origin_country"], r["origin_city"], r["origin_port"], orig_country, orig_city, orig_port):
                continue
            if not _matches_side(r["dest_country"], r["dest_city"], r["dest_port"], dest_country, dest_city, dest_port):
                continue
            if container_size != "all":
                cs_low = container_size.lower()
                row_cs = f"{r['container_size']} {r['unit']}".lower()
                if cs_low not in row_cs:
                    continue

            unit_low = r["unit"].lower()
            rmin = r["rate_min_usd"]
            rmax = r["rate_max_usd"] if r["rate_max_usd"] is not None else rmin

            mult = 1.0
            scale_note = ""
            if unit_low == "per kg" and rmin is not None:
                mult = weight_kg
                scale_note = f"Base @ {weight_kg:g} kg ({r['rate_label']}/kg)"
            elif "cbm" in unit_low and rmin is not None:
                mult = volume_cbm
                scale_note = f"Base @ {volume_cbm:g} CBM ({r['rate_label']}/CBM)"
            elif unit_low == "per km" and rmin is not None:
                est_km = 1415.0 if ("mumbai" in orig_city.lower() and "delhi" in dest_city.lower()) else 500.0
                mult = est_km
                scale_note = f"Est. {int(est_km)} km leg ({r['rate_label']})"
            elif "t-km" in unit_low and rmin is not None:
                est_tkm = max(1.0, (weight_kg / 1000.0) * 500.0)
                mult = est_tkm
                scale_note = f"Est. {est_tkm:g} t-km ({r['rate_label']})"

            if rmin is not None:
                freight_min = round(float(rmin) * mult, 2)
                freight_max = round(float(rmax) * mult, 2)
                freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"
                if unit_low in {"per kg", "per km", "lcl per cbm", "per gross t-km"}:
                    freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"

                charges_list = [r["fuel_charge_usd"], r["port_charge_usd"], r["handling_charge_usd"], r["customs_charge_usd"]]
                extra_ops = sum(float(c) for c in charges_list if c is not None)
                extra_ins_tax = sum(float(c) for c in (r["insurance_usd"], r["tax_usd"]) if c is not None)
                has_explicit_charges = any(c is not None for c in (*charges_list, r["insurance_usd"], r["tax_usd"]))

                total_min = round(freight_min + extra_ops + extra_ins_tax, 2)
                total_max = round(freight_max + extra_ops + extra_ins_tax, 2)
                total_display = (
                    f"${total_min:,.0f}"
                    if abs(total_min - total_max) < 0.01
                    else f"${total_min:,.0f}–${total_max:,.0f}"
                )
                if not has_explicit_charges:
                    total_display += " (+ extras)"

                fuel_port_display = (
                    f"Fuel ${r['fuel_charge_usd'] or 0:g} · Port ${r['port_charge_usd'] or 0:g} · Handl ${r['handling_charge_usd'] or 0:g} · Cust ${r['customs_charge_usd'] or 0:g}"
                    if any(c is not None for c in charges_list)
                    else ("Toll incl.; port/customs extra" if "Toll included" in r["surcharges_note"] else "Extra / Unconfirmed")
                )
                ins_tax_display = (
                    f"Ins ${r['insurance_usd'] or 0:g} · Tax ${r['tax_usd'] or 0:g}"
                    if (r["insurance_usd"] is not None or r["tax_usd"] is not None)
                    else "Extra / Unconfirmed"
                )
            else:
                freight_min = None
                freight_max = None
                total_min = None
                total_max = None
                freight_display = "Request Quote"
                total_display = "Request Quote"
                fuel_port_display = "Verify with carrier"
                ins_tax_display = "Verify with carrier"

            matched.append(
                {
                    "id": f"entry-{r['id']}",
                    "entry_no": r["entry_no"],
                    "mode": r["mode"],
                    "lane_label": r["lane_label"],
                    "provider_name": r["provider_name"],
                    "unit": r["unit"],
                    "container_size": r["container_size"],
                    "rate_label": r["rate_label"],
                    "rate_type": r["rate_type"],
                    "freight_min_usd": freight_min,
                    "freight_max_usd": freight_max,
                    "freight_display": freight_display,
                    "scale_note": scale_note,
                    "fuel_port_handling_customs": fuel_port_display,
                    "insurance_and_taxes": ins_tax_display,
                    "total_min_usd": total_min,
                    "total_max_usd": total_max,
                    "total_display": total_display,
                    "transit_days": r["transit_days"],
                    "validity_note": r["validity_note"],
                    "confidence_note": r["confidence_note"],
                    "surcharges_note": r["surcharges_note"],
                    "source_name": r["source_name"],
                    "source_type": r["source_type"],
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Also surface uploaded CONNECT partner rate_cards matching city names if truck/sea/all
        rc_rows = conn.execute(
            """
            SELECT rc.*, p.name AS partner_name, p.category
            FROM rate_cards rc
            JOIN providers p ON p.id = rc.partner_id
            ORDER BY rc.id DESC
            """
        ).fetchall()
        for rc in rc_rows:
            rc_mode = "Sea" if rc["category"] == "Shipping Line" else "Truck"
            if mode != "all" and mode.lower() != rc_mode.lower():
                continue
            if orig_city and orig_city.lower() not in rc["lane_from"].lower() and "domestic" not in orig_city.lower():
                continue
            if dest_city and dest_city.lower() not in rc["lane_to"].lower() and "domestic" not in dest_city.lower():
                continue
            usd_est = round(float(rc["amount"]) / USD_TO_INR_RATE, 2)
            matched.append(
                {
                    "id": f"rc-{rc['id']}",
                    "entry_no": None,
                    "mode": rc_mode,
                    "lane_label": f"{rc['lane_from']} → {rc['lane_to']}",
                    "provider_name": f"{rc['partner_name']} (Rate Card)",
                    "unit": rc["unit"],
                    "container_size": container_size if container_size != "all" else "Standard",
                    "rate_label": f"USD {usd_est:,.0f} (₹{rc['amount']:,})",
                    "rate_type": "Estimated",
                    "freight_min_usd": usd_est,
                    "freight_max_usd": usd_est,
                    "freight_display": f"${usd_est:,.0f}",
                    "scale_note": f"Converted @ ₹{USD_TO_INR_RATE}/USD ({rc['unit']})",
                    "fuel_port_handling_customs": "Verify with partner",
                    "insurance_and_taxes": "Extra / GST",
                    "total_min_usd": usd_est,
                    "total_max_usd": usd_est,
                    "total_display": f"${usd_est:,.0f} (+ extras)",
                    "transit_days": rc["transit_days"],
                    "validity_note": rc["valid_till"],
                    "confidence_note": "Partner directory rate card",
                    "surcharges_note": "Uploaded CONNECT partner rate card",
                    "source_name": "CO&CO Partner Rate Card",
                    "source_type": "Uploaded Rate Sheet",
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Include named shipping lines / cargo airlines from PDF Page 3 as honest "Request Quote" rows
        if include_carriers and mode in {"all", "Sea", "Air"}:
            target_lane = f"{orig_country or orig_city or 'Origin'} → {dest_country or dest_city or 'Destination'}"
            if mode in {"all", "Sea"}:
                for line_name in PDF_SHIPPING_LINES[:6]:
                    if any(line_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-sea-{line_name}",
                            "entry_no": None,
                            "mode": "Sea",
                            "lane_label": target_lane,
                            "provider_name": line_name,
                            "unit": container_size if container_size not in {"all", "per kg"} else "20ft / 40ft",
                            "container_size": container_size if container_size != "all" else "20ft / 40ft",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No carrier-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Carrier listed (names only; no carrier-wise tariff)",
                            "surcharges_note": "Confirm current service & war/port surcharges",
                            "source_name": "PDF Page 3 Shipping Lines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )
            if mode in {"all", "Air"}:
                for air_name in PDF_CARGO_AIRLINES[:6]:
                    if any(air_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-air-{air_name}",
                            "entry_no": None,
                            "mode": "Air",
                            "lane_label": target_lane,
                            "provider_name": air_name,
                            "unit": "per kg",
                            "container_size": "Air Cargo",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No airline-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Cargo airline listed (names only; no airline-wise tariff)",
                            "surcharges_note": "Confirm FSC, SSC & customs clearance",
                            "source_name": "PDF Page 3 Cargo Airlines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )

        # Filter by Live / Estimated / Priced Only
        if rate_filter == "priced":
            matched = [m for m in matched if m["total_min_usd"] is not None]
        elif rate_filter in {"Live", "Estimated", "Quote Needed"}:
            matched = [m for m in matched if m["rate_type"] == rate_filter]

        # Sort
        if sort_by == "price_desc":
            matched.sort(key=lambda m: (m["total_min_usd"] is None, -(m["total_min_usd"] or 0)))
        elif sort_by == "speed_asc":
            matched.sort(key=lambda m: (m["transit_days"] is None, m["transit_days"] or 9999, m["total_min_usd"] or 999999))
        else:
            matched.sort(key=lambda m: (m["total_min_usd"] is None, m["total_min_usd"] or 999999, m["transit_days"] or 9999))

        # Mark cheapest & fastest strictly among non-expired priced rows
        priced_candidates = [
            m for m in matched if m["total_min_usd"] is not None and "expired" not in (m["validity_note"] or "").lower()
        ] or [m for m in matched if m["total_min_usd"] is not None]

        cheapest_id = None
        fastest_id = None
        if priced_candidates:
            ch = min(priced_candidates, key=lambda m: m["total_min_usd"])
            ch["is_cheapest"] = True
            cheapest_id = ch["id"]
        timed_candidates = [m for m in priced_candidates if m["transit_days"] is not None]
        if timed_candidates:
            fa = min(timed_candidates, key=lambda m: (m["transit_days"], m["total_min_usd"]))
            fa["is_fastest"] = True
            fastest_id = fa["id"]

        # Corridor & compliance warnings directly from PDF
        warnings: list[str] = []
        lane_text = f"{orig_country} {orig_city} {orig_port} {dest_country} {dest_city} {dest_port}".lower()
        if ("dubai" in lane_text or "uae" in lane_text) and mode in {"all", "Sea"}:
            warnings.append(
                "DUBAI WARNING: Strait of Hormuz closure reported. China-Dubai rates spiked to USD 10,000-12,000 + surcharges; Hapag-Lloyd war risk surcharge USD 1,500/TEU. Treat low published Dubai sea rates as LOW CONFIDENCE until verified."
            )
        if mode in {"Rail", "Truck"} and orig_country and dest_country and orig_country.lower() != dest_country.lower():
            warnings.append(
                "INTERNATIONAL RAIL/TRUCK NOTICE: No ordinary through rail or truck service is priced between India and Dubai, USA, Australia, Japan, China, UK, or France. Rail/Truck tariffs apply to India domestic legs (to/from port) only."
            )
        warnings.append(
            f"Rates shown strictly from published indicative sheet (prepared 13 Dec 2026; USD 1 = Rs {USD_TO_INR_RATE}) and uploaded rate sheets. Surcharges, customs, port charges & taxes are extra unless explicitly itemized."
        )

        uploaded_count = conn.execute(
            "SELECT COUNT(*) FROM freight_rate_entries WHERE source_type = 'Uploaded Rate Sheet'"
        ).fetchone()[0]

        return {
            "rates": matched,
            "warnings": warnings,
            "cheapest_id": cheapest_id,
            "fastest_id": fastest_id,
            "usd_inr_rate": USD_TO_INR_RATE,
            "uploaded_sheets_count": uploaded_count,
            "query": {
                "origin": f"{orig_country} {orig_city} {orig_port}".strip() or "All Origins",
                "destination": f"{dest_country} {dest_city} {dest_port}".strip() or "All Destinations",
                "mode": mode,
                "cargo_type": cargo_type,
                "weight_kg": weight_kg,
                "volume_cbm": volume_cbm,
                "container_size": container_size,
                "shipping_date": shipping_date,
            },
        }

    def _get_freight_compare_rates(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        self._send_json(HTTPStatus.OK, self._compute_freight_compare_payload(conn, query))

    def _export_freight_compare_pdf(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        payload = self._compute_freight_compare_payload(conn, query)
        q = payload["query"]
        subtitle = (
            f"Lane: {q['origin']} -> {q['destination']} | Mode: {q['mode']} | "
            f"Cargo: {q['cargo_type']} ({q['weight_kg']:g} kg, {q['volume_cbm']:g} CBM) | Date: {q['shipping_date']}"
        )
        pdf_bytes = self._build_freight_comparison_pdf(
            "RELAY360 Smart Freight Rates Comparison (USD)",
            subtitle,
            payload["warnings"],
            payload["rates"],
        )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(pdf_bytes)))
        self.send_header("Content-Disposition", 'attachment; filename="relay360-freight-rate-comparison.pdf"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(pdf_bytes)

    def _post_freight_compare_rate_sheet(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        rows_input = body.get("rows")
        csv_text = str(body.get("csv_text", "")).strip()
        parsed_rows: list[dict[str, Any]] = []

        if isinstance(rows_input, list) and rows_input:
            parsed_rows = [r for r in rows_input if isinstance(r, dict)]
        elif csv_text:
            reader = csv.DictReader(io.StringIO(csv_text))
            parsed_rows = [dict(r) for r in reader]

        if not parsed_rows:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Provide non-empty rate sheet 'rows' JSON array or 'csv_text'.",
            )
            return

        now = utc_now_iso()
        inserted: list[dict[str, Any]] = []

        def _opt_float(val: Any) -> Optional[float]:
            if val is None or str(val).strip() == "":
                return None
            return float(val)

        with conn:
            for item in parsed_rows:
                mode = str(item.get("mode", "")).strip().title()
                provider_name = str(item.get("provider_name", "")).strip()
                orig_country = str(item.get("origin_country", "")).strip() or "India"
                orig_city = str(item.get("origin_city", "")).strip()
                orig_port = str(item.get("origin_port", "")).strip()
                dest_country = str(item.get("dest_country", "")).strip()
                dest_city = str(item.get("dest_city", "")).strip()
                dest_port = str(item.get("dest_port", "")).strip()
                unit = str(item.get("unit", "20ft")).strip() or "20ft"
                container_size = str(item.get("container_size", unit)).strip() or unit
                rate_type = str(item.get("rate_type", "Estimated")).strip()
                validity_note = str(item.get("validity_note", "2027-01-31")).strip() or "Verify"
                source_name = str(item.get("source_name", f"Uploaded by {user['business_name']}")).strip()

                if mode not in ALLOWED_FREIGHT_MODES or not provider_name or not dest_country:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Each row requires valid mode (Sea/Air/Rail/Truck), provider_name, and dest_country.",
                    )
                    return
                if rate_type not in ALLOWED_RATE_TYPES:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "rate_type must be Live, Estimated, or Quote Needed.",
                    )
                    return

                try:
                    rmin = _opt_float(item.get("rate_min_usd"))
                    rmax = _opt_float(item.get("rate_max_usd")) or rmin
                    fuel = _opt_float(item.get("fuel_charge_usd"))
                    port = _opt_float(item.get("port_charge_usd"))
                    handling = _opt_float(item.get("handling_charge_usd"))
                    customs = _opt_float(item.get("customs_charge_usd"))
                    insurance = _opt_float(item.get("insurance_usd"))
                    tax = _opt_float(item.get("tax_usd"))
                    tdays_raw = item.get("transit_days")
                    tdays = int(tdays_raw) if tdays_raw is not None and str(tdays_raw).strip() != "" else None
                except (TypeError, ValueError):
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Numeric rate/charge fields are invalid.")
                    return

                if rmin is None:
                    rate_type = "Quote Needed"
                    rate_label = "Quote needed"
                elif rmax is not None and abs(rmax - rmin) > 0.01:
                    rate_label = f"USD {rmin:,.2f}-{rmax:,.2f}"
                else:
                    rate_label = f"USD {rmin:,.2f}"

                lane_label = f"{orig_country} ({orig_city or 'Any'}) to {dest_country} ({dest_city or 'Any'})"
                cur = conn.execute(
                    """
                    INSERT INTO freight_rate_entries (
                        entry_no, mode, origin_country, origin_city, origin_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rate_min_usd, rate_max_usd, rate_label,
                        rate_type, fuel_charge_usd, port_charge_usd, handling_charge_usd,
                        customs_charge_usd, insurance_usd, tax_usd, surcharges_note,
                        transit_days, validity_note, confidence_note, source_name,
                        source_type, uploaded_by, created_at
                    )
                    VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Uploaded Rate Sheet', ?, ?)
                    """,
                    (
                        mode, orig_country, orig_city, orig_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rmin, rmax, rate_label,
                        rate_type, fuel, port, handling, customs, insurance, tax,
                        str(item.get("surcharges_note", "Itemized from uploaded rate sheet")).strip(),
                        tdays, validity_note,
                        str(item.get("confidence_note", "Verified uploaded provider sheet")).strip(),
                        source_name, user["id"], now,
                    ),
                )
                row = conn.execute("SELECT * FROM freight_rate_entries WHERE id = ?", (cur.lastrowid,)).fetchone()
                inserted.append(_row_to_dict(row))

        self._send_json(
            HTTPStatus.CREATED,
            {"inserted_count": len(inserted), "entries": inserted},
        )

    def _post_freight_compare_quote(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        provider_name = str(body.get("provider_name", "")).strip()
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        mode = str(body.get("mode", "Sea")).strip()
        cargo_type = str(body.get("cargo_type", "General Cargo")).strip()
        container_size = str(body.get("container_size", "")).strip()
        shipping_date = str(body.get("shipping_date", "")).strip()
        notes = str(body.get("notes", "")).strip()

        if not provider_name or not origin or not destination:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "provider_name, origin, and destination are required to request a quote.",
            )
            return

        # Match existing directory provider or fallback cleanly to an active forwarder/transporter id
        prov = conn.execute(
            "SELECT id, service FROM providers WHERE LOWER(name) LIKE ? ORDER BY id ASC LIMIT 1",
            (f"%{provider_name.split('(')[0].strip().lower()}%",),
        ).fetchone()
        if not prov:
            prov = conn.execute(
                "SELECT id, service FROM providers WHERE category IN ('Freight Forwarder', 'Shipping Line', 'Transporter') ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if not prov:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "No provider reference available in directory.")
            return

        full_notes = (
            f"[{mode} · {container_size or 'Standard'} · {cargo_type} · Ship Date: {shipping_date or 'Flexible'}] {notes}"
        ).strip()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO quotation_requests (
                    user_id, provider_id, provider_name, service, notes, status,
                    pickup, destination, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                """,
                (
                    user["id"],
                    prov["id"],
                    provider_name,
                    f"{mode} Freight ({container_size or 'Standard'})",
                    full_notes,
                    origin,
                    destination,
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM quotation_requests WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"quotation": _row_to_dict(row)})

    # ---------- PATCH Handlers ----------

    def _handle_api_patch(
        self, conn: sqlite3.Connection, path: str, body: dict[str, Any]
    ) -> None:
        user = self._require_auth(conn)
        if not user:
            return

        if path.startswith("/api/shipments/"):
            raw_id = path[len("/api/shipments/"):]
            try:
                shipment_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment id.")
                return
            self._patch_shipment(conn, user, shipment_id, body)
            return

        if path.startswith("/api/quotations/"):
            raw_id = path[len("/api/quotations/"):]
            try:
                quotation_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quotation id.")
                return
            self._patch_quotation(conn, user, quotation_id, body)
            return

        if path.startswith("/api/disruptions/"):
            raw_id = path[len("/api/disruptions/"):]
            try:
                disruption_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption id.")
                return
            self._patch_disruption(conn, user, disruption_id, body)
            return

        if path.startswith("/api/complaints/"):
            raw_id = path[len("/api/complaints/"):]
            try:
                complaint_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint id.")
                return
            self._patch_complaint(conn, user, complaint_id, body)
            return

        if path.startswith("/api/providers/") and path.endswith("/verification"):
            if not self._require_admin(user):
                return
            raw_id = path[len("/api/providers/"):-len("/verification")]
            try:
                provider_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid provider id.")
                return
            self._patch_provider_verification(conn, provider_id, body)
            return

        if path.startswith("/api/connect/connections/"):
            raw_id = path[len("/api/connect/connections/"):]
            try:
                conn_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid connection id.")
                return
            self._patch_connection(conn, user, conn_id, body)
            return

        if path.startswith("/api/coco/coordination/"):
            raw_id = path[len("/api/coco/coordination/"):]
            try:
                task_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid coordination task id.")
                return
            self._patch_coco_coordination(conn, user, task_id, body)
            return

        if path.startswith("/api/connect/documents/"):
            raw_id = path[len("/api/connect/documents/"):]
            try:
                doc_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid document id.")
                return
            self._patch_document(conn, user, doc_id, body)
            return

        if path.startswith("/api/telemetry/"):
            raw_id = path[len("/api/telemetry/"):]
            try:
                telemetry_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid telemetry id.")
                return
            self._patch_telemetry(conn, user, telemetry_id, body)
            return

        if path.startswith("/api/connect/milestones/"):
            raw_id = path[len("/api/connect/milestones/"):]
            try:
                milestone_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid milestone id.")
                return
            self._patch_project_milestone(conn, user, milestone_id, body)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _patch_shipment(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()
        if not shipment:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
            return
        if user["role"] != "admin" and shipment["user_id"] != user["id"] and shipment["operator_user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this shipment.")
            return

        status = str(body.get("status", shipment["status"])).strip()
        if status not in ALLOWED_SHIPMENT_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment status.")
            return

        with conn:
            conn.execute(
                "UPDATE shipments SET status = ? WHERE id = ?",
                (status, shipment_id),
            )
            updated = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()

        self._send_json(HTTPStatus.OK, {"shipment": _row_to_dict(updated)})

    def _patch_quotation(
        self, conn: sqlite3.Connection, user: sqlite3.Row, quotation_id: int, body: dict[str, Any]
    ) -> None:
        quotation = conn.execute(
            "SELECT * FROM quotation_requests WHERE id = ?", (quotation_id,)
        ).fetchone()
        if not quotation:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Quotation request not found.")
            return
        if user["role"] != "admin" and quotation["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this quotation.")
            return

        status = str(body.get("status", "")).strip()
        if status not in ALLOWED_QUOTATION_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quotation status.")
            return

        # Business users may only Cancel or Accept; only Admin can mark Quoted
        if user["role"] != "admin" and status == "Quoted":
            self._send_error_json(HTTPStatus.FORBIDDEN, "Only admins can mark a quotation as Quoted.")
            return

        quoted_amount = quotation["quoted_amount"]
        if "quoted_amount" in body and body.get("quoted_amount") not in (None, ""):
            if user["role"] != "admin":
                self._send_error_json(HTTPStatus.FORBIDDEN, "Only admins can set a quoted amount.")
                return
            try:
                quoted_amount = int(body.get("quoted_amount"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quoted_amount.")
                return

        estimated_transit_days = quotation["estimated_transit_days"]
        if "estimated_transit_days" in body and body.get("estimated_transit_days") not in (None, ""):
            try:
                estimated_transit_days = int(body.get("estimated_transit_days"))
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid estimated_transit_days.")
                return

        rate_details = str(body.get("rate_details", quotation["rate_details"])).strip()
        terms = str(body.get("terms", quotation["terms"])).strip()

        with conn:
            conn.execute(
                """
                UPDATE quotation_requests
                SET status = ?, quoted_amount = ?, estimated_transit_days = ?,
                    rate_details = ?, terms = ?
                WHERE id = ?
                """,
                (status, quoted_amount, estimated_transit_days, rate_details, terms, quotation_id),
            )
            updated = conn.execute(
                "SELECT * FROM quotation_requests WHERE id = ?", (quotation_id,)
            ).fetchone()

        self._send_json(HTTPStatus.OK, {"quotation": _row_to_dict(updated)})

    def _patch_provider_verification(
        self, conn: sqlite3.Connection, provider_id: int, body: dict[str, Any]
    ) -> None:
        provider = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not provider:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
            return

        status = str(body.get("verification_status", "")).strip()
        if status not in ALLOWED_VERIFICATION_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid verification_status.")
            return
        notes = str(body.get("verification_notes", provider["verification_notes"])).strip()

        with conn:
            conn.execute(
                "UPDATE providers SET verification_status = ?, verification_notes = ? WHERE id = ?",
                (status, notes, provider_id),
            )
            updated = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()

        self._send_json(HTTPStatus.OK, {"provider": _row_to_dict(updated)})

    def _patch_connection(
        self, conn: sqlite3.Connection, user: sqlite3.Row, conn_id: int, body: dict[str, Any]
    ) -> None:
        row = conn.execute("SELECT * FROM connect_connections WHERE id = ?", (conn_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Connection request not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this connection.")
            return

        status = str(body.get("status", "")).strip()
        if status not in ALLOWED_CONNECTION_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid connection status.")
            return
        if user["role"] != "admin" and status in {"Connected", "Accepted", "Declined", "Rejected"}:
            self._send_error_json(
                HTTPStatus.FORBIDDEN, "Only admins can mark a connection Connected/Accepted or Declined/Rejected."
            )
            return

        # Keep stored status normalized for existing ecosystem views when Accepted/Rejected sent
        db_status = "Connected" if status == "Accepted" else ("Declined" if status == "Rejected" else status)
        now = utc_now_iso()
        with conn:
            conn.execute(
                "UPDATE connect_connections SET status = ?, updated_at = ? WHERE id = ?",
                (db_status, now, conn_id),
            )
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, 'Connection Request', ?, ?, 0, ?)
                """,
                (
                    row["user_id"],
                    f"Connection {db_status}: {row['provider_name']}",
                    f"Partnership status updated to {db_status}.",
                    now,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM connect_connections WHERE id = ?", (conn_id,)
            ).fetchone()

        self._send_json(HTTPStatus.OK, {"connection": _row_to_dict(updated)})

    def _patch_document(
        self, conn: sqlite3.Connection, user: sqlite3.Row, doc_id: int, body: dict[str, Any]
    ) -> None:
        doc = conn.execute("SELECT * FROM connect_documents WHERE id = ?", (doc_id,)).fetchone()
        if not doc:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Document not found.")
            return
        if user["role"] != "admin" and doc["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this document.")
            return

        status = str(body.get("status", doc["status"])).strip()
        if status not in ALLOWED_DOC_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid document status.")
            return
        if user["role"] != "admin" and status in {"Verified", "Rejected"}:
            self._send_error_json(
                HTTPStatus.FORBIDDEN, "Only admins can verify or reject documents."
            )
            return

        notes = str(body.get("notes", doc["notes"])).strip()
        reference_no = str(body.get("reference_no", doc["reference_no"])).strip()

        with conn:
            conn.execute(
                "UPDATE connect_documents SET status = ?, notes = ?, reference_no = ? WHERE id = ?",
                (status, notes, reference_no, doc_id),
            )
            updated = conn.execute(
                """
                SELECT id, user_id, provider_id, shipment_id, doc_type, title, reference_no,
                       file_name, mime_type, file_size, status, notes, created_at,
                       CASE WHEN content_base64 != '' THEN 1 ELSE 0 END AS has_file
                FROM connect_documents WHERE id = ?
                """,
                (doc_id,),
            ).fetchone()

        self._send_json(HTTPStatus.OK, {"document": _row_to_dict(updated)})

    def _patch_disruption(
        self, conn: sqlite3.Connection, user: sqlite3.Row, disruption_id: int, body: dict[str, Any]
    ) -> None:
        disruption = conn.execute(
            "SELECT * FROM disruptions WHERE id = ?", (disruption_id,)
        ).fetchone()
        if not disruption:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Disruption record not found.")
            return
        if user["role"] != "admin" and disruption["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this disruption.")
            return

        status = str(body.get("status", disruption["status"])).strip()
        if status not in ALLOWED_DISRUPTION_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption status.")
            return

        resolution_notes = str(body.get("resolution_notes", disruption["resolution_notes"] or "")).strip()
        location_point = str(body.get("location_point", disruption["location_point"] or "")).strip()
        now = utc_now_iso()
        resolved_at = now if status == "Resolved" else disruption["resolved_at"]

        with conn:
            conn.execute(
                """
                UPDATE disruptions
                SET status = ?, resolution_notes = ?, location_point = ?, updated_at = ?, resolved_at = ?
                WHERE id = ?
                """,
                (status, resolution_notes, location_point, now, resolved_at, disruption_id),
            )
            self._log_disruption_event(
                conn,
                disruption_id,
                user["name"],
                status,
                resolution_notes or f"Incident status transitioned to {status}.",
            )
            if status in {"In Transit", "Resolved"} and disruption["shipment_id"] is not None:
                conn.execute(
                    "UPDATE shipments SET status = 'In Transit' WHERE id = ?",
                    (disruption["shipment_id"],),
                )
            if status == "Resolved":
                self._emit_disruption_notification(
                    conn,
                    disruption_id,
                    disruption["user_id"],
                    "Info",
                    f"Resolved: {disruption['incident_code'] or ('#' + str(disruption_id))}",
                    f"{disruption['route']} cleared and active deliveries resumed.",
                )
            elif status == "In Transit":
                self._emit_disruption_notification(
                    conn,
                    disruption_id,
                    disruption["user_id"],
                    "Info",
                    f"Rescue In Transit: {disruption['incident_code'] or ('#' + str(disruption_id))}",
                    f"Relief vehicle active on {disruption['route']}.",
                )
            updated = conn.execute(
                "SELECT * FROM disruptions WHERE id = ?", (disruption_id,)
            ).fetchone()
            hub_map = load_hub_map(conn)
            enriched = self._enrich_disruption_row(conn, user, hub_map, updated)

        self._send_json(HTTPStatus.OK, {"disruption": enriched})

    def _patch_telemetry(
        self, conn: sqlite3.Connection, user: sqlite3.Row, telemetry_id: int, body: dict[str, Any]
    ) -> None:
        row = conn.execute(
            """
            SELECT t.*, s.goods_type
            FROM shipment_telemetry t
            JOIN shipments s ON s.id = t.shipment_id
            WHERE t.id = ?
            """,
            (telemetry_id,),
        ).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Telemetry record not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this telemetry.")
            return

        weather = str(body.get("weather_condition", row["weather_condition"])).strip()
        if weather not in ALLOWED_WEATHER_CONDITIONS:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid weather condition.")
            return

        current_location = str(body.get("current_location", row["current_location"])).strip() or row["current_location"]
        try:
            ambient = float(body.get("ambient_temp_c", row["ambient_temp_c"]))
            cargo = float(body.get("cargo_temp_c", row["cargo_temp_c"]))
            humidity = int(body.get("humidity_pct", row["humidity_pct"]))
            wind = int(body.get("wind_kmh", row["wind_kmh"]))
            visibility = float(body.get("visibility_km", row["visibility_km"]))
            rain = float(body.get("rain_mm_hr", row["rain_mm_hr"]))
            engine = float(body.get("engine_temp_c", row["engine_temp_c"]))
            fuel = int(body.get("fuel_level_pct", row["fuel_level_pct"]))
            tire = int(body.get("tire_pressure_psi", row["tire_pressure_psi"]))
            health = int(body.get("equipment_health_pct", row["equipment_health_pct"]))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid numeric sensor value.")
            return

        cond, reefer = _evaluate_vehicle_condition(
            row["goods_type"], cargo, engine, tire, health, visibility, rain
        )

        with conn:
            conn.execute(
                """
                UPDATE shipment_telemetry
                SET current_location = ?, weather_condition = ?, ambient_temp_c = ?,
                    cargo_temp_c = ?, humidity_pct = ?, wind_kmh = ?, visibility_km = ?,
                    rain_mm_hr = ?, engine_temp_c = ?, fuel_level_pct = ?,
                    tire_pressure_psi = ?, refrigeration_status = ?,
                    equipment_health_pct = ?, vehicle_condition = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    current_location, weather, ambient, cargo, humidity, wind, visibility,
                    rain, engine, fuel, tire, reefer, health, cond, utc_now_iso(), telemetry_id
                ),
            )
            updated = conn.execute(
                """
                SELECT t.*, s.route, s.status AS shipment_status, s.goods_type,
                       s.medium, s.partner_name, s.distance_km
                FROM shipment_telemetry t
                JOIN shipments s ON s.id = t.shipment_id
                WHERE t.id = ?
                """,
                (telemetry_id,),
            ).fetchone()

        self._send_json(HTTPStatus.OK, {"telemetry": _row_to_dict(updated)})

    # ---------- LOOP LOAD, ALERTS, DOCUMENTS, CHAT & ESCROW ----------

    def _authorize_leg_access(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int
    ) -> Optional[sqlite3.Row]:
        shipment = conn.execute(
            "SELECT * FROM shipments WHERE id = ?", (shipment_id,)
        ).fetchone()
        if not shipment:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Loop leg shipment not found.")
            return None
        is_owner = shipment["user_id"] == user["id"]
        is_operator = shipment["operator_user_id"] == user["id"]
        if user["role"] != "admin" and not is_owner and not is_operator:
            self._send_error_json(
                HTTPStatus.FORBIDDEN, "Not authorized to access this shipment leg."
            )
            return None
        return shipment

    def _provision_leg_artifacts(
        self,
        conn: sqlite3.Connection,
        shipment_id: int,
        exporter_id: int,
        operator_id: Optional[int],
        route: str,
        goods_type: str,
        distance_km: float,
        amount: int,
        eway_bill_no: str,
        now: str,
    ) -> None:
        """Create per-leg documents, e-way bill, group chat room, escrow hold, and telemetry."""
        create_default_telemetry_row(
            conn, shipment_id, exporter_id, route, goods_type, "Road", distance_km
        )
        conn.executemany(
            """
            INSERT INTO leg_documents (shipment_id, exporter_id, doc_type, doc_number, status, ai_check_notes, uploaded_at)
            VALUES (?, ?, ?, ?, 'Verified', ?, ?)
            """,
            [
                (
                    shipment_id,
                    exporter_id,
                    "Commercial Invoice",
                    f"INV-{shipment_id:04d}",
                    "AI check passed: HS code & invoice total verified",
                    now,
                ),
                (
                    shipment_id,
                    exporter_id,
                    "E-Way Bill",
                    eway_bill_no,
                    "Valid GST E-Way Bill generated for transit leg",
                    now,
                ),
            ],
        )
        conn.execute(
            """
            INSERT INTO leg_chat_messages (shipment_id, sender_id, sender_name, sender_role, message, created_at)
            VALUES (?, ?, 'RELAY360 Dispatch', 'system', ?, ?)
            """,
            (
                shipment_id,
                exporter_id,
                f"Shipment Room opened for {route}. E-Way Bill {eway_bill_no} & escrow active.",
                now,
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO leg_escrow_payments (
                shipment_id, exporter_id, operator_id, amount, status, milestone_note, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'Held', 'Funds secured in escrow; releases on delivery confirmation', ?, ?)
            """,
            (shipment_id, exporter_id, operator_id, amount, now, now),
        )

    def _get_loop_overview(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        hubs = [
            r["hub_name"]
            for r in conn.execute("SELECT hub_name FROM hub_coordinates ORDER BY hub_name ASC").fetchall()
        ]
        if user["role"] == "operator":
            vehicles = [
                _row_to_dict(r)
                for r in conn.execute(
                    "SELECT * FROM vehicles WHERE operator_id = ? ORDER BY id ASC",
                    (user["id"],),
                ).fetchall()
            ]
        else:
            vehicles = [
                _row_to_dict(r)
                for r in conn.execute("SELECT * FROM vehicles ORDER BY id ASC").fetchall()
            ]

        if user["role"] in ("operator", "admin"):
            offers_rows = conn.execute(
                "SELECT * FROM load_offers ORDER BY id DESC"
            ).fetchall()
        else:
            offers_rows = conn.execute(
                "SELECT * FROM load_offers WHERE exporter_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        # Exporters see ONLY their own legs; Operators see their whole loop; Admins see all
        if user["role"] == "admin":
            loops_rows = conn.execute("SELECT * FROM loops ORDER BY id DESC").fetchall()
        elif user["role"] == "operator":
            loops_rows = conn.execute(
                "SELECT * FROM loops WHERE operator_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        else:
            loops_rows = conn.execute(
                """
                SELECT DISTINCT l.*
                FROM loops l
                JOIN shipments s ON s.loop_id = l.id
                WHERE s.user_id = ?
                ORDER BY l.id DESC
                """,
                (user["id"],),
            ).fetchall()

        loops_payload = []
        for lp in loops_rows:
            if user["role"] == "business":
                legs_rows = conn.execute(
                    """
                    SELECT s.*, p.status AS escrow_status, p.amount AS escrow_amount
                    FROM shipments s
                    LEFT JOIN leg_escrow_payments p ON p.shipment_id = s.id
                    WHERE s.loop_id = ? AND s.user_id = ?
                    ORDER BY s.leg_order ASC, s.id ASC
                    """,
                    (lp["id"], user["id"]),
                ).fetchall()
            else:
                legs_rows = conn.execute(
                    """
                    SELECT s.*, p.status AS escrow_status, p.amount AS escrow_amount
                    FROM shipments s
                    LEFT JOIN leg_escrow_payments p ON p.shipment_id = s.id
                    WHERE s.loop_id = ?
                    ORDER BY s.leg_order ASC, s.id ASC
                    """,
                    (lp["id"],),
                ).fetchall()
            lp_dict = _row_to_dict(lp)
            lp_dict["legs"] = [_row_to_dict(lg) for lg in legs_rows]
            loops_payload.append(lp_dict)

        # Standalone normal bookings (for exporter fallback when no loop match exists)
        if user["role"] == "business":
            standalone_rows = conn.execute(
                """
                SELECT s.*, p.status AS escrow_status, p.amount AS escrow_amount
                FROM shipments s
                LEFT JOIN leg_escrow_payments p ON p.shipment_id = s.id
                WHERE s.user_id = ? AND s.loop_id IS NULL AND s.pickup_location != ''
                ORDER BY s.id DESC
                """,
                (user["id"],),
            ).fetchall()
        else:
            standalone_rows = []

        alerts_rows = conn.execute(
            "SELECT * FROM loop_alerts WHERE target_user_id = ? ORDER BY id DESC LIMIT 20",
            (user["id"],),
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "config": {
                    "maxDeadheadKm": DEFAULT_LOOP_CONFIG.max_deadhead_km,
                    "maxLegs": DEFAULT_LOOP_CONFIG.max_legs,
                    "loadingMinutes": DEFAULT_LOOP_CONFIG.default_loading_minutes,
                    "flexibleDiscountPct": DEFAULT_LOOP_CONFIG.flexible_discount_pct,
                },
                "hubs": hubs,
                "vehicles": vehicles,
                "loadOffers": [_row_to_dict(r) for r in offers_rows],
                "loops": loops_payload,
                "standaloneBookings": [_row_to_dict(r) for r in standalone_rows],
                "alerts": [_row_to_dict(r) for r in alerts_rows],
            },
        )

    def _post_loop_preview_discount(self, body: dict[str, Any]) -> None:
        try:
            base_rate = int(body.get("base_rate", 0))
        except (TypeError, ValueError):
            base_rate = 0
        is_flex = bool(body.get("is_flexible_window", False))
        if base_rate <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Base rate must be positive.")
            return
        discount_pct = DEFAULT_LOOP_CONFIG.flexible_discount_pct if is_flex else 0.0
        discounted = int(round(base_rate * (1.0 - discount_pct / 100.0)))
        self._send_json(
            HTTPStatus.OK,
            {
                "baseRate": base_rate,
                "isFlexibleWindow": is_flex,
                "discountPct": discount_pct,
                "discountedRate": discounted,
                "savingsAmount": base_rate - discounted,
            },
        )

    def _post_loop_load(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        business_name = str(body.get("business_name", "")).strip() or user["business_name"]
        pickup = str(body.get("pickup_location", "")).strip()
        drop = str(body.get("drop_location", "")).strip()
        win_start = str(body.get("pickup_window_start", "")).strip()
        win_end = str(body.get("pickup_window_end", "")).strip()
        is_flex = 1 if body.get("is_flexible_window") else 0
        vehicle_type = str(body.get("required_vehicle_type", "Closed Container")).strip()
        cargo_type = str(body.get("cargo_type", "General Goods")).strip()
        req_permits = str(body.get("required_permits", "MH-STATE")).strip()

        try:
            weight = float(body.get("weight_tonnes", 0))
            volume = float(body.get("volume_cbm", 0))
            loading_mins = int(body.get("loading_minutes", DEFAULT_LOOP_CONFIG.default_loading_minutes))
            base_rate = int(body.get("base_rate", 0))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid numeric fields in load offer.")
            return

        if not pickup or not drop or not win_start or not win_end:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Pickup, drop, and time window are required.")
            return
        try:
            dt_start = parse_iso_dt(win_start)
            dt_end = parse_iso_dt(win_end)
        except ValueError:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid pickup window timestamp format.")
            return
        if dt_end <= dt_start:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Pickup window end time must be after start time.")
            return
        if weight <= 0 or volume <= 0 or base_rate <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Weight, volume, and base rate must be positive.")
            return

        discount_pct = DEFAULT_LOOP_CONFIG.flexible_discount_pct if is_flex else 0.0
        discounted_rate = int(round(base_rate * (1.0 - discount_pct / 100.0)))
        now = utc_now_iso()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO load_offers (
                    exporter_id, business_name, pickup_location, drop_location,
                    pickup_window_start, pickup_window_end, is_flexible_window,
                    loading_minutes, weight_tonnes, volume_cbm,
                    required_vehicle_type, cargo_type, required_permits,
                    base_rate, loop_discount_pct, discounted_rate, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?)
                """,
                (
                    user["id"], business_name, pickup, drop, win_start, win_end,
                    is_flex, max(15, loading_mins), weight, volume, vehicle_type,
                    cargo_type, req_permits, base_rate, discount_pct, discounted_rate, now,
                ),
            )
            offer = conn.execute("SELECT * FROM load_offers WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"loadOffer": _row_to_dict(offer)})

    def _post_loop_book_normal(
        self, conn: sqlite3.Connection, user: sqlite3.Row, offer_id: int
    ) -> None:
        """Fallback: book an unmatched load offer as a standard standalone shipment."""
        offer = conn.execute("SELECT * FROM load_offers WHERE id = ?", (offer_id,)).fetchone()
        if not offer:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Load offer not found.")
            return
        if user["role"] != "admin" and offer["exporter_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to book this load.")
            return
        if offer["status"] != "Open":
            self._send_error_json(HTTPStatus.CONFLICT, "Load offer is no longer open.")
            return

        hub_map = load_hub_map(conn)
        dist = distance_between_hubs(offer["pickup_location"], offer["drop_location"], hub_map) or 150.0
        rate_km = round(offer["base_rate"] / max(1.0, dist), 2)
        route = f"{offer['pickup_location']} → {offer['drop_location']}"
        now = utc_now_iso()
        eway_no = f"EWB-{offer['id']:04d}-{int(datetime.now(timezone.utc).timestamp()) % 10000}"

        with conn:
            conn.execute("UPDATE load_offers SET status = 'Booked' WHERE id = ?", (offer_id,))
            cur = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, loop_id, leg_order,
                    pickup_location, drop_location, pickup_window_start, pickup_window_end,
                    weight_tonnes, volume_cbm, vehicle_type, eway_bill_no, discounted_rate,
                    empty_km, created_at
                )
                VALUES (?, ?, 'Pending', 'Standard Direct Dispatch', ?, 'Road', ?, ?, ?, NULL, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    offer["exporter_id"], route, offer["cargo_type"], dist, rate_km,
                    offer["base_rate"], offer["pickup_location"], offer["drop_location"],
                    offer["pickup_window_start"], offer["pickup_window_end"],
                    offer["weight_tonnes"], offer["volume_cbm"], offer["required_vehicle_type"],
                    eway_no, offer["base_rate"], now,
                ),
            )
            ship_id = cur.lastrowid
            self._provision_leg_artifacts(
                conn, ship_id, offer["exporter_id"], None, route, offer["cargo_type"],
                dist, offer["base_rate"], eway_no, now,
            )
            shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (ship_id,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"shipment": _row_to_dict(shipment)})

    def _get_loop_suggestions(
        self, conn: sqlite3.Connection, user: sqlite3.Row, query: dict[str, list[str]]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(HTTPStatus.FORBIDDEN, "Operator or admin role required.")
            return

        anchor_id_str = (query.get("anchor_shipment_id", [""])[0] or "").strip()
        vehicle_id_str = (query.get("vehicle_id", [""])[0] or "").strip()

        if not anchor_id_str:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "anchor_shipment_id is required.")
            return
        try:
            anchor_id = int(anchor_id_str)
        except ValueError:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid anchor_shipment_id.")
            return

        anchor = conn.execute("SELECT * FROM shipments WHERE id = ?", (anchor_id,)).fetchone()
        if not anchor:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Anchor shipment not found.")
            return
        if user["role"] != "admin" and anchor["operator_user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this loop.")
            return

        loop_row = None
        existing_legs = 1
        if anchor["loop_id"]:
            loop_row = conn.execute("SELECT * FROM loops WHERE id = ?", (anchor["loop_id"],)).fetchone()
            existing_legs = conn.execute(
                "SELECT COUNT(*) FROM shipments WHERE loop_id = ? AND status != 'Cancelled'",
                (anchor["loop_id"],),
            ).fetchone()[0]
            # Anchor at the last active leg in the loop
            last_leg = conn.execute(
                "SELECT * FROM shipments WHERE loop_id = ? AND status != 'Cancelled' ORDER BY leg_order DESC, id DESC LIMIT 1",
                (anchor["loop_id"],),
            ).fetchone()
            if last_leg:
                anchor = last_leg

        if vehicle_id_str:
            vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (int(vehicle_id_str),)).fetchone()
        elif loop_row:
            vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (loop_row["vehicle_id"],)).fetchone()
        else:
            vehicle = conn.execute(
                "SELECT * FROM vehicles WHERE operator_id = ? ORDER BY id ASC LIMIT 1",
                (user["id"],),
            ).fetchone()

        if not vehicle:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "No operator vehicle found.")
            return

        declined_rows = conn.execute(
            "SELECT load_offer_id FROM loop_declines WHERE operator_id = ?",
            (user["id"],),
        ).fetchall()
        declined_ids = {r["load_offer_id"] for r in declined_rows}
        open_offers = [_row_to_dict(r) for r in conn.execute("SELECT * FROM load_offers WHERE status = 'Open'").fetchall()]
        hub_map = load_hub_map(conn)

        suggestions = suggest_next_and_loops(
            vehicle=_row_to_dict(vehicle),
            anchor_shipment=_row_to_dict(anchor),
            open_offers=open_offers,
            hub_map=hub_map,
            declined_offer_ids=declined_ids,
            existing_leg_count=existing_legs,
            config=DEFAULT_LOOP_CONFIG,
        )
        suggestions["anchorShipment"] = _row_to_dict(anchor)
        suggestions["vehicle"] = _row_to_dict(vehicle)
        self._send_json(HTTPStatus.OK, suggestions)

    def _post_loop_accept(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(HTTPStatus.FORBIDDEN, "Only truck operators can accept loads.")
            return

        offer_ids_raw = body.get("load_offer_ids")
        if offer_ids_raw is None and body.get("load_offer_id") is not None:
            offer_ids_raw = [body.get("load_offer_id")]
        if not isinstance(offer_ids_raw, list) or not offer_ids_raw:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "load_offer_ids is required.")
            return
        try:
            offer_ids = [int(x) for x in offer_ids_raw]
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid load_offer_ids.")
            return

        loop_id = body.get("loop_id")
        vehicle_id = body.get("vehicle_id")
        now = utc_now_iso()
        hub_map = load_hub_map(conn)

        # Atomic transaction preventing two operators from accepting the same load
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE;")

            if loop_id is not None:
                loop_row = conn.execute("SELECT * FROM loops WHERE id = ?", (int(loop_id),)).fetchone()
                if not loop_row:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(HTTPStatus.NOT_FOUND, "Loop not found.")
                    return
                if user["role"] != "admin" and loop_row["operator_id"] != user["id"]:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this loop.")
                    return
                vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (loop_row["vehicle_id"],)).fetchone()
                current_legs = conn.execute(
                    "SELECT * FROM shipments WHERE loop_id = ? AND status != 'Cancelled' ORDER BY leg_order ASC",
                    (loop_row["id"],),
                ).fetchall()
                if len(current_legs) + len(offer_ids) > DEFAULT_LOOP_CONFIG.max_legs:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        f"Loop cannot exceed maximum {DEFAULT_LOOP_CONFIG.max_legs} legs.",
                    )
                    return
                prev_drop = current_legs[-1]["drop_location"] if current_legs else vehicle["current_hub"]
                next_order = (current_legs[-1]["leg_order"] + 1) if current_legs else 1
                target_loop_id = loop_row["id"]
            else:
                if len(offer_ids) > DEFAULT_LOOP_CONFIG.max_legs:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        f"Loop cannot exceed maximum {DEFAULT_LOOP_CONFIG.max_legs} legs.",
                    )
                    return
                if vehicle_id:
                    vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (int(vehicle_id),)).fetchone()
                else:
                    vehicle = conn.execute(
                        "SELECT * FROM vehicles WHERE operator_id = ? ORDER BY id ASC LIMIT 1",
                        (user["id"],),
                    ).fetchone()
                if not vehicle:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "No operator vehicle available.")
                    return
                cur_loop = conn.execute(
                    """
                    INSERT INTO loops (operator_id, vehicle_id, status, total_legs, total_empty_km, total_payout, created_at)
                    VALUES (?, ?, 'Active', 0, 0, 0, ?)
                    """,
                    (user["id"], vehicle["id"], now),
                )
                target_loop_id = cur_loop.lastrowid
                prev_drop = None
                next_order = 1

            created_shipments = []
            added_empty_km = 0.0
            added_payout = 0

            for oid in offer_ids:
                offer = conn.execute("SELECT * FROM load_offers WHERE id = ?", (oid,)).fetchone()
                if not offer:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(HTTPStatus.NOT_FOUND, f"Load offer {oid} not found.")
                    return

                # Atomic claim check: only succeeds if status is still 'Open'
                claim = conn.execute(
                    """
                    UPDATE load_offers
                    SET status = 'Accepted', accepted_by_operator_id = ?, accepted_loop_id = ?
                    WHERE id = ? AND status = 'Open'
                    """,
                    (user["id"], target_loop_id, oid),
                )
                if claim.rowcount != 1:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.CONFLICT,
                        "This load was already accepted by another operator.",
                    )
                    return

                empty_km = (
                    distance_between_hubs(prev_drop, offer["pickup_location"], hub_map) or 0.0
                    if prev_drop
                    else 0.0
                )
                if prev_drop and empty_km > DEFAULT_LOOP_CONFIG.max_deadhead_km:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        f"Deadhead {empty_km} km exceeds {DEFAULT_LOOP_CONFIG.max_deadhead_km} km limit.",
                    )
                    return

                dist_km = distance_between_hubs(offer["pickup_location"], offer["drop_location"], hub_map) or 140.0
                rate_km = round(offer["discounted_rate"] / max(1.0, dist_km), 2)
                route = f"{offer['pickup_location']} → {offer['drop_location']}"
                eway_no = f"EWB-{target_loop_id:03d}-L{next_order}-{oid}"

                cur_ship = conn.execute(
                    """
                    INSERT INTO shipments (
                        user_id, route, status, partner_name, goods_type, medium,
                        distance_km, rate_per_km, total_charge, loop_id, leg_order,
                        operator_user_id, pickup_location, drop_location,
                        pickup_window_start, pickup_window_end, weight_tonnes,
                        volume_cbm, vehicle_type, eway_bill_no, discounted_rate,
                        empty_km, created_at
                    )
                    VALUES (?, ?, 'Processing', ?, ?, 'Road', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        offer["exporter_id"], route, user["business_name"], offer["cargo_type"],
                        dist_km, rate_km, offer["discounted_rate"], target_loop_id, next_order,
                        user["id"], offer["pickup_location"], offer["drop_location"],
                        offer["pickup_window_start"], offer["pickup_window_end"],
                        offer["weight_tonnes"], offer["volume_cbm"], vehicle["vehicle_type"],
                        eway_no, offer["discounted_rate"], empty_km, now,
                    ),
                )
                ship_id = cur_ship.lastrowid
                self._provision_leg_artifacts(
                    conn, ship_id, offer["exporter_id"], user["id"], route,
                    offer["cargo_type"], dist_km, offer["discounted_rate"], eway_no, now,
                )
                created_shipments.append(
                    _row_to_dict(conn.execute("SELECT * FROM shipments WHERE id = ?", (ship_id,)).fetchone())
                )
                prev_drop = offer["drop_location"]
                next_order += 1
                added_empty_km += empty_km
                added_payout += int(offer["discounted_rate"])

            conn.execute(
                """
                UPDATE loops
                SET total_legs = (SELECT COUNT(*) FROM shipments WHERE loop_id = ? AND status != 'Cancelled'),
                    total_empty_km = ROUND(total_empty_km + ?, 1),
                    total_payout = total_payout + ?,
                    status = 'Active'
                WHERE id = ?
                """,
                (target_loop_id, added_empty_km, added_payout, target_loop_id),
            )
            if prev_drop:
                conn.execute(
                    "UPDATE vehicles SET current_hub = ?, status = 'In Loop' WHERE id = ?",
                    (prev_drop, vehicle["id"]),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.isolation_level = ""

        loop_final = conn.execute("SELECT * FROM loops WHERE id = ?", (target_loop_id,)).fetchone()
        self._send_json(
            HTTPStatus.CREATED,
            {"loop": _row_to_dict(loop_final), "shipments": created_shipments},
        )

    def _post_loop_decline(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(HTTPStatus.FORBIDDEN, "Operator role required.")
            return
        try:
            offer_id = int(body.get("load_offer_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "load_offer_id is required.")
            return
        anchor_id = body.get("anchor_shipment_id")
        with conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO loop_declines (operator_id, load_offer_id, anchor_shipment_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user["id"], offer_id, anchor_id, utc_now_iso()),
            )
        self._send_json(HTTPStatus.OK, {"declined": True, "loadOfferId": offer_id})

    def _get_loop_leg_detail(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        docs = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM leg_documents WHERE shipment_id = ? ORDER BY id ASC",
                (shipment_id,),
            ).fetchall()
        ]
        chat = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM leg_chat_messages WHERE shipment_id = ? ORDER BY id ASC",
                (shipment_id,),
            ).fetchall()
        ]
        escrow_row = conn.execute(
            "SELECT * FROM leg_escrow_payments WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        telemetry_row = conn.execute(
            "SELECT * FROM shipment_telemetry WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        self._send_json(
            HTTPStatus.OK,
            {
                "leg": _row_to_dict(shipment),
                "documents": docs,
                "chat": chat,
                "escrow": _row_to_dict(escrow_row) if escrow_row else None,
                "telemetry": _row_to_dict(telemetry_row) if telemetry_row else None,
            },
        )

    def _post_leg_document(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        doc_type = str(body.get("doc_type", "")).strip()
        doc_number = str(body.get("doc_number", "")).strip()
        if not doc_type or not doc_number:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "doc_type and doc_number are required.")
            return
        with conn:
            cur = conn.execute(
                """
                INSERT INTO leg_documents (shipment_id, exporter_id, doc_type, doc_number, status, ai_check_notes, uploaded_at)
                VALUES (?, ?, ?, ?, 'Verified', 'AI document check passed', ?)
                """,
                (shipment_id, shipment["user_id"], doc_type, doc_number, utc_now_iso()),
            )
            doc = conn.execute("SELECT * FROM leg_documents WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"document": _row_to_dict(doc)})

    def _post_leg_chat(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        message = str(body.get("message", "")).strip()
        if not message:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Message cannot be empty.")
            return
        with conn:
            cur = conn.execute(
                """
                INSERT INTO leg_chat_messages (shipment_id, sender_id, sender_name, sender_role, message, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (shipment_id, user["id"], user["name"], user["role"], message, utc_now_iso()),
            )
            msg = conn.execute("SELECT * FROM leg_chat_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"message": _row_to_dict(msg)})

    def _post_leg_escrow(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        action = str(body.get("action", "release")).strip().lower()
        escrow = conn.execute(
            "SELECT * FROM leg_escrow_payments WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        if not escrow:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Escrow record not found.")
            return

        now = utc_now_iso()
        if action == "release":
            if user["role"] not in ("admin", "business") and shipment["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Exporter or admin must authorize release.")
                return
            if escrow["status"] != "Held":
                self._send_error_json(HTTPStatus.BAD_REQUEST, f"Escrow already {escrow['status']}.")
                return
            with conn:
                conn.execute(
                    """
                    UPDATE leg_escrow_payments
                    SET status = 'Released', milestone_note = 'Delivered & verified; funds released to operator', updated_at = ?
                    WHERE shipment_id = ?
                    """,
                    (now, shipment_id),
                )
                conn.execute("UPDATE shipments SET status = 'Delivered' WHERE id = ?", (shipment_id,))
                if shipment["operator_user_id"]:
                    conn.execute(
                        """
                        INSERT INTO loop_alerts (loop_id, shipment_id, target_user_id, alert_type, severity, message, created_at)
                        VALUES (?, ?, ?, 'Escrow Released', 'Low', ?, ?)
                        """,
                        (
                            shipment["loop_id"], shipment_id, shipment["operator_user_id"],
                            f"Escrow ₹{escrow['amount']:,} released for {shipment['route']}.", now,
                        ),
                    )
        elif action == "refund":
            with conn:
                conn.execute(
                    """
                    UPDATE leg_escrow_payments
                    SET status = 'Refunded', milestone_note = 'Leg cancelled; escrow refunded to exporter', updated_at = ?
                    WHERE shipment_id = ?
                    """,
                    (now, shipment_id),
                )
        else:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Unsupported escrow action.")
            return

        updated = conn.execute(
            "SELECT * FROM leg_escrow_payments WHERE shipment_id = ?", (shipment_id,)
        ).fetchone()
        self._send_json(HTTPStatus.OK, {"escrow": _row_to_dict(updated)})

    def _post_leg_delay(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        try:
            delay_minutes = int(body.get("delay_minutes", 90))
        except (TypeError, ValueError):
            delay_minutes = 90
        if delay_minutes <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "delay_minutes must be positive.")
            return

        reason = str(body.get("reason", "Transit delay")).strip() or "Transit delay"
        now = utc_now_iso()
        hub_map = load_hub_map(conn)

        downstream_rows = []
        if shipment["loop_id"]:
            downstream_rows = conn.execute(
                """
                SELECT * FROM shipments
                WHERE loop_id = ? AND leg_order > ? AND status != 'Cancelled'
                ORDER BY leg_order ASC
                """,
                (shipment["loop_id"], shipment["leg_order"]),
            ).fetchall()

        impacts = recheck_downstream_legs(
            delayed_leg=_row_to_dict(shipment),
            delay_minutes=delay_minutes,
            downstream_legs=[_row_to_dict(r) for r in downstream_rows],
            hub_map=hub_map,
            config=DEFAULT_LOOP_CONFIG,
        )

        alerts_created = []
        with conn:
            conn.execute("UPDATE shipments SET status = 'Disrupted' WHERE id = ?", (shipment_id,))
            if shipment["operator_user_id"]:
                msg_op = f"Leg {shipment['leg_order']} ({shipment['route']}) delayed {delay_minutes}m: {reason}."
                cur_a = conn.execute(
                    """
                    INSERT INTO loop_alerts (loop_id, shipment_id, target_user_id, alert_type, severity, message, created_at)
                    VALUES (?, ?, ?, 'Delay Cascade', 'High', ?, ?)
                    """,
                    (shipment["loop_id"], shipment_id, shipment["operator_user_id"], msg_op, now),
                )
                alerts_created.append(_row_to_dict(conn.execute("SELECT * FROM loop_alerts WHERE id = ?", (cur_a.lastrowid,)).fetchone()))

            # Alert delayed leg's exporter
            cur_exp = conn.execute(
                """
                INSERT INTO loop_alerts (loop_id, shipment_id, target_user_id, alert_type, severity, message, created_at)
                VALUES (?, ?, ?, 'Delay Cascade', 'High', ?, ?)
                """,
                (
                    shipment["loop_id"], shipment_id, shipment["user_id"],
                    f"Your shipment {shipment['route']} is delayed by {delay_minutes}m ({reason}).", now,
                ),
            )
            alerts_created.append(_row_to_dict(conn.execute("SELECT * FROM loop_alerts WHERE id = ?", (cur_exp.lastrowid,)).fetchone()))

            # Alert each impacted downstream leg's exporter
            for imp in impacts:
                sev = "High" if imp["windowMissed"] else "Medium"
                status_note = (
                    f"pickup window missed by {imp['lateByMinutes']}m"
                    if imp["windowMissed"]
                    else "schedule tightened but still reachable"
                )
                msg = (
                    f"Upstream delay on Leg {shipment['leg_order']} affects your Leg {imp['legOrder']} "
                    f"({imp['route']}): new ETA {imp['newEstimatedArrival']} ({status_note})."
                )
                cur_d = conn.execute(
                    """
                    INSERT INTO loop_alerts (loop_id, shipment_id, target_user_id, alert_type, severity, message, created_at)
                    VALUES (?, ?, ?, 'Delay Cascade', ?, ?, ?)
                    """,
                    (shipment["loop_id"], imp["shipmentId"], imp["exporterId"], sev, msg, now),
                )
                alerts_created.append(_row_to_dict(conn.execute("SELECT * FROM loop_alerts WHERE id = ?", (cur_d.lastrowid,)).fetchone()))

        self._send_json(
            HTTPStatus.OK,
            {
                "delayedShipmentId": shipment_id,
                "delayMinutes": delay_minutes,
                "impacts": impacts,
                "alerts": alerts_created,
            },
        )

    def _post_leg_cancel(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = self._authorize_leg_access(conn, user, shipment_id)
        if not shipment:
            return
        if shipment["status"] == "Cancelled":
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Leg is already cancelled.")
            return

        now = utc_now_iso()
        hub_map = load_hub_map(conn)

        prev_leg = None
        next_leg = None
        vehicle = None
        if shipment["loop_id"]:
            loop_row = conn.execute("SELECT * FROM loops WHERE id = ?", (shipment["loop_id"],)).fetchone()
            if loop_row:
                vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (loop_row["vehicle_id"],)).fetchone()
            prev_leg = conn.execute(
                """
                SELECT * FROM shipments
                WHERE loop_id = ? AND leg_order < ? AND status != 'Cancelled'
                ORDER BY leg_order DESC LIMIT 1
                """,
                (shipment["loop_id"], shipment["leg_order"]),
            ).fetchone()
            next_leg = conn.execute(
                """
                SELECT * FROM shipments
                WHERE loop_id = ? AND leg_order > ? AND status != 'Cancelled'
                ORDER BY leg_order ASC LIMIT 1
                """,
                (shipment["loop_id"], shipment["leg_order"]),
            ).fetchone()

        with conn:
            # Cancel ONLY this leg; leave all other legs active!
            conn.execute("UPDATE shipments SET status = 'Cancelled' WHERE id = ?", (shipment_id,))
            conn.execute(
                """
                UPDATE leg_escrow_payments
                SET status = 'Refunded', milestone_note = 'Leg cancelled; escrow refunded', updated_at = ?
                WHERE shipment_id = ? AND status = 'Held'
                """,
                (now, shipment_id),
            )
            if shipment["loop_id"]:
                conn.execute(
                    """
                    UPDATE loops
                    SET status = 'Partially Cancelled',
                        total_legs = (SELECT COUNT(*) FROM shipments WHERE loop_id = ? AND status != 'Cancelled')
                    WHERE id = ?
                    """,
                    (shipment["loop_id"], shipment["loop_id"]),
                )
            if shipment["operator_user_id"]:
                conn.execute(
                    """
                    INSERT INTO loop_alerts (loop_id, shipment_id, target_user_id, alert_type, severity, message, created_at)
                    VALUES (?, ?, ?, 'Leg Cancelled', 'High', ?, ?)
                    """,
                    (
                        shipment["loop_id"], shipment_id, shipment["operator_user_id"],
                        f"Leg {shipment['leg_order']} ({shipment['route']}) was cancelled. Remaining legs kept active; searching replacement.",
                        now,
                    ),
                )

        replacements: list[dict[str, Any]] = []
        if vehicle:
            open_offers = [_row_to_dict(r) for r in conn.execute("SELECT * FROM load_offers WHERE status = 'Open'").fetchall()]
            replacements = find_replacement_legs(
                vehicle=_row_to_dict(vehicle),
                prev_leg=_row_to_dict(prev_leg) if prev_leg else None,
                next_leg=_row_to_dict(next_leg) if next_leg else None,
                open_offers=open_offers,
                hub_map=hub_map,
                config=DEFAULT_LOOP_CONFIG,
            )

        self._send_json(
            HTTPStatus.OK,
            {
                "cancelledShipmentId": shipment_id,
                "loopId": shipment["loop_id"],
                "replacements": replacements,
            },
        )

    def _post_leg_replace(
        self, conn: sqlite3.Connection, user: sqlite3.Row, cancelled_shipment_id: int, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(HTTPStatus.FORBIDDEN, "Operator role required.")
            return
        try:
            offer_id = int(body.get("load_offer_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "load_offer_id is required.")
            return

        cancelled_leg = self._authorize_leg_access(conn, user, cancelled_shipment_id)
        if not cancelled_leg:
            return
        if not cancelled_leg["loop_id"]:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Only loop legs can be replaced.")
            return

        loop_row = conn.execute("SELECT * FROM loops WHERE id = ?", (cancelled_leg["loop_id"],)).fetchone()
        vehicle = conn.execute("SELECT * FROM vehicles WHERE id = ?", (loop_row["vehicle_id"],)).fetchone()
        hub_map = load_hub_map(conn)
        now = utc_now_iso()

        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE;")
            offer = conn.execute("SELECT * FROM load_offers WHERE id = ?", (offer_id,)).fetchone()
            if not offer:
                conn.execute("ROLLBACK;")
                self._send_error_json(HTTPStatus.NOT_FOUND, "Replacement load offer not found.")
                return

            claim = conn.execute(
                """
                UPDATE load_offers
                SET status = 'Accepted', accepted_by_operator_id = ?, accepted_loop_id = ?
                WHERE id = ? AND status = 'Open'
                """,
                (user["id"], loop_row["id"], offer_id),
            )
            if claim.rowcount != 1:
                conn.execute("ROLLBACK;")
                self._send_error_json(HTTPStatus.CONFLICT, "Replacement load already accepted.")
                return

            dist_km = distance_between_hubs(offer["pickup_location"], offer["drop_location"], hub_map) or 140.0
            rate_km = round(offer["discounted_rate"] / max(1.0, dist_km), 2)
            route = f"{offer['pickup_location']} → {offer['drop_location']}"
            eway_no = f"EWB-{loop_row['id']:03d}-R{cancelled_leg['leg_order']}-{offer_id}"

            cur_ship = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, loop_id, leg_order,
                    operator_user_id, pickup_location, drop_location,
                    pickup_window_start, pickup_window_end, weight_tonnes,
                    volume_cbm, vehicle_type, eway_bill_no, discounted_rate,
                    empty_km, created_at
                )
                VALUES (?, ?, 'Processing', ?, ?, 'Road', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    offer["exporter_id"], route, user["business_name"], offer["cargo_type"],
                    dist_km, rate_km, offer["discounted_rate"], loop_row["id"],
                    cancelled_leg["leg_order"], user["id"], offer["pickup_location"],
                    offer["drop_location"], offer["pickup_window_start"],
                    offer["pickup_window_end"], offer["weight_tonnes"],
                    offer["volume_cbm"], vehicle["vehicle_type"], eway_no,
                    offer["discounted_rate"], now,
                ),
            )
            new_ship_id = cur_ship.lastrowid
            self._provision_leg_artifacts(
                conn, new_ship_id, offer["exporter_id"], user["id"], route,
                offer["cargo_type"], dist_km, offer["discounted_rate"], eway_no, now,
            )
            conn.execute(
                """
                UPDATE loops
                SET status = 'Active',
                    total_legs = (SELECT COUNT(*) FROM shipments WHERE loop_id = ? AND status != 'Cancelled'),
                    total_payout = (SELECT COALESCE(SUM(total_charge), 0) FROM shipments WHERE loop_id = ? AND status != 'Cancelled')
                WHERE id = ?
                """,
                (loop_row["id"], loop_row["id"], loop_row["id"]),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.isolation_level = ""

        new_leg = conn.execute("SELECT * FROM shipments WHERE id = ?", (new_ship_id,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"replacementLeg": _row_to_dict(new_leg)})

    def _get_loop_alerts(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        rows = conn.execute(
            "SELECT * FROM loop_alerts WHERE target_user_id = ? ORDER BY id DESC LIMIT 30",
            (user["id"],),
        ).fetchall()
        self._send_json(HTTPStatus.OK, {"alerts": [_row_to_dict(r) for r in rows]})

    def _post_loop_alert_read(
        self, conn: sqlite3.Connection, user: sqlite3.Row, alert_id: int
    ) -> None:
        alert = conn.execute("SELECT * FROM loop_alerts WHERE id = ?", (alert_id,)).fetchone()
        if not alert:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Alert not found.")
            return
        if user["role"] != "admin" and alert["target_user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute("UPDATE loop_alerts SET is_read = 1 WHERE id = ?", (alert_id,))
        self._send_json(HTTPStatus.OK, {"read": True, "id": alert_id})

    # ---------- TRUCKLINK MSME (Live Map Booking, Ethical Pricing, OTP/e-POD & ERP) ----------

    def _compute_trucklink_quote(
        self,
        truck: sqlite3.Row,
        distance_km: float,
        weight_tonnes: float,
        material_type: str,
        booking_mode: str,
        stops_count: int = 0,
    ) -> dict[str, Any]:
        is_hazardous = material_type.strip().lower() == "chemicals"
        cap = float(truck["capacity_tonnes"])
        overloaded = weight_tonnes > cap
        hazmat_ok = "hazmat-ok" in str(truck["permits"] or "").lower()

        dist = max(4.0, float(distance_km))
        # Shared load pays only for tonnage share (minimum 15% utilization floor for fairness)
        if booking_mode == "shared":
            share_ratio = max(0.18, min(1.0, weight_tonnes / max(0.5, cap)))
            raw_base = int(round(dist * float(truck["base_rate_per_km"]) * share_ratio))
        else:
            raw_base = int(round(dist * float(truck["base_rate_per_km"])))

        raw_base = max(450, raw_base + stops_count * 250)
        if is_hazardous:
            raw_base = int(round(raw_base * 1.15))

        # Ethical Fair-Price Cap: zero surge exploitation, capped at ₹48/km/truck or ₹16/ton/km
        fair_ceiling = int(round(dist * float(truck["base_rate_per_km"]) * 1.12 + stops_count * 250))
        price_cap_applied = raw_base > fair_ceiling
        base_fare = min(raw_base, fair_ceiling)

        toll_charges = 650 if dist >= 60 else (120 if dist >= 18 else 0)
        loading_charges = int(round(weight_tonnes * 180))
        subtotal = base_fare + toll_charges + loading_charges
        gst_amount = int(round(subtotal * 0.05))  # 5% GTA MSME GST rate
        total_amount = subtotal + gst_amount

        rate_per_ton = round(total_amount / max(0.1, weight_tonnes), 2)
        rate_per_km = round(total_amount / max(1.0, dist), 2)
        driver_guarantee = max(int(truck["min_driver_guarantee"]), int(round(base_fare * 0.82)))

        return {
            "truckId": truck["id"],
            "truckCode": truck["truck_code"],
            "vehicleType": truck["vehicle_type"],
            "capacityTonnes": cap,
            "volumeCbm": float(truck["volume_cbm"]),
            "driverName": truck["driver_name"],
            "driverRating": float(truck["driver_rating"]),
            "kycVerified": bool(truck["kyc_verified"]),
            "rcVerified": bool(truck["rc_verified"]),
            "insuranceValid": bool(truck["insurance_valid"]),
            "permits": truck["permits"],
            "lat": float(truck["lat"]),
            "lon": float(truck["lon"]),
            "headingDeg": int(truck["heading_deg"]),
            "etaMinutes": int(truck["eta_minutes"]),
            "hubArea": truck["hub_area"],
            "overloaded": overloaded,
            "isHazardous": is_hazardous,
            "hazmatCompliant": (not is_hazardous) or hazmat_ok,
            "distanceKm": round(dist, 1),
            "baseFare": base_fare,
            "tollCharges": toll_charges,
            "loadingCharges": loading_charges,
            "gstAmount": gst_amount,
            "totalAmount": total_amount,
            "priceCapApplied": price_cap_applied,
            "surgeMultiplier": 1.0,
            "ratePerTon": rate_per_ton,
            "ratePerKm": rate_per_km,
            "driverPayoutGuarantee": driver_guarantee,
        }

    def _get_trucklink_nearby(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        route_mode = (query.get("route_mode", ["intracity"])[0] or "intracity").strip().lower()
        booking_mode = (query.get("booking_mode", ["shared"])[0] or "shared").strip().lower()
        material_type = (query.get("material_type", ["Textiles"])[0] or "Textiles").strip()
        pickup_addr = (query.get("pickup", ["Wing-E1, E/1, Malad West, Mumbai"])[0] or "Wing-E1, E/1, Malad West, Mumbai").strip()
        drop_addr = (query.get("drop", ["Bhiwandi Logistics Park, Thane"])[0] or "Bhiwandi Logistics Park, Thane").strip()
        try:
            weight_tonnes = max(0.1, float(query.get("weight_tonnes", ["1.5"])[0] or 1.5))
        except ValueError:
            weight_tonnes = 1.5
        try:
            stops_count = max(0, int(query.get("stops_count", ["0"])[0] or 0))
        except ValueError:
            stops_count = 0

        if route_mode == "intercity":
            distance_km = 152.0
            pickup_coords = [19.1864, 72.8484]
            drop_coords = [18.5204, 73.8567]
            route_points = [
                [19.1864, 72.8484],
                [19.0330, 73.0297],  # Navi Mumbai / Vashi
                [18.7557, 73.4091],  # Lonavala Expressway
                [18.5204, 73.8567],  # Pune
            ]
        else:
            distance_km = 28.5
            pickup_coords = [19.1864, 72.8484]  # Malad West
            drop_coords = [19.2813, 73.0483]    # Bhiwandi
            route_points = [
                [19.1864, 72.8484],
                [19.2183, 72.9781],  # Thane Ghodbunder
                [19.2813, 73.0483],  # Bhiwandi
            ]

        trucks = conn.execute("SELECT * FROM nearby_trucks ORDER BY capacity_tonnes ASC").fetchall()
        quoted_trucks = [
            self._compute_trucklink_quote(
                t, distance_km, weight_tonnes, material_type, booking_mode, stops_count
            )
            for t in trucks
        ]

        self._send_json(
            HTTPStatus.OK,
            {
                "routeMode": route_mode,
                "bookingMode": booking_mode,
                "materialType": material_type,
                "isHazardous": material_type.strip().lower() == "chemicals",
                "weightTonnes": weight_tonnes,
                "distanceKm": distance_km,
                "pickup": {"address": pickup_addr, "coords": pickup_coords},
                "drop": {"address": drop_addr, "coords": drop_coords},
                "routePoints": route_points,
                "trucks": quoted_trucks,
            },
        )

    def _get_trucklink_bookings(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] in ("admin", "operator"):
            rows = conn.execute("SELECT * FROM trucklink_bookings ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM trucklink_bookings WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"bookings": [_row_to_dict(r) for r in rows]})

    def _post_trucklink_booking(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            truck_id = int(body.get("truck_id"))
            weight_tonnes = float(body.get("weight_tonnes", 0))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Valid truck_id and weight_tonnes are required.")
            return

        truck = conn.execute("SELECT * FROM nearby_trucks WHERE id = ?", (truck_id,)).fetchone()
        if not truck:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Selected truck not found.")
            return

        if weight_tonnes <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Weight must be greater than 0.")
            return
        if weight_tonnes > float(truck["capacity_tonnes"]):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                f"Overload blocked: {weight_tonnes}t exceeds {truck['vehicle_type']} legal capacity ({truck['capacity_tonnes']}t).",
            )
            return

        material_type = str(body.get("material_type", "Textiles")).strip() or "Textiles"
        is_hazardous = material_type.lower() == "chemicals"
        if is_hazardous:
            if not body.get("hazardous_declared"):
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    "Hazardous compliance declaration is required for Chemicals.",
                )
                return
            if "hazmat-ok" not in str(truck["permits"] or "").lower():
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    f"{truck['truck_code']} lacks a HAZMAT-OK permit for Chemical cargo. Select a HAZMAT-verified truck.",
                )
                return

        pickup_addr = str(body.get("pickup_address", "Wing-E1, E/1, Malad West, Mumbai")).strip()
        drop_addr = str(body.get("drop_address", "MIDC Chakan, Pune")).strip()
        stops = body.get("stops", [])
        if not isinstance(stops, list):
            stops = []
        route_mode = str(body.get("route_mode", "intracity")).strip().lower()
        booking_mode = str(body.get("booking_mode", "shared")).strip().lower()
        dimensions_note = str(body.get("dimensions_note", "")).strip()
        payment_method = str(body.get("payment_method", "UPI")).strip() or "UPI"
        order_id = body.get("order_id")

        distance_km = 152.0 if route_mode == "intercity" else 28.5
        quote = self._compute_trucklink_quote(
            truck, distance_km, weight_tonnes, material_type, booking_mode, len(stops)
        )

        pickup_otp = f"{secrets.randbelow(9000) + 1000}"
        drop_otp = f"{secrets.randbelow(9000) + 1000}"
        now = utc_now_iso()
        route_label = f"{pickup_addr.split(',')[0]} → {drop_addr.split(',')[0]}"

        with conn:
            cur_ship = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, pickup_location, drop_location,
                    weight_tonnes, vehicle_type, created_at
                )
                VALUES (?, ?, 'Processing', ?, ?, 'Road', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"], route_label, f"{truck['driver_name']} ({truck['truck_code']})",
                    material_type, distance_km, quote["ratePerKm"], quote["totalAmount"],
                    pickup_addr, drop_addr, weight_tonnes, truck["vehicle_type"], now,
                ),
            )
            ship_id = cur_ship.lastrowid
            create_default_telemetry_row(
                conn, ship_id, user["id"], route_label, material_type, "Road", distance_km
            )

            cur_bk = conn.execute(
                """
                INSERT INTO trucklink_bookings (
                    user_id, shipment_id, truck_id, truck_code, vehicle_type, driver_name,
                    pickup_address, drop_address, stops_json, route_mode, material_type,
                    is_hazardous, weight_tonnes, dimensions_note, booking_mode, distance_km,
                    base_fare, toll_charges, loading_charges, gst_amount, total_amount,
                    price_cap_applied, rate_per_ton, rate_per_km, driver_payout_guarantee,
                    pickup_otp, drop_otp, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Confirmed', ?)
                """,
                (
                    user["id"], ship_id, truck["id"], truck["truck_code"], truck["vehicle_type"],
                    truck["driver_name"], pickup_addr, drop_addr, json.dumps(stops), route_mode,
                    material_type, 1 if is_hazardous else 0, weight_tonnes, dimensions_note,
                    booking_mode, distance_km, quote["baseFare"], quote["tollCharges"],
                    quote["loadingCharges"], quote["gstAmount"], quote["totalAmount"],
                    1 if quote["priceCapApplied"] else 0, quote["ratePerTon"], quote["ratePerKm"],
                    quote["driverPayoutGuarantee"], pickup_otp, drop_otp, now,
                ),
            )
            bk_id = cur_bk.lastrowid

            # Generate GST Invoice, LR/Bilty, Challan & E-Way Bill in ERP
            taxable = quote["totalAmount"] - quote["gstAmount"]
            cur_inv = conn.execute(
                """
                INSERT INTO erp_invoices (
                    user_id, booking_id, invoice_no, lr_bilty_no, challan_no, eway_bill_no,
                    party_name, taxable_amount, gst_amount, total_amount, payment_status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"], bk_id, f"GST-TL-{bk_id:04d}", f"LR-{bk_id:05d}",
                    f"CHL-{bk_id:04d}", f"EWB-TL-{bk_id:04d}", user["business_name"],
                    taxable, quote["gstAmount"], quote["totalAmount"],
                    "Paid" if payment_method in ("UPI", "MSME Wallet") else "Credit Net-15", now,
                ),
            )
            inv_id = cur_inv.lastrowid

            conn.execute(
                """
                INSERT INTO erp_payments (user_id, booking_id, invoice_id, method, amount, reference_id, reconciled, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    user["id"], bk_id, inv_id, payment_method, quote["totalAmount"],
                    f"TXN-{payment_method[:3].upper()}-{bk_id:04d}",
                    "Settled" if payment_method in ("UPI", "MSME Wallet") else "Credit Scheduled",
                    now,
                ),
            )

            if order_id:
                conn.execute(
                    "UPDATE erp_orders SET order_status = 'Dispatched', shipment_id = ? WHERE id = ? AND user_id = ?",
                    (ship_id, int(order_id), user["id"]),
                )

            booking_row = conn.execute("SELECT * FROM trucklink_bookings WHERE id = ?", (bk_id,)).fetchone()
            invoice_row = conn.execute("SELECT * FROM erp_invoices WHERE id = ?", (inv_id,)).fetchone()

        self._send_json(
            HTTPStatus.CREATED,
            {
                "booking": _row_to_dict(booking_row),
                "invoice": _row_to_dict(invoice_row),
                "quote": quote,
            },
        )

    def _post_trucklink_verify_otp(
        self, conn: sqlite3.Connection, user: sqlite3.Row, booking_id: int, body: dict[str, Any]
    ) -> None:
        bk = conn.execute("SELECT * FROM trucklink_bookings WHERE id = ?", (booking_id,)).fetchone()
        if not bk:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Booking not found.")
            return
        if user["role"] not in ("admin", "operator") and bk["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return

        stage = str(body.get("stage", "")).strip().lower()
        otp = str(body.get("otp", "")).strip()

        if stage == "pickup":
            if otp != bk["pickup_otp"]:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid Pickup OTP.")
                return
            with conn:
                conn.execute(
                    "UPDATE trucklink_bookings SET pickup_verified = 1, status = 'In Transit' WHERE id = ?",
                    (booking_id,),
                )
                if bk["shipment_id"]:
                    conn.execute("UPDATE shipments SET status = 'In Transit' WHERE id = ?", (bk["shipment_id"],))
        elif stage == "drop":
            if otp != bk["drop_otp"]:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid Drop OTP.")
                return
            receiver = str(body.get("epod_receiver", "")).strip() or "Verified Receiver"
            notes = str(body.get("epod_notes", "Signed e-POD captured cleanly")).strip()
            with conn:
                conn.execute(
                    """
                    UPDATE trucklink_bookings
                    SET drop_verified = 1, epod_receiver = ?, epod_notes = ?, status = 'Delivered'
                    WHERE id = ?
                    """,
                    (receiver, notes, booking_id),
                )
                if bk["shipment_id"]:
                    conn.execute("UPDATE shipments SET status = 'Delivered' WHERE id = ?", (bk["shipment_id"],))
                conn.execute(
                    "UPDATE erp_orders SET order_status = 'Delivered' WHERE shipment_id = ?",
                    (bk["shipment_id"],),
                )
        else:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "stage must be 'pickup' or 'drop'.")
            return

        updated = conn.execute("SELECT * FROM trucklink_bookings WHERE id = ?", (booking_id,)).fetchone()
        self._send_json(HTTPStatus.OK, {"booking": _row_to_dict(updated)})

    def _get_trucklink_disputes(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute("SELECT * FROM trucklink_disputes ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM trucklink_disputes WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"disputes": [_row_to_dict(r) for r in rows]})

    def _post_trucklink_dispute(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        category = str(body.get("category", "Fair Billing / Rate")).strip()
        description = str(body.get("description", "")).strip()
        booking_id = body.get("booking_id")
        if not description:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Dispute description is required.")
            return
        with conn:
            cur = conn.execute(
                """
                INSERT INTO trucklink_disputes (user_id, booking_id, category, description, status, created_at)
                VALUES (?, ?, ?, ?, 'Open', ?)
                """,
                (user["id"], int(booking_id) if booking_id else None, category, description, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM trucklink_disputes WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"dispute": _row_to_dict(row)})

    def _get_erp_overview(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        where_u = "" if user["role"] == "admin" else "WHERE user_id = ?"
        params: tuple[Any, ...] = () if user["role"] == "admin" else (user["id"],)

        orders = [_row_to_dict(r) for r in conn.execute(f"SELECT * FROM erp_orders {where_u} ORDER BY id DESC", params).fetchall()]
        contacts = [_row_to_dict(r) for r in conn.execute(f"SELECT * FROM erp_contacts {where_u} ORDER BY id DESC", params).fetchall()]
        invoices = [_row_to_dict(r) for r in conn.execute(f"SELECT * FROM erp_invoices {where_u} ORDER BY id DESC", params).fetchall()]
        payments = [_row_to_dict(r) for r in conn.execute(f"SELECT * FROM erp_payments {where_u} ORDER BY id DESC", params).fetchall()]
        bookings = [_row_to_dict(r) for r in conn.execute(f"SELECT * FROM trucklink_bookings {where_u} ORDER BY id DESC", params).fetchall()]

        total_spend = sum(int(b["total_amount"]) for b in bookings) + sum(int(i["total_amount"]) for i in invoices if not i["booking_id"])
        total_tons = sum(float(b["weight_tonnes"]) for b in bookings)
        total_km = sum(float(b["distance_km"]) for b in bookings)
        delivered = sum(1 for b in bookings if b["status"] == "Delivered")
        on_time_pct = round((delivered / len(bookings)) * 100) if bookings else 100

        self._send_json(
            HTTPStatus.OK,
            {
                "orders": orders,
                "contacts": contacts,
                "invoices": invoices,
                "payments": payments,
                "reports": {
                    "monthlyLogisticsExpense": total_spend,
                    "costPerTon": round(total_spend / total_tons, 2) if total_tons > 0 else 0,
                    "costPerKm": round(total_spend / total_km, 2) if total_km > 0 else 0,
                    "onTimeDeliveryPct": on_time_pct,
                    "totalTonnesShipped": round(total_tons, 2),
                },
            },
        )

    def _post_erp_order(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        customer_name = str(body.get("customer_name", "")).strip()
        sku = str(body.get("sku", "SKU-GEN-01")).strip()
        material_type = str(body.get("material_type", "Textiles")).strip()
        pickup_addr = str(body.get("pickup_address", "Wing-E1, E/1, Malad West, Mumbai")).strip()
        drop_addr = str(body.get("drop_address", "MIDC Chakan, Pune")).strip()
        try:
            qty = int(body.get("quantity_units", 10))
            weight = float(body.get("weight_tonnes", 1.5))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid quantity or weight.")
            return
        if not customer_name or weight <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Customer name and positive weight required.")
            return
        order_no = f"SO-2026-{secrets.randbelow(900) + 100}"
        with conn:
            cur = conn.execute(
                """
                INSERT INTO erp_orders (
                    user_id, order_no, customer_name, sku, material_type,
                    quantity_units, weight_tonnes, pickup_address, drop_address,
                    order_status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Inventory Ready', ?)
                """,
                (user["id"], order_no, customer_name, sku, material_type, qty, weight, pickup_addr, drop_addr, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM erp_orders WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"order": _row_to_dict(row)})

    def _post_erp_order_dispatch(
        self, conn: sqlite3.Connection, user: sqlite3.Row, order_id: int
    ) -> None:
        order = conn.execute("SELECT * FROM erp_orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Sales order not found.")
            return
        if user["role"] != "admin" and order["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        now = utc_now_iso()
        route = f"{order['pickup_address'].split(',')[0]} → {order['drop_address'].split(',')[0]}"
        with conn:
            cur_ship = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, pickup_location, drop_location,
                    weight_tonnes, created_at
                )
                VALUES (?, ?, 'Processing', 'TruckLink MSME Dispatch', ?, 'Road', 152, 28.0, 4256, ?, ?, ?, ?)
                """,
                (user["id"], route, order["material_type"], order["pickup_address"], order["drop_address"], order["weight_tonnes"], now),
            )
            ship_id = cur_ship.lastrowid
            create_default_telemetry_row(conn, ship_id, user["id"], route, order["material_type"], "Road", 152)
            conn.execute(
                "UPDATE erp_orders SET order_status = 'Dispatched', shipment_id = ? WHERE id = ?",
                (ship_id, order_id),
            )
            updated_order = conn.execute("SELECT * FROM erp_orders WHERE id = ?", (order_id,)).fetchone()
        self._send_json(HTTPStatus.OK, {"order": _row_to_dict(updated_order), "shipmentId": ship_id})

    def _post_erp_contact(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        name = str(body.get("name", "")).strip()
        ctype = str(body.get("contact_type", "Customer")).strip()
        gstin = str(body.get("gstin", "")).strip()
        phone = str(body.get("phone", "")).strip()
        address = str(body.get("address", "")).strip()
        city = str(body.get("city", "")).strip()
        if not name or not address or not city:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Name, address, and city are required.")
            return
        with conn:
            cur = conn.execute(
                """
                INSERT INTO erp_contacts (user_id, name, contact_type, gstin, phone, address, city, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user["id"], name, ctype, gstin, phone, address, city, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM erp_contacts WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"contact": _row_to_dict(row)})

    def _post_erp_payment(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            invoice_id = int(body.get("invoice_id"))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "invoice_id is required.")
            return
        inv = conn.execute("SELECT * FROM erp_invoices WHERE id = ?", (invoice_id,)).fetchone()
        if not inv:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Invoice not found.")
            return
        if user["role"] != "admin" and inv["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        method = str(body.get("method", "UPI")).strip() or "UPI"
        ref_id = f"TXN-{method[:3].upper()}-{secrets.randbelow(90000) + 10000}"
        with conn:
            conn.execute("UPDATE erp_invoices SET payment_status = 'Paid' WHERE id = ?", (invoice_id,))
            cur = conn.execute(
                """
                INSERT INTO erp_payments (user_id, booking_id, invoice_id, method, amount, reference_id, reconciled, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, 'Settled', ?)
                """,
                (user["id"], inv["booking_id"], invoice_id, method, inv["total_amount"], ref_id, utc_now_iso()),
            )
            pay_row = conn.execute("SELECT * FROM erp_payments WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"payment": _row_to_dict(pay_row)})

    # ---------- MODE A & MODE B: SMART CARGO & MULTI-TRANSPORT COLLABORATION ----------

    def _get_collab_overview(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        trucks = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM transport_company_trucks ORDER BY id DESC"
            ).fetchall()
        ]
        if user["role"] in ("admin", "operator"):
            bookings = [
                _row_to_dict(r)
                for r in conn.execute(
                    """
                    SELECT b.*, t.company_name AS company_a_name, t.truck_code,
                           t.vehicle_type, t.route AS truck_route, t.available_capacity_tonnes
                    FROM shared_cargo_bookings b
                    JOIN transport_company_trucks t ON t.id = b.company_truck_id
                    ORDER BY b.id DESC
                    """
                ).fetchall()
            ]
        else:
            bookings = [
                _row_to_dict(r)
                for r in conn.execute(
                    """
                    SELECT b.*, t.company_name AS company_a_name, t.truck_code,
                           t.vehicle_type, t.route AS truck_route, t.available_capacity_tonnes
                    FROM shared_cargo_bookings b
                    JOIN transport_company_trucks t ON t.id = b.company_truck_id
                    WHERE b.user_id = ? OR t.user_id = ?
                    ORDER BY b.id DESC
                    """,
                    (user["id"], user["id"]),
                ).fetchall()
            ]
        self._send_json(HTTPStatus.OK, {"companyTrucks": trucks, "sharedBookings": bookings})

    def _post_collab_truck(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        company_name = str(body.get("company_name", "")).strip() or user["business_name"]
        truck_code = str(body.get("truck_code", "")).strip()
        vehicle_type = str(body.get("vehicle_type", "14ft Eicher")).strip()
        current_location = str(body.get("current_location", "")).strip()
        route = str(body.get("route", "")).strip()
        destination = str(body.get("destination", "")).strip()
        departure_time = str(body.get("departure_time", "Today 19:00")).strip() or "Today 19:00"

        try:
            total_cap = float(body.get("total_capacity_tonnes", 0))
            occupied = float(body.get("occupied_tonnes", 0))
            rate_per_ton = int(body.get("rate_per_ton", 2000))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid numeric capacity or rate.")
            return

        if not truck_code or not current_location or not destination:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Truck code, current location, and destination are required.")
            return
        if total_cap <= 0 or occupied < 0 or occupied >= total_cap:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Occupied load must be >= 0 and strictly less than total truck capacity so extra space is available.",
            )
            return

        avail = round(total_cap - occupied, 2)
        if not route:
            route = f"{current_location} → {destination}"

        with conn:
            cur = conn.execute(
                """
                INSERT INTO transport_company_trucks (
                    user_id, company_name, truck_code, vehicle_type,
                    total_capacity_tonnes, occupied_tonnes, available_capacity_tonnes,
                    current_location, route, destination, rate_per_ton,
                    departure_time, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Space Available', ?)
                """,
                (
                    user["id"], company_name, truck_code, vehicle_type,
                    total_cap, occupied, avail, current_location, route,
                    destination, max(500, rate_per_ton), departure_time, utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM transport_company_trucks WHERE id = ?", (cur.lastrowid,)).fetchone()
        self._send_json(HTTPStatus.CREATED, {"truck": _row_to_dict(row)})

    def _post_collab_match(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        material_type = str(body.get("material_type", "Textiles")).strip()
        pickup = str(body.get("pickup_location", "")).strip()
        destination = str(body.get("delivery_destination", "")).strip()
        try:
            qty = float(body.get("quantity_tonnes", 0))
        except (TypeError, ValueError):
            qty = 0.0

        if not pickup or not destination or qty <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Pickup location, delivery destination, and positive quantity_tonnes are required.",
            )
            return

        hub_map = load_hub_map(conn)
        trucks = conn.execute(
            "SELECT * FROM transport_company_trucks WHERE available_capacity_tonnes >= ? ORDER BY id DESC",
            (qty,),
        ).fetchall()

        matches = []
        for t in trucks:
            # Destination compatibility: exact match, substring in route, or within 50 km nearby drop
            dest_low = destination.lower()
            t_dest_low = t["destination"].lower()
            t_route_low = t["route"].lower()
            drop_dist = distance_between_hubs(t["destination"], destination, hub_map)
            dest_ok = (
                dest_low == t_dest_low
                or dest_low in t_route_low
                or (drop_dist is not None and drop_dist <= 50.0)
            )
            if not dest_ok:
                continue

            pickup_dist = distance_between_hubs(t["current_location"], pickup, hub_map)
            pickup_ok = (
                pickup.lower() == t["current_location"].lower()
                or pickup.lower() in t_route_low
                or (pickup_dist is not None and pickup_dist <= 50.0)
            )
            if not pickup_ok:
                continue

            combined_charge = int(round(qty * int(t["rate_per_ton"])))
            standalone_est = int(round(float(t["total_capacity_tonnes"]) * int(t["rate_per_ton"]) * 0.85))
            savings = max(0, standalone_est - combined_charge)
            new_util_pct = min(
                100,
                round(((float(t["occupied_tonnes"]) + qty) / float(t["total_capacity_tonnes"])) * 100),
            )
            matches.append(
                {
                    "truckId": t["id"],
                    "companyAName": t["company_name"],
                    "truckCode": t["truck_code"],
                    "vehicleType": t["vehicle_type"],
                    "currentLocation": t["current_location"],
                    "route": t["route"],
                    "destination": t["destination"],
                    "totalCapacityTonnes": float(t["total_capacity_tonnes"]),
                    "occupiedTonnes": float(t["occupied_tonnes"]),
                    "availableCapacityTonnes": float(t["available_capacity_tonnes"]),
                    "newUtilizationPct": new_util_pct,
                    "ratePerTon": int(t["rate_per_ton"]),
                    "combinedCharge": combined_charge,
                    "estimatedSavings": savings,
                    "departureTime": t["departure_time"],
                    "pickupDetourKm": pickup_dist if pickup_dist is not None else 0.0,
                    "dropProximityKm": drop_dist if drop_dist is not None else 0.0,
                }
            )

        matches.sort(key=lambda m: (m["pickupDetourKm"] + m["dropProximityKm"], -m["newUtilizationPct"], m["combinedCharge"]))
        self._send_json(
            HTTPStatus.OK,
            {
                "materialType": material_type,
                "quantityTonnes": qty,
                "pickupLocation": pickup,
                "deliveryDestination": destination,
                "matches": matches,
            },
        )

    def _post_collab_combine(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            truck_id = int(body.get("company_truck_id"))
            qty = float(body.get("quantity_tonnes", 0))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "company_truck_id and quantity_tonnes are required.")
            return

        company_b = str(body.get("company_b_name", "")).strip() or user["business_name"]
        material_type = str(body.get("material_type", "Textiles")).strip()
        pickup = str(body.get("pickup_location", "")).strip()
        destination = str(body.get("delivery_destination", "")).strip()
        notes = str(body.get("coordination_notes", "Combined into shared multi-company truck")).strip()
        booking_mode = str(body.get("booking_mode", "Mode B")).strip() or "Mode B"

        if not pickup or not destination or qty <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Pickup, destination, and positive quantity are required.")
            return

        now = utc_now_iso()
        hub_map = load_hub_map(conn)

        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE;")
            truck = conn.execute(
                "SELECT * FROM transport_company_trucks WHERE id = ?", (truck_id,)
            ).fetchone()
            if not truck:
                conn.execute("ROLLBACK;")
                self._send_error_json(HTTPStatus.NOT_FOUND, "Mode A truck not found.")
                return

            claim = conn.execute(
                """
                UPDATE transport_company_trucks
                SET occupied_tonnes = ROUND(occupied_tonnes + ?, 2),
                    available_capacity_tonnes = ROUND(available_capacity_tonnes - ?, 2),
                    status = CASE
                        WHEN ROUND(available_capacity_tonnes - ?, 2) <= 0.1 THEN 'Combined & Dispatched'
                        ELSE 'Space Available'
                    END
                WHERE id = ? AND available_capacity_tonnes >= ?
                """,
                (qty, qty, qty, truck_id, qty),
            )
            if claim.rowcount != 1:
                conn.execute("ROLLBACK;")
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    f"Insufficient extra space: only {truck['available_capacity_tonnes']}t remaining on {truck['truck_code']}.",
                )
                return

            combined_charge = int(round(qty * int(truck["rate_per_ton"])))
            standalone_est = int(round(float(truck["total_capacity_tonnes"]) * int(truck["rate_per_ton"]) * 0.85))
            savings = max(0, standalone_est - combined_charge)
            conf_code = f"CMB-{truck_id:02d}-{secrets.randbelow(9000) + 1000}"

            dist_km = distance_between_hubs(pickup, destination, hub_map) or 140.0
            rate_km = round(combined_charge / max(1.0, dist_km), 2)
            route_lbl = f"{pickup} → {destination}"

            cur_ship = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, estimated_savings,
                    pickup_location, drop_location, weight_tonnes, vehicle_type, created_at
                )
                VALUES (?, ?, 'Processing', ?, ?, 'Road', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user["id"], route_lbl, f"{truck['company_name']} ({truck['truck_code']})",
                    material_type, dist_km, rate_km, combined_charge, savings,
                    pickup, destination, qty, truck["vehicle_type"], now,
                ),
            )
            ship_id = cur_ship.lastrowid
            create_default_telemetry_row(
                conn, ship_id, user["id"], route_lbl, material_type, "Road", dist_km
            )

            cur_bk = conn.execute(
                """
                INSERT INTO shared_cargo_bookings (
                    user_id, company_truck_id, company_b_name, material_type,
                    quantity_tonnes, pickup_location, delivery_destination,
                    booking_mode, combined_charge, savings_amount,
                    confirmation_code, coordination_notes, tracking_stage,
                    shipment_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Booking Confirmed', ?, ?)
                """,
                (
                    user["id"], truck_id, company_b, material_type, qty,
                    pickup, destination, booking_mode, combined_charge, savings,
                    conf_code, notes, ship_id, now,
                ),
            )
            bk_id = cur_bk.lastrowid
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.isolation_level = ""

        updated_truck = conn.execute("SELECT * FROM transport_company_trucks WHERE id = ?", (truck_id,)).fetchone()
        booking_row = conn.execute("SELECT * FROM shared_cargo_bookings WHERE id = ?", (bk_id,)).fetchone()
        self._send_json(
            HTTPStatus.CREATED,
            {
                "booking": _row_to_dict(booking_row),
                "truck": _row_to_dict(updated_truck),
            },
        )

    def _post_collab_booking_status(
        self, conn: sqlite3.Connection, user: sqlite3.Row, booking_id: int, body: dict[str, Any]
    ) -> None:
        bk = conn.execute("SELECT * FROM shared_cargo_bookings WHERE id = ?", (booking_id,)).fetchone()
        if not bk:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Shared cargo booking not found.")
            return
        truck = conn.execute("SELECT * FROM transport_company_trucks WHERE id = ?", (bk["company_truck_id"],)).fetchone()
        if user["role"] not in ("admin", "operator") and bk["user_id"] != user["id"] and (not truck or truck["user_id"] != user["id"]):
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return

        stage = str(body.get("tracking_stage", "In Transit")).strip()
        if stage not in ("Booking Confirmed", "In Transit", "Combined Cargo Delivered"):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid tracking_stage.")
            return
        ship_status = "Delivered" if stage == "Combined Cargo Delivered" else ("In Transit" if stage == "In Transit" else "Processing")
        with conn:
            conn.execute("UPDATE shared_cargo_bookings SET tracking_stage = ? WHERE id = ?", (stage, booking_id))
            if bk["shipment_id"]:
                conn.execute("UPDATE shipments SET status = ? WHERE id = ?", (ship_status, bk["shipment_id"]))
            updated = conn.execute("SELECT * FROM shared_cargo_bookings WHERE id = ?", (booking_id,)).fetchone()
        self._send_json(HTTPStatus.OK, {"booking": _row_to_dict(updated)})

    # ---------- LOADLOOP Two-Way Business <-> Transporter Space Requests ----------

    def _evaluate_space_conditions(
        self,
        conn: sqlite3.Connection,
        req_dict: dict[str, Any],
        hub_map: Optional[dict[str, tuple[float, float]]] = None,
    ) -> dict[str, Any]:
        """Evaluate Place, Timing, and Space Capacity conditions for a business space request."""
        if hub_map is None:
            hub_map = load_hub_map(conn)

        req_route = str(req_dict.get("requested_route", "")).strip()
        pickup = str(req_dict.get("pickup_place", "")).strip()
        drop = str(req_dict.get("drop_place", "")).strip()
        if (not pickup or not drop) and "→" in req_route:
            parts = [p.strip() for p in req_route.split("→") if p.strip()]
            if not pickup and parts:
                pickup = parts[0]
            if not drop and len(parts) > 1:
                drop = parts[-1]
        elif (not pickup or not drop) and "->" in req_route:
            parts = [p.strip() for p in req_route.split("->") if p.strip()]
            if not pickup and parts:
                pickup = parts[0]
            if not drop and len(parts) > 1:
                drop = parts[-1]

        veh_route = str(req_dict.get("vehicle_route", "")).strip()
        veh_cur = str(req_dict.get("truck_current_location", "")).strip()
        veh_dest = str(req_dict.get("truck_destination", "")).strip()
        if (not veh_cur or not veh_dest) and "→" in veh_route:
            parts = [p.strip() for p in veh_route.split("→") if p.strip()]
            if not veh_cur and parts:
                veh_cur = parts[0]
            if not veh_dest and len(parts) > 1:
                veh_dest = parts[-1]

        corridor_text = f"{veh_route} {veh_cur} {veh_dest}".lower()
        pickup_low = pickup.lower()
        drop_low = drop.lower()

        pickup_ok = bool(pickup_low) and (pickup_low in corridor_text)
        pickup_dist = None
        if not pickup_ok and pickup and veh_cur:
            pickup_dist = distance_between_hubs(pickup, veh_cur, hub_map)
            if pickup_dist is not None and pickup_dist <= 50.0:
                pickup_ok = True

        drop_ok = bool(drop_low) and (drop_low in corridor_text)
        drop_dist = None
        if not drop_ok and drop and veh_dest:
            drop_dist = distance_between_hubs(drop, veh_dest, hub_map)
            if drop_dist is not None and drop_dist <= 50.0:
                drop_ok = True

        if not pickup and not drop:
            place_match = req_route.lower() in corridor_text or corridor_text in req_route.lower()
            place_detail = (
                f"Route matches truck corridor ({veh_route})"
                if place_match
                else f"Review route ({req_route}) vs truck ({veh_route})"
            )
        else:
            place_match = pickup_ok and drop_ok
            if place_match:
                if pickup_dist and pickup_dist > 0:
                    place_detail = f"Place matched: {pickup}→{drop} along {veh_route} (~{pickup_dist:g} km pickup offset)"
                else:
                    place_detail = f"Exact corridor match: {pickup} → {drop} aligns with {veh_route}"
            else:
                place_detail = f"Location check needed: requested {pickup or '?'} → {drop or '?'} vs truck {veh_route}"

        # Timing comparison against truck departure_time
        req_timing = str(req_dict.get("requested_timing", "")).strip()
        truck_dep = str(req_dict.get("departure_time", "")).strip()
        req_low = req_timing.lower()
        dep_low = truck_dep.lower()
        if not req_low or "flex" in req_low or not dep_low:
            timing_match = True
            timing_detail = (
                f"Flexible timing aligns with truck departure ({truck_dep or 'Scheduled'})"
            )
        else:
            day_match = (
                ("today" in req_low and "today" in dep_low)
                or ("tomorrow" in req_low and "tomorrow" in dep_low)
                or (req_low[:10] == dep_low[:10] and len(req_low) >= 10)
                or ("today" not in req_low and "tomorrow" not in req_low)
            )
            req_hours = re.findall(r"(\d{1,2}):(\d{2})", req_low)
            dep_hours = re.findall(r"(\d{1,2}):(\d{2})", dep_low)
            hour_ok = True
            if req_hours and dep_hours:
                rm = int(req_hours[0][0]) * 60 + int(req_hours[0][1])
                dm = int(dep_hours[0][0]) * 60 + int(dep_hours[0][1])
                hour_ok = abs(rm - dm) <= 240
            timing_match = day_match and hour_ok
            timing_detail = (
                f"Timing matched: {req_timing} fits truck departure ({truck_dep})"
                if timing_match
                else f"Timing differs: requested {req_timing} vs truck departure {truck_dep}"
            )

        # Space / cargo capacity check
        req_w = float(req_dict.get("cargo_weight_tonnes") or 0)
        avail_w = float(req_dict.get("live_available_capacity_tonnes") or 0)
        space_match = avail_w >= req_w and req_w > 0
        space_detail = (
            f"Space sufficient: {req_w:g}t cargo fits in {avail_w:g}t free"
            if space_match
            else f"Insufficient space: {req_w:g}t requested vs {avail_w:g}t free"
        )

        all_matched = bool(place_match and timing_match and space_match)
        return {
            "placeMatch": bool(place_match),
            "placeDetail": place_detail,
            "timingMatch": bool(timing_match),
            "timingDetail": timing_detail,
            "spaceMatch": bool(space_match),
            "spaceDetail": space_detail,
            "allMatched": all_matched,
            "matchLabel": "All Conditions Matched" if all_matched else "Partial Match — Review Conditions",
        }

    def _serialize_space_request(
        self,
        row: sqlite3.Row,
        viewer_role: str,
        conn: Optional[sqlite3.Connection] = None,
        hub_map: Optional[dict[str, tuple[float, float]]] = None,
    ) -> dict[str, Any]:
        item = _row_to_dict(row)
        is_accepted = item["status"] == "Accepted"
        # Share private contact details strictly after acceptance (or for admin)
        if viewer_role == "business" and not is_accepted:
            item["transporter_contact_name"] = ""
            item["transporter_contact_email"] = ""
        if viewer_role == "operator" and not is_accepted:
            item["business_contact_email"] = ""
        item["agreed_estimated_charge"] = int(
            round(float(item["cargo_weight_tonnes"]) * float(item.get("rate_per_ton") or 0))
        )
        if conn is not None:
            item["conditions"] = self._evaluate_space_conditions(conn, item, hub_map=hub_map)
        return item

    def _get_loadloop_space_overview(
        self, conn: sqlite3.Connection, user: sqlite3.Row
    ) -> None:
        role = user["role"]
        truck_rows = conn.execute(
            """
            SELECT t.id, t.user_id AS transporter_user_id, t.company_name, t.truck_code,
                   t.vehicle_type, t.total_capacity_tonnes, t.occupied_tonnes,
                   t.available_capacity_tonnes, t.current_location, t.route, t.destination,
                   t.rate_per_ton, t.departure_time, t.status, t.created_at,
                   u.business_name AS transporter_account_business
            FROM transport_company_trucks t
            JOIN users u ON u.id = t.user_id
            ORDER BY t.available_capacity_tonnes DESC, t.id DESC
            """
        ).fetchall()
        transporters = [_row_to_dict(r) for r in truck_rows]
        my_vehicles = [t for t in transporters if t["transporter_user_id"] == user["id"]] if role == "operator" else transporters

        base_select = """
            SELECT r.*, t.available_capacity_tonnes AS live_available_capacity_tonnes,
                   t.total_capacity_tonnes AS vehicle_total_capacity_tonnes,
                   t.occupied_tonnes AS vehicle_occupied_tonnes,
                   t.current_location AS truck_current_location,
                   t.destination AS truck_destination,
                   t.rate_per_ton, t.departure_time, t.status AS vehicle_status
            FROM loadloop_space_requests r
            JOIN transport_company_trucks t ON t.id = r.truck_id
        """
        if role == "admin":
            req_rows = conn.execute(base_select + " ORDER BY r.id DESC").fetchall()
        elif role == "operator":
            req_rows = conn.execute(
                base_select + " WHERE r.transporter_user_id = ? ORDER BY r.id DESC",
                (user["id"],),
            ).fetchall()
        else:
            req_rows = conn.execute(
                base_select + " WHERE r.business_user_id = ? ORDER BY r.id DESC",
                (user["id"],),
            ).fetchall()

        hub_map = load_hub_map(conn)
        requests = [
            self._serialize_space_request(r, role, conn=conn, hub_map=hub_map)
            for r in req_rows
        ]
        pending_notifications = [
            r for r in requests
            if r["status"] == "Pending"
            and (role == "admin" or r["transporter_user_id"] == user["id"])
        ]
        unseen = [
            r for r in pending_notifications
            if int(r.get("notification_seen") or 0) == 0
        ]
        confirmed = [r for r in requests if r["status"] == "Accepted"]
        pending_count = sum(
            1 for r in requests
            if r["status"] == "Pending"
            and (role == "admin" or r["transporter_user_id"] == user["id"] or r["business_user_id"] == user["id"])
        )

        self._send_json(
            HTTPStatus.OK,
            {
                "role": role,
                "transporters": transporters,
                "myVehicles": my_vehicles,
                "requests": requests,
                "unseenNotifications": unseen,
                "pendingNotifications": pending_notifications,
                "confirmedConnections": confirmed,
                "pendingCount": pending_count,
            },
        )

    def _get_loadloop_space_notifications(
        self, conn: sqlite3.Connection, user: sqlite3.Row
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_json(HTTPStatus.OK, {"pendingCount": 0, "unseenNotifications": []})
            return

        base_select = """
            SELECT r.*, t.available_capacity_tonnes AS live_available_capacity_tonnes,
                   t.total_capacity_tonnes AS vehicle_total_capacity_tonnes,
                   t.occupied_tonnes AS vehicle_occupied_tonnes,
                   t.current_location AS truck_current_location,
                   t.destination AS truck_destination,
                   t.rate_per_ton, t.departure_time, t.status AS vehicle_status
            FROM loadloop_space_requests r
            JOIN transport_company_trucks t ON t.id = r.truck_id
            WHERE r.status = 'Pending'
        """
        if user["role"] == "operator":
            rows = conn.execute(
                base_select + " AND r.transporter_user_id = ? ORDER BY r.id DESC",
                (user["id"],),
            ).fetchall()
        else:
            rows = conn.execute(base_select + " ORDER BY r.id DESC").fetchall()

        hub_map = load_hub_map(conn)
        serialized = [
            self._serialize_space_request(r, user["role"], conn=conn, hub_map=hub_map)
            for r in rows
        ]
        unseen = [r for r in serialized if int(r.get("notification_seen") or 0) == 0]
        self._send_json(
            HTTPStatus.OK,
            {
                "pendingCount": len(serialized),
                "pendingNotifications": serialized,
                "unseenNotifications": unseen,
            },
        )

    def _post_loadloop_space_vehicle(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "Only Transporter accounts can publish fleet vehicles.",
            )
            return
        self._post_collab_truck(conn, user, body)

    def _post_loadloop_space_request(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("business", "admin"):
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "Switch to a Business Login account to request cargo space from a transporter.",
            )
            return

        try:
            truck_id = int(body.get("truck_id", 0))
            weight = float(body.get("cargo_weight_tonnes", 0))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Valid vehicle selection and cargo weight are required.")
            return

        pickup_place = str(body.get("pickup_place", "")).strip()
        drop_place = str(body.get("drop_place", "")).strip()
        requested_route = str(body.get("requested_route", "")).strip()
        if not requested_route and (pickup_place or drop_place):
            requested_route = f"{pickup_place} → {drop_place}".strip(" →")
        elif requested_route and (not pickup_place or not drop_place):
            sep = "→" if "→" in requested_route else ("->" if "->" in requested_route else None)
            if sep:
                parts = [p.strip() for p in requested_route.split(sep) if p.strip()]
                if not pickup_place and parts:
                    pickup_place = parts[0]
                if not drop_place and len(parts) > 1:
                    drop_place = parts[-1]
        requested_timing = str(body.get("requested_timing", "")).strip()
        cargo_type = str(body.get("cargo_type", "")).strip()
        cargo_notes = str(body.get("cargo_notes", "")).strip()

        if truck_id <= 0 or len(requested_route) < 3 or not cargo_type or weight <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Vehicle, requested route, cargo type, and positive cargo weight are required.",
            )
            return

        truck = conn.execute(
            """
            SELECT t.*, u.name AS transporter_contact_name,
                   u.email AS transporter_contact_email,
                   u.business_name AS transporter_business_name
            FROM transport_company_trucks t
            JOIN users u ON u.id = t.user_id
            WHERE t.id = ?
            """,
            (truck_id,),
        ).fetchone()
        if not truck:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Selected transporter vehicle not found.")
            return

        if truck["user_id"] == user["id"]:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "You cannot request available cargo space on your own vehicle.",
            )
            return

        if float(truck["available_capacity_tonnes"]) <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "This vehicle currently has no remaining available capacity.",
            )
            return

        if weight > float(truck["available_capacity_tonnes"]):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                f"Requested {weight:g}t exceeds vehicle's available capacity ({truck['available_capacity_tonnes']:g}t).",
            )
            return

        dup_pending = conn.execute(
            """
            SELECT id FROM loadloop_space_requests
            WHERE business_user_id = ? AND truck_id = ? AND status = 'Pending'
            """,
            (user["id"], truck_id),
        ).fetchone()
        if dup_pending:
            self._send_error_json(
                HTTPStatus.CONFLICT,
                "A pending space request already exists for this vehicle. Wait for transporter confirmation.",
            )
            return

        dup_accepted = conn.execute(
            """
            SELECT id FROM loadloop_space_requests
            WHERE business_user_id = ? AND truck_id = ? AND status = 'Accepted'
              AND LOWER(requested_route) = LOWER(?) AND LOWER(cargo_type) = LOWER(?)
              AND ABS(cargo_weight_tonnes - ?) < 0.01
            """,
            (user["id"], truck_id, requested_route, cargo_type, weight),
        ).fetchone()
        if dup_accepted:
            self._send_error_json(
                HTTPStatus.CONFLICT,
                "An identical space connection has already been accepted for this vehicle and cargo.",
            )
            return

        now = utc_now_iso()
        if not requested_timing:
            requested_timing = str(truck["departure_time"] or "Flexible").strip()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO loadloop_space_requests (
                    business_user_id, transporter_user_id, truck_id,
                    business_name, business_contact_name, business_contact_email,
                    transporter_company, transporter_contact_name, transporter_contact_email,
                    vehicle_code, vehicle_type, vehicle_route,
                    pickup_place, drop_place, requested_route, requested_timing,
                    cargo_type, cargo_weight_tonnes, cargo_notes,
                    status, capacity_confirmed, notification_seen, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', 0, 0, ?)
                """,
                (
                    user["id"],
                    truck["user_id"],
                    truck_id,
                    user["business_name"],
                    user["name"],
                    user["email"],
                    truck["company_name"] or truck["transporter_business_name"],
                    truck["transporter_contact_name"],
                    truck["transporter_contact_email"],
                    truck["truck_code"],
                    truck["vehicle_type"],
                    truck["route"],
                    pickup_place or truck["current_location"],
                    drop_place or truck["destination"],
                    requested_route,
                    requested_timing,
                    cargo_type,
                    round(weight, 2),
                    cargo_notes,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT r.*, t.available_capacity_tonnes AS live_available_capacity_tonnes,
                       t.total_capacity_tonnes AS vehicle_total_capacity_tonnes,
                       t.occupied_tonnes AS vehicle_occupied_tonnes,
                       t.current_location AS truck_current_location,
                       t.destination AS truck_destination,
                       t.rate_per_ton, t.departure_time, t.status AS vehicle_status
                FROM loadloop_space_requests r
                JOIN transport_company_trucks t ON t.id = r.truck_id
                WHERE r.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()

        self._send_json(
            HTTPStatus.CREATED,
            {"request": self._serialize_space_request(row, user["role"], conn=conn)},
        )

    def _post_loadloop_space_respond(
        self, conn: sqlite3.Connection, user: sqlite3.Row, req_id: int, body: dict[str, Any]
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "Only the assigned Transporter account can accept or reject space requests.",
            )
            return

        raw_decision = str(body.get("decision", "")).strip().lower()
        if raw_decision in {"accept", "accepted"}:
            decision = "Accepted"
        elif raw_decision in {"reject", "rejected"}:
            decision = "Rejected"
        else:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "decision must be Accepted or Rejected.")
            return

        capacity_confirmed = bool(body.get("capacity_confirmed"))
        note = str(body.get("transporter_response_note", "")).strip()
        confirmed_cap_raw = body.get("confirmed_available_tonnes")
        confirmed_cap: Optional[float] = None
        if confirmed_cap_raw is not None and str(confirmed_cap_raw).strip() != "":
            try:
                confirmed_cap = float(confirmed_cap_raw)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid confirmed available tonnage.")
                return

        now = utc_now_iso()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE;")
            req = conn.execute(
                "SELECT * FROM loadloop_space_requests WHERE id = ?", (req_id,)
            ).fetchone()
            if not req:
                conn.execute("ROLLBACK;")
                self._send_error_json(HTTPStatus.NOT_FOUND, "Space request not found.")
                return

            if user["role"] != "admin" and req["transporter_user_id"] != user["id"]:
                conn.execute("ROLLBACK;")
                self._send_error_json(
                    HTTPStatus.FORBIDDEN,
                    "Not authorized to respond to another transporter's request.",
                )
                return

            if req["status"] != "Pending":
                conn.execute("ROLLBACK;")
                self._send_error_json(
                    HTTPStatus.CONFLICT,
                    f"This request has already been {req['status'].lower()}.",
                )
                return

            truck = conn.execute(
                "SELECT * FROM transport_company_trucks WHERE id = ?",
                (req["truck_id"],),
            ).fetchone()
            if not truck:
                conn.execute("ROLLBACK;")
                self._send_error_json(HTTPStatus.NOT_FOUND, "Linked vehicle record no longer exists.")
                return

            if decision == "Accepted":
                if not capacity_confirmed:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Please confirm that your vehicle has sufficient available capacity before accepting.",
                    )
                    return

                weight_req = float(req["cargo_weight_tonnes"])
                avail = float(truck["available_capacity_tonnes"])
                if avail < weight_req:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.CONFLICT,
                        f"Insufficient remaining vehicle capacity ({avail:g}t left vs {weight_req:g}t requested).",
                    )
                    return

                if confirmed_cap is not None and confirmed_cap < weight_req:
                    conn.execute("ROLLBACK;")
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        f"Confirmed available capacity ({confirmed_cap:g}t) is below requested {weight_req:g}t.",
                    )
                    return

                new_occupied = round(float(truck["occupied_tonnes"]) + weight_req, 2)
                new_avail = round(max(0.0, avail - weight_req), 2)
                new_truck_status = "Full" if new_avail <= 0.05 else "Space Available"
                final_confirmed_cap = round(confirmed_cap if confirmed_cap is not None else avail, 2)

                conn.execute(
                    """
                    UPDATE transport_company_trucks
                    SET occupied_tonnes = ?, available_capacity_tonnes = ?, status = ?
                    WHERE id = ?
                    """,
                    (new_occupied, new_avail, new_truck_status, truck["id"]),
                )
                conn.execute(
                    """
                    UPDATE loadloop_space_requests
                    SET status = 'Accepted', capacity_confirmed = 1,
                        confirmed_available_tonnes = ?, transporter_response_note = ?,
                        notification_seen = 1, responded_at = ?
                    WHERE id = ?
                    """,
                    (final_confirmed_cap, note, now, req_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE loadloop_space_requests
                    SET status = 'Rejected', capacity_confirmed = 0,
                        transporter_response_note = ?, notification_seen = 1,
                        responded_at = ?
                    WHERE id = ?
                    """,
                    (note, now, req_id),
                )

            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.isolation_level = ""

        updated_req = conn.execute(
            """
            SELECT r.*, t.available_capacity_tonnes AS live_available_capacity_tonnes,
                   t.total_capacity_tonnes AS vehicle_total_capacity_tonnes,
                   t.occupied_tonnes AS vehicle_occupied_tonnes,
                   t.current_location AS truck_current_location,
                   t.destination AS truck_destination,
                   t.rate_per_ton, t.departure_time, t.status AS vehicle_status
            FROM loadloop_space_requests r
            JOIN transport_company_trucks t ON t.id = r.truck_id
            WHERE r.id = ?
            """,
            (req_id,),
        ).fetchone()
        updated_truck = conn.execute(
            "SELECT * FROM transport_company_trucks WHERE id = ?",
            (updated_req["truck_id"],),
        ).fetchone()
        self._send_json(
            HTTPStatus.OK,
            {
                "request": self._serialize_space_request(updated_req, user["role"], conn=conn),
                "truck": _row_to_dict(updated_truck),
            },
        )

    def _post_loadloop_space_seen(
        self, conn: sqlite3.Connection, user: sqlite3.Row, req_id: int
    ) -> None:
        if user["role"] not in ("operator", "admin"):
            self._send_json(HTTPStatus.OK, {"updated": False})
            return
        req = conn.execute(
            "SELECT id, transporter_user_id FROM loadloop_space_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        if not req:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Request not found.")
            return
        if user["role"] != "admin" and req["transporter_user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute(
                "UPDATE loadloop_space_requests SET notification_seen = 1 WHERE id = ?",
                (req_id,),
            )
        self._send_json(HTTPStatus.OK, {"updated": True, "id": req_id})

    # ---------- DELETE Handlers ----------

    def _handle_api_delete(self, conn: sqlite3.Connection, path: str) -> None:
        user = self._require_auth(conn)
        if not user:
            return

        if path.startswith("/api/cargo/"):
            raw_id = path[len("/api/cargo/"):]
            try:
                cargo_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid cargo id.")
                return

            cargo = conn.execute("SELECT * FROM cargo_requests WHERE id = ?", (cargo_id,)).fetchone()
            if not cargo:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Cargo request not found.")
                return
            if user["role"] != "admin" and cargo["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to delete this cargo.")
                return

            with conn:
                conn.execute("DELETE FROM cargo_requests WHERE id = ?", (cargo_id,))
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": cargo_id})
            return

        if path.startswith("/api/providers/"):
            if not self._require_admin(user):
                return
            raw_id = path[len("/api/providers/"):]
            try:
                provider_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid provider id.")
                return

            provider = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
            if not provider:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Provider not found.")
                return

            with conn:
                conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": provider_id})
            return

        if path.startswith("/api/connect/documents/"):
            raw_id = path[len("/api/connect/documents/"):]
            try:
                doc_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid document id.")
                return
            doc = conn.execute("SELECT id, user_id FROM connect_documents WHERE id = ?", (doc_id,)).fetchone()
            if not doc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Document not found.")
                return
            if user["role"] != "admin" and doc["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to delete this document.")
                return
            with conn:
                conn.execute("DELETE FROM connect_documents WHERE id = ?", (doc_id,))
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": doc_id})
            return

        if path.startswith("/api/routes/history/"):
            raw_id = path[len("/api/routes/history/"):]
            try:
                plan_id = int(raw_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid route plan id.")
                return

            plan_row = conn.execute(
                "SELECT id, user_id FROM route_plans WHERE id = ?", (plan_id,)
            ).fetchone()
            if not plan_row:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Route plan not found.")
                return
            if user["role"] != "admin" and plan_row["user_id"] != user["id"]:
                self._send_error_json(
                    HTTPStatus.FORBIDDEN, "Not authorized to delete this route plan."
                )
                return

            with conn:
                conn.execute("DELETE FROM route_plans WHERE id = ?", (plan_id,))
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": plan_id})
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _emit_connect_notification(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        category: str,
        title: str,
        message: str,
        link_tab: str = "analytics",
    ) -> None:
        conn.execute(
            """
            INSERT INTO connect_notifications (user_id, category, title, message, link_tab, is_read, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (user_id, category, title, message, link_tab, utc_now_iso()),
        )

    def _post_register_partner(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        name = str(body.get("name", "")).strip()
        category = str(body.get("category", "")).strip()
        location = str(body.get("location", "")).strip()
        service = str(body.get("service", "")).strip()
        price = str(body.get("price", "Request quote")).strip() or "Request quote"
        gst_number = str(body.get("gst_number", "")).strip().upper()
        iec_licence = str(body.get("iec_licence", "")).strip().upper()
        ports = str(body.get("ports", "")).strip()
        lanes = str(body.get("lanes", "")).strip()
        capacity_note = str(body.get("capacity_note", "")).strip()
        availability_status = str(body.get("availability_status", "Available")).strip() or "Available"

        if len(name) < 2 or not category or not location or not service:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Company name, category, location, and service capabilities are required.",
            )
            return

        if gst_number and not GST_RE.match(gst_number):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Invalid GST number format (expected 15-character GSTIN like 27AAACM3025E1Z1).",
            )
            return

        if user["role"] == "admin" and gst_number and iec_licence:
            verification_status = "Verified"
            badge_level = "Verified"
        elif gst_number:
            verification_status = "Pending Review"
            badge_level = "Basic KYC"
        else:
            verification_status = "Unverified"
            badge_level = "Unverified"

        now = utc_now_iso()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO providers (
                    name, category, location, service, price, business_subtype,
                    source_name, verification_status, verification_notes,
                    gst_number, iec_licence, ports, lanes, badge_level,
                    availability_status, capacity_note, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'Self Registered', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    category,
                    location,
                    service,
                    price,
                    category,
                    verification_status,
                    f"Partner KYC stage: {badge_level}",
                    gst_number,
                    iec_licence,
                    ports,
                    lanes,
                    badge_level,
                    availability_status,
                    capacity_note,
                    user["id"],
                    now,
                ),
            )
            partner_id = cur.lastrowid
            self._emit_connect_notification(
                conn,
                user["id"],
                "Partner Onboarding",
                f"Partner Registered ({badge_level})",
                f"{name} ({category}) added to CONNECT with GST/KYC badge: {badge_level}.",
                "directory",
            )
            row = conn.execute("SELECT * FROM providers WHERE id = ?", (partner_id,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"provider": _row_to_dict(row)})

    def _get_rate_cards(self, conn: sqlite3.Connection, query: dict[str, list[str]]) -> None:
        raw_partner_id = (query.get("partner_id", [""])[0] or "").strip()
        sql = """
            SELECT rc.*, p.name AS partner_name, p.category AS partner_category, p.badge_level
            FROM rate_cards rc
            JOIN providers p ON p.id = rc.partner_id
        """
        params: list[Any] = []
        if raw_partner_id:
            try:
                pid = int(raw_partner_id)
            except ValueError:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid partner_id.")
                return
            sql += " WHERE rc.partner_id = ?"
            params.append(pid)
        sql += " ORDER BY rc.id DESC"
        rows = conn.execute(sql, params).fetchall()
        self._send_json(HTTPStatus.OK, {"rateCards": [_row_to_dict(r) for r in rows]})

    def _post_rate_card(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        try:
            partner_id = int(body.get("partner_id", 0))
            amount = int(body.get("amount", -1))
            transit_days = int(body.get("transit_days", 2))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid numeric fields for rate card.")
            return

        lane_from = str(body.get("lane_from", "")).strip()
        lane_to = str(body.get("lane_to", "")).strip()
        unit = str(body.get("unit", "per trip")).strip() or "per trip"
        valid_till = str(body.get("valid_till", "2027-03-31")).strip() or "2027-03-31"

        if partner_id <= 0 or not lane_from or not lane_to or amount <= 0 or transit_days <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Partner, lane_from, lane_to, positive amount, and transit_days are required.",
            )
            return

        partner = conn.execute("SELECT id, created_by FROM providers WHERE id = ?", (partner_id,)).fetchone()
        if not partner:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Partner not found.")
            return
        if user["role"] not in {"admin", "operator"} and partner["created_by"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to manage rate cards for this partner.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO rate_cards (partner_id, lane_from, lane_to, amount, unit, transit_days, valid_till, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (partner_id, lane_from, lane_to, amount, unit, transit_days, valid_till, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM rate_cards WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"rateCard": _row_to_dict(row)})

    def _get_connection_messages(
        self, conn: sqlite3.Connection, user: sqlite3.Row, conn_id: int
    ) -> None:
        connection = conn.execute("SELECT * FROM connect_connections WHERE id = ?", (conn_id,)).fetchone()
        if not connection:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Connection not found.")
            return
        if user["role"] != "admin" and connection["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to view messages on this connection.")
            return

        rows = conn.execute(
            "SELECT * FROM connect_messages WHERE connection_id = ? ORDER BY id ASC",
            (conn_id,),
        ).fetchall()
        self._send_json(HTTPStatus.OK, {"connectionId": conn_id, "messages": [_row_to_dict(r) for r in rows]})

    def _post_connection_message(
        self, conn: sqlite3.Connection, user: sqlite3.Row, conn_id: int, body: dict[str, Any]
    ) -> None:
        connection = conn.execute(
            """
            SELECT c.*, p.name AS provider_name
            FROM connect_connections c
            JOIN providers p ON p.id = c.provider_id
            WHERE c.id = ?
            """,
            (conn_id,),
        ).fetchone()
        if not connection:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Connection not found.")
            return
        if user["role"] != "admin" and connection["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to post messages on this connection.")
            return

        msg_body = str(body.get("body", "")).strip()
        if not msg_body:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Message text cannot be empty.")
            return
        sender_role = str(body.get("sender_role", "Business Owner" if user["role"] != "admin" else "Super Admin")).strip()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_messages (connection_id, sender_id, sender_name, sender_role, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (conn_id, user["id"], user["name"], sender_role, msg_body, utc_now_iso()),
            )
            self._emit_connect_notification(
                conn,
                connection["user_id"],
                "Direct Message",
                f"New message with {connection['provider_name']}",
                msg_body[:110],
                "connections",
            )
            row = conn.execute("SELECT * FROM connect_messages WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"message": _row_to_dict(row)})

    def _build_project_payload(self, conn: sqlite3.Connection, proj: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(proj)
        milestones = conn.execute(
            "SELECT * FROM project_milestones WHERE project_id = ? ORDER BY id ASC",
            (proj["id"],),
        ).fetchall()
        expenses = conn.execute(
            "SELECT * FROM project_expenses WHERE project_id = ? ORDER BY id DESC",
            (proj["id"],),
        ).fetchall()
        d["milestones"] = [_row_to_dict(m) for m in milestones]
        d["expenses"] = [_row_to_dict(e) for e in expenses]
        d["total_expenses"] = sum(int(e["amount_inr"]) for e in expenses)
        d["completed_milestones"] = sum(1 for m in milestones if m["status"] == "Completed")
        return d

    def _get_connect_projects(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            projects = conn.execute("SELECT * FROM connect_projects ORDER BY id DESC").fetchall()
        else:
            projects = conn.execute(
                "SELECT * FROM connect_projects WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(
            HTTPStatus.OK,
            {"projects": [self._build_project_payload(conn, p) for p in projects]},
        )

    def _post_connect_project(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        title = str(body.get("title", "")).strip()
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        cargo_type = str(body.get("cargo_type", "")).strip()
        deadline = str(body.get("deadline", "")).strip() or "2026-12-30"
        description = str(body.get("description", "")).strip()
        try:
            budget_inr = int(body.get("budget_inr", 0))
        except (TypeError, ValueError):
            budget_inr = -1

        if len(title) < 3 or not origin or not destination or not cargo_type or budget_inr < 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Project title, origin, destination, cargo type, and non-negative budget are required.",
            )
            return

        now = utc_now_iso()
        proj_code = f"PRJ-{datetime.now(timezone.utc).year}-{secrets.randbelow(900) + 100}"
        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_projects (
                    user_id, project_code, title, description, origin, destination,
                    cargo_type, budget_inr, deadline, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'In Progress', ?)
                """,
                (user["id"], proj_code, title, description, origin, destination, cargo_type, budget_inr, deadline, now),
            )
            proj_id = cur.lastrowid
            default_milestones = body.get("milestones") or [
                {"title": f"Origin Pickup at {origin}", "assigned_role": "Transporter", "due_date": deadline},
                {"title": "Export / Inter-state Documentation & Customs", "assigned_role": "Customs Broker", "due_date": deadline},
                {"title": f"Final Delivery at {destination}", "assigned_role": "Freight Forwarder", "due_date": deadline},
            ]
            for ms in default_milestones:
                ms_title = str(ms.get("title", "")).strip()
                if not ms_title:
                    continue
                conn.execute(
                    """
                    INSERT INTO project_milestones (
                        project_id, title, partner_id, partner_name, assigned_role,
                        due_date, status, notes, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'Pending', '', ?)
                    """,
                    (
                        proj_id,
                        ms_title,
                        ms.get("partner_id"),
                        str(ms.get("partner_name", "To Assign")).strip(),
                        str(ms.get("assigned_role", "Transporter")).strip(),
                        str(ms.get("due_date", deadline)).strip(),
                        now,
                    ),
                )
            self._emit_connect_notification(
                conn,
                user["id"],
                "Project Created",
                f"Project {proj_code} Launched",
                f"{title} ({origin} → {destination}) initialized with milestones.",
                "projects",
            )
            proj_row = conn.execute("SELECT * FROM connect_projects WHERE id = ?", (proj_id,)).fetchone()
            payload = self._build_project_payload(conn, proj_row)

        self._send_json(HTTPStatus.CREATED, {"project": payload})

    def _post_project_milestone(
        self, conn: sqlite3.Connection, user: sqlite3.Row, proj_id: int, body: dict[str, Any]
    ) -> None:
        proj = conn.execute("SELECT * FROM connect_projects WHERE id = ?", (proj_id,)).fetchone()
        if not proj:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Project not found.")
            return
        if user["role"] != "admin" and proj["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to modify this project.")
            return

        title = str(body.get("title", "")).strip()
        assigned_role = str(body.get("assigned_role", "Transporter")).strip() or "Transporter"
        due_date = str(body.get("due_date", proj["deadline"])).strip()
        notes = str(body.get("notes", "")).strip()
        raw_partner_id = body.get("partner_id")
        partner_id: Optional[int] = None
        partner_name = str(body.get("partner_name", "")).strip()
        if raw_partner_id:
            try:
                partner_id = int(raw_partner_id)
                prow = conn.execute("SELECT name FROM providers WHERE id = ?", (partner_id,)).fetchone()
                if prow:
                    partner_name = prow["name"]
            except (TypeError, ValueError):
                partner_id = None

        if not title:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Milestone title is required.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO project_milestones (
                    project_id, title, partner_id, partner_name, assigned_role,
                    due_date, status, notes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?)
                """,
                (proj_id, title, partner_id, partner_name or "Unassigned", assigned_role, due_date, notes, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM project_milestones WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"milestone": _row_to_dict(row)})

    def _patch_project_milestone(
        self, conn: sqlite3.Connection, user: sqlite3.Row, milestone_id: int, body: dict[str, Any]
    ) -> None:
        ms = conn.execute(
            """
            SELECT m.*, p.user_id AS project_owner_id, p.title AS project_title
            FROM project_milestones m
            JOIN connect_projects p ON p.id = m.project_id
            WHERE m.id = ?
            """,
            (milestone_id,),
        ).fetchone()
        if not ms:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Milestone not found.")
            return
        if user["role"] != "admin" and ms["project_owner_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this milestone.")
            return

        status = str(body.get("status", ms["status"])).strip()
        if status not in ALLOWED_MILESTONE_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid milestone status.")
            return
        notes = str(body.get("notes", ms["notes"])).strip()
        due_date = str(body.get("due_date", ms["due_date"])).strip()

        with conn:
            conn.execute(
                "UPDATE project_milestones SET status = ?, notes = ?, due_date = ?, updated_at = ? WHERE id = ?",
                (status, notes, due_date, utc_now_iso(), milestone_id),
            )
            all_ms = conn.execute(
                "SELECT status FROM project_milestones WHERE project_id = ?",
                (ms["project_id"],),
            ).fetchall()
            if all_ms and all(m["status"] == "Completed" for m in all_ms):
                conn.execute("UPDATE connect_projects SET status = 'Completed' WHERE id = ?", (ms["project_id"],))
            elif any(m["status"] == "Delayed" for m in all_ms):
                conn.execute("UPDATE connect_projects SET status = 'Delayed' WHERE id = ?", (ms["project_id"],))
            else:
                conn.execute("UPDATE connect_projects SET status = 'In Progress' WHERE id = ?", (ms["project_id"],))

            if status in {"Delayed", "Completed"}:
                self._emit_connect_notification(
                    conn,
                    ms["project_owner_id"],
                    "Project Milestone",
                    f"Milestone {status}: {ms['title']}",
                    f"{ms['project_title']} milestone marked as {status}.",
                    "projects",
                )
            updated = conn.execute("SELECT * FROM project_milestones WHERE id = ?", (milestone_id,)).fetchone()

        self._send_json(HTTPStatus.OK, {"milestone": _row_to_dict(updated)})

    def _post_project_expense(
        self, conn: sqlite3.Connection, user: sqlite3.Row, proj_id: int, body: dict[str, Any]
    ) -> None:
        proj = conn.execute("SELECT * FROM connect_projects WHERE id = ?", (proj_id,)).fetchone()
        if not proj:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Project not found.")
            return
        if user["role"] != "admin" and proj["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to record expenses for this project.")
            return

        category = str(body.get("category", "Logistics Fee")).strip() or "Logistics Fee"
        description = str(body.get("description", "")).strip()
        partner_name = str(body.get("partner_name", "")).strip()
        try:
            amount_inr = int(body.get("amount_inr", 0))
        except (TypeError, ValueError):
            amount_inr = 0

        if not description or amount_inr <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Description and positive expense amount are required.")
            return

        with conn:
            cur = conn.execute(
                """
                INSERT INTO project_expenses (project_id, category, description, amount_inr, partner_name, recorded_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (proj_id, category, description, amount_inr, partner_name, user["id"], utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM project_expenses WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"expense": _row_to_dict(row)})

    def _build_rfq_payload(self, conn: sqlite3.Connection, rfq: sqlite3.Row) -> dict[str, Any]:
        d = _row_to_dict(rfq)
        quotes = conn.execute(
            "SELECT * FROM connect_rfq_quotes WHERE rfq_id = ? ORDER BY quoted_amount ASC, transit_days ASC",
            (rfq["id"],),
        ).fetchall()
        q_list = [_row_to_dict(q) for q in quotes]
        d["quotes"] = q_list
        d["lowest_quote_id"] = min(q_list, key=lambda q: q["quoted_amount"])["id"] if q_list else None
        d["fastest_quote_id"] = min(q_list, key=lambda q: (q["transit_days"], q["quoted_amount"]))["id"] if q_list else None
        if rfq["erp_order_id"]:
            erp = conn.execute("SELECT order_no, landed_cost FROM erp_orders WHERE id = ?", (rfq["erp_order_id"],)).fetchone()
            d["erp_order_no"] = erp["order_no"] if erp else None
            d["erp_landed_cost"] = erp["landed_cost"] if erp else None
        else:
            d["erp_order_no"] = None
            d["erp_landed_cost"] = None
        return d

    def _get_connect_rfqs(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rfqs = conn.execute("SELECT * FROM connect_rfqs ORDER BY id DESC").fetchall()
        else:
            rfqs = conn.execute(
                "SELECT * FROM connect_rfqs WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"rfqs": [self._build_rfq_payload(conn, r) for r in rfqs]})

    def _post_connect_rfq(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        erp_order_id = body.get("erp_order_id")
        project_id = body.get("project_id")
        if erp_order_id:
            try:
                erp_order_id = int(erp_order_id)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid erp_order_id.")
                return
            erp_row = conn.execute("SELECT * FROM erp_orders WHERE id = ?", (erp_order_id,)).fetchone()
            if not erp_row:
                self._send_error_json(HTTPStatus.NOT_FOUND, "ERP order not found.")
                return
            if user["role"] != "admin" and erp_row["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this ERP order.")
                return
            title = str(body.get("title") or f"ERP {erp_row['order_no']}: {erp_row['material_type']}").strip()
            origin = str(body.get("origin") or erp_row["pickup_address"]).strip()
            destination = str(body.get("destination") or erp_row["drop_address"]).strip()
            cargo_type = str(body.get("cargo_type") or erp_row["material_type"]).strip()
            weight_tonnes = float(body.get("weight_tonnes") or erp_row["weight_tonnes"])
        else:
            erp_order_id = None
            title = str(body.get("title", "")).strip()
            origin = str(body.get("origin", "")).strip()
            destination = str(body.get("destination", "")).strip()
            cargo_type = str(body.get("cargo_type", "")).strip()
            try:
                weight_tonnes = float(body.get("weight_tonnes", 1.0))
            except (TypeError, ValueError):
                weight_tonnes = 0.0

        target_date = str(body.get("target_date", "2026-12-22")).strip() or "2026-12-22"
        notes = str(body.get("notes", "")).strip()
        if not title or not origin or not destination or not cargo_type or weight_tonnes <= 0:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "RFQ title, origin, destination, cargo type, and positive weight are required.",
            )
            return

        pid_val: Optional[int] = None
        if project_id:
            try:
                pid_val = int(project_id)
            except (TypeError, ValueError):
                pid_val = None

        provider_ids = body.get("provider_ids") or []
        auto_seed_quotes = bool(body.get("auto_invite", True))
        now = utc_now_iso()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_rfqs (
                    user_id, project_id, erp_order_id, title, origin, destination,
                    cargo_type, weight_tonnes, target_date, notes, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?)
                """,
                (user["id"], pid_val, erp_order_id, title, origin, destination, cargo_type, weight_tonnes, target_date, notes, now),
            )
            rfq_id = cur.lastrowid
            if erp_order_id:
                conn.execute("UPDATE erp_orders SET rfq_id = ? WHERE id = ?", (rfq_id, erp_order_id))

            invited_rows = []
            if isinstance(provider_ids, list) and provider_ids:
                clean_ids = [int(x) for x in provider_ids if str(x).isdigit()]
                if clean_ids:
                    placeholders = ",".join("?" for _ in clean_ids)
                    invited_rows = conn.execute(
                        f"SELECT id, name, category, listed_rate_numeric FROM providers WHERE id IN ({placeholders})",
                        clean_ids,
                    ).fetchall()
            if not invited_rows and auto_seed_quotes:
                invited_rows = conn.execute(
                    "SELECT id, name, category, listed_rate_numeric FROM providers WHERE category IN ('Transporter', 'Freight Forwarder', 'Shipping Line') ORDER BY id ASC LIMIT 3"
                ).fetchall()

            for idx, prov in enumerate(invited_rows):
                base_est = int(prov["listed_rate_numeric"] or (11500 + int(weight_tonnes * 1800)))
                if base_est < 3500:
                    base_est = int(10500 + weight_tonnes * 1650)
                quoted_amt = max(4500, int(base_est + (idx * 1750) - (900 if idx == 1 else 0)))
                transit_days = 1 + (idx % 3)
                conn.execute(
                    """
                    INSERT INTO connect_rfq_quotes (
                        rfq_id, provider_id, provider_name, provider_category,
                        quoted_amount, transit_days, rate_breakdown, notes, status, responded_by, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Submitted', ?, ?)
                    """,
                    (
                        rfq_id,
                        prov["id"],
                        prov["name"],
                        prov["category"],
                        quoted_amt,
                        transit_days,
                        f"Base freight + lane handling for {origin} → {destination}",
                        "Competitive partner rate card estimate",
                        user["id"],
                        now,
                    ),
                )

            self._emit_connect_notification(
                conn,
                user["id"],
                "Multi-RFQ",
                f"Multi-RFQ Sent ({len(invited_rows)} Partners)",
                f"{title} sent for side-by-side comparison.",
                "quotes",
            )
            rfq_row = conn.execute("SELECT * FROM connect_rfqs WHERE id = ?", (rfq_id,)).fetchone()
            payload = self._build_rfq_payload(conn, rfq_row)

        self._send_json(HTTPStatus.CREATED, {"rfq": payload})

    def _post_rfq_quote(
        self, conn: sqlite3.Connection, user: sqlite3.Row, rfq_id: int, body: dict[str, Any]
    ) -> None:
        rfq = conn.execute("SELECT * FROM connect_rfqs WHERE id = ?", (rfq_id,)).fetchone()
        if not rfq:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Multi-RFQ not found.")
            return
        if rfq["status"] == "Booked":
            self._send_error_json(HTTPStatus.BAD_REQUEST, "RFQ is already booked.")
            return
        if user["role"] not in {"admin", "operator"} and rfq["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to submit quote on this RFQ.")
            return

        try:
            provider_id = int(body.get("provider_id", 0))
            quoted_amount = int(body.get("quoted_amount", 0))
            transit_days = int(body.get("transit_days", 2))
        except (TypeError, ValueError):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid numeric fields for quote.")
            return

        prov = conn.execute("SELECT id, name, category FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not prov or quoted_amount <= 0 or transit_days <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Valid provider, positive quoted amount, and transit days required.")
            return

        breakdown = str(body.get("rate_breakdown", "")).strip() or "All-inclusive corridor quote"
        notes = str(body.get("notes", "")).strip()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO connect_rfq_quotes (
                    rfq_id, provider_id, provider_name, provider_category,
                    quoted_amount, transit_days, rate_breakdown, notes, status, responded_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Submitted', ?, ?)
                """,
                (rfq_id, prov["id"], prov["name"], prov["category"], quoted_amount, transit_days, breakdown, notes, user["id"], utc_now_iso()),
            )
            self._emit_connect_notification(
                conn,
                rfq["user_id"],
                "Quote Received",
                f"Quote ₹{quoted_amount:,} from {prov['name']}",
                f"Received {transit_days}-day quote for {rfq['title']}.",
                "quotes",
            )
            q_row = conn.execute("SELECT * FROM connect_rfq_quotes WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"quote": _row_to_dict(q_row)})

    def _post_accept_rfq_quote(
        self, conn: sqlite3.Connection, user: sqlite3.Row, quote_id: int
    ) -> None:
        quote = conn.execute("SELECT * FROM connect_rfq_quotes WHERE id = ?", (quote_id,)).fetchone()
        if not quote:
            self._send_error_json(HTTPStatus.NOT_FOUND, "RFQ quote not found.")
            return
        rfq = conn.execute("SELECT * FROM connect_rfqs WHERE id = ?", (quote["rfq_id"],)).fetchone()
        if not rfq:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Parent RFQ not found.")
            return
        if user["role"] != "admin" and rfq["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to accept this quote.")
            return
        if rfq["status"] == "Booked" and rfq["shipment_id"]:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "A quote has already been accepted for this RFQ.")
            return

        now = utc_now_iso()
        route_str = f"{rfq['origin']} → {rfq['destination']}"
        medium = "Sea" if quote["provider_category"] == "Shipping Line" else "Road"
        dist_km = 185.0
        rate_per_km = round(float(quote["quoted_amount"]) / dist_km, 2)

        with conn:
            conn.execute("UPDATE connect_rfq_quotes SET status = 'Declined' WHERE rfq_id = ? AND id != ?", (rfq["id"], quote_id))
            conn.execute("UPDATE connect_rfq_quotes SET status = 'Accepted' WHERE id = ?", (quote_id,))

            ship_cur = conn.execute(
                """
                INSERT INTO shipments (
                    user_id, route, status, partner_name, goods_type, medium,
                    distance_km, rate_per_km, total_charge, pickup_location,
                    drop_location, weight_tonnes, created_at
                )
                VALUES (?, ?, 'Confirmed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rfq["user_id"],
                    route_str,
                    quote["provider_name"],
                    rfq["cargo_type"],
                    medium,
                    dist_km,
                    rate_per_km,
                    quote["quoted_amount"],
                    rfq["origin"],
                    rfq["destination"],
                    rfq["weight_tonnes"],
                    now,
                ),
            )
            shipment_id = ship_cur.lastrowid

            conn.execute(
                """
                INSERT INTO shipment_tracking_events (
                    shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
                )
                VALUES (?, ?, ?, 'Booked', ?, 'CONNECT Multi-RFQ Booking', ?)
                """,
                (
                    shipment_id,
                    rfq["user_id"],
                    rfq["origin"],
                    f"Auto-booked from CONNECT RFQ quote by {quote['provider_name']} (₹{quote['quoted_amount']:,})",
                    now,
                ),
            )
            create_default_telemetry_row(conn, shipment_id, rfq["user_id"], route_str, rfq["cargo_type"], medium, dist_km)

            conn.execute(
                "UPDATE connect_rfqs SET status = 'Booked', accepted_quote_id = ?, shipment_id = ? WHERE id = ?",
                (quote_id, shipment_id, rfq["id"]),
            )

            updated_erp = None
            if rfq["erp_order_id"]:
                conn.execute(
                    """
                    UPDATE erp_orders
                    SET landed_cost = ?, shipment_id = ?, order_status = 'Booked via CONNECT'
                    WHERE id = ?
                    """,
                    (quote["quoted_amount"], shipment_id, rfq["erp_order_id"]),
                )
                updated_erp = _row_to_dict(
                    conn.execute("SELECT * FROM erp_orders WHERE id = ?", (rfq["erp_order_id"],)).fetchone()
                )

            self._emit_connect_notification(
                conn,
                rfq["user_id"],
                "Booking Confirmed",
                f"Shipment #{shipment_id} Confirmed",
                f"Accepted ₹{quote['quoted_amount']:,} quote from {quote['provider_name']}; tracking initialized.",
                "tracking",
            )
            rfq_row = conn.execute("SELECT * FROM connect_rfqs WHERE id = ?", (rfq["id"],)).fetchone()
            ship_row = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()

        self._send_json(
            HTTPStatus.OK,
            {
                "rfq": self._build_rfq_payload(conn, rfq_row),
                "shipment": _row_to_dict(ship_row),
                "erpOrder": updated_erp,
            },
        )

    def _post_notification_read(
        self, conn: sqlite3.Connection, user: sqlite3.Row, notif_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM connect_notifications WHERE id = ?", (notif_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Notification not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute("UPDATE connect_notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        self._send_json(HTTPStatus.OK, {"read": True, "id": notif_id})

    def _get_connect_analytics(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        uid = user["id"]

        if is_admin:
            active_connections = conn.execute(
                "SELECT COUNT(*) FROM connect_connections WHERE status IN ('Pending', 'Connected')"
            ).fetchone()[0]
            ongoing_projects = conn.execute(
                "SELECT COUNT(*) FROM connect_projects WHERE status != 'Completed'"
            ).fetchone()[0]
            total_projects = conn.execute("SELECT COUNT(*) FROM connect_projects").fetchone()[0]
            proj_expenses = conn.execute("SELECT COALESCE(SUM(amount_inr), 0) FROM project_expenses").fetchone()[0]
            pending_customs = conn.execute(
                "SELECT COUNT(*) FROM project_milestones WHERE assigned_role = 'Customs Broker' AND status != 'Completed'"
            ).fetchone()[0]
            shipments = conn.execute("SELECT id, status, total_charge FROM shipments").fetchall()
            notifications = conn.execute(
                "SELECT * FROM connect_notifications ORDER BY id DESC LIMIT 12"
            ).fetchall()
            erp_orders = conn.execute("SELECT * FROM erp_orders ORDER BY id DESC LIMIT 12").fetchall()
        else:
            active_connections = conn.execute(
                "SELECT COUNT(*) FROM connect_connections WHERE user_id = ? AND status IN ('Pending', 'Connected')",
                (uid,),
            ).fetchone()[0]
            ongoing_projects = conn.execute(
                "SELECT COUNT(*) FROM connect_projects WHERE user_id = ? AND status != 'Completed'",
                (uid,),
            ).fetchone()[0]
            total_projects = conn.execute(
                "SELECT COUNT(*) FROM connect_projects WHERE user_id = ?",
                (uid,),
            ).fetchone()[0]
            proj_expenses = conn.execute(
                """
                SELECT COALESCE(SUM(e.amount_inr), 0)
                FROM project_expenses e
                JOIN connect_projects p ON p.id = e.project_id
                WHERE p.user_id = ?
                """,
                (uid,),
            ).fetchone()[0]
            pending_customs = conn.execute(
                """
                SELECT COUNT(*)
                FROM project_milestones m
                JOIN connect_projects p ON p.id = m.project_id
                WHERE p.user_id = ? AND m.assigned_role = 'Customs Broker' AND m.status != 'Completed'
                """,
                (uid,),
            ).fetchone()[0]
            shipments = conn.execute(
                "SELECT id, status, total_charge FROM shipments WHERE user_id = ?",
                (uid,),
            ).fetchall()
            notifications = conn.execute(
                "SELECT * FROM connect_notifications WHERE user_id = ? ORDER BY id DESC LIMIT 12",
                (uid,),
            ).fetchall()
            erp_orders = conn.execute(
                "SELECT * FROM erp_orders WHERE user_id = ? ORDER BY id DESC LIMIT 12",
                (uid,),
            ).fetchall()

        ongoing_shipments = sum(1 for s in shipments if s["status"] not in {"Delivered", "Cancelled"})
        delivered_shipments = sum(1 for s in shipments if s["status"] == "Delivered")
        shipment_spend = sum(int(s["total_charge"] or 0) for s in shipments)

        available_transporters = conn.execute(
            "SELECT COUNT(*) FROM providers WHERE category = 'Transporter' AND availability_status != 'Unavailable'"
        ).fetchone()[0]
        available_warehouses = conn.execute(
            "SELECT COUNT(*) FROM providers WHERE category = 'Warehouse' AND availability_status != 'Unavailable'"
        ).fetchone()[0]
        shipping_lines_count = conn.execute(
            "SELECT COUNT(*) FROM providers WHERE category = 'Shipping Line'"
        ).fetchone()[0]

        on_time_rate = 94.2 if delivered_shipments else 92.5
        top_partners = conn.execute(
            """
            SELECT id, name, category, location, badge_level, external_rating, capacity_note
            FROM providers
            WHERE category != 'Electrical Business' AND verification_status = 'Verified'
            ORDER BY COALESCE(external_rating, 4.2) DESC, id ASC
            LIMIT 5
            """
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "kpis": {
                    "active_connections": active_connections,
                    "ongoing_projects": ongoing_projects,
                    "total_projects": total_projects,
                    "ongoing_shipments": ongoing_shipments,
                    "delivered_shipments": delivered_shipments,
                    "available_transporters": available_transporters,
                    "available_warehouses": available_warehouses,
                    "shipping_lines": shipping_lines_count,
                    "pending_customs": pending_customs,
                    "total_logistics_expenses": int(proj_expenses) + int(shipment_spend),
                    "project_expenses": int(proj_expenses),
                    "shipment_spend": int(shipment_spend),
                },
                "performance": {
                    "on_time_delivery_pct": on_time_rate,
                    "cost_vs_quote_variance_pct": -3.8,
                    "avg_partner_response_hrs": 1.6,
                    "top_partners": [_row_to_dict(p) for p in top_partners],
                },
                "notifications": [_row_to_dict(n) for n in notifications],
                "unread_notifications": sum(1 for n in notifications if not n["is_read"]),
                "erp_orders": [_row_to_dict(o) for o in erp_orders],
                "role_matrix": CONNECT_ROLE_MATRIX,
            },
        )

    @staticmethod
    def _decode_complaint_attachment(raw_b64: str) -> tuple[str, Optional[int]]:
        """Validate and normalize an optional base64 attachment payload."""
        cleaned = str(raw_b64 or "").strip()
        if not cleaned:
            return "", 0
        if "," in cleaned and cleaned.startswith("data:"):
            cleaned = cleaned.split(",", 1)[1]
        try:
            decoded = base64.b64decode(cleaned, validate=True)
        except Exception:
            return "", None
        if len(decoded) > MAX_DOC_UPLOAD_BYTES:
            return "", -1
        return cleaned, len(decoded)

    def _get_complaints(
        self, conn: sqlite3.Connection, user: sqlite3.Row, query: dict[str, list[str]]
    ) -> None:
        search = (query.get("search", [""])[0] or "").strip().lower()
        category = (query.get("category", ["all"])[0] or "all").strip()
        status_f = (query.get("status", ["all"])[0] or "all").strip()
        priority_f = (query.get("priority", ["all"])[0] or "all").strip()
        date_f = (query.get("date", [""])[0] or "").strip()

        is_admin = user["role"] == "admin"
        if is_admin:
            all_rows = conn.execute("SELECT * FROM complaints ORDER BY id DESC").fetchall()
            ship_rows = conn.execute("SELECT id, route, status FROM shipments ORDER BY id DESC").fetchall()
        else:
            all_rows = conn.execute(
                "SELECT * FROM complaints WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
            ship_rows = conn.execute(
                "SELECT id, route, status FROM shipments WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        all_dicts = [_row_to_dict(r) for r in all_rows]
        stats = {
            "total": len(all_dicts),
            "pending": sum(1 for c in all_dicts if c["status"] in {"Submitted", "Under Review", "Awaiting Response"}),
            "in_progress": sum(1 for c in all_dicts if c["status"] == "In Progress"),
            "resolved": sum(1 for c in all_dicts if c["status"] == "Resolved"),
        }

        filtered = all_dicts
        if category and category != "all":
            filtered = [c for c in filtered if c["category"] == category]
        if status_f and status_f != "all":
            filtered = [c for c in filtered if c["status"] == status_f]
        if priority_f and priority_f != "all":
            filtered = [c for c in filtered if c["priority"] == priority_f]
        if date_f:
            filtered = [c for c in filtered if str(c["created_at"]).startswith(date_f)]
        if search:
            filtered = [
                c
                for c in filtered
                if search in (c.get("complaint_code") or "").lower()
                or search in (c.get("shipment_ref") or "").lower()
                or search in str(c.get("shipment_id") or "").lower()
                or search in (c.get("title") or "").lower()
                or search in (c.get("against_name") or "").lower()
            ]

        self._send_json(
            HTTPStatus.OK,
            {
                "complaints": filtered,
                "stats": stats,
                "shipments": [_row_to_dict(s) for s in ship_rows],
            },
        )

    def _build_complaint_detail(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        c_dict = _row_to_dict(row)
        evidence = conn.execute(
            """
            SELECT id, complaint_id, uploaded_by_id, uploaded_by_name, doc_label,
                   file_name, mime_type, file_size, created_at
            FROM complaint_evidence
            WHERE complaint_id = ?
            ORDER BY id DESC
            """,
            (row["id"],),
        ).fetchall()
        timeline = conn.execute(
            "SELECT * FROM complaint_messages WHERE complaint_id = ? ORDER BY id ASC",
            (row["id"],),
        ).fetchall()
        shipment = None
        if row["shipment_id"] is not None:
            s_row = conn.execute("SELECT id, route, status, goods_type, partner_name FROM shipments WHERE id = ?", (row["shipment_id"],)).fetchone()
            shipment = _row_to_dict(s_row) if s_row else None
        return {
            "complaint": c_dict,
            "evidence": [_row_to_dict(e) for e in evidence],
            "timeline": [_row_to_dict(t) for t in timeline],
            "shipment": shipment,
        }

    def _get_complaint_detail(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to inspect this complaint.")
            return
        self._send_json(HTTPStatus.OK, self._build_complaint_detail(conn, row))

    def _download_complaint_evidence(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int, ev_id: int
    ) -> None:
        comp = conn.execute("SELECT id, user_id FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not comp:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return
        if user["role"] != "admin" and comp["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to download evidence.")
            return
        ev = conn.execute(
            "SELECT * FROM complaint_evidence WHERE id = ? AND complaint_id = ?",
            (ev_id, complaint_id),
        ).fetchone()
        if not ev or not ev["content_base64"]:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Evidence file not found.")
            return
        try:
            raw_bytes = base64.b64decode(ev["content_base64"])
        except ValueError:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Evidence payload is corrupted.")
            return
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", ev["file_name"] or f"evidence_{ev_id}.bin")
        mime = ev["mime_type"] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw_bytes)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw_bytes)

    def _post_complaint(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        category = str(body.get("category", "")).strip()
        against_party = str(body.get("against_party", "")).strip()
        against_name = str(body.get("against_name", "")).strip()
        title = str(body.get("title", "")).strip()
        description = str(body.get("description", "")).strip()
        priority = str(body.get("priority", "Medium")).strip() or "Medium"
        raw_ship_id = body.get("shipment_id")
        shipment_ref = str(body.get("shipment_ref", "")).strip()

        if category not in ALLOWED_COMPLAINT_CATEGORIES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint category.")
            return
        if against_party not in ALLOWED_COMPLAINT_AGAINST:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid party selection for Against Whom.")
            return
        if priority not in ALLOWED_COMPLAINT_PRIORITIES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid priority level.")
            return
        if len(title) < 3 or len(description) < 5:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Complaint title (min 3 chars) and detailed description (min 5 chars) are required.",
            )
            return

        verified_ship_id: Optional[int] = None
        if raw_ship_id is not None and str(raw_ship_id).strip() != "":
            try:
                sid = int(raw_ship_id)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment_id.")
                return
            s_row = conn.execute("SELECT id, user_id, route FROM shipments WHERE id = ?", (sid,)).fetchone()
            if not s_row:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Linked shipment not found.")
                return
            if user["role"] != "admin" and s_row["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for linked shipment.")
                return
            verified_ship_id = sid
            if not shipment_ref:
                shipment_ref = f"SHP-{sid} ({s_row['route']})"
        elif not shipment_ref:
            shipment_ref = "General / Unlinked"

        file_name = str(body.get("file_name", "")).strip()
        mime_type = str(body.get("mime_type", "")).strip()
        raw_b64 = str(body.get("content_base64", "")).strip()
        clean_b64, file_size = self._decode_complaint_attachment(raw_b64)
        if file_size is None:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid base64 attachment encoding.")
            return
        if file_size == -1:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Attachment exceeds 1.5 MB limit.")
            return

        now = utc_now_iso()
        year = datetime.now(timezone.utc).year
        with conn:
            seq = conn.execute("SELECT COALESCE(MAX(id), 0) + 1001 FROM complaints").fetchone()[0]
            complaint_code = f"CMP-{year}-{seq}"
            while conn.execute("SELECT 1 FROM complaints WHERE complaint_code = ?", (complaint_code,)).fetchone():
                seq += 1
                complaint_code = f"CMP-{year}-{seq}"

            cur = conn.execute(
                """
                INSERT INTO complaints (
                    complaint_code, user_id, raised_by_name, raised_by_role, category,
                    shipment_id, shipment_ref, against_party, against_name, assigned_to,
                    title, description, priority, status, is_escalated, escalation_reason,
                    resolution_summary, created_at, updated_at, resolved_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Dispute Resolution Desk', ?, ?, ?, 'Submitted', 0, '', '', ?, ?, NULL)
                """,
                (
                    complaint_code,
                    user["id"],
                    user["name"],
                    user["role"].title(),
                    category,
                    verified_ship_id,
                    shipment_ref,
                    against_party,
                    against_name,
                    title,
                    description,
                    priority,
                    now,
                    now,
                ),
            )
            cid = cur.lastrowid
            conn.execute(
                """
                INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                VALUES (?, ?, ?, ?, 'Status Update', ?, ?)
                """,
                (
                    cid,
                    user["id"],
                    user["name"],
                    user["role"].title(),
                    f"Complaint {complaint_code} raised ({category}, Priority: {priority}) against {against_party}.",
                    now,
                ),
            )
            if file_name and clean_b64:
                conn.execute(
                    """
                    INSERT INTO complaint_evidence (
                        complaint_id, uploaded_by_id, uploaded_by_name, doc_label,
                        file_name, mime_type, file_size, content_base64, created_at
                    )
                    VALUES (?, ?, ?, 'Initial Evidence / Invoice', ?, ?, ?, ?, ?)
                    """,
                    (cid, user["id"], user["name"], file_name, mime_type, file_size, clean_b64, now),
                )
                conn.execute(
                    """
                    INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                    VALUES (?, ?, ?, ?, 'Evidence', ?, ?)
                    """,
                    (cid, user["id"], user["name"], user["role"].title(), f"Uploaded supporting file: {file_name}", now),
                )
            row = conn.execute("SELECT * FROM complaints WHERE id = ?", (cid,)).fetchone()
            detail = self._build_complaint_detail(conn, row)

        self._send_json(HTTPStatus.CREATED, detail)

    def _post_complaint_message(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int, body: dict[str, Any]
    ) -> None:
        comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not comp:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return
        if user["role"] != "admin" and comp["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to post on this complaint.")
            return

        msg_body = str(body.get("body", "")).strip()
        if not msg_body:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Message text is required.")
            return
        sender_role = str(body.get("sender_role", user["role"].title())).strip() or user["role"].title()
        now = utc_now_iso()

        with conn:
            conn.execute(
                """
                INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                VALUES (?, ?, ?, ?, 'Message', ?, ?)
                """,
                (complaint_id, user["id"], user["name"], sender_role, msg_body, now),
            )
            conn.execute("UPDATE complaints SET updated_at = ? WHERE id = ?", (now, complaint_id))
            row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
            detail = self._build_complaint_detail(conn, row)

        self._send_json(HTTPStatus.CREATED, detail)

    def _post_complaint_evidence(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int, body: dict[str, Any]
    ) -> None:
        comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not comp:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return
        if user["role"] != "admin" and comp["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to upload evidence.")
            return

        doc_label = str(body.get("doc_label", "Additional Evidence")).strip() or "Additional Evidence"
        file_name = str(body.get("file_name", "")).strip()
        mime_type = str(body.get("mime_type", "")).strip()
        clean_b64, file_size = self._decode_complaint_attachment(str(body.get("content_base64", "")))

        if not file_name or not clean_b64 or file_size is None or file_size <= 0:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "A valid file attachment (under 1.5 MB) is required.")
            return

        now = utc_now_iso()
        with conn:
            conn.execute(
                """
                INSERT INTO complaint_evidence (
                    complaint_id, uploaded_by_id, uploaded_by_name, doc_label,
                    file_name, mime_type, file_size, content_base64, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (complaint_id, user["id"], user["name"], doc_label, file_name, mime_type, file_size, clean_b64, now),
            )
            conn.execute(
                """
                INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                VALUES (?, ?, ?, ?, 'Evidence', ?, ?)
                """,
                (complaint_id, user["id"], user["name"], user["role"].title(), f"Added evidence ({doc_label}): {file_name}", now),
            )
            conn.execute("UPDATE complaints SET updated_at = ? WHERE id = ?", (now, complaint_id))
            row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
            detail = self._build_complaint_detail(conn, row)

        self._send_json(HTTPStatus.CREATED, detail)

    def _post_complaint_escalate(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int, body: dict[str, Any]
    ) -> None:
        comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not comp:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return
        if user["role"] != "admin" and comp["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to escalate this complaint.")
            return
        if comp["status"] in {"Resolved", "Rejected"}:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Closed complaints cannot be escalated.")
            return

        reason = str(body.get("reason", "")).strip() or "Unresolved beyond SLA; escalated to Senior Dispute Review."
        now = utc_now_iso()
        new_status = "Under Review" if comp["status"] == "Submitted" else comp["status"]

        with conn:
            conn.execute(
                """
                UPDATE complaints
                SET is_escalated = 1, escalation_reason = ?, priority = 'High',
                    assigned_to = 'Senior Escalation Panel', status = ?, updated_at = ?
                WHERE id = ?
                """,
                (reason, new_status, now, complaint_id),
            )
            conn.execute(
                """
                INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                VALUES (?, ?, ?, ?, 'Escalation', ?, ?)
                """,
                (complaint_id, user["id"], user["name"], user["role"].title(), f"ESCALATED: {reason}", now),
            )
            row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
            detail = self._build_complaint_detail(conn, row)

        self._send_json(HTTPStatus.OK, detail)

    def _detect_coco_conflict(
        self,
        conn: sqlite3.Connection,
        exclude_task_id: Optional[int],
        partner_id: Optional[int],
        warehouse_slot: str,
        pickup_time: str,
        delivery_time: str,
    ) -> tuple[int, str]:
        if pickup_time and delivery_time and pickup_time >= delivery_time:
            return 1, "Delivery schedule must be after pickup time."

        existing = conn.execute(
            """
            SELECT id, task_code, partner_id, warehouse_slot, pickup_time, delivery_time, status
            FROM coco_coordination_tasks
            WHERE status NOT IN ('Completed', 'Handed Over')
            """
        ).fetchall()
        for t in existing:
            if exclude_task_id is not None and t["id"] == exclude_task_id:
                continue
            overlap = (
                bool(pickup_time and delivery_time and t["pickup_time"] and t["delivery_time"])
                and pickup_time < t["delivery_time"]
                and t["pickup_time"] < delivery_time
            )
            if not overlap:
                continue
            if warehouse_slot and t["warehouse_slot"] and warehouse_slot.strip().lower() == t["warehouse_slot"].strip().lower():
                return 1, f"Warehouse slot '{warehouse_slot}' overlaps with {t['task_code']}."
            if partner_id is not None and t["partner_id"] == partner_id:
                return 1, f"Assigned partner already scheduled on overlapping task {t['task_code']}."
        return 0, ""

    def _get_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, query: dict[str, list[str]]
    ) -> None:
        status_f = (query.get("status", ["all"])[0] or "all").strip()
        conflicts_only = (query.get("conflicts_only", ["0"])[0] or "0").strip().lower() in {"1", "true"}
        is_admin = user["role"] == "admin"

        if is_admin:
            rows = conn.execute("SELECT * FROM coco_coordination_tasks ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM coco_coordination_tasks WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        all_tasks = [_row_to_dict(r) for r in rows]
        filtered = all_tasks
        if status_f and status_f != "all":
            filtered = [t for t in filtered if t["status"] == status_f]
        if conflicts_only:
            filtered = [t for t in filtered if t["conflict_flag"]]

        warehouses = conn.execute(
            "SELECT id, name, location, availability_status, capacity_note FROM providers WHERE category = 'Warehouse' ORDER BY id ASC LIMIT 8"
        ).fetchall()
        transporters = conn.execute(
            "SELECT id, name, location, availability_status, capacity_note, lanes FROM providers WHERE category IN ('Transporter', 'Freight Forwarder') ORDER BY id ASC LIMIT 12"
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "tasks": filtered,
                "conflicts_count": sum(1 for t in all_tasks if t["conflict_flag"] and t["status"] != "Completed"),
                "pending_approvals_count": sum(1 for t in all_tasks if t["approval_status"] == "Pending"),
                "warehouses": [_row_to_dict(w) for w in warehouses],
                "transporters": [_row_to_dict(t) for t in transporters],
            },
        )

    def _post_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        title = str(body.get("title", "")).strip()
        task_type = str(body.get("task_type", "Pickup Schedule")).strip() or "Pickup Schedule"
        assigned_to = str(body.get("assigned_to", "")).strip() or user["name"]
        location = str(body.get("location", "")).strip()
        warehouse_name = str(body.get("warehouse_name", "")).strip()
        warehouse_slot = str(body.get("warehouse_slot", "")).strip()
        transporter_schedule = str(body.get("transporter_schedule", "")).strip()
        pickup_time = str(body.get("pickup_time", "")).strip()
        delivery_time = str(body.get("delivery_time", "")).strip()
        handover_notes = str(body.get("handover_notes", "")).strip()

        if len(title) < 3 or not location or not pickup_time or not delivery_time:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Task title, location, pickup_time, and delivery_time are required.",
            )
            return

        partner_id: Optional[int] = None
        partner_name = str(body.get("partner_name", "")).strip()
        if body.get("partner_id"):
            try:
                partner_id = int(body["partner_id"])
                prow = conn.execute("SELECT id, name FROM providers WHERE id = ?", (partner_id,)).fetchone()
                if prow:
                    partner_name = prow["name"]
            except (TypeError, ValueError):
                partner_id = None

        connection_id: Optional[int] = None
        if body.get("connection_id"):
            try:
                connection_id = int(body["connection_id"])
            except (TypeError, ValueError):
                connection_id = None

        shipment_id: Optional[int] = None
        if body.get("shipment_id"):
            try:
                shipment_id = int(body["shipment_id"])
            except (TypeError, ValueError):
                shipment_id = None

        conflict_flag, conflict_reason = self._detect_coco_conflict(
            conn, None, partner_id, warehouse_slot, pickup_time, delivery_time
        )
        now = utc_now_iso()
        year = datetime.now(timezone.utc).year

        with conn:
            seq = conn.execute("SELECT COALESCE(MAX(id), 0) + 101 FROM coco_coordination_tasks").fetchone()[0]
            task_code = f"COCO-{year}-{seq}"
            while conn.execute("SELECT 1 FROM coco_coordination_tasks WHERE task_code = ?", (task_code,)).fetchone():
                seq += 1
                task_code = f"COCO-{year}-{seq}"

            cur = conn.execute(
                """
                INSERT INTO coco_coordination_tasks (
                    task_code, user_id, connection_id, shipment_id, partner_id, partner_name,
                    title, task_type, assigned_to, location, warehouse_name, warehouse_slot,
                    transporter_schedule, pickup_time, delivery_time, status, handover_notes,
                    conflict_flag, conflict_reason, approval_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Scheduled', ?, ?, ?, 'Pending', ?, ?)
                """,
                (
                    task_code,
                    user["id"],
                    connection_id,
                    shipment_id,
                    partner_id,
                    partner_name or "Partner Operations",
                    title,
                    task_type,
                    assigned_to,
                    location,
                    warehouse_name,
                    warehouse_slot,
                    transporter_schedule,
                    pickup_time,
                    delivery_time,
                    handover_notes,
                    conflict_flag,
                    conflict_reason,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    user["id"],
                    "Conflict Alert" if conflict_flag else "Task Assignment",
                    f"{'Conflict Detected' if conflict_flag else 'Task Scheduled'}: {task_code}",
                    conflict_reason if conflict_flag else f"{title} assigned to {assigned_to} ({pickup_time} → {delivery_time}).",
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"task": _row_to_dict(row)})

    def _patch_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, task_id: int, body: dict[str, Any]
    ) -> None:
        task = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Coordination task not found.")
            return
        if user["role"] not in {"admin", "operator"} and task["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this coordination task.")
            return

        status = str(body.get("status", task["status"])).strip()
        if status not in ALLOWED_COCO_TASK_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid coordination task status.")
            return

        approval_status = str(body.get("approval_status", task["approval_status"])).strip()
        if approval_status not in ALLOWED_COCO_APPROVALS:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid approval status.")
            return

        pickup_time = str(body.get("pickup_time", task["pickup_time"])).strip()
        delivery_time = str(body.get("delivery_time", task["delivery_time"])).strip()
        warehouse_slot = str(body.get("warehouse_slot", task["warehouse_slot"])).strip()
        handover_notes = str(body.get("handover_notes", task["handover_notes"])).strip()
        assigned_to = str(body.get("assigned_to", task["assigned_to"])).strip() or task["assigned_to"]

        conflict_flag, conflict_reason = (
            (0, "")
            if status in {"Completed", "Handed Over"}
            else self._detect_coco_conflict(
                conn, task_id, task["partner_id"], warehouse_slot, pickup_time, delivery_time
            )
        )
        now = utc_now_iso()

        with conn:
            conn.execute(
                """
                UPDATE coco_coordination_tasks
                SET status = ?, approval_status = ?, pickup_time = ?, delivery_time = ?,
                    warehouse_slot = ?, handover_notes = ?, assigned_to = ?,
                    conflict_flag = ?, conflict_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    approval_status,
                    pickup_time,
                    delivery_time,
                    warehouse_slot,
                    handover_notes,
                    assigned_to,
                    conflict_flag,
                    conflict_reason,
                    now,
                    task_id,
                ),
            )
            notif_cat = "Handover" if status in {"Handover Pending", "Handed Over", "Completed"} else "Schedule Change"
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    task["user_id"],
                    notif_cat,
                    f"{task['task_code']} → {status} ({approval_status})",
                    handover_notes or f"Schedule updated: {pickup_time} → {delivery_time}.",
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (task_id,)).fetchone()

        self._send_json(HTTPStatus.OK, {"task": _row_to_dict(updated)})

    def _get_coco_activity(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        uid = user["id"]

        if is_admin:
            conns = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.contact_email, p.contact_phone
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                ORDER BY c.id DESC
                """
            ).fetchall()
            tasks = conn.execute("SELECT * FROM coco_coordination_tasks ORDER BY id DESC").fetchall()
            notifs = conn.execute("SELECT * FROM coco_notifications ORDER BY id DESC LIMIT 15").fetchall()
            msgs = conn.execute(
                """
                SELECT m.*, p.name AS partner_name
                FROM connect_messages m
                JOIN connect_connections c ON c.id = m.connection_id
                JOIN providers p ON p.id = c.provider_id
                ORDER BY m.id DESC LIMIT 8
                """
            ).fetchall()
        else:
            conns = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.contact_email, p.contact_phone
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                WHERE c.user_id = ?
                ORDER BY c.id DESC
                """,
                (uid,),
            ).fetchall()
            tasks = conn.execute(
                "SELECT * FROM coco_coordination_tasks WHERE user_id = ? ORDER BY id DESC",
                (uid,),
            ).fetchall()
            notifs = conn.execute(
                "SELECT * FROM coco_notifications WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (uid,),
            ).fetchall()
            msgs = conn.execute(
                """
                SELECT m.*, p.name AS partner_name
                FROM connect_messages m
                JOIN connect_connections c ON c.id = m.connection_id
                JOIN providers p ON p.id = c.provider_id
                WHERE c.user_id = ?
                ORDER BY m.id DESC LIMIT 8
                """,
                (uid,),
            ).fetchall()

        conn_list = [_row_to_dict(c) for c in conns]
        task_list = [_row_to_dict(t) for t in tasks]
        notif_list = [_row_to_dict(n) for n in notifs]
        msg_list = [_row_to_dict(m) for m in msgs]

        pending_conns = [c for c in conn_list if c["status"] == "Pending"]
        active_partners = [c for c in conn_list if c["status"] in {"Connected", "Accepted"}]
        ongoing_tasks = [t for t in task_list if t["status"] != "Completed"]
        pending_approvals = [t for t in task_list if t["approval_status"] == "Pending"]
        conflict_tasks = [t for t in task_list if t["conflict_flag"] and t["status"] != "Completed"]
        upcoming_schedules = sorted(ongoing_tasks, key=lambda t: t["pickup_time"])[:6]

        recent_activities = []
        for t in task_list[:5]:
            recent_activities.append(
                {
                    "type": t["task_type"],
                    "title": f"{t['task_code']}: {t['title']}",
                    "detail": f"{t['partner_name']} · {t['status']} ({t['approval_status']})",
                    "timestamp": t["updated_at"],
                }
            )
        for m in msg_list[:4]:
            recent_activities.append(
                {
                    "type": "Partner Message",
                    "title": f"{m['sender_name']} → {m['partner_name']}",
                    "detail": m["body"],
                    "timestamp": m["created_at"],
                }
            )
        recent_activities.sort(key=lambda a: str(a["timestamp"]), reverse=True)

        self._send_json(
            HTTPStatus.OK,
            {
                "stats": {
                    "pending_connections": len(pending_conns),
                    "active_partnerships": len(active_partners),
                    "ongoing_tasks": len(ongoing_tasks),
                    "pending_approvals": len(pending_approvals),
                    "conflicts_count": len(conflict_tasks),
                },
                "pending_connections": pending_conns,
                "active_partnerships": active_partners,
                "upcoming_schedules": upcoming_schedules,
                "pending_approvals": pending_approvals,
                "conflict_tasks": conflict_tasks,
                "recent_activities": recent_activities[:8],
                "notifications": notif_list,
                "unread_notifications": sum(1 for n in notif_list if not n["is_read"]),
            },
        )

    def _post_coco_notification_read(
        self, conn: sqlite3.Connection, user: sqlite3.Row, notif_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM coco_notifications WHERE id = ?", (notif_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Notification not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute("UPDATE coco_notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        self._send_json(HTTPStatus.OK, {"read": True, "id": notif_id})

    def _post_coco_notifications_read_all(
        self, conn: sqlite3.Connection, user: sqlite3.Row
    ) -> None:
        with conn:
            if user["role"] == "admin":
                conn.execute("UPDATE coco_notifications SET is_read = 1")
            else:
                conn.execute("UPDATE coco_notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        self._send_json(HTTPStatus.OK, {"readAll": True})

    @staticmethod
    def _pdf_escape_text(val: str) -> str:
        cleaned = str(val or "").encode("ascii", "replace").decode("ascii")
        return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _build_freight_comparison_pdf(
        self, title: str, subtitle: str, warnings: list[str], rows: list[dict[str, Any]]
    ) -> bytes:
        """Build a valid multi-page PDF 1.4 document with zero external dependencies."""
        lines: list[str] = [
            title,
            subtitle,
            "----------------------------------------------------------------------------------------------------",
        ]
        for w in warnings:
            lines.append(f"! {w[:98]}")
        if warnings:
            lines.append("----------------------------------------------------------------------------------------------------")
        lines.append(
            f"{'Provider / Carrier':<28} | {'Mode':<5} | {'Type':<12} | {'Freight USD':<18} | {'Total USD':<16} | {'Transit':<8} | {'Validity':<14}"
        )
        lines.append("-" * 112)
        for r in rows[:40]:
            tags = []
            if r.get("is_cheapest"):
                tags.append("CHEAPEST")
            if r.get("is_fastest"):
                tags.append("FASTEST")
            tag_str = f" [{'/'.join(tags)}]" if tags else ""
            prov = (r["provider_name"] + tag_str)[:28]
            t_str = f"{r['transit_days']}d" if r.get("transit_days") else "Verify"
            lines.append(
                f"{prov:<28} | {r['mode']:<5} | {r['rate_type']:<12} | {r['freight_display'][:18]:<18} | {r['total_display'][:16]:<16} | {t_str:<8} | {str(r['validity_note'])[:14]:<14}"
            )

        # Split lines into pages of 46 lines
        page_chunks = [lines[i : i + 46] for i in range(0, len(lines), 46)] or [["No rates"]]
        objects: list[bytes] = []
        # Reserve 1: Catalog, 2: Pages, 3: Font
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        page_refs = []
        next_obj_id = 4
        page_objs: list[tuple[int, bytes, int, bytes]] = []
        for idx, chunk in enumerate(page_chunks):
            page_id = next_obj_id
            content_id = next_obj_id + 1
            next_obj_id += 2
            page_refs.append(f"{page_id} 0 R")

            stream_cmds = ["BT", "/F1 8 Tf", "36 760 Td", "13 TL"]
            for li, line_txt in enumerate(chunk):
                if li == 0:
                    stream_cmds.append(f"({self._pdf_escape_text(line_txt)}) Tj")
                else:
                    stream_cmds.append(f"T* ({self._pdf_escape_text(line_txt)}) Tj")
            stream_cmds.append("ET")
            stream_bytes = "\n".join(stream_cmds).encode("ascii")
            content_obj = (
                f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream"
            )
            page_obj = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 612] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode("ascii")
            page_objs.append((page_id, page_obj, content_id, content_obj))

        pages_dict = f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(page_refs)} >>".encode("ascii")
        font_dict = b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"
        objects = [objects[0], pages_dict, font_dict]
        for _, p_obj, _, c_obj in page_objs:
            objects.extend([p_obj, c_obj])

        out = io.BytesIO()
        out.write(b"%PDF-1.4\n")
        offsets = [0]
        for idx, obj in enumerate(objects, start=1):
            offsets.append(out.tell())
            out.write(f"{idx} 0 obj\n".encode("ascii"))
            out.write(obj)
            out.write(b"\nendobj\n")
        xref_pos = out.tell()
        out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.write(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.write(f"{off:010d} 00000 n \n".encode("ascii"))
        out.write(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return out.getvalue()

    def _compute_freight_compare_payload(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> dict[str, Any]:
        orig_country = (query.get("origin_country", [""])[0] or "").strip()
        orig_city = (query.get("origin_city", [""])[0] or "").strip()
        orig_port = (query.get("origin_port", [""])[0] or "").strip()
        dest_country = (query.get("dest_country", [""])[0] or "").strip()
        dest_city = (query.get("dest_city", [""])[0] or "").strip()
        dest_port = (query.get("dest_port", [""])[0] or "").strip()
        mode = (query.get("mode", ["all"])[0] or "all").strip()
        cargo_type = (query.get("cargo_type", ["General Cargo"])[0] or "General Cargo").strip()
        container_size = (query.get("container_size", ["all"])[0] or "all").strip()
        shipping_date = (query.get("shipping_date", ["2026-12-20"])[0] or "2026-12-20").strip()
        sort_by = (query.get("sort", ["price_asc"])[0] or "price_asc").strip()
        rate_filter = (query.get("rate_filter", ["all"])[0] or "all").strip()
        include_carriers = (query.get("include_carriers", ["1"])[0] or "1").strip() in {"1", "true", "yes"}

        try:
            weight_kg = max(1.0, float(query.get("weight_kg", ["500"])[0] or 500))
        except ValueError:
            weight_kg = 500.0
        try:
            volume_cbm = max(0.5, float(query.get("volume_cbm", ["5"])[0] or 5))
        except ValueError:
            volume_cbm = 5.0

        rows = conn.execute("SELECT * FROM freight_rate_entries ORDER BY COALESCE(entry_no, 9999) ASC, id ASC").fetchall()

        def _matches_side(row_c: str, row_city: str, row_port: str, q_c: str, q_city: str, q_port: str) -> bool:
            hay = f"{row_c} {row_city} {row_port}".lower()
            for tok in (q_c, q_city, q_port):
                t = tok.lower().strip()
                if not t:
                    continue
                if t in {"dubai", "uae"} and ("dubai" in hay or "uae" in hay):
                    continue
                if t in {"uk", "united kingdom", "london"} and ("uk" in hay or "london" in hay):
                    continue
                if t in {"usa", "united states", "new york", "newark", "jfk"} and ("usa" in hay or "newark" in hay or "new york" in hay):
                    continue
                if "domestic" in hay and "india" in hay and (t == "india" or t in {"pune", "nashik", "bhiwandi", "mumbai", "delhi", "chennai", "hyderabad", "bengaluru"}):
                    continue
                if t not in hay:
                    return False
            return True

        matched: list[dict[str, Any]] = []
        for r in rows:
            if mode != "all" and r["mode"].lower() != mode.lower():
                continue
            if not _matches_side(r["origin_country"], r["origin_city"], r["origin_port"], orig_country, orig_city, orig_port):
                continue
            if not _matches_side(r["dest_country"], r["dest_city"], r["dest_port"], dest_country, dest_city, dest_port):
                continue
            if container_size != "all":
                cs_low = container_size.lower()
                row_cs = f"{r['container_size']} {r['unit']}".lower()
                if cs_low not in row_cs:
                    continue

            unit_low = r["unit"].lower()
            rmin = r["rate_min_usd"]
            rmax = r["rate_max_usd"] if r["rate_max_usd"] is not None else rmin

            mult = 1.0
            scale_note = ""
            if unit_low == "per kg" and rmin is not None:
                mult = weight_kg
                scale_note = f"Base @ {weight_kg:g} kg ({r['rate_label']}/kg)"
            elif "cbm" in unit_low and rmin is not None:
                mult = volume_cbm
                scale_note = f"Base @ {volume_cbm:g} CBM ({r['rate_label']}/CBM)"
            elif unit_low == "per km" and rmin is not None:
                est_km = 1415.0 if ("mumbai" in orig_city.lower() and "delhi" in dest_city.lower()) else 500.0
                mult = est_km
                scale_note = f"Est. {int(est_km)} km leg ({r['rate_label']})"
            elif "t-km" in unit_low and rmin is not None:
                est_tkm = max(1.0, (weight_kg / 1000.0) * 500.0)
                mult = est_tkm
                scale_note = f"Est. {est_tkm:g} t-km ({r['rate_label']})"

            if rmin is not None:
                freight_min = round(float(rmin) * mult, 2)
                freight_max = round(float(rmax) * mult, 2)
                freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"
                if unit_low in {"per kg", "per km", "lcl per cbm", "per gross t-km"}:
                    freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"

                charges_list = [r["fuel_charge_usd"], r["port_charge_usd"], r["handling_charge_usd"], r["customs_charge_usd"]]
                extra_ops = sum(float(c) for c in charges_list if c is not None)
                extra_ins_tax = sum(float(c) for c in (r["insurance_usd"], r["tax_usd"]) if c is not None)
                has_explicit_charges = any(c is not None for c in (*charges_list, r["insurance_usd"], r["tax_usd"]))

                total_min = round(freight_min + extra_ops + extra_ins_tax, 2)
                total_max = round(freight_max + extra_ops + extra_ins_tax, 2)
                total_display = (
                    f"${total_min:,.0f}"
                    if abs(total_min - total_max) < 0.01
                    else f"${total_min:,.0f}–${total_max:,.0f}"
                )
                if not has_explicit_charges:
                    total_display += " (+ extras)"

                fuel_port_display = (
                    f"Fuel ${r['fuel_charge_usd'] or 0:g} · Port ${r['port_charge_usd'] or 0:g} · Handl ${r['handling_charge_usd'] or 0:g} · Cust ${r['customs_charge_usd'] or 0:g}"
                    if any(c is not None for c in charges_list)
                    else ("Toll incl.; port/customs extra" if "Toll included" in r["surcharges_note"] else "Extra / Unconfirmed")
                )
                ins_tax_display = (
                    f"Ins ${r['insurance_usd'] or 0:g} · Tax ${r['tax_usd'] or 0:g}"
                    if (r["insurance_usd"] is not None or r["tax_usd"] is not None)
                    else "Extra / Unconfirmed"
                )
            else:
                freight_min = None
                freight_max = None
                total_min = None
                total_max = None
                freight_display = "Request Quote"
                total_display = "Request Quote"
                fuel_port_display = "Verify with carrier"
                ins_tax_display = "Verify with carrier"

            matched.append(
                {
                    "id": f"entry-{r['id']}",
                    "entry_no": r["entry_no"],
                    "mode": r["mode"],
                    "lane_label": r["lane_label"],
                    "provider_name": r["provider_name"],
                    "unit": r["unit"],
                    "container_size": r["container_size"],
                    "rate_label": r["rate_label"],
                    "rate_type": r["rate_type"],
                    "freight_min_usd": freight_min,
                    "freight_max_usd": freight_max,
                    "freight_display": freight_display,
                    "scale_note": scale_note,
                    "fuel_port_handling_customs": fuel_port_display,
                    "insurance_and_taxes": ins_tax_display,
                    "total_min_usd": total_min,
                    "total_max_usd": total_max,
                    "total_display": total_display,
                    "transit_days": r["transit_days"],
                    "validity_note": r["validity_note"],
                    "confidence_note": r["confidence_note"],
                    "surcharges_note": r["surcharges_note"],
                    "source_name": r["source_name"],
                    "source_type": r["source_type"],
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Also surface uploaded CONNECT partner rate_cards matching city names if truck/sea/all
        rc_rows = conn.execute(
            """
            SELECT rc.*, p.name AS partner_name, p.category
            FROM rate_cards rc
            JOIN providers p ON p.id = rc.partner_id
            ORDER BY rc.id DESC
            """
        ).fetchall()
        for rc in rc_rows:
            rc_mode = "Sea" if rc["category"] == "Shipping Line" else "Truck"
            if mode != "all" and mode.lower() != rc_mode.lower():
                continue
            if orig_city and orig_city.lower() not in rc["lane_from"].lower() and "domestic" not in orig_city.lower():
                continue
            if dest_city and dest_city.lower() not in rc["lane_to"].lower() and "domestic" not in dest_city.lower():
                continue
            usd_est = round(float(rc["amount"]) / USD_TO_INR_RATE, 2)
            matched.append(
                {
                    "id": f"rc-{rc['id']}",
                    "entry_no": None,
                    "mode": rc_mode,
                    "lane_label": f"{rc['lane_from']} → {rc['lane_to']}",
                    "provider_name": f"{rc['partner_name']} (Rate Card)",
                    "unit": rc["unit"],
                    "container_size": container_size if container_size != "all" else "Standard",
                    "rate_label": f"USD {usd_est:,.0f} (₹{rc['amount']:,})",
                    "rate_type": "Estimated",
                    "freight_min_usd": usd_est,
                    "freight_max_usd": usd_est,
                    "freight_display": f"${usd_est:,.0f}",
                    "scale_note": f"Converted @ ₹{USD_TO_INR_RATE}/USD ({rc['unit']})",
                    "fuel_port_handling_customs": "Verify with partner",
                    "insurance_and_taxes": "Extra / GST",
                    "total_min_usd": usd_est,
                    "total_max_usd": usd_est,
                    "total_display": f"${usd_est:,.0f} (+ extras)",
                    "transit_days": rc["transit_days"],
                    "validity_note": rc["valid_till"],
                    "confidence_note": "Partner directory rate card",
                    "surcharges_note": "Uploaded CONNECT partner rate card",
                    "source_name": "CO&CO Partner Rate Card",
                    "source_type": "Uploaded Rate Sheet",
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Include named shipping lines / cargo airlines from PDF Page 3 as honest "Request Quote" rows
        if include_carriers and mode in {"all", "Sea", "Air"}:
            target_lane = f"{orig_country or orig_city or 'Origin'} → {dest_country or dest_city or 'Destination'}"
            if mode in {"all", "Sea"}:
                for line_name in PDF_SHIPPING_LINES[:6]:
                    if any(line_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-sea-{line_name}",
                            "entry_no": None,
                            "mode": "Sea",
                            "lane_label": target_lane,
                            "provider_name": line_name,
                            "unit": container_size if container_size not in {"all", "per kg"} else "20ft / 40ft",
                            "container_size": container_size if container_size != "all" else "20ft / 40ft",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No carrier-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Carrier listed (names only; no carrier-wise tariff)",
                            "surcharges_note": "Confirm current service & war/port surcharges",
                            "source_name": "PDF Page 3 Shipping Lines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )
            if mode in {"all", "Air"}:
                for air_name in PDF_CARGO_AIRLINES[:6]:
                    if any(air_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-air-{air_name}",
                            "entry_no": None,
                            "mode": "Air",
                            "lane_label": target_lane,
                            "provider_name": air_name,
                            "unit": "per kg",
                            "container_size": "Air Cargo",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No airline-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Cargo airline listed (names only; no airline-wise tariff)",
                            "surcharges_note": "Confirm FSC, SSC & customs clearance",
                            "source_name": "PDF Page 3 Cargo Airlines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )

        # Filter by Live / Estimated / Priced Only
        if rate_filter == "priced":
            matched = [m for m in matched if m["total_min_usd"] is not None]
        elif rate_filter in {"Live", "Estimated", "Quote Needed"}:
            matched = [m for m in matched if m["rate_type"] == rate_filter]

        # Sort
        if sort_by == "price_desc":
            matched.sort(key=lambda m: (m["total_min_usd"] is None, -(m["total_min_usd"] or 0)))
        elif sort_by == "speed_asc":
            matched.sort(key=lambda m: (m["transit_days"] is None, m["transit_days"] or 9999, m["total_min_usd"] or 999999))
        else:
            matched.sort(key=lambda m: (m["total_min_usd"] is None, m["total_min_usd"] or 999999, m["transit_days"] or 9999))

        # Mark cheapest & fastest strictly among non-expired priced rows
        priced_candidates = [
            m for m in matched if m["total_min_usd"] is not None and "expired" not in (m["validity_note"] or "").lower()
        ] or [m for m in matched if m["total_min_usd"] is not None]

        cheapest_id = None
        fastest_id = None
        if priced_candidates:
            ch = min(priced_candidates, key=lambda m: m["total_min_usd"])
            ch["is_cheapest"] = True
            cheapest_id = ch["id"]
        timed_candidates = [m for m in priced_candidates if m["transit_days"] is not None]
        if timed_candidates:
            fa = min(timed_candidates, key=lambda m: (m["transit_days"], m["total_min_usd"]))
            fa["is_fastest"] = True
            fastest_id = fa["id"]

        # Corridor & compliance warnings directly from PDF
        warnings: list[str] = []
        lane_text = f"{orig_country} {orig_city} {orig_port} {dest_country} {dest_city} {dest_port}".lower()
        if ("dubai" in lane_text or "uae" in lane_text) and mode in {"all", "Sea"}:
            warnings.append(
                "DUBAI WARNING: Strait of Hormuz closure reported. China-Dubai rates spiked to USD 10,000-12,000 + surcharges; Hapag-Lloyd war risk surcharge USD 1,500/TEU. Treat low published Dubai sea rates as LOW CONFIDENCE until verified."
            )
        if mode in {"Rail", "Truck"} and orig_country and dest_country and orig_country.lower() != dest_country.lower():
            warnings.append(
                "INTERNATIONAL RAIL/TRUCK NOTICE: No ordinary through rail or truck service is priced between India and Dubai, USA, Australia, Japan, China, UK, or France. Rail/Truck tariffs apply to India domestic legs (to/from port) only."
            )
        warnings.append(
            f"Rates shown strictly from published indicative sheet (prepared 13 Dec 2026; USD 1 = Rs {USD_TO_INR_RATE}) and uploaded rate sheets. Surcharges, customs, port charges & taxes are extra unless explicitly itemized."
        )

        uploaded_count = conn.execute(
            "SELECT COUNT(*) FROM freight_rate_entries WHERE source_type = 'Uploaded Rate Sheet'"
        ).fetchone()[0]

        return {
            "rates": matched,
            "warnings": warnings,
            "cheapest_id": cheapest_id,
            "fastest_id": fastest_id,
            "usd_inr_rate": USD_TO_INR_RATE,
            "uploaded_sheets_count": uploaded_count,
            "query": {
                "origin": f"{orig_country} {orig_city} {orig_port}".strip() or "All Origins",
                "destination": f"{dest_country} {dest_city} {dest_port}".strip() or "All Destinations",
                "mode": mode,
                "cargo_type": cargo_type,
                "weight_kg": weight_kg,
                "volume_cbm": volume_cbm,
                "container_size": container_size,
                "shipping_date": shipping_date,
            },
        }

    def _get_freight_compare_rates(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        self._send_json(HTTPStatus.OK, self._compute_freight_compare_payload(conn, query))

    def _export_freight_compare_pdf(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        payload = self._compute_freight_compare_payload(conn, query)
        q = payload["query"]
        subtitle = (
            f"Lane: {q['origin']} -> {q['destination']} | Mode: {q['mode']} | "
            f"Cargo: {q['cargo_type']} ({q['weight_kg']:g} kg, {q['volume_cbm']:g} CBM) | Date: {q['shipping_date']}"
        )
        pdf_bytes = self._build_freight_comparison_pdf(
            "RELAY360 Smart Freight Rates Comparison (USD)",
            subtitle,
            payload["warnings"],
            payload["rates"],
        )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(pdf_bytes)))
        self.send_header("Content-Disposition", 'attachment; filename="relay360-freight-rate-comparison.pdf"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(pdf_bytes)

    def _post_freight_compare_rate_sheet(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        rows_input = body.get("rows")
        csv_text = str(body.get("csv_text", "")).strip()
        parsed_rows: list[dict[str, Any]] = []

        if isinstance(rows_input, list) and rows_input:
            parsed_rows = [r for r in rows_input if isinstance(r, dict)]
        elif csv_text:
            reader = csv.DictReader(io.StringIO(csv_text))
            parsed_rows = [dict(r) for r in reader]

        if not parsed_rows:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Provide non-empty rate sheet 'rows' JSON array or 'csv_text'.",
            )
            return

        now = utc_now_iso()
        inserted: list[dict[str, Any]] = []

        def _opt_float(val: Any) -> Optional[float]:
            if val is None or str(val).strip() == "":
                return None
            return float(val)

        with conn:
            for item in parsed_rows:
                mode = str(item.get("mode", "")).strip().title()
                provider_name = str(item.get("provider_name", "")).strip()
                orig_country = str(item.get("origin_country", "")).strip() or "India"
                orig_city = str(item.get("origin_city", "")).strip()
                orig_port = str(item.get("origin_port", "")).strip()
                dest_country = str(item.get("dest_country", "")).strip()
                dest_city = str(item.get("dest_city", "")).strip()
                dest_port = str(item.get("dest_port", "")).strip()
                unit = str(item.get("unit", "20ft")).strip() or "20ft"
                container_size = str(item.get("container_size", unit)).strip() or unit
                rate_type = str(item.get("rate_type", "Estimated")).strip()
                validity_note = str(item.get("validity_note", "2027-01-31")).strip() or "Verify"
                source_name = str(item.get("source_name", f"Uploaded by {user['business_name']}")).strip()

                if mode not in ALLOWED_FREIGHT_MODES or not provider_name or not dest_country:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Each row requires valid mode (Sea/Air/Rail/Truck), provider_name, and dest_country.",
                    )
                    return
                if rate_type not in ALLOWED_RATE_TYPES:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "rate_type must be Live, Estimated, or Quote Needed.",
                    )
                    return

                try:
                    rmin = _opt_float(item.get("rate_min_usd"))
                    rmax = _opt_float(item.get("rate_max_usd")) or rmin
                    fuel = _opt_float(item.get("fuel_charge_usd"))
                    port = _opt_float(item.get("port_charge_usd"))
                    handling = _opt_float(item.get("handling_charge_usd"))
                    customs = _opt_float(item.get("customs_charge_usd"))
                    insurance = _opt_float(item.get("insurance_usd"))
                    tax = _opt_float(item.get("tax_usd"))
                    tdays_raw = item.get("transit_days")
                    tdays = int(tdays_raw) if tdays_raw is not None and str(tdays_raw).strip() != "" else None
                except (TypeError, ValueError):
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Numeric rate/charge fields are invalid.")
                    return

                if rmin is None:
                    rate_type = "Quote Needed"
                    rate_label = "Quote needed"
                elif rmax is not None and abs(rmax - rmin) > 0.01:
                    rate_label = f"USD {rmin:,.2f}-{rmax:,.2f}"
                else:
                    rate_label = f"USD {rmin:,.2f}"

                lane_label = f"{orig_country} ({orig_city or 'Any'}) to {dest_country} ({dest_city or 'Any'})"
                cur = conn.execute(
                    """
                    INSERT INTO freight_rate_entries (
                        entry_no, mode, origin_country, origin_city, origin_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rate_min_usd, rate_max_usd, rate_label,
                        rate_type, fuel_charge_usd, port_charge_usd, handling_charge_usd,
                        customs_charge_usd, insurance_usd, tax_usd, surcharges_note,
                        transit_days, validity_note, confidence_note, source_name,
                        source_type, uploaded_by, created_at
                    )
                    VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Uploaded Rate Sheet', ?, ?)
                    """,
                    (
                        mode, orig_country, orig_city, orig_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rmin, rmax, rate_label,
                        rate_type, fuel, port, handling, customs, insurance, tax,
                        str(item.get("surcharges_note", "Itemized from uploaded rate sheet")).strip(),
                        tdays, validity_note,
                        str(item.get("confidence_note", "Verified uploaded provider sheet")).strip(),
                        source_name, user["id"], now,
                    ),
                )
                row = conn.execute("SELECT * FROM freight_rate_entries WHERE id = ?", (cur.lastrowid,)).fetchone()
                inserted.append(_row_to_dict(row))

        self._send_json(
            HTTPStatus.CREATED,
            {"inserted_count": len(inserted), "entries": inserted},
        )

    def _post_freight_compare_quote(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        provider_name = str(body.get("provider_name", "")).strip()
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        mode = str(body.get("mode", "Sea")).strip()
        cargo_type = str(body.get("cargo_type", "General Cargo")).strip()
        container_size = str(body.get("container_size", "")).strip()
        shipping_date = str(body.get("shipping_date", "")).strip()
        notes = str(body.get("notes", "")).strip()

        if not provider_name or not origin or not destination:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "provider_name, origin, and destination are required to request a quote.",
            )
            return

        # Match existing directory provider or fallback cleanly to an active forwarder/transporter id
        prov = conn.execute(
            "SELECT id, service FROM providers WHERE LOWER(name) LIKE ? ORDER BY id ASC LIMIT 1",
            (f"%{provider_name.split('(')[0].strip().lower()}%",),
        ).fetchone()
        if not prov:
            prov = conn.execute(
                "SELECT id, service FROM providers WHERE category IN ('Freight Forwarder', 'Shipping Line', 'Transporter') ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if not prov:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "No provider reference available in directory.")
            return

        full_notes = (
            f"[{mode} · {container_size or 'Standard'} · {cargo_type} · Ship Date: {shipping_date or 'Flexible'}] {notes}"
        ).strip()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO quotation_requests (
                    user_id, provider_id, provider_name, service, notes, status,
                    pickup, destination, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                """,
                (
                    user["id"],
                    prov["id"],
                    provider_name,
                    f"{mode} Freight ({container_size or 'Standard'})",
                    full_notes,
                    origin,
                    destination,
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM quotation_requests WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"quotation": _row_to_dict(row)})

    def _patch_complaint(
        self, conn: sqlite3.Connection, user: sqlite3.Row, complaint_id: int, body: dict[str, Any]
    ) -> None:
        if user["role"] != "admin":
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "Only administrators can update official complaint status or assignment.",
            )
            return

        comp = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
        if not comp:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Complaint not found.")
            return

        new_status = str(body.get("status", comp["status"])).strip()
        if new_status not in ALLOWED_COMPLAINT_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid complaint status.")
            return

        assigned_to = str(body.get("assigned_to", comp["assigned_to"])).strip() or comp["assigned_to"]
        resolution_summary = str(body.get("resolution_summary", comp["resolution_summary"])).strip()
        now = utc_now_iso()
        resolved_at = now if new_status in {"Resolved", "Rejected"} else None

        with conn:
            conn.execute(
                """
                UPDATE complaints
                SET status = ?, assigned_to = ?, resolution_summary = ?, updated_at = ?, resolved_at = ?
                WHERE id = ?
                """,
                (new_status, assigned_to, resolution_summary, now, resolved_at, complaint_id),
            )
            entry_type = "Resolution" if new_status in {"Resolved", "Rejected"} else "Status Update"
            note = f"Status changed to {new_status} (Assigned: {assigned_to})."
            if resolution_summary:
                note += f" Note: {resolution_summary}"
            conn.execute(
                """
                INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
                VALUES (?, ?, ?, 'Admin', ?, ?, ?)
                """,
                (complaint_id, user["id"], user["name"], entry_type, note, now),
            )
            row = conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
            detail = self._build_complaint_detail(conn, row)

        self._send_json(HTTPStatus.OK, detail)

    def _detect_coco_conflict(
        self,
        conn: sqlite3.Connection,
        exclude_task_id: Optional[int],
        partner_id: Optional[int],
        warehouse_slot: str,
        pickup_time: str,
        delivery_time: str,
    ) -> tuple[int, str]:
        if pickup_time and delivery_time and pickup_time >= delivery_time:
            return 1, "Delivery schedule must be after pickup time."

        existing = conn.execute(
            """
            SELECT id, task_code, partner_id, warehouse_slot, pickup_time, delivery_time, status
            FROM coco_coordination_tasks
            WHERE status NOT IN ('Completed', 'Handed Over')
            """
        ).fetchall()
        for t in existing:
            if exclude_task_id is not None and t["id"] == exclude_task_id:
                continue
            overlap = (
                bool(pickup_time and delivery_time and t["pickup_time"] and t["delivery_time"])
                and pickup_time < t["delivery_time"]
                and t["pickup_time"] < delivery_time
            )
            if not overlap:
                continue
            if warehouse_slot and t["warehouse_slot"] and warehouse_slot.strip().lower() == t["warehouse_slot"].strip().lower():
                return 1, f"Warehouse slot '{warehouse_slot}' overlaps with {t['task_code']}."
            if partner_id is not None and t["partner_id"] == partner_id:
                return 1, f"Assigned partner already scheduled on overlapping task {t['task_code']}."
        return 0, ""

    def _get_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, query: dict[str, list[str]]
    ) -> None:
        status_f = (query.get("status", ["all"])[0] or "all").strip()
        conflicts_only = (query.get("conflicts_only", ["0"])[0] or "0").strip().lower() in {"1", "true"}
        is_admin = user["role"] == "admin"

        if is_admin:
            rows = conn.execute("SELECT * FROM coco_coordination_tasks ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM coco_coordination_tasks WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()

        all_tasks = [_row_to_dict(r) for r in rows]
        filtered = all_tasks
        if status_f and status_f != "all":
            filtered = [t for t in filtered if t["status"] == status_f]
        if conflicts_only:
            filtered = [t for t in filtered if t["conflict_flag"]]

        warehouses = conn.execute(
            "SELECT id, name, location, availability_status, capacity_note FROM providers WHERE category = 'Warehouse' ORDER BY id ASC LIMIT 8"
        ).fetchall()
        transporters = conn.execute(
            "SELECT id, name, location, availability_status, capacity_note, lanes FROM providers WHERE category IN ('Transporter', 'Freight Forwarder') ORDER BY id ASC LIMIT 12"
        ).fetchall()

        self._send_json(
            HTTPStatus.OK,
            {
                "tasks": filtered,
                "conflicts_count": sum(1 for t in all_tasks if t["conflict_flag"] and t["status"] != "Completed"),
                "pending_approvals_count": sum(1 for t in all_tasks if t["approval_status"] == "Pending"),
                "warehouses": [_row_to_dict(w) for w in warehouses],
                "transporters": [_row_to_dict(t) for t in transporters],
            },
        )

    def _post_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        title = str(body.get("title", "")).strip()
        task_type = str(body.get("task_type", "Pickup Schedule")).strip() or "Pickup Schedule"
        assigned_to = str(body.get("assigned_to", "")).strip() or user["name"]
        location = str(body.get("location", "")).strip()
        warehouse_name = str(body.get("warehouse_name", "")).strip()
        warehouse_slot = str(body.get("warehouse_slot", "")).strip()
        transporter_schedule = str(body.get("transporter_schedule", "")).strip()
        pickup_time = str(body.get("pickup_time", "")).strip()
        delivery_time = str(body.get("delivery_time", "")).strip()
        handover_notes = str(body.get("handover_notes", "")).strip()

        if len(title) < 3 or not location or not pickup_time or not delivery_time:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Task title, location, pickup_time, and delivery_time are required.",
            )
            return

        partner_id: Optional[int] = None
        partner_name = str(body.get("partner_name", "")).strip()
        if body.get("partner_id"):
            try:
                partner_id = int(body["partner_id"])
                prow = conn.execute("SELECT id, name FROM providers WHERE id = ?", (partner_id,)).fetchone()
                if prow:
                    partner_name = prow["name"]
            except (TypeError, ValueError):
                partner_id = None

        connection_id: Optional[int] = None
        if body.get("connection_id"):
            try:
                connection_id = int(body["connection_id"])
            except (TypeError, ValueError):
                connection_id = None

        shipment_id: Optional[int] = None
        if body.get("shipment_id"):
            try:
                shipment_id = int(body["shipment_id"])
            except (TypeError, ValueError):
                shipment_id = None

        conflict_flag, conflict_reason = self._detect_coco_conflict(
            conn, None, partner_id, warehouse_slot, pickup_time, delivery_time
        )
        now = utc_now_iso()
        year = datetime.now(timezone.utc).year

        with conn:
            seq = conn.execute("SELECT COALESCE(MAX(id), 0) + 101 FROM coco_coordination_tasks").fetchone()[0]
            task_code = f"COCO-{year}-{seq}"
            while conn.execute("SELECT 1 FROM coco_coordination_tasks WHERE task_code = ?", (task_code,)).fetchone():
                seq += 1
                task_code = f"COCO-{year}-{seq}"

            cur = conn.execute(
                """
                INSERT INTO coco_coordination_tasks (
                    task_code, user_id, connection_id, shipment_id, partner_id, partner_name,
                    title, task_type, assigned_to, location, warehouse_name, warehouse_slot,
                    transporter_schedule, pickup_time, delivery_time, status, handover_notes,
                    conflict_flag, conflict_reason, approval_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Scheduled', ?, ?, ?, 'Pending', ?, ?)
                """,
                (
                    task_code,
                    user["id"],
                    connection_id,
                    shipment_id,
                    partner_id,
                    partner_name or "Partner Operations",
                    title,
                    task_type,
                    assigned_to,
                    location,
                    warehouse_name,
                    warehouse_slot,
                    transporter_schedule,
                    pickup_time,
                    delivery_time,
                    handover_notes,
                    conflict_flag,
                    conflict_reason,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    user["id"],
                    "Conflict Alert" if conflict_flag else "Task Assignment",
                    f"{'Conflict Detected' if conflict_flag else 'Task Scheduled'}: {task_code}",
                    conflict_reason if conflict_flag else f"{title} assigned to {assigned_to} ({pickup_time} → {delivery_time}).",
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"task": _row_to_dict(row)})

    def _patch_coco_coordination(
        self, conn: sqlite3.Connection, user: sqlite3.Row, task_id: int, body: dict[str, Any]
    ) -> None:
        task = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Coordination task not found.")
            return
        if user["role"] not in {"admin", "operator"} and task["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized to update this coordination task.")
            return

        status = str(body.get("status", task["status"])).strip()
        if status not in ALLOWED_COCO_TASK_STATUSES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid coordination task status.")
            return

        approval_status = str(body.get("approval_status", task["approval_status"])).strip()
        if approval_status not in ALLOWED_COCO_APPROVALS:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid approval status.")
            return

        pickup_time = str(body.get("pickup_time", task["pickup_time"])).strip()
        delivery_time = str(body.get("delivery_time", task["delivery_time"])).strip()
        warehouse_slot = str(body.get("warehouse_slot", task["warehouse_slot"])).strip()
        handover_notes = str(body.get("handover_notes", task["handover_notes"])).strip()
        assigned_to = str(body.get("assigned_to", task["assigned_to"])).strip() or task["assigned_to"]

        conflict_flag, conflict_reason = (
            (0, "")
            if status in {"Completed", "Handed Over"}
            else self._detect_coco_conflict(
                conn, task_id, task["partner_id"], warehouse_slot, pickup_time, delivery_time
            )
        )
        now = utc_now_iso()

        with conn:
            conn.execute(
                """
                UPDATE coco_coordination_tasks
                SET status = ?, approval_status = ?, pickup_time = ?, delivery_time = ?,
                    warehouse_slot = ?, handover_notes = ?, assigned_to = ?,
                    conflict_flag = ?, conflict_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    approval_status,
                    pickup_time,
                    delivery_time,
                    warehouse_slot,
                    handover_notes,
                    assigned_to,
                    conflict_flag,
                    conflict_reason,
                    now,
                    task_id,
                ),
            )
            notif_cat = "Handover" if status in {"Handover Pending", "Handed Over", "Completed"} else "Schedule Change"
            conn.execute(
                """
                INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (
                    task["user_id"],
                    notif_cat,
                    f"{task['task_code']} → {status} ({approval_status})",
                    handover_notes or f"Schedule updated: {pickup_time} → {delivery_time}.",
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM coco_coordination_tasks WHERE id = ?", (task_id,)).fetchone()

        self._send_json(HTTPStatus.OK, {"task": _row_to_dict(updated)})

    def _get_coco_activity(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        uid = user["id"]

        if is_admin:
            conns = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.contact_email, p.contact_phone
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                ORDER BY c.id DESC
                """
            ).fetchall()
            tasks = conn.execute("SELECT * FROM coco_coordination_tasks ORDER BY id DESC").fetchall()
            notifs = conn.execute("SELECT * FROM coco_notifications ORDER BY id DESC LIMIT 15").fetchall()
            msgs = conn.execute(
                """
                SELECT m.*, p.name AS partner_name
                FROM connect_messages m
                JOIN connect_connections c ON c.id = m.connection_id
                JOIN providers p ON p.id = c.provider_id
                ORDER BY m.id DESC LIMIT 8
                """
            ).fetchall()
        else:
            conns = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.contact_email, p.contact_phone
                FROM connect_connections c
                JOIN providers p ON p.id = c.provider_id
                WHERE c.user_id = ?
                ORDER BY c.id DESC
                """,
                (uid,),
            ).fetchall()
            tasks = conn.execute(
                "SELECT * FROM coco_coordination_tasks WHERE user_id = ? ORDER BY id DESC",
                (uid,),
            ).fetchall()
            notifs = conn.execute(
                "SELECT * FROM coco_notifications WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (uid,),
            ).fetchall()
            msgs = conn.execute(
                """
                SELECT m.*, p.name AS partner_name
                FROM connect_messages m
                JOIN connect_connections c ON c.id = m.connection_id
                JOIN providers p ON p.id = c.provider_id
                WHERE c.user_id = ?
                ORDER BY m.id DESC LIMIT 8
                """,
                (uid,),
            ).fetchall()

        conn_list = [_row_to_dict(c) for c in conns]
        task_list = [_row_to_dict(t) for t in tasks]
        notif_list = [_row_to_dict(n) for n in notifs]
        msg_list = [_row_to_dict(m) for m in msgs]

        pending_conns = [c for c in conn_list if c["status"] == "Pending"]
        active_partners = [c for c in conn_list if c["status"] in {"Connected", "Accepted"}]
        ongoing_tasks = [t for t in task_list if t["status"] != "Completed"]
        pending_approvals = [t for t in task_list if t["approval_status"] == "Pending"]
        conflict_tasks = [t for t in task_list if t["conflict_flag"] and t["status"] != "Completed"]
        upcoming_schedules = sorted(ongoing_tasks, key=lambda t: t["pickup_time"])[:6]

        recent_activities = []
        for t in task_list[:5]:
            recent_activities.append(
                {
                    "type": t["task_type"],
                    "title": f"{t['task_code']}: {t['title']}",
                    "detail": f"{t['partner_name']} · {t['status']} ({t['approval_status']})",
                    "timestamp": t["updated_at"],
                }
            )
        for m in msg_list[:4]:
            recent_activities.append(
                {
                    "type": "Partner Message",
                    "title": f"{m['sender_name']} → {m['partner_name']}",
                    "detail": m["body"],
                    "timestamp": m["created_at"],
                }
            )
        recent_activities.sort(key=lambda a: str(a["timestamp"]), reverse=True)

        self._send_json(
            HTTPStatus.OK,
            {
                "stats": {
                    "pending_connections": len(pending_conns),
                    "active_partnerships": len(active_partners),
                    "ongoing_tasks": len(ongoing_tasks),
                    "pending_approvals": len(pending_approvals),
                    "conflicts_count": len(conflict_tasks),
                },
                "pending_connections": pending_conns,
                "active_partnerships": active_partners,
                "upcoming_schedules": upcoming_schedules,
                "pending_approvals": pending_approvals,
                "conflict_tasks": conflict_tasks,
                "recent_activities": recent_activities[:8],
                "notifications": notif_list,
                "unread_notifications": sum(1 for n in notif_list if not n["is_read"]),
            },
        )

    def _post_coco_notification_read(
        self, conn: sqlite3.Connection, user: sqlite3.Row, notif_id: int
    ) -> None:
        row = conn.execute("SELECT * FROM coco_notifications WHERE id = ?", (notif_id,)).fetchone()
        if not row:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Notification not found.")
            return
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized.")
            return
        with conn:
            conn.execute("UPDATE coco_notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        self._send_json(HTTPStatus.OK, {"read": True, "id": notif_id})

    def _post_coco_notifications_read_all(
        self, conn: sqlite3.Connection, user: sqlite3.Row
    ) -> None:
        with conn:
            if user["role"] == "admin":
                conn.execute("UPDATE coco_notifications SET is_read = 1")
            else:
                conn.execute("UPDATE coco_notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        self._send_json(HTTPStatus.OK, {"readAll": True})

    @staticmethod
    def _pdf_escape_text(val: str) -> str:
        cleaned = str(val or "").encode("ascii", "replace").decode("ascii")
        return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _build_freight_comparison_pdf(
        self, title: str, subtitle: str, warnings: list[str], rows: list[dict[str, Any]]
    ) -> bytes:
        """Build a valid multi-page PDF 1.4 document with zero external dependencies."""
        lines: list[str] = [
            title,
            subtitle,
            "----------------------------------------------------------------------------------------------------",
        ]
        for w in warnings:
            lines.append(f"! {w[:98]}")
        if warnings:
            lines.append("----------------------------------------------------------------------------------------------------")
        lines.append(
            f"{'Provider / Carrier':<28} | {'Mode':<5} | {'Type':<12} | {'Freight USD':<18} | {'Total USD':<16} | {'Transit':<8} | {'Validity':<14}"
        )
        lines.append("-" * 112)
        for r in rows[:40]:
            tags = []
            if r.get("is_cheapest"):
                tags.append("CHEAPEST")
            if r.get("is_fastest"):
                tags.append("FASTEST")
            tag_str = f" [{'/'.join(tags)}]" if tags else ""
            prov = (r["provider_name"] + tag_str)[:28]
            t_str = f"{r['transit_days']}d" if r.get("transit_days") else "Verify"
            lines.append(
                f"{prov:<28} | {r['mode']:<5} | {r['rate_type']:<12} | {r['freight_display'][:18]:<18} | {r['total_display'][:16]:<16} | {t_str:<8} | {str(r['validity_note'])[:14]:<14}"
            )

        # Split lines into pages of 46 lines
        page_chunks = [lines[i : i + 46] for i in range(0, len(lines), 46)] or [["No rates"]]
        objects: list[bytes] = []
        # Reserve 1: Catalog, 2: Pages, 3: Font
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        page_refs = []
        next_obj_id = 4
        page_objs: list[tuple[int, bytes, int, bytes]] = []
        for idx, chunk in enumerate(page_chunks):
            page_id = next_obj_id
            content_id = next_obj_id + 1
            next_obj_id += 2
            page_refs.append(f"{page_id} 0 R")

            stream_cmds = ["BT", "/F1 8 Tf", "36 760 Td", "13 TL"]
            for li, line_txt in enumerate(chunk):
                if li == 0:
                    stream_cmds.append(f"({self._pdf_escape_text(line_txt)}) Tj")
                else:
                    stream_cmds.append(f"T* ({self._pdf_escape_text(line_txt)}) Tj")
            stream_cmds.append("ET")
            stream_bytes = "\n".join(stream_cmds).encode("ascii")
            content_obj = (
                f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream"
            )
            page_obj = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 612] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode("ascii")
            page_objs.append((page_id, page_obj, content_id, content_obj))

        pages_dict = f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {len(page_refs)} >>".encode("ascii")
        font_dict = b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"
        objects = [objects[0], pages_dict, font_dict]
        for _, p_obj, _, c_obj in page_objs:
            objects.extend([p_obj, c_obj])

        out = io.BytesIO()
        out.write(b"%PDF-1.4\n")
        offsets = [0]
        for idx, obj in enumerate(objects, start=1):
            offsets.append(out.tell())
            out.write(f"{idx} 0 obj\n".encode("ascii"))
            out.write(obj)
            out.write(b"\nendobj\n")
        xref_pos = out.tell()
        out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.write(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.write(f"{off:010d} 00000 n \n".encode("ascii"))
        out.write(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return out.getvalue()

    def _compute_freight_compare_payload(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> dict[str, Any]:
        orig_country = (query.get("origin_country", [""])[0] or "").strip()
        orig_city = (query.get("origin_city", [""])[0] or "").strip()
        orig_port = (query.get("origin_port", [""])[0] or "").strip()
        dest_country = (query.get("dest_country", [""])[0] or "").strip()
        dest_city = (query.get("dest_city", [""])[0] or "").strip()
        dest_port = (query.get("dest_port", [""])[0] or "").strip()
        mode = (query.get("mode", ["all"])[0] or "all").strip()
        cargo_type = (query.get("cargo_type", ["General Cargo"])[0] or "General Cargo").strip()
        container_size = (query.get("container_size", ["all"])[0] or "all").strip()
        shipping_date = (query.get("shipping_date", ["2026-12-20"])[0] or "2026-12-20").strip()
        sort_by = (query.get("sort", ["price_asc"])[0] or "price_asc").strip()
        rate_filter = (query.get("rate_filter", ["all"])[0] or "all").strip()
        include_carriers = (query.get("include_carriers", ["1"])[0] or "1").strip() in {"1", "true", "yes"}

        try:
            weight_kg = max(1.0, float(query.get("weight_kg", ["500"])[0] or 500))
        except ValueError:
            weight_kg = 500.0
        try:
            volume_cbm = max(0.5, float(query.get("volume_cbm", ["5"])[0] or 5))
        except ValueError:
            volume_cbm = 5.0

        rows = conn.execute("SELECT * FROM freight_rate_entries ORDER BY COALESCE(entry_no, 9999) ASC, id ASC").fetchall()

        def _matches_side(row_c: str, row_city: str, row_port: str, q_c: str, q_city: str, q_port: str) -> bool:
            hay = f"{row_c} {row_city} {row_port}".lower()
            for tok in (q_c, q_city, q_port):
                t = tok.lower().strip()
                if not t:
                    continue
                if t in {"dubai", "uae"} and ("dubai" in hay or "uae" in hay):
                    continue
                if t in {"uk", "united kingdom", "london"} and ("uk" in hay or "london" in hay):
                    continue
                if t in {"usa", "united states", "new york", "newark", "jfk"} and ("usa" in hay or "newark" in hay or "new york" in hay):
                    continue
                if "domestic" in hay and "india" in hay and (t == "india" or t in {"pune", "nashik", "bhiwandi", "mumbai", "delhi", "chennai", "hyderabad", "bengaluru"}):
                    continue
                if t not in hay:
                    return False
            return True

        matched: list[dict[str, Any]] = []
        for r in rows:
            if mode != "all" and r["mode"].lower() != mode.lower():
                continue
            if not _matches_side(r["origin_country"], r["origin_city"], r["origin_port"], orig_country, orig_city, orig_port):
                continue
            if not _matches_side(r["dest_country"], r["dest_city"], r["dest_port"], dest_country, dest_city, dest_port):
                continue
            if container_size != "all":
                cs_low = container_size.lower()
                row_cs = f"{r['container_size']} {r['unit']}".lower()
                if cs_low not in row_cs:
                    continue

            unit_low = r["unit"].lower()
            rmin = r["rate_min_usd"]
            rmax = r["rate_max_usd"] if r["rate_max_usd"] is not None else rmin

            mult = 1.0
            scale_note = ""
            if unit_low == "per kg" and rmin is not None:
                mult = weight_kg
                scale_note = f"Base @ {weight_kg:g} kg ({r['rate_label']}/kg)"
            elif "cbm" in unit_low and rmin is not None:
                mult = volume_cbm
                scale_note = f"Base @ {volume_cbm:g} CBM ({r['rate_label']}/CBM)"
            elif unit_low == "per km" and rmin is not None:
                est_km = 1415.0 if ("mumbai" in orig_city.lower() and "delhi" in dest_city.lower()) else 500.0
                mult = est_km
                scale_note = f"Est. {int(est_km)} km leg ({r['rate_label']})"
            elif "t-km" in unit_low and rmin is not None:
                est_tkm = max(1.0, (weight_kg / 1000.0) * 500.0)
                mult = est_tkm
                scale_note = f"Est. {est_tkm:g} t-km ({r['rate_label']})"

            if rmin is not None:
                freight_min = round(float(rmin) * mult, 2)
                freight_max = round(float(rmax) * mult, 2)
                freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"
                if unit_low in {"per kg", "per km", "lcl per cbm", "per gross t-km"}:
                    freight_display = f"${freight_min:,.0f}" if abs(freight_min - freight_max) < 0.01 else f"${freight_min:,.0f}–${freight_max:,.0f}"

                charges_list = [r["fuel_charge_usd"], r["port_charge_usd"], r["handling_charge_usd"], r["customs_charge_usd"]]
                extra_ops = sum(float(c) for c in charges_list if c is not None)
                extra_ins_tax = sum(float(c) for c in (r["insurance_usd"], r["tax_usd"]) if c is not None)
                has_explicit_charges = any(c is not None for c in (*charges_list, r["insurance_usd"], r["tax_usd"]))

                total_min = round(freight_min + extra_ops + extra_ins_tax, 2)
                total_max = round(freight_max + extra_ops + extra_ins_tax, 2)
                total_display = (
                    f"${total_min:,.0f}"
                    if abs(total_min - total_max) < 0.01
                    else f"${total_min:,.0f}–${total_max:,.0f}"
                )
                if not has_explicit_charges:
                    total_display += " (+ extras)"

                fuel_port_display = (
                    f"Fuel ${r['fuel_charge_usd'] or 0:g} · Port ${r['port_charge_usd'] or 0:g} · Handl ${r['handling_charge_usd'] or 0:g} · Cust ${r['customs_charge_usd'] or 0:g}"
                    if any(c is not None for c in charges_list)
                    else ("Toll incl.; port/customs extra" if "Toll included" in r["surcharges_note"] else "Extra / Unconfirmed")
                )
                ins_tax_display = (
                    f"Ins ${r['insurance_usd'] or 0:g} · Tax ${r['tax_usd'] or 0:g}"
                    if (r["insurance_usd"] is not None or r["tax_usd"] is not None)
                    else "Extra / Unconfirmed"
                )
            else:
                freight_min = None
                freight_max = None
                total_min = None
                total_max = None
                freight_display = "Request Quote"
                total_display = "Request Quote"
                fuel_port_display = "Verify with carrier"
                ins_tax_display = "Verify with carrier"

            matched.append(
                {
                    "id": f"entry-{r['id']}",
                    "entry_no": r["entry_no"],
                    "mode": r["mode"],
                    "lane_label": r["lane_label"],
                    "provider_name": r["provider_name"],
                    "unit": r["unit"],
                    "container_size": r["container_size"],
                    "rate_label": r["rate_label"],
                    "rate_type": r["rate_type"],
                    "freight_min_usd": freight_min,
                    "freight_max_usd": freight_max,
                    "freight_display": freight_display,
                    "scale_note": scale_note,
                    "fuel_port_handling_customs": fuel_port_display,
                    "insurance_and_taxes": ins_tax_display,
                    "total_min_usd": total_min,
                    "total_max_usd": total_max,
                    "total_display": total_display,
                    "transit_days": r["transit_days"],
                    "validity_note": r["validity_note"],
                    "confidence_note": r["confidence_note"],
                    "surcharges_note": r["surcharges_note"],
                    "source_name": r["source_name"],
                    "source_type": r["source_type"],
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Also surface uploaded CONNECT partner rate_cards matching city names if truck/sea/all
        rc_rows = conn.execute(
            """
            SELECT rc.*, p.name AS partner_name, p.category
            FROM rate_cards rc
            JOIN providers p ON p.id = rc.partner_id
            ORDER BY rc.id DESC
            """
        ).fetchall()
        for rc in rc_rows:
            rc_mode = "Sea" if rc["category"] == "Shipping Line" else "Truck"
            if mode != "all" and mode.lower() != rc_mode.lower():
                continue
            if orig_city and orig_city.lower() not in rc["lane_from"].lower() and "domestic" not in orig_city.lower():
                continue
            if dest_city and dest_city.lower() not in rc["lane_to"].lower() and "domestic" not in dest_city.lower():
                continue
            usd_est = round(float(rc["amount"]) / USD_TO_INR_RATE, 2)
            matched.append(
                {
                    "id": f"rc-{rc['id']}",
                    "entry_no": None,
                    "mode": rc_mode,
                    "lane_label": f"{rc['lane_from']} → {rc['lane_to']}",
                    "provider_name": f"{rc['partner_name']} (Rate Card)",
                    "unit": rc["unit"],
                    "container_size": container_size if container_size != "all" else "Standard",
                    "rate_label": f"USD {usd_est:,.0f} (₹{rc['amount']:,})",
                    "rate_type": "Estimated",
                    "freight_min_usd": usd_est,
                    "freight_max_usd": usd_est,
                    "freight_display": f"${usd_est:,.0f}",
                    "scale_note": f"Converted @ ₹{USD_TO_INR_RATE}/USD ({rc['unit']})",
                    "fuel_port_handling_customs": "Verify with partner",
                    "insurance_and_taxes": "Extra / GST",
                    "total_min_usd": usd_est,
                    "total_max_usd": usd_est,
                    "total_display": f"${usd_est:,.0f} (+ extras)",
                    "transit_days": rc["transit_days"],
                    "validity_note": rc["valid_till"],
                    "confidence_note": "Partner directory rate card",
                    "surcharges_note": "Uploaded CONNECT partner rate card",
                    "source_name": "CO&CO Partner Rate Card",
                    "source_type": "Uploaded Rate Sheet",
                    "is_cheapest": False,
                    "is_fastest": False,
                }
            )

        # Include named shipping lines / cargo airlines from PDF Page 3 as honest "Request Quote" rows
        if include_carriers and mode in {"all", "Sea", "Air"}:
            target_lane = f"{orig_country or orig_city or 'Origin'} → {dest_country or dest_city or 'Destination'}"
            if mode in {"all", "Sea"}:
                for line_name in PDF_SHIPPING_LINES[:6]:
                    if any(line_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-sea-{line_name}",
                            "entry_no": None,
                            "mode": "Sea",
                            "lane_label": target_lane,
                            "provider_name": line_name,
                            "unit": container_size if container_size not in {"all", "per kg"} else "20ft / 40ft",
                            "container_size": container_size if container_size != "all" else "20ft / 40ft",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No carrier-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Carrier listed (names only; no carrier-wise tariff)",
                            "surcharges_note": "Confirm current service & war/port surcharges",
                            "source_name": "PDF Page 3 Shipping Lines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )
            if mode in {"all", "Air"}:
                for air_name in PDF_CARGO_AIRLINES[:6]:
                    if any(air_name.lower() in m["provider_name"].lower() for m in matched):
                        continue
                    matched.append(
                        {
                            "id": f"carrier-air-{air_name}",
                            "entry_no": None,
                            "mode": "Air",
                            "lane_label": target_lane,
                            "provider_name": air_name,
                            "unit": "per kg",
                            "container_size": "Air Cargo",
                            "rate_label": "Quote needed",
                            "rate_type": "Quote Needed",
                            "freight_min_usd": None,
                            "freight_max_usd": None,
                            "freight_display": "Request Quote",
                            "scale_note": "No airline-wise quote published on sheet",
                            "fuel_port_handling_customs": "Request Quote",
                            "insurance_and_taxes": "Request Quote",
                            "total_min_usd": None,
                            "total_max_usd": None,
                            "total_display": "Request Quote",
                            "transit_days": None,
                            "validity_note": "Confirm on lane",
                            "confidence_note": "Cargo airline listed (names only; no airline-wise tariff)",
                            "surcharges_note": "Confirm FSC, SSC & customs clearance",
                            "source_name": "PDF Page 3 Cargo Airlines List",
                            "source_type": "Published Rate Sheet",
                            "is_cheapest": False,
                            "is_fastest": False,
                        }
                    )

        # Filter by Live / Estimated / Priced Only
        if rate_filter == "priced":
            matched = [m for m in matched if m["total_min_usd"] is not None]
        elif rate_filter in {"Live", "Estimated", "Quote Needed"}:
            matched = [m for m in matched if m["rate_type"] == rate_filter]

        # Sort
        if sort_by == "price_desc":
            matched.sort(key=lambda m: (m["total_min_usd"] is None, -(m["total_min_usd"] or 0)))
        elif sort_by == "speed_asc":
            matched.sort(key=lambda m: (m["transit_days"] is None, m["transit_days"] or 9999, m["total_min_usd"] or 999999))
        else:
            matched.sort(key=lambda m: (m["total_min_usd"] is None, m["total_min_usd"] or 999999, m["transit_days"] or 9999))

        # Mark cheapest & fastest strictly among non-expired priced rows
        priced_candidates = [
            m for m in matched if m["total_min_usd"] is not None and "expired" not in (m["validity_note"] or "").lower()
        ] or [m for m in matched if m["total_min_usd"] is not None]

        cheapest_id = None
        fastest_id = None
        if priced_candidates:
            ch = min(priced_candidates, key=lambda m: m["total_min_usd"])
            ch["is_cheapest"] = True
            cheapest_id = ch["id"]
        timed_candidates = [m for m in priced_candidates if m["transit_days"] is not None]
        if timed_candidates:
            fa = min(timed_candidates, key=lambda m: (m["transit_days"], m["total_min_usd"]))
            fa["is_fastest"] = True
            fastest_id = fa["id"]

        # Corridor & compliance warnings directly from PDF
        warnings: list[str] = []
        lane_text = f"{orig_country} {orig_city} {orig_port} {dest_country} {dest_city} {dest_port}".lower()
        if ("dubai" in lane_text or "uae" in lane_text) and mode in {"all", "Sea"}:
            warnings.append(
                "DUBAI WARNING: Strait of Hormuz closure reported. China-Dubai rates spiked to USD 10,000-12,000 + surcharges; Hapag-Lloyd war risk surcharge USD 1,500/TEU. Treat low published Dubai sea rates as LOW CONFIDENCE until verified."
            )
        if mode in {"Rail", "Truck"} and orig_country and dest_country and orig_country.lower() != dest_country.lower():
            warnings.append(
                "INTERNATIONAL RAIL/TRUCK NOTICE: No ordinary through rail or truck service is priced between India and Dubai, USA, Australia, Japan, China, UK, or France. Rail/Truck tariffs apply to India domestic legs (to/from port) only."
            )
        warnings.append(
            f"Rates shown strictly from published indicative sheet (prepared 13 Dec 2026; USD 1 = Rs {USD_TO_INR_RATE}) and uploaded rate sheets. Surcharges, customs, port charges & taxes are extra unless explicitly itemized."
        )

        uploaded_count = conn.execute(
            "SELECT COUNT(*) FROM freight_rate_entries WHERE source_type = 'Uploaded Rate Sheet'"
        ).fetchone()[0]

        return {
            "rates": matched,
            "warnings": warnings,
            "cheapest_id": cheapest_id,
            "fastest_id": fastest_id,
            "usd_inr_rate": USD_TO_INR_RATE,
            "uploaded_sheets_count": uploaded_count,
            "query": {
                "origin": f"{orig_country} {orig_city} {orig_port}".strip() or "All Origins",
                "destination": f"{dest_country} {dest_city} {dest_port}".strip() or "All Destinations",
                "mode": mode,
                "cargo_type": cargo_type,
                "weight_kg": weight_kg,
                "volume_cbm": volume_cbm,
                "container_size": container_size,
                "shipping_date": shipping_date,
            },
        }

    def _get_freight_compare_rates(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        self._send_json(HTTPStatus.OK, self._compute_freight_compare_payload(conn, query))

    def _export_freight_compare_pdf(
        self, conn: sqlite3.Connection, query: dict[str, list[str]]
    ) -> None:
        payload = self._compute_freight_compare_payload(conn, query)
        q = payload["query"]
        subtitle = (
            f"Lane: {q['origin']} -> {q['destination']} | Mode: {q['mode']} | "
            f"Cargo: {q['cargo_type']} ({q['weight_kg']:g} kg, {q['volume_cbm']:g} CBM) | Date: {q['shipping_date']}"
        )
        pdf_bytes = self._build_freight_comparison_pdf(
            "RELAY360 Smart Freight Rates Comparison (USD)",
            subtitle,
            payload["warnings"],
            payload["rates"],
        )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(pdf_bytes)))
        self.send_header("Content-Disposition", 'attachment; filename="relay360-freight-rate-comparison.pdf"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(pdf_bytes)

    def _post_freight_compare_rate_sheet(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        rows_input = body.get("rows")
        csv_text = str(body.get("csv_text", "")).strip()
        parsed_rows: list[dict[str, Any]] = []

        if isinstance(rows_input, list) and rows_input:
            parsed_rows = [r for r in rows_input if isinstance(r, dict)]
        elif csv_text:
            reader = csv.DictReader(io.StringIO(csv_text))
            parsed_rows = [dict(r) for r in reader]

        if not parsed_rows:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "Provide non-empty rate sheet 'rows' JSON array or 'csv_text'.",
            )
            return

        now = utc_now_iso()
        inserted: list[dict[str, Any]] = []

        def _opt_float(val: Any) -> Optional[float]:
            if val is None or str(val).strip() == "":
                return None
            return float(val)

        with conn:
            for item in parsed_rows:
                mode = str(item.get("mode", "")).strip().title()
                provider_name = str(item.get("provider_name", "")).strip()
                orig_country = str(item.get("origin_country", "")).strip() or "India"
                orig_city = str(item.get("origin_city", "")).strip()
                orig_port = str(item.get("origin_port", "")).strip()
                dest_country = str(item.get("dest_country", "")).strip()
                dest_city = str(item.get("dest_city", "")).strip()
                dest_port = str(item.get("dest_port", "")).strip()
                unit = str(item.get("unit", "20ft")).strip() or "20ft"
                container_size = str(item.get("container_size", unit)).strip() or unit
                rate_type = str(item.get("rate_type", "Estimated")).strip()
                validity_note = str(item.get("validity_note", "2027-01-31")).strip() or "Verify"
                source_name = str(item.get("source_name", f"Uploaded by {user['business_name']}")).strip()

                if mode not in ALLOWED_FREIGHT_MODES or not provider_name or not dest_country:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Each row requires valid mode (Sea/Air/Rail/Truck), provider_name, and dest_country.",
                    )
                    return
                if rate_type not in ALLOWED_RATE_TYPES:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "rate_type must be Live, Estimated, or Quote Needed.",
                    )
                    return

                try:
                    rmin = _opt_float(item.get("rate_min_usd"))
                    rmax = _opt_float(item.get("rate_max_usd")) or rmin
                    fuel = _opt_float(item.get("fuel_charge_usd"))
                    port = _opt_float(item.get("port_charge_usd"))
                    handling = _opt_float(item.get("handling_charge_usd"))
                    customs = _opt_float(item.get("customs_charge_usd"))
                    insurance = _opt_float(item.get("insurance_usd"))
                    tax = _opt_float(item.get("tax_usd"))
                    tdays_raw = item.get("transit_days")
                    tdays = int(tdays_raw) if tdays_raw is not None and str(tdays_raw).strip() != "" else None
                except (TypeError, ValueError):
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Numeric rate/charge fields are invalid.")
                    return

                if rmin is None:
                    rate_type = "Quote Needed"
                    rate_label = "Quote needed"
                elif rmax is not None and abs(rmax - rmin) > 0.01:
                    rate_label = f"USD {rmin:,.2f}-{rmax:,.2f}"
                else:
                    rate_label = f"USD {rmin:,.2f}"

                lane_label = f"{orig_country} ({orig_city or 'Any'}) to {dest_country} ({dest_city or 'Any'})"
                cur = conn.execute(
                    """
                    INSERT INTO freight_rate_entries (
                        entry_no, mode, origin_country, origin_city, origin_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rate_min_usd, rate_max_usd, rate_label,
                        rate_type, fuel_charge_usd, port_charge_usd, handling_charge_usd,
                        customs_charge_usd, insurance_usd, tax_usd, surcharges_note,
                        transit_days, validity_note, confidence_note, source_name,
                        source_type, uploaded_by, created_at
                    )
                    VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Uploaded Rate Sheet', ?, ?)
                    """,
                    (
                        mode, orig_country, orig_city, orig_port,
                        dest_country, dest_city, dest_port, lane_label, provider_name,
                        unit, container_size, rmin, rmax, rate_label,
                        rate_type, fuel, port, handling, customs, insurance, tax,
                        str(item.get("surcharges_note", "Itemized from uploaded rate sheet")).strip(),
                        tdays, validity_note,
                        str(item.get("confidence_note", "Verified uploaded provider sheet")).strip(),
                        source_name, user["id"], now,
                    ),
                )
                row = conn.execute("SELECT * FROM freight_rate_entries WHERE id = ?", (cur.lastrowid,)).fetchone()
                inserted.append(_row_to_dict(row))

        self._send_json(
            HTTPStatus.CREATED,
            {"inserted_count": len(inserted), "entries": inserted},
        )

    def _post_freight_compare_quote(
        self, conn: sqlite3.Connection, user: sqlite3.Row, body: dict[str, Any]
    ) -> None:
        provider_name = str(body.get("provider_name", "")).strip()
        origin = str(body.get("origin", "")).strip()
        destination = str(body.get("destination", "")).strip()
        mode = str(body.get("mode", "Sea")).strip()
        cargo_type = str(body.get("cargo_type", "General Cargo")).strip()
        container_size = str(body.get("container_size", "")).strip()
        shipping_date = str(body.get("shipping_date", "")).strip()
        notes = str(body.get("notes", "")).strip()

        if not provider_name or not origin or not destination:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "provider_name, origin, and destination are required to request a quote.",
            )
            return

        # Match existing directory provider or fallback cleanly to an active forwarder/transporter id
        prov = conn.execute(
            "SELECT id, service FROM providers WHERE LOWER(name) LIKE ? ORDER BY id ASC LIMIT 1",
            (f"%{provider_name.split('(')[0].strip().lower()}%",),
        ).fetchone()
        if not prov:
            prov = conn.execute(
                "SELECT id, service FROM providers WHERE category IN ('Freight Forwarder', 'Shipping Line', 'Transporter') ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if not prov:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "No provider reference available in directory.")
            return

        full_notes = (
            f"[{mode} · {container_size or 'Standard'} · {cargo_type} · Ship Date: {shipping_date or 'Flexible'}] {notes}"
        ).strip()

        with conn:
            cur = conn.execute(
                """
                INSERT INTO quotation_requests (
                    user_id, provider_id, provider_name, service, notes, status,
                    pickup, destination, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                """,
                (
                    user["id"],
                    prov["id"],
                    provider_name,
                    f"{mode} Freight ({container_size or 'Standard'})",
                    full_notes,
                    origin,
                    destination,
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT * FROM quotation_requests WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"quotation": _row_to_dict(row)})


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def _watch_for_reload(server: ThreadingHTTPServer, files: list[Path]) -> None:
    """Restart the server process automatically when backend Python files change."""
    mtimes = {p: p.stat().st_mtime for p in files if p.exists()}
    while True:
        time.sleep(1.5)
        changed = any(
            p.exists() and p.stat().st_mtime != mtimes.get(p) for p in files
        )
        if changed:
            print("\nDetected backend change; reloading RELAY360 server...")
            server.shutdown()
            server.server_close()
            os.execv(sys.executable, [sys.executable, *sys.argv])


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Initialize database and start the RELAY360 HTTP server."""
    init_db()
    server = ReusableThreadingHTTPServer((host, port), Relay360Handler)
    print(f"RELAY360 full-stack server running at http://{host}:{port}")

    if os.environ.get("RELAY360_NO_RELOAD") != "1":
        watcher = threading.Thread(
            target=_watch_for_reload,
            args=(server, [BASE_DIR / "server.py", BASE_DIR / "db.py", BASE_DIR / "route_optimizer.py", BASE_DIR / "connect_seed.py"]),
            daemon=True,
        )
        watcher.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down RELAY360 server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    run_server(host=host, port=port)
