"""SQLite database initialization, password hashing, and seed data for RELAY360."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from connect_seed import (
    ELECTRICAL_SOURCE_NOTE,
    IMPORTED_ELECTRICAL_BUSINESSES,
    IMPORTED_TRANSPORTERS,
    TRANSPORTER_SOURCE_NOTE,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "relay360.db"


def get_db_path() -> Path:
    """Return the configured SQLite database file path."""
    env_path = os.environ.get("RELAY360_DB_PATH")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Open a SQLite connection with row factory and foreign keys enabled."""
    conn = sqlite3.connect(str(db_path or get_db_path()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random salt."""
    iterations = 200_000
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        algorithm, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, TypeError):
        return False

    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(derived, expected)


def hash_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a session token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    business_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('business', 'operator', 'admin')),
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    location TEXT NOT NULL,
    service TEXT NOT NULL,
    price TEXT NOT NULL,
    business_subtype TEXT NOT NULL DEFAULT '',
    listed_rate_numeric REAL,
    rate_unit TEXT NOT NULL DEFAULT '',
    external_rating REAL,
    rating_source TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    source_notes TEXT NOT NULL DEFAULT '',
    verification_status TEXT NOT NULL DEFAULT 'Unverified',
    verification_notes TEXT NOT NULL DEFAULT '',
    trust_indicator TEXT NOT NULL DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (created_by) REFERENCES users (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS transport_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    pickup TEXT NOT NULL,
    destination TEXT NOT NULL,
    capacity REAL NOT NULL,
    handling TEXT NOT NULL,
    quote INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS cargo_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    business TEXT NOT NULL,
    pickup TEXT NOT NULL,
    destination TEXT NOT NULL,
    weight REAL NOT NULL CHECK (weight > 0),
    date TEXT NOT NULL,
    type TEXT NOT NULL,
    handling TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Available for Matching',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quotation_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider_id INTEGER NOT NULL,
    provider_name TEXT NOT NULL,
    service TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending',
    pickup TEXT NOT NULL DEFAULT '',
    destination TEXT NOT NULL DEFAULT '',
    quoted_amount INTEGER,
    rate_details TEXT NOT NULL DEFAULT '',
    estimated_transit_days INTEGER,
    terms TEXT NOT NULL DEFAULT '',
    shipment_id INTEGER,
    cargo_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (provider_id) REFERENCES providers (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider_id INTEGER NOT NULL,
    provider_name TEXT NOT NULL,
    connection_type TEXT NOT NULL DEFAULT 'Partner Inquiry',
    message TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (provider_id) REFERENCES providers (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider_id INTEGER,
    shipment_id INTEGER,
    doc_type TEXT NOT NULL,
    title TEXT NOT NULL,
    reference_no TEXT NOT NULL DEFAULT '',
    file_name TEXT NOT NULL DEFAULT '',
    mime_type TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    content_base64 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Uploaded',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (provider_id) REFERENCES providers (id) ON DELETE SET NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS provider_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (provider_id) REFERENCES providers (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shipment_tracking_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    location TEXT NOT NULL,
    milestone TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    tracking_mode TEXT NOT NULL DEFAULT 'Manual / Demo Checkpoint',
    created_at TEXT NOT NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS hub_coordinates (
    hub_name TEXT PRIMARY KEY,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    region TEXT NOT NULL DEFAULT 'MH'
);

CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER NOT NULL,
    vehicle_code TEXT NOT NULL UNIQUE,
    vehicle_type TEXT NOT NULL,
    max_weight_tonnes REAL NOT NULL CHECK (max_weight_tonnes > 0),
    max_volume_cbm REAL NOT NULL CHECK (max_volume_cbm > 0),
    allowed_cargo_types TEXT NOT NULL,
    permits TEXT NOT NULL DEFAULT '',
    home_hub TEXT NOT NULL,
    current_hub TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Available',
    created_at TEXT NOT NULL,
    FOREIGN KEY (operator_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS loops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER NOT NULL,
    vehicle_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'Completed', 'Partially Cancelled')),
    total_legs INTEGER NOT NULL DEFAULT 1,
    total_empty_km REAL NOT NULL DEFAULT 0,
    total_payout INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (operator_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (vehicle_id) REFERENCES vehicles (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shipments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    route TEXT NOT NULL,
    status TEXT NOT NULL,
    partner_name TEXT NOT NULL DEFAULT '',
    goods_type TEXT NOT NULL DEFAULT 'General Goods',
    medium TEXT NOT NULL DEFAULT 'Road',
    distance_km REAL NOT NULL DEFAULT 0,
    rate_per_km REAL NOT NULL DEFAULT 0,
    total_charge INTEGER NOT NULL DEFAULT 0,
    estimated_savings INTEGER NOT NULL DEFAULT 0,
    loop_id INTEGER,
    leg_order INTEGER NOT NULL DEFAULT 1,
    operator_user_id INTEGER,
    pickup_location TEXT NOT NULL DEFAULT '',
    drop_location TEXT NOT NULL DEFAULT '',
    pickup_window_start TEXT NOT NULL DEFAULT '',
    pickup_window_end TEXT NOT NULL DEFAULT '',
    weight_tonnes REAL NOT NULL DEFAULT 0,
    volume_cbm REAL NOT NULL DEFAULT 0,
    vehicle_type TEXT NOT NULL DEFAULT 'Closed Container',
    eway_bill_no TEXT NOT NULL DEFAULT '',
    discounted_rate INTEGER NOT NULL DEFAULT 0,
    empty_km REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (loop_id) REFERENCES loops (id) ON DELETE SET NULL,
    FOREIGN KEY (operator_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS load_offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exporter_id INTEGER NOT NULL,
    business_name TEXT NOT NULL,
    pickup_location TEXT NOT NULL,
    drop_location TEXT NOT NULL,
    pickup_window_start TEXT NOT NULL,
    pickup_window_end TEXT NOT NULL,
    is_flexible_window INTEGER NOT NULL DEFAULT 0,
    loading_minutes INTEGER NOT NULL DEFAULT 60,
    weight_tonnes REAL NOT NULL CHECK (weight_tonnes > 0),
    volume_cbm REAL NOT NULL CHECK (volume_cbm > 0),
    required_vehicle_type TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    required_permits TEXT NOT NULL DEFAULT '',
    base_rate INTEGER NOT NULL CHECK (base_rate > 0),
    loop_discount_pct REAL NOT NULL DEFAULT 12.0,
    discounted_rate INTEGER NOT NULL CHECK (discounted_rate > 0),
    status TEXT NOT NULL DEFAULT 'Open' CHECK (status IN ('Open', 'Accepted', 'Booked', 'Cancelled')),
    accepted_by_operator_id INTEGER,
    accepted_loop_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (exporter_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (accepted_by_operator_id) REFERENCES users (id) ON DELETE SET NULL,
    FOREIGN KEY (accepted_loop_id) REFERENCES loops (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS loop_declines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id INTEGER NOT NULL,
    load_offer_id INTEGER NOT NULL,
    anchor_shipment_id INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (operator_id, load_offer_id),
    FOREIGN KEY (operator_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (load_offer_id) REFERENCES load_offers (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS leg_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL,
    exporter_id INTEGER NOT NULL,
    doc_type TEXT NOT NULL,
    doc_number TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Verified',
    ai_check_notes TEXT NOT NULL DEFAULT 'Verified automatically',
    uploaded_at TEXT NOT NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (exporter_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS leg_chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    sender_name TEXT NOT NULL,
    sender_role TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (sender_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS leg_escrow_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL UNIQUE,
    exporter_id INTEGER NOT NULL,
    operator_id INTEGER,
    amount INTEGER NOT NULL CHECK (amount >= 0),
    status TEXT NOT NULL DEFAULT 'Held' CHECK (status IN ('Held', 'Released', 'Refunded')),
    milestone_note TEXT NOT NULL DEFAULT 'Held in escrow upon leg confirmation',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (exporter_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (operator_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS loop_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loop_id INTEGER,
    shipment_id INTEGER,
    target_user_id INTEGER NOT NULL,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'Medium',
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (loop_id) REFERENCES loops (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (target_user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS freight_calculations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    goods_type TEXT NOT NULL,
    weight_tonnes REAL NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    medium TEXT NOT NULL,
    route_path TEXT NOT NULL,
    distance_km REAL NOT NULL,
    charge_per_km REAL NOT NULL,
    total_charge INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS disruptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    shipment_id INTEGER,
    route TEXT NOT NULL,
    issue TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'Medium',
    status TEXT NOT NULL DEFAULT 'Open',
    rescue_partner TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS shipment_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    vehicle_code TEXT NOT NULL,
    current_location TEXT NOT NULL,
    speed_kmh INTEGER NOT NULL DEFAULT 52,
    eta_minutes INTEGER NOT NULL DEFAULT 180,
    weather_condition TEXT NOT NULL DEFAULT 'Clear',
    ambient_temp_c REAL NOT NULL DEFAULT 29.0,
    cargo_temp_c REAL NOT NULL DEFAULT 18.0,
    humidity_pct INTEGER NOT NULL DEFAULT 58,
    wind_kmh INTEGER NOT NULL DEFAULT 14,
    visibility_km REAL NOT NULL DEFAULT 9.5,
    rain_mm_hr REAL NOT NULL DEFAULT 0.0,
    engine_temp_c REAL NOT NULL DEFAULT 84.0,
    fuel_level_pct INTEGER NOT NULL DEFAULT 76,
    tire_pressure_psi INTEGER NOT NULL DEFAULT 105,
    battery_voltage REAL NOT NULL DEFAULT 24.4,
    refrigeration_status TEXT NOT NULL DEFAULT 'Standby',
    equipment_health_pct INTEGER NOT NULL DEFAULT 95,
    vehicle_condition TEXT NOT NULL DEFAULT 'Optimal',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS route_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    vehicle_type TEXT NOT NULL,
    cargo_weight_tonnes REAL NOT NULL,
    goods_type TEXT NOT NULL,
    priority_mode TEXT NOT NULL,
    scenario TEXT NOT NULL DEFAULT 'auto',
    recommended_route_name TEXT NOT NULL,
    recommended_route_code TEXT NOT NULL,
    distance_km REAL NOT NULL,
    estimated_time_min INTEGER NOT NULL,
    fuel_liters REAL NOT NULL,
    fuel_cost INTEGER NOT NULL,
    toll_charges INTEGER NOT NULL,
    total_cost INTEGER NOT NULL,
    estimated_savings INTEGER NOT NULL,
    time_savings_min INTEGER NOT NULL,
    risk_score INTEGER NOT NULL,
    weather_summary TEXT NOT NULL,
    traffic_summary TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
"""


def init_db(db_path: Optional[Path] = None) -> None:
    """Create schema and seed initial data if the database is empty."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.executescript(SCHEMA_SQL)
            _migrate_schema(conn)
            _seed_initial_data(conn)
            _seed_imported_connect_directory(conn)
            ensure_telemetry_for_shipments(conn)
            ensure_tracking_for_shipments(conn)
    finally:
        conn.close()


def create_default_telemetry_row(
    conn: sqlite3.Connection,
    shipment_id: int,
    user_id: int,
    route: str,
    goods_type: str,
    medium: str,
    distance_km: float,
) -> None:
    """Create an initial weather & vehicle sensor telemetry snapshot for a shipment."""
    now = utc_now_iso()
    is_reefer = "refrigerated" in goods_type.lower() or "food" in goods_type.lower()
    origin_part = route.split("→")[0].strip() if "→" in route else route

    presets = {
        "Mumbai → Delhi": ("MH-01-FR-9042", "Vadodara Freight Yard", 64, 680, "Clear", 34.2, 24.5, 42, 16, 10.0, 0.0, 86.5, 81, 106, 24.6, "Standby", 96, "Optimal"),
        "Nashik → JNPA": ("MH-15-RC-4821", "Igatpuri Ghat Section", 48, 135, "Light Rain", 23.4, 3.8, 84, 24, 5.2, 4.6, 83.0, 68, 104, 24.3, "Active", 94, "Optimal"),
        "Pune → Bengaluru": ("MH-12-TX-7310", "Kolhapur Highway Hub", 56, 490, "Gusty Winds", 31.8, 26.0, 51, 32, 8.0, 0.0, 92.4, 54, 96, 23.9, "Standby", 82, "Attention Needed"),
    }

    if route in presets:
        vals = presets[route]
    else:
        veh_prefix = {"Road": "TR", "Rail": "RL", "Sea": "VS", "Air": "AC"}.get(medium, "TR")
        vehicle_code = f"IN-{shipment_id:02d}-{veh_prefix}-{1000 + (shipment_id * 137) % 8999}"
        speed = {"Road": 52, "Rail": 66, "Sea": 29, "Air": 620}.get(medium, 50)
        eta_min = max(35, int(round((distance_km or 220) / max(1, speed) * 60)))
        cargo_temp = 3.6 if is_reefer else 23.5
        reefer_status = "Active" if is_reefer else "Standby"
        vals = (
            vehicle_code,
            f"{origin_part} Corridor Checkpoint",
            speed,
            eta_min,
            "Clear",
            28.5,
            cargo_temp,
            56,
            14,
            9.8,
            0.0,
            84.0,
            82,
            106,
            24.5,
            reefer_status,
            96,
            "Optimal",
        )

    conn.execute(
        """
        INSERT OR IGNORE INTO shipment_telemetry (
            shipment_id, user_id, vehicle_code, current_location,
            speed_kmh, eta_minutes, weather_condition, ambient_temp_c,
            cargo_temp_c, humidity_pct, wind_kmh, visibility_km, rain_mm_hr,
            engine_temp_c, fuel_level_pct, tire_pressure_psi, battery_voltage,
            refrigeration_status, equipment_health_pct, vehicle_condition, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (shipment_id, user_id, *vals, now),
    )


def ensure_telemetry_for_shipments(conn: sqlite3.Connection) -> None:
    """Backfill telemetry records for any shipments missing sensor rows."""
    missing = conn.execute(
        """
        SELECT s.id, s.user_id, s.route, s.goods_type, s.medium, s.distance_km
        FROM shipments s
        LEFT JOIN shipment_telemetry t ON t.shipment_id = s.id
        WHERE t.id IS NULL
        """
    ).fetchall()
    for row in missing:
        create_default_telemetry_row(
            conn,
            row["id"],
            row["user_id"],
            row["route"],
            row["goods_type"],
            row["medium"],
            row["distance_km"],
        )


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Safely upgrade existing database schema without deleting any records."""
    users_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if users_sql_row and "'operator'" not in (users_sql_row["sql"] or ""):
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.executescript(
            """
            CREATE TABLE users_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                business_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('business', 'operator', 'admin')),
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO users_new (id, name, email, business_name, role, password_hash, created_at)
            SELECT id, name, email, business_name, role, password_hash, created_at FROM users;
            DROP TABLE users;
            ALTER TABLE users_new RENAME TO users;
            """
        )
        conn.execute("PRAGMA foreign_keys = ON;")

    existing_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(shipments)").fetchall()
    }
    migrations = [
        ("goods_type", "TEXT NOT NULL DEFAULT 'General Goods'"),
        ("medium", "TEXT NOT NULL DEFAULT 'Road'"),
        ("distance_km", "REAL NOT NULL DEFAULT 0"),
        ("rate_per_km", "REAL NOT NULL DEFAULT 0"),
        ("total_charge", "INTEGER NOT NULL DEFAULT 0"),
        ("loop_id", "INTEGER REFERENCES loops(id) ON DELETE SET NULL"),
        ("leg_order", "INTEGER NOT NULL DEFAULT 1"),
        ("operator_user_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("pickup_location", "TEXT NOT NULL DEFAULT ''"),
        ("drop_location", "TEXT NOT NULL DEFAULT ''"),
        ("pickup_window_start", "TEXT NOT NULL DEFAULT ''"),
        ("pickup_window_end", "TEXT NOT NULL DEFAULT ''"),
        ("weight_tonnes", "REAL NOT NULL DEFAULT 0"),
        ("volume_cbm", "REAL NOT NULL DEFAULT 0"),
        ("vehicle_type", "TEXT NOT NULL DEFAULT 'Closed Container'"),
        ("eway_bill_no", "TEXT NOT NULL DEFAULT ''"),
        ("discounted_rate", "INTEGER NOT NULL DEFAULT 0"),
        ("empty_km", "REAL NOT NULL DEFAULT 0"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE shipments ADD COLUMN {col_name} {col_def};")

    # Backfill existing seeded corridors if upgraded from an earlier DB file
    backfills = [
        ("Electronics", "Rail", 1384, 26.0, 35984, "Mumbai → Delhi"),
        ("Refrigerated Goods", "Road", 195, 42.5, 8288, "Nashik → JNPA"),
        ("Textiles", "Road", 840, 34.0, 28560, "Pune → Bengaluru"),
    ]
    for goods_type, medium, dist, rate, total, route in backfills:
        conn.execute(
            """
            UPDATE shipments
            SET goods_type = ?, medium = ?, distance_km = ?, rate_per_km = ?, total_charge = ?
            WHERE route = ? AND distance_km = 0
            """,
            (goods_type, medium, dist, rate, total, route),
        )

    provider_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(providers)").fetchall()
    }
    provider_migrations = [
        ("business_subtype", "TEXT NOT NULL DEFAULT ''"),
        ("listed_rate_numeric", "REAL"),
        ("rate_unit", "TEXT NOT NULL DEFAULT ''"),
        ("external_rating", "REAL"),
        ("rating_source", "TEXT NOT NULL DEFAULT ''"),
        ("source_name", "TEXT NOT NULL DEFAULT ''"),
        ("source_notes", "TEXT NOT NULL DEFAULT ''"),
        ("verification_status", "TEXT NOT NULL DEFAULT 'Unverified'"),
        ("verification_notes", "TEXT NOT NULL DEFAULT ''"),
        ("trust_indicator", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col_name, col_def in provider_migrations:
        if col_name not in provider_cols:
            conn.execute(f"ALTER TABLE providers ADD COLUMN {col_name} {col_def};")

    quote_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(quotation_requests)").fetchall()
    }
    quote_migrations = [
        ("pickup", "TEXT NOT NULL DEFAULT ''"),
        ("destination", "TEXT NOT NULL DEFAULT ''"),
        ("quoted_amount", "INTEGER"),
        ("rate_details", "TEXT NOT NULL DEFAULT ''"),
        ("estimated_transit_days", "INTEGER"),
        ("terms", "TEXT NOT NULL DEFAULT ''"),
        ("shipment_id", "INTEGER"),
        ("cargo_id", "INTEGER"),
    ]
    for col_name, col_def in quote_migrations:
        if col_name not in quote_cols:
            conn.execute(f"ALTER TABLE quotation_requests ADD COLUMN {col_name} {col_def};")


def ensure_tracking_for_shipments(conn: sqlite3.Connection) -> None:
    """Create an initial manual/demo tracking checkpoint for shipments lacking tracking events."""
    now = utc_now_iso()
    missing = conn.execute(
        """
        SELECT s.id, s.user_id, s.route, s.status
        FROM shipments s
        LEFT JOIN shipment_tracking_events e ON e.shipment_id = s.id
        WHERE e.id IS NULL
        """
    ).fetchall()
    for row in missing:
        origin = row["route"].split("→")[0].strip() if "→" in row["route"] else row["route"]
        milestone = "Delivered" if row["status"] == "Delivered" else (
            "In Transit" if row["status"] == "In Transit" else "Booked"
        )
        conn.execute(
            """
            INSERT INTO shipment_tracking_events (
                shipment_id, user_id, location, milestone, notes, tracking_mode, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'Manual / Demo Checkpoint', ?)
            """,
            (
                row["id"],
                row["user_id"],
                origin,
                milestone,
                "Initial shipment checkpoint (manual/demo tracking; live GPS not connected).",
                now,
            ),
        )


def _seed_imported_connect_directory(conn: sqlite3.Connection) -> None:
    """Idempotently import all 62 transporters and 30 electrical businesses from PDFs."""
    now = utc_now_iso()
    existing = {
        (row["name"].strip().lower(), row["category"].strip().lower())
        for row in conn.execute("SELECT name, category FROM providers").fetchall()
    }

    to_insert: list[tuple[Any, ...]] = []
    for item in IMPORTED_TRANSPORTERS:
        key = (item["name"].strip().lower(), "transporter")
        if key in existing:
            continue
        rating = item["external_rating"]
        to_insert.append(
            (
                item["name"],
                "Transporter",
                item["location"],
                item["service"],
                item["price"],
                "Road Freight Transporter",
                item["listed_rate_numeric"],
                item["rate_unit"],
                rating,
                "IndiaMART buyer rating" if rating is not None else "",
                "IndiaMART listings (Dec 2026)",
                TRANSPORTER_SOURCE_NOTE,
                "Unverified",
                "Reliability not verified; check GST number and reviews.",
                item["trust_indicator"],
                None,
                now,
            )
        )

    for item in IMPORTED_ELECTRICAL_BUSINESSES:
        key = (item["name"].strip().lower(), "electrical business")
        if key in existing:
            continue
        to_insert.append(
            (
                item["name"],
                "Electrical Business",
                item["location"],
                item["service"],
                "Not listed",
                item["business_subtype"],
                None,
                "",
                None,
                "",
                item["source_name"],
                ELECTRICAL_SOURCE_NOTE,
                "Unverified",
                "Compiled from public B2B directories; verify before use.",
                "",
                None,
                now,
            )
        )

    if to_insert:
        conn.executemany(
            """
            INSERT INTO providers (
                name, category, location, service, price,
                business_subtype, listed_rate_numeric, rate_unit,
                external_rating, rating_source, source_name, source_notes,
                verification_status, verification_notes, trust_indicator,
                created_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            to_insert,
        )


def _seed_initial_data(conn: sqlite3.Connection) -> None:
    """Populate initial demo users, providers, hubs, vehicles, and loop load demo data."""
    now = utc_now_iso()

    seed_users = [
        (
            "Aarav Mehta",
            "demo@relay360.in",
            "Mehta Agro Exports",
            "business",
            hash_password("Relay360@123"),
            now,
        ),
        (
            "System Admin",
            "admin@relay360.in",
            "RELAY360 Operations",
            "admin",
            hash_password("Admin360@123"),
            now,
        ),
        (
            "Priya Deshmukh",
            "partner@sahyadrifarms.in",
            "Sahyadri Fresh Produce",
            "business",
            hash_password("Sahyadri@123"),
            now,
        ),
        (
            "Vikram Shinde",
            "operator@relay360.in",
            "Sahyadri Fleet Operators",
            "operator",
            hash_password("Operator@123"),
            now,
        ),
        (
            "Neha Joshi",
            "exporter2@deccanfoods.in",
            "Deccan Auto & Plastics",
            "business",
            hash_password("Deccan@123"),
            now,
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO users (name, email, business_name, role, password_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        seed_users,
    )

    hubs = [
        ("Pune", 18.5204, 73.8567, "MH"),
        ("Chakan", 18.7606, 73.8636, "MH"),
        ("JNPT", 18.9502, 72.9489, "MH"),
        ("JNPA", 18.9502, 72.9489, "MH"),
        ("Panvel", 18.9894, 73.1175, "MH"),
        ("Taloja", 19.0604, 73.1030, "MH"),
        ("Bhiwandi", 19.2813, 73.0483, "MH"),
        ("Thane", 19.2183, 72.9781, "MH"),
        ("Mumbai", 19.0760, 72.8777, "MH"),
        ("Nashik", 19.9975, 73.7898, "MH"),
        ("Surat", 21.1702, 72.8311, "GJ"),
        ("Ahmedabad", 23.0225, 72.5714, "GJ"),
        ("Delhi", 28.7041, 77.1025, "DL"),
        ("Bengaluru", 12.9716, 77.5946, "KA"),
        ("Chennai", 13.0827, 80.2707, "TN"),
        ("Hyderabad", 17.3850, 78.4867, "TS"),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO hub_coordinates (hub_name, latitude, longitude, region)
        VALUES (?, ?, ?, ?)
        """,
        hubs,
    )

    provider_count = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
    if provider_count == 0:
        providers = [
            ("Western Transport Services", "Transporter", "Nashik", "Road transportation", "₹18,000", None, now),
            ("Maharashtra Freight Co.", "Transporter", "Mumbai", "Container transportation", "₹22,000", None, now),
            ("SafeStore Warehousing", "Warehouse", "Bhiwandi", "Storage and inventory", "Request quote", None, now),
            ("Global Freight Solutions", "Freight Forwarder", "Mumbai", "Domestic and international freight", "Request quote", None, now),
            ("Swift Customs Services", "Customs Broker", "JNPA", "Customs documentation support", "Request quote", None, now),
            ("LocalMove Logistics", "Transporter", "Thane", "Small cargo transportation", "Request quote", None, now),
        ]
        conn.executemany(
            """
            INSERT INTO providers (name, category, location, service, price, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            providers,
        )

    transport_count = conn.execute("SELECT COUNT(*) FROM transport_options").fetchone()[0]
    if transport_count == 0:
        options = [
            ("Western Transport Services", "Nashik", "JNPA", 4.0, "Refrigerated", 18000),
            ("Maharashtra Freight Co.", "Nashik", "JNPA", 8.0, "Standard", 22000),
            ("LocalMove Logistics", "Mumbai", "JNPA", 5.0, "Standard", 12000),
        ]
        conn.executemany(
            """
            INSERT INTO transport_options (name, pickup, destination, capacity, handling, quote)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            options,
        )

    demo_user = conn.execute(
        "SELECT id FROM users WHERE email = ?", ("demo@relay360.in",)
    ).fetchone()
    partner_user = conn.execute(
        "SELECT id FROM users WHERE email = ?", ("partner@sahyadrifarms.in",)
    ).fetchone()

    if demo_user and conn.execute("SELECT COUNT(*) FROM shipments").fetchone()[0] == 0:
        demo_shipments = [
            (
                demo_user["id"],
                "Mumbai → Delhi",
                "In Transit",
                "Maharashtra Freight Co.",
                "Electronics",
                "Rail",
                1384,
                26.0,
                35984,
                7500,
                now,
            ),
            (
                demo_user["id"],
                "Nashik → JNPA",
                "Processing",
                "Western Transport Services",
                "Refrigerated Goods",
                "Road",
                195,
                42.5,
                8288,
                6000,
                now,
            ),
            (
                demo_user["id"],
                "Pune → Bengaluru",
                "Pending",
                "Global Freight Solutions",
                "Textiles",
                "Road",
                840,
                34.0,
                28560,
                4500,
                now,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO shipments (
                user_id, route, status, partner_name,
                goods_type, medium, distance_km, rate_per_km, total_charge,
                estimated_savings, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            demo_shipments,
        )

    if partner_user and conn.execute("SELECT COUNT(*) FROM cargo_requests").fetchone()[0] == 0:
        conn.execute(
            """
            INSERT INTO cargo_requests (user_id, business, pickup, destination, weight, date, type, handling, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                partner_user["id"],
                "Sahyadri Fresh Produce",
                "Nashik",
                "JNPA",
                1.5,
                (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d"),
                "Food",
                "Refrigerated",
                "Available for Matching",
                now,
            ),
        )

    operator_user = conn.execute(
        "SELECT id FROM users WHERE email = ?", ("operator@relay360.in",)
    ).fetchone()
    exporter2_user = conn.execute(
        "SELECT id FROM users WHERE email = ?", ("exporter2@deccanfoods.in",)
    ).fetchone()

    if operator_user and conn.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO vehicles (
                operator_id, vehicle_code, vehicle_type, max_weight_tonnes,
                max_volume_cbm, allowed_cargo_types, permits, home_hub,
                current_hub, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    operator_user["id"],
                    "MH-12-LP-2040",
                    "Closed Container",
                    12.0,
                    42.0,
                    "General Goods,Textiles,Electronics,Industrial Machinery,Food Products",
                    "MH-STATE,PORT-JNPT,EWAY-OK",
                    "Pune",
                    "Pune",
                    "Available",
                    now,
                ),
                (
                    operator_user["id"],
                    "MH-14-RF-8812",
                    "Reefer Truck",
                    8.0,
                    28.0,
                    "Refrigerated Goods,Food Products",
                    "MH-STATE,PORT-JNPT,COLD-CHAIN",
                    "Pune",
                    "Pune",
                    "Available",
                    now,
                ),
            ],
        )

    if (
        demo_user
        and partner_user
        and exporter2_user
        and conn.execute("SELECT COUNT(*) FROM load_offers").fetchone()[0] == 0
    ):
        base_day = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
        sample_offers = [
            # Leg 1 of example loop: Pune -> JNPT
            (
                demo_user["id"],
                "Mehta Agro Exports",
                "Pune",
                "JNPT",
                f"{base_day}T06:00:00+00:00",
                f"{base_day}T09:00:00+00:00",
                1,
                60,
                5.5,
                18.0,
                "Closed Container",
                "Textiles",
                "MH-STATE,PORT-JNPT",
                18500,
                12.0,
                16280,
                "Open",
                None,
                None,
                now,
            ),
            # Leg 2 of example loop: JNPT -> Bhiwandi (0 km empty from JNPT)
            (
                partner_user["id"],
                "Sahyadri Fresh Produce",
                "JNPT",
                "Bhiwandi",
                f"{base_day}T10:30:00+00:00",
                f"{base_day}T16:00:00+00:00",
                1,
                60,
                4.2,
                14.0,
                "Closed Container",
                "General Goods",
                "MH-STATE,PORT-JNPT",
                9800,
                12.0,
                8624,
                "Open",
                None,
                None,
                now,
            ),
            # Alternative Leg 2 near JNPT (~17 km deadhead, higher payout)
            (
                partner_user["id"],
                "Sahyadri Fresh Produce",
                "Taloja",
                "Bhiwandi",
                f"{base_day}T11:30:00+00:00",
                f"{base_day}T16:30:00+00:00",
                1,
                60,
                3.8,
                12.0,
                "Closed Container",
                "Electronics",
                "MH-STATE",
                11200,
                12.0,
                9856,
                "Open",
                None,
                None,
                now,
            ),
            # Leg 3 of example loop: Bhiwandi -> Pune (0 km empty from Bhiwandi)
            (
                exporter2_user["id"],
                "Deccan Auto & Plastics",
                "Bhiwandi",
                "Pune",
                f"{base_day}T14:00:00+00:00",
                f"{base_day}T21:00:00+00:00",
                1,
                60,
                6.0,
                20.0,
                "Closed Container",
                "Industrial Machinery",
                "MH-STATE",
                15400,
                12.0,
                13552,
                "Open",
                None,
                None,
                now,
            ),
            # Out-of-range load (> 50 km deadhead from JNPT): Nashik -> Surat
            (
                demo_user["id"],
                "Mehta Agro Exports",
                "Nashik",
                "Surat",
                f"{base_day}T11:00:00+00:00",
                f"{base_day}T15:00:00+00:00",
                0,
                60,
                4.0,
                15.0,
                "Closed Container",
                "Food Products",
                "MH-STATE",
                14000,
                0.0,
                14000,
                "Open",
                None,
                None,
                now,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO load_offers (
                exporter_id, business_name, pickup_location, drop_location,
                pickup_window_start, pickup_window_end, is_flexible_window,
                loading_minutes, weight_tonnes, volume_cbm,
                required_vehicle_type, cargo_type, required_permits,
                base_rate, loop_discount_pct, discounted_rate, status,
                accepted_by_operator_id, accepted_loop_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_offers,
        )
