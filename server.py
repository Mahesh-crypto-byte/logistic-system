"""RELAY360 Full-Stack HTTP Server, Auth & REST API."""

from __future__ import annotations

import base64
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

SESSION_COOKIE_NAME = "relay360_session"
SESSION_TTL_DAYS = 7
STATIC_DIR = BASE_DIR / "static"

ALLOWED_SHIPMENT_STATUSES = {
    "Pending",
    "Processing",
    "In Transit",
    "Delivered",
    "Disrupted",
}
ALLOWED_QUOTATION_STATUSES = {"Pending", "Quoted", "Accepted", "Cancelled"}
ALLOWED_DISRUPTION_SEVERITIES = {"Low", "Medium", "High", "Critical"}
ALLOWED_DISRUPTION_STATUSES = {"Open", "Rerouted", "Resolved"}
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
ALLOWED_CONNECTION_STATUSES = {"Pending", "Connected", "Declined", "Withdrawn"}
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
            self._get_disruptions(conn, user)
            return

        if path == "/api/insights":
            self._get_insights(conn, user)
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

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _get_dashboard(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        where_user = "" if is_admin else "WHERE user_id = ?"
        params: tuple[Any, ...] = () if is_admin else (user["id"],)

        active_shipments = conn.execute(
            f"""
            SELECT COUNT(*) FROM shipments
            {where_user + (' AND ' if where_user else 'WHERE ')}status != 'Delivered'
            """,
            params,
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
            {where_user}
            """,
            params,
        ).fetchone()[0]

        total_distance_km = conn.execute(
            f"SELECT COALESCE(SUM(distance_km), 0) FROM shipments {where_user}",
            params,
        ).fetchone()[0]

        recent_rows = conn.execute(
            f"""
            SELECT id, route, status, partner_name, goods_type, medium,
                   distance_km, rate_per_km, total_charge, created_at
            FROM shipments
            {where_user}
            ORDER BY id DESC
            LIMIT 5
            """,
            params,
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
                "OR LOWER(p.price) LIKE ? OR LOWER(p.source_name) LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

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

        self._send_json(
            HTTPStatus.OK,
            {
                "provider": _row_to_dict(provider),
                "reviews": [_row_to_dict(r) for r in reviews],
                "connection": _row_to_dict(connection) if connection else None,
                "quotations": [_row_to_dict(q) for q in quotes],
                "documents": [_row_to_dict(d) for d in docs],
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

    def _get_disruptions(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        if user["role"] == "admin":
            rows = conn.execute(
                "SELECT * FROM disruptions ORDER BY id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM disruptions WHERE user_id = ? ORDER BY id DESC",
                (user["id"],),
            ).fetchall()
        self._send_json(HTTPStatus.OK, {"disruptions": [_row_to_dict(r) for r in rows]})

    def _get_insights(self, conn: sqlite3.Connection, user: sqlite3.Row) -> None:
        is_admin = user["role"] == "admin"
        where_user = "" if is_admin else "WHERE user_id = ?"
        params: tuple[Any, ...] = () if is_admin else (user["id"],)

        total_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_user}", params
        ).fetchone()[0]
        delivered_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_user + (' AND ' if where_user else 'WHERE ')}status = 'Delivered'",
            params,
        ).fetchone()[0]
        disrupted_shipments = conn.execute(
            f"SELECT COUNT(*) FROM shipments {where_user + (' AND ' if where_user else 'WHERE ')}status = 'Disrupted'",
            params,
        ).fetchone()[0]
        total_cargo_weight = conn.execute(
            f"SELECT COALESCE(SUM(weight), 0) FROM cargo_requests {where_user}", params
        ).fetchone()[0]
        cargo_count = conn.execute(
            f"SELECT COUNT(*) FROM cargo_requests {where_user}", params
        ).fetchone()[0]
        total_quotations = conn.execute(
            f"SELECT COUNT(*) FROM quotation_requests {where_user}", params
        ).fetchone()[0]
        total_freight_charge = conn.execute(
            f"SELECT COALESCE(SUM(total_charge), 0) FROM shipments {where_user}",
            params,
        ).fetchone()[0]
        avg_rate_per_km = conn.execute(
            f"SELECT COALESCE(AVG(NULLIF(rate_per_km, 0)), 0) FROM shipments {where_user}",
            params,
        ).fetchone()[0]
        total_distance_km = conn.execute(
            f"SELECT COALESCE(SUM(distance_km), 0) FROM shipments {where_user}",
            params,
        ).fetchone()[0]

        status_rows = conn.execute(
            f"SELECT status, COUNT(*) AS count FROM shipments {where_user} GROUP BY status",
            params,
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

        if path == "/api/freight/calculate":
            self._post_freight_calculate(conn, user, body)
            return

        if path == "/api/routes/optimize":
            self._post_route_optimize(conn, user, body)
            return

        if path == "/api/telemetry/simulate":
            self._post_telemetry_simulate(conn, user, body)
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

        # Public registration always assigns 'business' role (never self-escalates to 'admin').
        role = "business"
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
            row = conn.execute(
                """
                SELECT c.*, p.category, p.location, p.price, p.verification_status, p.external_rating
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
        issue = str(body.get("issue", "")).strip()
        severity = str(body.get("severity", "Medium")).strip()
        shipment_id = body.get("shipment_id")

        if not route or not issue:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Route and issue description are required.")
            return
        if severity not in ALLOWED_DISRUPTION_SEVERITIES:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid disruption severity.")
            return

        verified_shipment_id = None
        if shipment_id is not None and str(shipment_id).strip() != "":
            try:
                sid = int(shipment_id)
            except (TypeError, ValueError):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Invalid shipment_id.")
                return
            shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (sid,)).fetchone()
            if not shipment:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
                return
            if user["role"] != "admin" and shipment["user_id"] != user["id"]:
                self._send_error_json(HTTPStatus.FORBIDDEN, "Not authorized for this shipment.")
                return
            verified_shipment_id = sid

        # Suggest an alternative transporter from providers
        rescue = conn.execute(
            "SELECT name FROM providers WHERE category = 'Transporter' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        rescue_partner = rescue["name"] if rescue else "Western Transport Services"

        with conn:
            cur = conn.execute(
                """
                INSERT INTO disruptions (user_id, shipment_id, route, issue, severity, status, rescue_partner, created_at)
                VALUES (?, ?, ?, ?, ?, 'Open', ?, ?)
                """,
                (user["id"], verified_shipment_id, route, issue, severity, rescue_partner, utc_now_iso()),
            )
            if verified_shipment_id is not None:
                conn.execute(
                    "UPDATE shipments SET status = 'Disrupted' WHERE id = ?",
                    (verified_shipment_id,),
                )
            row = conn.execute("SELECT * FROM disruptions WHERE id = ?", (cur.lastrowid,)).fetchone()

        self._send_json(HTTPStatus.CREATED, {"disruption": _row_to_dict(row)})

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

        self._send_error_json(HTTPStatus.NOT_FOUND, "API route not found.")

    def _patch_shipment(
        self, conn: sqlite3.Connection, user: sqlite3.Row, shipment_id: int, body: dict[str, Any]
    ) -> None:
        shipment = conn.execute("SELECT * FROM shipments WHERE id = ?", (shipment_id,)).fetchone()
        if not shipment:
            self._send_error_json(HTTPStatus.NOT_FOUND, "Shipment not found.")
            return
        if user["role"] != "admin" and shipment["user_id"] != user["id"]:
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
        if user["role"] != "admin" and status in {"Connected", "Declined"}:
            self._send_error_json(
                HTTPStatus.FORBIDDEN, "Only admins can mark a connection Connected or Declined."
            )
            return

        with conn:
            conn.execute(
                "UPDATE connect_connections SET status = ?, updated_at = ? WHERE id = ?",
                (status, utc_now_iso(), conn_id),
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

        with conn:
            conn.execute(
                "UPDATE disruptions SET status = ? WHERE id = ?",
                (status, disruption_id),
            )
            if status == "Resolved" and disruption["shipment_id"] is not None:
                conn.execute(
                    "UPDATE shipments SET status = 'In Transit' WHERE id = ?",
                    (disruption["shipment_id"],),
                )
            updated = conn.execute(
                "SELECT * FROM disruptions WHERE id = ?", (disruption_id,)
            ).fetchone()

        self._send_json(HTTPStatus.OK, {"disruption": _row_to_dict(updated)})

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
