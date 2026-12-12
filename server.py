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
from loop_matcher import (
    DEFAULT_LOOP_CONFIG,
    distance_between_hubs,
    find_replacement_legs,
    load_hub_map,
    recheck_downstream_legs,
    suggest_next_and_loops,
)

SESSION_COOKIE_NAME = "relay360_session"
SESSION_TTL_DAYS = 7
STATIC_DIR = BASE_DIR / "static"

ALLOWED_SHIPMENT_STATUSES = {
    "Pending",
    "Processing",
    "In Transit",
    "Delivered",
    "Disrupted",
    "Cancelled",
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

        if path == "/api/loop/overview":
            self._get_loop_overview(conn, user)
            return

        if path == "/api/loop/suggestions":
            self._get_loop_suggestions(conn, user, query)
            return

        if path == "/api/loop/alerts":
            self._get_loop_alerts(conn, user)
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
