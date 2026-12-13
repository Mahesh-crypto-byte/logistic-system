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

CREATE TABLE IF NOT EXISTS nearby_trucks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    truck_code TEXT NOT NULL UNIQUE,
    vehicle_type TEXT NOT NULL,
    capacity_tonnes REAL NOT NULL,
    volume_cbm REAL NOT NULL,
    driver_name TEXT NOT NULL,
    driver_rating REAL NOT NULL DEFAULT 4.8,
    kyc_verified INTEGER NOT NULL DEFAULT 1,
    rc_verified INTEGER NOT NULL DEFAULT 1,
    insurance_valid INTEGER NOT NULL DEFAULT 1,
    permits TEXT NOT NULL DEFAULT 'MH-STATE',
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    heading_deg INTEGER NOT NULL DEFAULT 0,
    eta_minutes INTEGER NOT NULL DEFAULT 10,
    rate_per_ton_km REAL NOT NULL DEFAULT 8.5,
    base_rate_per_km REAL NOT NULL DEFAULT 28.0,
    min_driver_guarantee INTEGER NOT NULL DEFAULT 1200,
    hub_area TEXT NOT NULL DEFAULT 'Malad West, Mumbai',
    status TEXT NOT NULL DEFAULT 'Available'
);

CREATE TABLE IF NOT EXISTS trucklink_bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    shipment_id INTEGER,
    truck_id INTEGER NOT NULL,
    truck_code TEXT NOT NULL,
    vehicle_type TEXT NOT NULL,
    driver_name TEXT NOT NULL,
    pickup_address TEXT NOT NULL,
    drop_address TEXT NOT NULL,
    stops_json TEXT NOT NULL DEFAULT '[]',
    route_mode TEXT NOT NULL DEFAULT 'intracity',
    material_type TEXT NOT NULL,
    is_hazardous INTEGER NOT NULL DEFAULT 0,
    weight_tonnes REAL NOT NULL,
    dimensions_note TEXT NOT NULL DEFAULT '',
    booking_mode TEXT NOT NULL DEFAULT 'shared',
    distance_km REAL NOT NULL,
    base_fare INTEGER NOT NULL,
    toll_charges INTEGER NOT NULL,
    loading_charges INTEGER NOT NULL,
    gst_amount INTEGER NOT NULL,
    total_amount INTEGER NOT NULL,
    price_cap_applied INTEGER NOT NULL DEFAULT 0,
    rate_per_ton REAL NOT NULL,
    rate_per_km REAL NOT NULL,
    driver_payout_guarantee INTEGER NOT NULL,
    pickup_otp TEXT NOT NULL,
    drop_otp TEXT NOT NULL,
    pickup_verified INTEGER NOT NULL DEFAULT 0,
    drop_verified INTEGER NOT NULL DEFAULT 0,
    epod_receiver TEXT NOT NULL DEFAULT '',
    epod_notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Confirmed',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL,
    FOREIGN KEY (truck_id) REFERENCES nearby_trucks (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS erp_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    order_no TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    sku TEXT NOT NULL,
    material_type TEXT NOT NULL,
    quantity_units INTEGER NOT NULL DEFAULT 1,
    weight_tonnes REAL NOT NULL,
    pickup_address TEXT NOT NULL,
    drop_address TEXT NOT NULL,
    order_status TEXT NOT NULL DEFAULT 'Inventory Ready',
    shipment_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS erp_contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    contact_type TEXT NOT NULL DEFAULT 'Customer',
    gstin TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS erp_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    booking_id INTEGER,
    invoice_no TEXT NOT NULL,
    lr_bilty_no TEXT NOT NULL,
    challan_no TEXT NOT NULL,
    eway_bill_no TEXT NOT NULL,
    party_name TEXT NOT NULL,
    taxable_amount INTEGER NOT NULL,
    gst_amount INTEGER NOT NULL,
    total_amount INTEGER NOT NULL,
    payment_status TEXT NOT NULL DEFAULT 'Pending',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (booking_id) REFERENCES trucklink_bookings (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS erp_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    booking_id INTEGER,
    invoice_id INTEGER,
    method TEXT NOT NULL,
    amount INTEGER NOT NULL,
    reference_id TEXT NOT NULL,
    reconciled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'Settled',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trucklink_disputes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    booking_id INTEGER,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Open',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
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

CREATE TABLE IF NOT EXISTS transport_company_trucks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    company_name TEXT NOT NULL,
    truck_code TEXT NOT NULL,
    vehicle_type TEXT NOT NULL,
    total_capacity_tonnes REAL NOT NULL CHECK (total_capacity_tonnes > 0),
    occupied_tonnes REAL NOT NULL DEFAULT 0 CHECK (occupied_tonnes >= 0),
    available_capacity_tonnes REAL NOT NULL CHECK (available_capacity_tonnes >= 0),
    current_location TEXT NOT NULL,
    route TEXT NOT NULL,
    destination TEXT NOT NULL,
    rate_per_ton INTEGER NOT NULL DEFAULT 2200,
    departure_time TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Space Available',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shared_cargo_bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    company_truck_id INTEGER NOT NULL,
    company_b_name TEXT NOT NULL,
    material_type TEXT NOT NULL,
    quantity_tonnes REAL NOT NULL CHECK (quantity_tonnes > 0),
    pickup_location TEXT NOT NULL,
    delivery_destination TEXT NOT NULL,
    booking_mode TEXT NOT NULL DEFAULT 'Mode B',
    combined_charge INTEGER NOT NULL,
    savings_amount INTEGER NOT NULL DEFAULT 0,
    confirmation_code TEXT NOT NULL,
    coordination_notes TEXT NOT NULL DEFAULT '',
    tracking_stage TEXT NOT NULL DEFAULT 'Booking Confirmed',
    shipment_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (company_truck_id) REFERENCES transport_company_trucks (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS disruptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    shipment_id INTEGER,
    incident_code TEXT NOT NULL DEFAULT '',
    route TEXT NOT NULL,
    location_point TEXT NOT NULL DEFAULT '',
    issue TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'Medium',
    status TEXT NOT NULL DEFAULT 'Reported',
    rescue_partner TEXT NOT NULL DEFAULT '',
    assigned_carrier_id INTEGER,
    assigned_carrier_name TEXT NOT NULL DEFAULT '',
    assigned_vehicle_code TEXT NOT NULL DEFAULT '',
    impacted_delivery_count INTEGER NOT NULL DEFAULT 0,
    impacted_summary TEXT NOT NULL DEFAULT '',
    resolution_notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    resolved_at TEXT,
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

CREATE TABLE IF NOT EXISTS rate_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    partner_id INTEGER NOT NULL,
    lane_from TEXT NOT NULL,
    lane_to TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount >= 0),
    unit TEXT NOT NULL,
    transit_days INTEGER NOT NULL DEFAULT 2,
    valid_till TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (partner_id) REFERENCES providers (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    sender_name TEXT NOT NULL,
    sender_role TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (connection_id) REFERENCES connect_connections (id) ON DELETE CASCADE,
    FOREIGN KEY (sender_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_code TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    budget_inr INTEGER NOT NULL DEFAULT 0,
    deadline TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Active',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS project_milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    partner_id INTEGER,
    partner_name TEXT NOT NULL DEFAULT '',
    assigned_role TEXT NOT NULL DEFAULT 'Transporter',
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES connect_projects (id) ON DELETE CASCADE,
    FOREIGN KEY (partner_id) REFERENCES providers (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS project_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    description TEXT NOT NULL,
    amount_inr INTEGER NOT NULL CHECK (amount_inr >= 0),
    partner_name TEXT NOT NULL DEFAULT '',
    recorded_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES connect_projects (id) ON DELETE CASCADE,
    FOREIGN KEY (recorded_by) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_rfqs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    project_id INTEGER,
    erp_order_id INTEGER,
    title TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    weight_tonnes REAL NOT NULL DEFAULT 1.0,
    target_date TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Open',
    accepted_quote_id INTEGER,
    shipment_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (project_id) REFERENCES connect_projects (id) ON DELETE SET NULL,
    FOREIGN KEY (erp_order_id) REFERENCES erp_orders (id) ON DELETE SET NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS connect_rfq_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rfq_id INTEGER NOT NULL,
    provider_id INTEGER NOT NULL,
    provider_name TEXT NOT NULL,
    provider_category TEXT NOT NULL,
    quoted_amount INTEGER NOT NULL CHECK (quoted_amount > 0),
    transit_days INTEGER NOT NULL DEFAULT 2,
    rate_breakdown TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Submitted',
    responded_by INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (rfq_id) REFERENCES connect_rfqs (id) ON DELETE CASCADE,
    FOREIGN KEY (provider_id) REFERENCES providers (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS connect_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT 'System',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    link_tab TEXT NOT NULL DEFAULT 'analytics',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS disruption_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    disruption_id INTEGER NOT NULL,
    actor_name TEXT NOT NULL,
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (disruption_id) REFERENCES disruptions (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS disruption_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    disruption_id INTEGER,
    user_id INTEGER NOT NULL,
    level TEXT NOT NULL DEFAULT 'Info',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (disruption_id) REFERENCES disruptions (id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS complaints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_code TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    raised_by_name TEXT NOT NULL,
    raised_by_role TEXT NOT NULL,
    category TEXT NOT NULL,
    shipment_id INTEGER,
    shipment_ref TEXT NOT NULL DEFAULT '',
    against_party TEXT NOT NULL,
    against_name TEXT NOT NULL DEFAULT '',
    assigned_to TEXT NOT NULL DEFAULT 'Dispute Resolution Desk',
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'Medium',
    status TEXT NOT NULL DEFAULT 'Submitted',
    is_escalated INTEGER NOT NULL DEFAULT 0,
    escalation_reason TEXT NOT NULL DEFAULT '',
    resolution_summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS complaint_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    uploaded_by_id INTEGER NOT NULL,
    uploaded_by_name TEXT NOT NULL,
    doc_label TEXT NOT NULL DEFAULT 'Supporting Evidence',
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    content_base64 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (complaint_id) REFERENCES complaints (id) ON DELETE CASCADE,
    FOREIGN KEY (uploaded_by_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS complaint_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    sender_name TEXT NOT NULL,
    sender_role TEXT NOT NULL,
    entry_type TEXT NOT NULL DEFAULT 'Message',
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (complaint_id) REFERENCES complaints (id) ON DELETE CASCADE,
    FOREIGN KEY (sender_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS coco_coordination_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_code TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    connection_id INTEGER,
    shipment_id INTEGER,
    partner_id INTEGER,
    partner_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'Pickup Schedule',
    assigned_to TEXT NOT NULL DEFAULT 'Operations Coordinator',
    location TEXT NOT NULL,
    warehouse_name TEXT NOT NULL DEFAULT '',
    warehouse_slot TEXT NOT NULL DEFAULT '',
    transporter_schedule TEXT NOT NULL DEFAULT '',
    pickup_time TEXT NOT NULL,
    delivery_time TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Scheduled',
    handover_notes TEXT NOT NULL DEFAULT '',
    conflict_flag INTEGER NOT NULL DEFAULT 0,
    conflict_reason TEXT NOT NULL DEFAULT '',
    approval_status TEXT NOT NULL DEFAULT 'Pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (connection_id) REFERENCES connect_connections (id) ON DELETE SET NULL,
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE SET NULL,
    FOREIGN KEY (partner_id) REFERENCES providers (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS coco_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT 'Task Assignment',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS freight_rate_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_no INTEGER,
    mode TEXT NOT NULL,
    origin_country TEXT NOT NULL,
    origin_city TEXT NOT NULL DEFAULT '',
    origin_port TEXT NOT NULL DEFAULT '',
    dest_country TEXT NOT NULL,
    dest_city TEXT NOT NULL DEFAULT '',
    dest_port TEXT NOT NULL DEFAULT '',
    lane_label TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    unit TEXT NOT NULL,
    container_size TEXT NOT NULL DEFAULT '',
    rate_min_usd REAL,
    rate_max_usd REAL,
    rate_label TEXT NOT NULL,
    rate_type TEXT NOT NULL DEFAULT 'Estimated' CHECK (rate_type IN ('Live', 'Estimated', 'Quote Needed')),
    fuel_charge_usd REAL,
    port_charge_usd REAL,
    handling_charge_usd REAL,
    customs_charge_usd REAL,
    insurance_usd REAL,
    tax_usd REAL,
    surcharges_note TEXT NOT NULL DEFAULT 'Surcharges, customs, port charges & taxes extra/unconfirmed',
    transit_days INTEGER,
    validity_note TEXT NOT NULL DEFAULT 'Dec 2026',
    confidence_note TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'Published Rate Sheet',
    uploaded_by INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (uploaded_by) REFERENCES users (id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS loadloop_space_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_user_id INTEGER NOT NULL,
    transporter_user_id INTEGER NOT NULL,
    truck_id INTEGER NOT NULL,
    business_name TEXT NOT NULL,
    business_contact_name TEXT NOT NULL DEFAULT '',
    business_contact_email TEXT NOT NULL DEFAULT '',
    transporter_company TEXT NOT NULL,
    transporter_contact_name TEXT NOT NULL DEFAULT '',
    transporter_contact_email TEXT NOT NULL DEFAULT '',
    vehicle_code TEXT NOT NULL,
    vehicle_type TEXT NOT NULL,
    vehicle_route TEXT NOT NULL,
    pickup_place TEXT NOT NULL DEFAULT '',
    drop_place TEXT NOT NULL DEFAULT '',
    requested_route TEXT NOT NULL,
    requested_timing TEXT NOT NULL DEFAULT '',
    cargo_type TEXT NOT NULL,
    cargo_weight_tonnes REAL NOT NULL CHECK (cargo_weight_tonnes > 0),
    cargo_notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Accepted', 'Rejected')),
    capacity_confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_available_tonnes REAL,
    transporter_response_note TEXT NOT NULL DEFAULT '',
    notification_seen INTEGER NOT NULL DEFAULT 0,
    responded_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (business_user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (transporter_user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY (truck_id) REFERENCES transport_company_trucks (id) ON DELETE CASCADE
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
            _seed_connect_ecosystem(conn)
            _seed_routerescue_demo(conn)
            _seed_complaints_demo(conn)
            _seed_coco_demo(conn)
            _seed_freight_rate_sheet(conn)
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

    ll_space_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(loadloop_space_requests)").fetchall()
    }
    if ll_space_cols:
        for col_name, col_def in (
            ("pickup_place", "TEXT NOT NULL DEFAULT ''"),
            ("drop_place", "TEXT NOT NULL DEFAULT ''"),
            ("requested_timing", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in ll_space_cols:
                conn.execute(
                    f"ALTER TABLE loadloop_space_requests ADD COLUMN {col_name} {col_def};"
                )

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

    provider_cols_updated = {row["name"] for row in conn.execute("PRAGMA table_info(providers)").fetchall()}
    provider_connect_migrations = [
        ("gst_number", "TEXT NOT NULL DEFAULT ''"),
        ("iec_licence", "TEXT NOT NULL DEFAULT ''"),
        ("ports", "TEXT NOT NULL DEFAULT ''"),
        ("lanes", "TEXT NOT NULL DEFAULT ''"),
        ("badge_level", "TEXT NOT NULL DEFAULT 'Unverified'"),
        ("availability_status", "TEXT NOT NULL DEFAULT 'Available'"),
        ("capacity_note", "TEXT NOT NULL DEFAULT ''"),
        ("contact_email", "TEXT NOT NULL DEFAULT ''"),
        ("contact_phone", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col_name, col_def in provider_connect_migrations:
        if col_name not in provider_cols_updated:
            conn.execute(f"ALTER TABLE providers ADD COLUMN {col_name} {col_def};")

    erp_order_cols = {row["name"] for row in conn.execute("PRAGMA table_info(erp_orders)").fetchall()}
    for col_name, col_def in [
        ("landed_cost", "INTEGER NOT NULL DEFAULT 0"),
        ("rfq_id", "INTEGER"),
    ]:
        if col_name not in erp_order_cols:
            conn.execute(f"ALTER TABLE erp_orders ADD COLUMN {col_name} {col_def};")

    disruption_cols = {row["name"] for row in conn.execute("PRAGMA table_info(disruptions)").fetchall()}
    disruption_migrations = [
        ("incident_code", "TEXT NOT NULL DEFAULT ''"),
        ("location_point", "TEXT NOT NULL DEFAULT ''"),
        ("assigned_carrier_id", "INTEGER"),
        ("assigned_carrier_name", "TEXT NOT NULL DEFAULT ''"),
        ("assigned_vehicle_code", "TEXT NOT NULL DEFAULT ''"),
        ("impacted_delivery_count", "INTEGER NOT NULL DEFAULT 0"),
        ("impacted_summary", "TEXT NOT NULL DEFAULT ''"),
        ("resolution_notes", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "TEXT NOT NULL DEFAULT ''"),
        ("resolved_at", "TEXT"),
    ]
    for col_name, col_def in disruption_migrations:
        if col_name not in disruption_cols:
            conn.execute(f"ALTER TABLE disruptions ADD COLUMN {col_name} {col_def};")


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
        ("Jammu", 32.7266, 74.8570, "JK"),
        ("Srinagar", 34.0837, 74.7973, "JK"),
        ("Chandigarh", 30.7333, 76.7794, "CH"),
        ("Jaipur", 26.9124, 75.7873, "RJ"),
        ("Lucknow", 26.8467, 80.9462, "UP"),
        ("Indore", 22.7196, 75.8577, "MP"),
        ("Kolkata", 22.5726, 88.3639, "WB"),
        ("Kochi", 9.9312, 76.2673, "KL"),
        ("Visakhapatnam", 17.6868, 83.2185, "AP"),
        ("Coimbatore", 11.0168, 76.9558, "TN"),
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

    if conn.execute("SELECT COUNT(*) FROM nearby_trucks").fetchone()[0] == 0:
        trucks_seed = [
            ("MH-02-TA-1104", "Tata Ace", 0.75, 4.5, "Ramesh Yadav", 4.8, 1, 1, 1, "MH-STATE", 19.1902, 72.8455, 42, 6, 18.0, 22.0, 750, "Malad West, Mumbai", "Available"),
            ("MH-02-MT-2390", "Mini Truck", 1.5, 7.0, "Suresh Patil", 4.9, 1, 1, 1, "MH-STATE", 19.1828, 72.8521, 130, 8, 14.5, 25.0, 950, "Malad West, Mumbai", "Available"),
            ("MH-04-PK-4421", "Pickup", 2.5, 10.0, "Imran Shaikh", 4.7, 1, 1, 1, "MH-STATE,PORT-JNPT", 19.1931, 72.8518, 215, 11, 12.0, 28.0, 1200, "Malad West, Mumbai", "Available"),
            ("MH-47-EC-5518", "14ft", 4.0, 18.0, "Mahesh Pawar", 4.8, 1, 1, 1, "MH-STATE,PORT-JNPT", 19.1795, 72.8419, 305, 14, 9.5, 34.0, 1800, "Goregaon / Malad", "Available"),
            ("MH-43-CN-7820", "19ft", 7.0, 28.0, "Vikram Shinde", 4.9, 1, 1, 1, "MH-STATE,PORT-JNPT,HAZMAT-OK", 19.1975, 72.8390, 85, 16, 8.2, 42.0, 2400, "Kandivali / Malad", "Available"),
            ("MH-46-CT-9034", "32ft Container", 15.0, 56.0, "Harpreet Gill", 4.9, 1, 1, 1, "MH-STATE,PORT-JNPT,NATIONAL", 19.1740, 72.8602, 165, 22, 6.8, 56.0, 3500, "Western Express Hwy", "Available"),
        ]
        conn.executemany(
            """
            INSERT INTO nearby_trucks (
                truck_code, vehicle_type, capacity_tonnes, volume_cbm, driver_name,
                driver_rating, kyc_verified, rc_verified, insurance_valid, permits,
                lat, lon, heading_deg, eta_minutes, rate_per_ton_km, base_rate_per_km,
                min_driver_guarantee, hub_area, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            trucks_seed,
        )

    if demo_user and conn.execute("SELECT COUNT(*) FROM erp_contacts").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO erp_contacts (user_id, name, contact_type, gstin, phone, address, city, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (demo_user["id"], "Mehta Packaging Unit", "Supplier", "27AABCM1234F1Z5", "+91-98201-44510", "Wing-E1, E/1, Malad West, Mumbai", "Mumbai", now),
                (demo_user["id"], "Sahyadri Industrial Traders", "Customer", "27AAACS8812K1Z2", "+91-98220-77890", "MIDC Chakan Phase II, Pune", "Pune", now),
                (demo_user["id"], "Bhiwandi Mega Hub", "Customer", "27AAACB3309L1Z8", "+91-98192-31002", "Gala 14, Dapode Logistics Park, Bhiwandi", "Bhiwandi", now),
            ],
        )

    if demo_user and conn.execute("SELECT COUNT(*) FROM erp_orders").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO erp_orders (
                user_id, order_no, customer_name, sku, material_type,
                quantity_units, weight_tonnes, pickup_address, drop_address,
                order_status, shipment_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            [
                (demo_user["id"], "SO-2026-101", "Sahyadri Industrial Traders", "SKU-STL-44", "Steel / Metal", 40, 2.4, "Wing-E1, E/1, Malad West, Mumbai", "MIDC Chakan Phase II, Pune", "Inventory Ready", now),
                (demo_user["id"], "SO-2026-102", "Bhiwandi Mega Hub", "SKU-TXT-19", "Textiles", 120, 1.8, "Wing-E1, E/1, Malad West, Mumbai", "Gala 14, Dapode, Bhiwandi", "Inventory Ready", now),
            ],
        )

    if operator_user and conn.execute("SELECT COUNT(*) FROM transport_company_trucks").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO transport_company_trucks (
                user_id, company_name, truck_code, vehicle_type,
                total_capacity_tonnes, occupied_tonnes, available_capacity_tonnes,
                current_location, route, destination, rate_per_ton,
                departure_time, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    operator_user["id"],
                    "Western Transport Co.",
                    "MH-04-WT-4410",
                    "14ft Eicher",
                    4.0,
                    1.5,
                    2.5,
                    "Mumbai",
                    "Mumbai → Panvel → Pune",
                    "Pune",
                    2100,
                    "Today 18:00",
                    "Space Available",
                    now,
                ),
                (
                    operator_user["id"],
                    "Maharashtra Freight Lines",
                    "MH-43-MF-7821",
                    "19ft Container",
                    7.0,
                    2.5,
                    4.5,
                    "Bhiwandi",
                    "Bhiwandi → JNPT → Pune",
                    "Pune",
                    1950,
                    "Today 20:30",
                    "Space Available",
                    now,
                ),
                (
                    operator_user["id"],
                    "Sahyadri Fleet Operators",
                    "MH-12-SF-9034",
                    "32ft Container",
                    15.0,
                    6.0,
                    9.0,
                    "Pune",
                    "Pune → Chakan → Nashik",
                    "Nashik",
                    1800,
                    "Tomorrow 07:00",
                    "Space Available",
                    now,
                ),
            ],
        )


def _seed_connect_ecosystem(conn: sqlite3.Connection) -> None:
    """Idempotently seed Shipping Lines, rate cards, projects, multi-RFQs, messages, and alerts."""
    now = utc_now_iso()
    demo_user = conn.execute("SELECT id, name FROM users WHERE email = 'demo@relay360.in'").fetchone()
    if not demo_user:
        demo_user = conn.execute("SELECT id, name FROM users ORDER BY id ASC LIMIT 1").fetchone()
    if not demo_user:
        return
    demo_uid = demo_user["id"]

    existing = {
        (row["name"].strip().lower(), row["category"].strip().lower())
        for row in conn.execute("SELECT name, category FROM providers").fetchall()
    }
    new_partners = [
        (
            "Maersk India Feeder Desk",
            "Shipping Line",
            "JNPT / Nhava Sheva, Navi Mumbai",
            "FCL & LCL Ocean Containers (20ft / 40ft HC)",
            "₹64,500 / 20ft FCL",
            "Container Shipping Line",
            64500,
            "per 20ft container",
            4.8,
            "Verified Desk",
            "RELAY360 Maritime",
            "Direct vessel slots for JNPT-Dubai & JNPT-Rotterdam",
            "Verified",
            "Shipping line license & port tariff verified",
            "",
            "27AAACM3025E1Z1",
            "IEC-0388120944",
            "JNPT, Mundra, Chennai",
            "JNPT → Jebel Ali, JNPT → Rotterdam, Mundra → Singapore",
            "TrustSEAL",
            "Slots Open",
            "18 FCL slots this week",
        ),
        (
            "MSC Mediterranean Freight India",
            "Shipping Line",
            "Mundra & Nhava Sheva Terminals",
            "Deep-Sea Export Boxes, Reefer Slots & Feeder Connections",
            "₹61,800 / 20ft FCL",
            "Container Shipping Line",
            61800,
            "per 20ft container",
            4.6,
            "Verified Desk",
            "RELAY360 Maritime",
            "Weekly container sailings ex West Coast India",
            "Verified",
            "SQM & FMC filing verified",
            "",
            "27AABCM4412K1Z8",
            "IEC-0394552011",
            "JNPT, Mundra, Hazira",
            "JNPT → Colombo, Mundra → Hamburg, Nhava Sheva → Antwerp",
            "Verified",
            "Slots Open",
            "24 TEU allocation available",
        ),
        (
            "Concor & West Coast Customs Desk",
            "Customs Broker",
            "JNPT & Taloja ICD, Maharashtra",
            "ICEGATE Filing, Shipping Bill, RoDTEP & Bond Clearance",
            "₹4,200 / shipping bill",
            "Licensed CHA",
            4200,
            "per shipping bill",
            4.7,
            "Verified Desk",
            "RELAY360 Trade",
            "F-card CHA with automated EDI clearance",
            "Verified",
            "CBIC CHA license & GST verified",
            "",
            "27AAACC1204F1Z5",
            "CBIC-CHA-MH-8841",
            "JNPT, Pune ICD, Mulund CFS",
            "Pune → JNPT Customs, Bhiwandi → JNPT Port Gate",
            "TrustSEAL",
            "Available",
            "Same-day EDI filing",
        ),
        (
            "Konkan Reefer & Bonded Warehouse",
            "Warehouse",
            "Taloja MIDC & Panvel, Navi Mumbai",
            "2-8C Cold Storage, Pallet Cross-Dock & Export Stuffing",
            "₹18 / sq.ft / day",
            "Bonded & Cold Warehouse",
            18,
            "per sq.ft/day",
            4.5,
            "Verified Desk",
            "RELAY360 Infra",
            "Customs bonded + IoT temperature monitored bays",
            "Verified",
            "FSSAI & Customs bonded license verified",
            "",
            "27AABCK7741M1Z2",
            "BOND-WH-MH-204",
            "Panvel, Taloja, JNPT",
            "Pune → Panvel → JNPT Port Shuttle",
            "Verified",
            "Space Available",
            "14,000 sq.ft + 40 reefer pallets",
        ),
        (
            "Sahyadri Global Freight Forwarders",
            "Freight Forwarder",
            "Andheri East & Pune Chakan",
            "Door-to-Port Multimodal, Air Cargo & NVOCC Consolidation",
            "₹14,500 / shipment",
            "Multimodal Forwarder",
            14500,
            "per consignment",
            4.6,
            "Verified Desk",
            "RELAY360 Trade",
            "End-to-end Factory -> CHA -> Port -> Ocean desk",
            "Verified",
            "MTO & IATA registration verified",
            "",
            "27AABCS9120L1Z7",
            "MTO-DGS-4490",
            "JNPT, Mumbai Air, Pune ICD",
            "Pune → JNPT, Nashik → JNPT, Mumbai → Dubai",
            "TrustSEAL",
            "Available",
            "12 active export corridors",
        ),
    ]
    for p in new_partners:
        if (p[0].strip().lower(), p[1].strip().lower()) in existing:
            continue
        conn.execute(
            """
            INSERT INTO providers (
                name, category, location, service, price,
                business_subtype, listed_rate_numeric, rate_unit,
                external_rating, rating_source, source_name, source_notes,
                verification_status, verification_notes, trust_indicator,
                gst_number, iec_licence, ports, lanes, badge_level,
                availability_status, capacity_note, created_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*p, demo_uid, now),
        )

    # Backfill Connect metadata on verified non-electrical partners that do not yet have badge/lanes
    conn.execute(
        """
        UPDATE providers
        SET badge_level = CASE
                WHEN verification_status = 'Verified' AND trust_indicator LIKE '%Trust%' THEN 'TrustSEAL'
                WHEN verification_status = 'Verified' THEN 'Verified'
                ELSE badge_level
            END,
            gst_number = CASE
                WHEN gst_number = '' AND category != 'Electrical Business' AND verification_status = 'Verified'
                THEN printf('27AAACR%04dE1Z%d', id % 9000 + 1000, id % 9)
                ELSE gst_number
            END,
            ports = CASE
                WHEN ports = '' AND category IN ('Transporter', 'Warehouse', 'Freight Forwarder', 'Customs Broker', 'Shipping Line')
                THEN 'JNPT, Mumbai, Pune ICD'
                ELSE ports
            END,
            lanes = CASE
                WHEN lanes = '' AND category != 'Electrical Business'
                THEN location || ' → JNPT / Mumbai Corridor'
                ELSE lanes
            END,
            capacity_note = CASE
                WHEN capacity_note = '' AND category = 'Transporter' THEN '2-4 trucks open this week'
                WHEN capacity_note = '' AND category = 'Warehouse' THEN '8,500 sq.ft rack capacity'
                ELSE capacity_note
            END
        WHERE category != 'Electrical Business'
        """
    )

    if conn.execute("SELECT COUNT(*) FROM rate_cards").fetchone()[0] == 0:
        partners = conn.execute(
            "SELECT id, category, listed_rate_numeric, rate_unit FROM providers WHERE category != 'Electrical Business' ORDER BY id ASC LIMIT 8"
        ).fetchall()
        lanes = [
            ("Pune", "JNPT", 12500, "per 14ft trip", 1),
            ("Nashik", "JNPT", 16800, "per reefer trip", 1),
            ("Bhiwandi", "Delhi", 44000, "per 32ft container", 3),
            ("JNPT", "Jebel Ali", 64500, "per 20ft FCL", 5),
            ("Pune ICD", "JNPT Gate", 4200, "per shipping bill", 1),
            ("Taloja", "Panvel CFS", 8900, "per pallet batch", 1),
        ]
        for idx, partner in enumerate(partners):
            lane = lanes[idx % len(lanes)]
            amt = partner["listed_rate_numeric"] or lane[2]
            unit = partner["rate_unit"] or lane[3]
            conn.execute(
                """
                INSERT INTO rate_cards (partner_id, lane_from, lane_to, amount, unit, transit_days, valid_till, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (partner["id"], lane[0], lane[1], int(amt), unit, lane[4], "2027-03-31", now),
            )

    if conn.execute("SELECT COUNT(*) FROM connect_projects").fetchone()[0] == 0:
        conn.execute(
            """
            INSERT INTO connect_projects (
                user_id, project_code, title, description, origin, destination,
                cargo_type, budget_inr, deadline, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                demo_uid,
                "PRJ-2026-01",
                "Pune Auto Components Export Consolidation",
                "Factory pickup in Chakan -> Customs EDI -> JNPT Feeder Vessel to Jebel Ali",
                "Pune (Chakan MIDC)",
                "Jebel Ali via JNPT",
                "Automotive CNC Assemblies",
                148000,
                "2026-12-24",
                "In Progress",
                now,
            ),
        )
        proj_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        trans = conn.execute("SELECT id, name FROM providers WHERE category = 'Transporter' ORDER BY id ASC LIMIT 1").fetchone()
        cha = conn.execute("SELECT id, name FROM providers WHERE category = 'Customs Broker' ORDER BY id ASC LIMIT 1").fetchone()
        line = conn.execute("SELECT id, name FROM providers WHERE category = 'Shipping Line' ORDER BY id ASC LIMIT 1").fetchone()
        milestones = [
            (proj_id, "Factory Loading & Pre-Gate Weighment", trans["id"] if trans else None, trans["name"] if trans else "Partner Transporter", "Transporter", "2026-12-16", "Completed", "Loaded & sealed with e-way bill", now),
            (proj_id, "Shipping Bill & ICEGATE Customs Clearance", cha["id"] if cha else None, cha["name"] if cha else "Customs Desk", "Customs Broker", "2026-12-18", "In Progress", "LEO expected within 4 hrs", now),
            (proj_id, "Container Gate-In & Vessel Sail Ex JNPT", line["id"] if line else None, line["name"] if line else "Shipping Line", "Shipping Line", "2026-12-22", "Pending", "Booking confirmed for MV Horizon", now),
        ]
        conn.executemany(
            """
            INSERT INTO project_milestones (
                project_id, title, partner_id, partner_name, assigned_role,
                due_date, status, notes, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            milestones,
        )
        conn.executemany(
            """
            INSERT INTO project_expenses (project_id, category, description, amount_inr, partner_name, recorded_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (proj_id, "Primary Transport", "Chakan to JNPT 32ft flatbed haulage", 24500, trans["name"] if trans else "Partner Transporter", demo_uid, now),
                (proj_id, "Customs & Port", "Shipping bill, CFS handling & seal charges", 8400, cha["name"] if cha else "Customs Desk", demo_uid, now),
            ],
        )

    if conn.execute("SELECT COUNT(*) FROM connect_rfqs").fetchone()[0] == 0:
        proj_row = conn.execute("SELECT id FROM connect_projects ORDER BY id ASC LIMIT 1").fetchone()
        conn.execute(
            """
            INSERT INTO connect_rfqs (
                user_id, project_id, title, origin, destination, cargo_type,
                weight_tonnes, target_date, notes, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                demo_uid,
                proj_row["id"] if proj_row else None,
                "Multi-Quote: Pune -> JNPT Export Reefer Batch",
                "Pune",
                "JNPT",
                "Pharma & Fresh Produce",
                8.5,
                "2026-12-19",
                "Compare fastest transit vs lowest door-to-port rate",
                "Open",
                now,
            ),
        )
        rfq_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        rfq_providers = conn.execute(
            "SELECT id, name, category FROM providers WHERE category IN ('Transporter', 'Freight Forwarder') ORDER BY id ASC LIMIT 3"
        ).fetchall()
        sample_quotes = [
            (18400, 1, "Base ₹15,800 + Express Toll ₹2,600", "Dedicated GPS + reefer plug"),
            (16200, 2, "Base ₹14,100 + Handling ₹2,100", "Consolidated return leg slot"),
            (21000, 1, "All-inclusive door-to-gate priority", "Zero wait gate pass included"),
        ]
        for idx, prov in enumerate(rfq_providers):
            q = sample_quotes[idx % len(sample_quotes)]
            conn.execute(
                """
                INSERT INTO connect_rfq_quotes (
                    rfq_id, provider_id, provider_name, provider_category,
                    quoted_amount, transit_days, rate_breakdown, notes, status, responded_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Submitted', ?, ?)
                """,
                (rfq_id, prov["id"], prov["name"], prov["category"], q[0], q[1], q[2], q[3], demo_uid, now),
            )

    if conn.execute("SELECT COUNT(*) FROM connect_messages").fetchone()[0] == 0:
        first_conn = conn.execute("SELECT id FROM connect_connections ORDER BY id ASC LIMIT 1").fetchone()
        if first_conn:
            conn.executemany(
                """
                INSERT INTO connect_messages (connection_id, sender_id, sender_name, sender_role, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (first_conn["id"], demo_uid, demo_user["name"], "Business Owner", "Confirmed export gate slot for 18 Dec. Please share truck RC & driver KYC.", now),
                    (first_conn["id"], demo_uid, "Partner Dispatch Desk", "Transporter", "Vehicle MH-12-TR-4402 assigned. E-way bill Part-B ready on confirmation.", now),
                ],
            )

    if conn.execute("SELECT COUNT(*) FROM connect_notifications").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO connect_notifications (user_id, category, title, message, link_tab, is_read, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            [
                (demo_uid, "Multi-RFQ", "3 Quotes Ready for Comparison", "Pune -> JNPT Reefer Batch has 3 competing quotes ready to accept.", "quotes", now),
                (demo_uid, "Project Milestone", "Customs Filing In Progress", "Project PRJ-2026-01 milestone moved to customs clearance at JNPT.", "projects", now),
                (demo_uid, "Partner KYC", "Shipping Lines & Customs Desks Added", "5 verified maritime & customs partners added to your CONNECT directory.", "directory", now),
            ],
        )


def _seed_routerescue_demo(conn: sqlite3.Connection) -> None:
    """Idempotently seed additional corridor hubs and sample ROUTERESCUE incidents."""
    extra_hubs = [
        ("Igatpuri", 19.6967, 73.5624, "MH"),
        ("Vadodara", 22.3072, 73.1812, "GJ"),
        ("Kolhapur", 16.7050, 74.2433, "MH"),
        ("Satara", 17.6805, 74.0183, "MH"),
        ("Vapi", 20.3893, 72.9106, "GJ"),
        ("Nagpur", 21.1458, 79.0882, "MH"),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO hub_coordinates (hub_name, latitude, longitude, region)
        VALUES (?, ?, ?, ?)
        """,
        extra_hubs,
    )

    if conn.execute("SELECT COUNT(*) FROM disruptions").fetchone()[0] > 0:
        return

    demo_user = conn.execute("SELECT id, name FROM users WHERE email = 'demo@relay360.in'").fetchone()
    if not demo_user:
        demo_user = conn.execute("SELECT id, name FROM users ORDER BY id ASC LIMIT 1").fetchone()
    if not demo_user:
        return
    demo_uid = demo_user["id"]

    ship_pune = conn.execute(
        "SELECT id, route FROM shipments WHERE user_id = ? AND route LIKE '%Pune%' ORDER BY id ASC LIMIT 1",
        (demo_uid,),
    ).fetchone()
    ship_mumbai = conn.execute(
        "SELECT id, route FROM shipments WHERE user_id = ? AND route LIKE '%Mumbai%' ORDER BY id ASC LIMIT 1",
        (demo_uid,),
    ).fetchone()
    trans = conn.execute(
        "SELECT id, name FROM providers WHERE category = 'Transporter' ORDER BY id ASC LIMIT 1"
    ).fetchone()
    rescue_id = trans["id"] if trans else None
    rescue_name = trans["name"] if trans else "Western Transport Services"

    now_dt = datetime.now(timezone.utc)
    t_active = (now_dt - timedelta(minutes=38)).isoformat()
    t_old_start = (now_dt - timedelta(hours=4, minutes=20)).isoformat()
    t_old_end = (now_dt - timedelta(hours=2, minutes=5)).isoformat()

    conn.execute(
        """
        INSERT INTO disruptions (
            user_id, shipment_id, incident_code, route, location_point, issue,
            severity, status, rescue_partner, assigned_carrier_id, assigned_carrier_name,
            assigned_vehicle_code, impacted_delivery_count, impacted_summary,
            resolution_notes, updated_at, resolved_at, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            demo_uid,
            ship_pune["id"] if ship_pune else None,
            "RR-2026-101",
            ship_pune["route"] if ship_pune else "Pune → Bengaluru",
            "Kolhapur",
            "Axle sensor alert + crosswind slowdown near Kolhapur bypass",
            "Critical",
            "Under Review",
            rescue_name,
            None,
            "",
            "",
            2,
            "Pune → Bengaluru primary truck + downstream Satara hub handoff delayed",
            "",
            t_active,
            None,
            t_active,
        ),
    )
    active_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    conn.execute(
        """
        INSERT INTO disruptions (
            user_id, shipment_id, incident_code, route, location_point, issue,
            severity, status, rescue_partner, assigned_carrier_id, assigned_carrier_name,
            assigned_vehicle_code, impacted_delivery_count, impacted_summary,
            resolution_notes, updated_at, resolved_at, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            demo_uid,
            ship_mumbai["id"] if ship_mumbai else None,
            "RR-2026-100",
            ship_mumbai["route"] if ship_mumbai else "Mumbai → Delhi",
            "Vadodara",
            "NH-48 toll plaza congestion & monsoon lane diversion",
            "High",
            "Resolved",
            rescue_name,
            rescue_id,
            rescue_name,
            "MH-04-TR-8821",
            1,
            "Mumbai → Delhi express pallet batch rerouted via Vadodara bypass",
            "Relief carrier handed over sealed trailer; corridor cleared in 135m",
            t_old_end,
            t_old_end,
            t_old_start,
        ),
    )
    resolved_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    conn.executemany(
        """
        INSERT INTO disruption_events (disruption_id, actor_name, status, notes, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (active_id, demo_user["name"], "Reported", "Critical axle & gust warning logged from telemetry corridor.", t_active),
            (active_id, "ROUTERESCUE Triage", "Under Review", "Scanning compatible standby trucks near Kolhapur & Pune.", t_active),
            (resolved_id, demo_user["name"], "Reported", "Toll plaza queue exceeded 45 minutes on NH-48.", t_old_start),
            (resolved_id, "ROUTERESCUE Dispatch", "Rescue Assigned", f"Confirmed {rescue_name} (MH-04-TR-8821) bypass shuttle.", t_old_end),
            (resolved_id, demo_user["name"], "Resolved", "Corridor congestion cleared and shipment back on schedule.", t_old_end),
        ],
    )

    conn.executemany(
        """
        INSERT INTO disruption_notifications (disruption_id, user_id, level, title, message, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                active_id,
                demo_uid,
                "Critical",
                "CRITICAL Disruption: Pune → Bengaluru (Kolhapur)",
                "Axle sensor alert + crosswind slowdown. Review smart carrier recommendations & confirm rescue assignment.",
                0,
                t_active,
            ),
            (
                resolved_id,
                demo_uid,
                "Info",
                "Resolved: RR-2026-100 (Mumbai → Delhi)",
                f"Rescue handoff via {rescue_name} completed in 135 mins.",
                1,
                t_old_end,
            ),
        ],
    )


def _seed_complaints_demo(conn: sqlite3.Connection) -> None:
    """Idempotently seed sample complaints, evidence metadata, and timeline history."""
    if conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0] > 0:
        return

    demo_user = conn.execute("SELECT id, name, role FROM users WHERE email = 'demo@relay360.in'").fetchone()
    if not demo_user:
        demo_user = conn.execute("SELECT id, name, role FROM users ORDER BY id ASC LIMIT 1").fetchone()
    if not demo_user:
        return

    uid = demo_user["id"]
    uname = demo_user["name"]
    ship1 = conn.execute("SELECT id, route FROM shipments WHERE user_id = ? ORDER BY id ASC LIMIT 1", (uid,)).fetchone()
    ship2 = conn.execute("SELECT id, route FROM shipments WHERE user_id = ? ORDER BY id ASC LIMIT 1 OFFSET 1", (uid,)).fetchone()
    now_dt = datetime.now(timezone.utc)
    t1 = (now_dt - timedelta(days=2, hours=3)).isoformat()
    t2 = (now_dt - timedelta(days=1, hours=5)).isoformat()
    t3 = (now_dt - timedelta(days=4, hours=1)).isoformat()
    t3_res = (now_dt - timedelta(days=2)).isoformat()

    conn.execute(
        """
        INSERT INTO complaints (
            complaint_code, user_id, raised_by_name, raised_by_role, category,
            shipment_id, shipment_ref, against_party, against_name, assigned_to,
            title, description, priority, status, is_escalated, escalation_reason,
            resolution_summary, created_at, updated_at, resolved_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '', ?, ?, NULL)
        """,
        (
            "CMP-2026-1001",
            uid,
            uname,
            "Shipper",
            "Damaged or Missing Cargo",
            ship1["id"] if ship1 else None,
            f"SHP-{ship1['id']}" if ship1 else "SHP-101",
            "Transporter",
            "Western Transport Services",
            "Rohan Kulkarni (Claims Desk)",
            "Outer crate moisture damage on pallet #4",
            "4 cartons on pallet #4 arrived with water seepage after monsoon transit; POD photo attached.",
            "High",
            "In Progress",
            t1,
            t1,
        ),
    )
    c1_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    conn.execute(
        """
        INSERT INTO complaints (
            complaint_code, user_id, raised_by_name, raised_by_role, category,
            shipment_id, shipment_ref, against_party, against_name, assigned_to,
            title, description, priority, status, is_escalated, escalation_reason,
            resolution_summary, created_at, updated_at, resolved_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '', ?, ?, NULL)
        """,
        (
            "CMP-2026-1002",
            uid,
            uname,
            "Shipper",
            "Payment Issues",
            ship2["id"] if ship2 else None,
            f"SHP-{ship2['id']}" if ship2 else "SHP-102",
            "Buyer",
            "Deccan Retail Distributors",
            "Accounts Reconciliation Team",
            "Delayed GST freight detention settlement",
            "Unloading detention of 11 hours at JNPA staging yard remains unpaid against invoice #INV-884.",
            "Medium",
            "Awaiting Response",
            t2,
            t2,
        ),
    )
    c2_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    conn.execute(
        """
        INSERT INTO complaints (
            complaint_code, user_id, raised_by_name, raised_by_role, category,
            shipment_id, shipment_ref, against_party, against_name, assigned_to,
            title, description, priority, status, is_escalated, escalation_reason,
            resolution_summary, created_at, updated_at, resolved_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?, ?)
        """,
        (
            "CMP-2026-1003",
            uid,
            uname,
            "Shipper",
            "Documentation Errors",
            None,
            "SHP-098",
            "Customs",
            "JNPT EDI Desk",
            "System Admin (Compliance)",
            "HSN code mismatch on draft shipping bill",
            "Draft shipping bill reflected 8536 instead of 8538 for switchgear assemblies prior to LEO.",
            "Low",
            "Resolved",
            "Amended HSN code to 8538 via ICEGATE supplement; clearance granted.",
            t3,
            t3_res,
            t3_res,
        ),
    )
    c3_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    import base64
    sample_b64 = base64.b64encode(
        b"RELAY360 Dispute Evidence Summary\nComplaint: CMP-2026-1001\nCondition: Outer carton dampness inspected at dock.\n"
    ).decode("ascii")
    conn.execute(
        """
        INSERT INTO complaint_evidence (
            complaint_id, uploaded_by_id, uploaded_by_name, doc_label,
            file_name, mime_type, file_size, content_base64, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (c1_id, uid, uname, "Inspection Report / Invoice", "pallet4-inspection.txt", "text/plain", 98, sample_b64, t1),
    )

    conn.executemany(
        """
        INSERT INTO complaint_messages (complaint_id, sender_id, sender_name, sender_role, entry_type, body, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (c1_id, uid, uname, "Business Owner", "Status Update", "Complaint CMP-2026-1001 filed with inspection report.", t1),
            (c1_id, uid, "Rohan Kulkarni (Claims Desk)", "Admin / Mediator", "Status Update", "Moved to In Progress; reviewing transporter tarpaulin inspection log.", t1),
            (c2_id, uid, uname, "Business Owner", "Status Update", "Complaint CMP-2026-1002 filed against Buyer.", t2),
            (c2_id, uid, "Accounts Reconciliation Team", "Admin / Mediator", "Message", "Awaiting buyer confirmation on yard gate-out timestamp.", t2),
            (c3_id, uid, uname, "Business Owner", "Status Update", "Complaint CMP-2026-1003 filed.", t3),
            (c3_id, uid, "System Admin", "Admin", "Resolution", "Amended HSN code to 8538 via ICEGATE supplement; clearance granted.", t3_res),
        ],
    )


def _seed_coco_demo(conn: sqlite3.Connection) -> None:
    """Idempotently backfill partner contact details and seed CO&CO coordination tasks."""
    conn.execute(
        """
        UPDATE providers
        SET contact_email = CASE
                WHEN contact_email = '' AND category != 'Electrical Business'
                THEN printf('dispatch-%d@relay360partners.in', id)
                ELSE contact_email
            END,
            contact_phone = CASE
                WHEN contact_phone = '' AND category != 'Electrical Business'
                THEN printf('+91-9820%06d', (id * 7919) % 999999)
                ELSE contact_phone
            END
        WHERE category != 'Electrical Business'
        """
    )

    if conn.execute("SELECT COUNT(*) FROM coco_coordination_tasks").fetchone()[0] > 0:
        return

    demo_user = conn.execute("SELECT id, name FROM users WHERE email = 'demo@relay360.in'").fetchone()
    if not demo_user:
        demo_user = conn.execute("SELECT id, name FROM users ORDER BY id ASC LIMIT 1").fetchone()
    if not demo_user:
        return
    uid = demo_user["id"]

    p_trans = conn.execute("SELECT id, name FROM providers WHERE category = 'Transporter' ORDER BY id ASC LIMIT 1").fetchone()
    p_wh = conn.execute("SELECT id, name FROM providers WHERE category = 'Warehouse' ORDER BY id ASC LIMIT 1").fetchone()
    ship1 = conn.execute("SELECT id, route FROM shipments WHERE user_id = ? ORDER BY id ASC LIMIT 1", (uid,)).fetchone()
    first_conn = conn.execute("SELECT id FROM connect_connections WHERE user_id = ? ORDER BY id ASC LIMIT 1", (uid,)).fetchone()

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    pick_a = (now_dt + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    deliv_a = (now_dt + timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M")
    pick_b = (now_dt + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")
    deliv_b = (now_dt + timedelta(hours=11)).strftime("%Y-%m-%dT%H:%M")

    conn.executemany(
        """
        INSERT INTO coco_coordination_tasks (
            task_code, user_id, connection_id, shipment_id, partner_id, partner_name,
            title, task_type, assigned_to, location, warehouse_name, warehouse_slot,
            transporter_schedule, pickup_time, delivery_time, status, handover_notes,
            conflict_flag, conflict_reason, approval_status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "COCO-2026-101",
                uid,
                first_conn["id"] if first_conn else None,
                ship1["id"] if ship1 else None,
                p_trans["id"] if p_trans else None,
                p_trans["name"] if p_trans else "Western Transport Services",
                "JNPT Gate-In Cross-Dock & Export Seal Handover",
                "Pickup Schedule",
                "Vikram Shinde (Fleet Lead)",
                "Panvel / Taloja ICD",
                p_wh["name"] if p_wh else "Konkan Reefer & Bonded Warehouse",
                "Bay-B04 (10:00–14:00)",
                "MH-12-TR-4402 · Chakan -> Panvel Express",
                pick_a,
                deliv_a,
                "In Progress",
                "Awaiting factory gate-out weighment slip for dock Bay-B04.",
                0,
                "",
                "Approved",
                now_iso,
                now_iso,
            ),
            (
                "COCO-2026-102",
                uid,
                first_conn["id"] if first_conn else None,
                None,
                p_trans["id"] if p_trans else None,
                p_trans["name"] if p_trans else "Western Transport Services",
                "Mumbai Consolidation Trailer Dock Overlap",
                "Warehouse Slot",
                "Priya Deshmukh (Warehouse Ops)",
                "Bhiwandi Logistics Park",
                p_wh["name"] if p_wh else "Konkan Reefer & Bonded Warehouse",
                "Bay-B04 (10:00–14:00)",
                "MH-04-TA-8810 · Secondary Shuttle",
                pick_b,
                deliv_b,
                "Handover Pending",
                "Overlapping Bay-B04 dock slot requires time re-slot or alternate bay.",
                1,
                "Warehouse Bay-B04 (10:00–14:00) overlaps with COCO-2026-101",
                "Pending",
                now_iso,
                now_iso,
            ),
        ],
    )

    if conn.execute("SELECT COUNT(*) FROM coco_notifications").fetchone()[0] == 0:
        conn.executemany(
            """
            INSERT INTO coco_notifications (user_id, category, title, message, is_read, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            [
                (uid, "Conflict Alert", "Schedule Overlap on Bay-B04", "COCO-2026-102 conflicts with COCO-2026-101 on Bay-B04 (10:00–14:00).", now_iso),
                (uid, "Task Assignment", "Handover Pending: COCO-2026-102", "Assigned to Priya Deshmukh — awaiting schedule approval.", now_iso),
            ],
        )


def _seed_freight_rate_sheet(conn: sqlite3.Connection) -> None:
    """Idempotently seed all 50 published indicative rate entries from the 13 Dec 2026 PDF sheet."""
    if conn.execute("SELECT COUNT(*) FROM freight_rate_entries").fetchone()[0] > 0:
        return

    now_iso = utc_now_iso()
    # Tuple format:
    # (entry_no, mode, orig_c, orig_city, orig_port, dest_c, dest_city, dest_port,
    #  lane_label, provider_name, unit, container_size, min_usd, max_usd, rate_label,
    #  rate_type, transit_days, validity_note, confidence_note, surcharges_note, source_name)
    extra_note = "Surcharges, customs, port charges & taxes extra or unconfirmed"
    toll_note = "Toll included; customs/loading/taxes extra if applicable"
    entries = [
        (1, "Sea", "India", "Mumbai", "JNPT / Nhava Sheva", "UAE", "Dubai", "Jebel Ali", "India to Dubai", "Onslog Sea Guide", "20ft", "20ft", 1299.0, 2706.0, "USD 1,299-2,706", "Estimated", 7, "Dec 2026", "May not include war surcharges (Hormuz crisis); verify", extra_note, "Source 1: Onslog India-UAE Sea Guide (2026)"),
        (2, "Sea", "India", "Mumbai", "JNPT / Nhava Sheva", "UAE", "Dubai", "Jebel Ali", "India to Dubai", "Onslog Sea Guide", "40ft", "40ft", 1948.0, 3788.0, "USD 1,948-3,788", "Estimated", 7, "Dec 2026", "May not include war surcharges (Hormuz crisis); verify", extra_note, "Source 1: Onslog India-UAE Sea Guide (2026)"),
        (3, "Air", "India", "Mumbai", "BOM", "UAE", "Dubai", "DXB", "India to Dubai", "International Shipping Cargo", "per kg", "per kg", 0.87, 1.62, "USD 0.87-1.62", "Estimated", 2, "Oct 2026", "Other sites quote far higher", extra_note, "Source 3: International Shipping Cargo (Oct 2026)"),
        (4, "Sea", "UAE", "Dubai", "Jebel Ali", "India", "Mumbai", "JNPT / Nhava Sheva", "Dubai to India", "Vortex Shipping", "20ft", "20ft", 550.0, 550.0, "USD 550", "Estimated", 8, "Sep 2026 (Verify)", "LOW CONFIDENCE in current Hormuz crisis", extra_note, "Source 2: Vortex Shipping Dubai-India (Sep 2026)"),
        (5, "Sea", "UAE", "Dubai", "Jebel Ali", "India", "Mumbai", "JNPT / Nhava Sheva", "Dubai to India", "Vortex Shipping", "40ft", "40ft", 850.0, 850.0, "USD 850", "Estimated", 8, "Sep 2026 (Verify)", "LOW CONFIDENCE in current Hormuz crisis", extra_note, "Source 2: Vortex Shipping Dubai-India (Sep 2026)"),
        (6, "Air", "UAE", "Dubai", "DXB", "India", "Mumbai", "BOM", "Dubai to India", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 2, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #6"),

        (7, "Sea", "India", "Mumbai", "JNPT / Mundra", "USA", "New York / Newark", "USNYC", "India to USA", "Suaid Global Ocean", "20ft", "20ft", 2000.0, 3500.0, "USD 2,000-3,500", "Estimated", 28, "Dec 2026", "Planning range, port to port", extra_note, "Source 4: Suaid Global Ocean Rates (Dec 2026)"),
        (8, "Sea", "India", "Mumbai", "JNPT / Mundra", "USA", "New York / Newark", "USNYC", "India to USA", "Warp / Suaid Global (40HC Live Range)", "40ft", "40ft / 40HC", 3000.0, 5500.0, "USD 3,000-5,500 (40HC live: 6,573-13,509)", "Estimated", 27, "Dec 2026", "Planning 3,000-5,500; 40HC live quote range 6,573-13,509 (src 5)", extra_note, "Sources 4 & 5: Suaid Global & Warp (Dec 2026)"),
        (9, "Air", "India", "Delhi / Mumbai", "DEL / BOM", "USA", "New York", "JFK", "India to USA", "GoFreight Air Guide", "per kg", "per kg", 4.50, 8.50, "USD 4.50-8.50", "Estimated", 4, "Dec 2026", "General cargo", extra_note, "Source 6: GoFreight India-USA Guide (2026)"),
        (10, "Sea", "USA", "Newark / NY", "USNYC", "India", "Mumbai", "JNPT / Nhava Sheva", "USA to India", "ExFreight Sea", "20ft", "20ft", 1800.0, 3500.0, "USD 1,800-3,500", "Estimated", 29, "Dec 2026", "Port to port", extra_note, "Source 7: ExFreight USA-India (2026)"),
        (11, "Sea", "USA", "Newark", "USNYC", "India", "Mumbai", "JNPT / Nhava Sheva", "USA to India", "Warp / ExFreight (40HC Newark)", "40ft", "40ft / 40HC", 2500.0, 5000.0, "USD 2,500-5,000 (40HC: 2,021-3,312)", "Estimated", 28, "Dec 2026", "40HC Newark quote 2,021-3,312 (src 8)", extra_note, "Sources 7 & 8: ExFreight & Warp (Dec 2026)"),
        (12, "Air", "USA", "New York", "JFK", "India", "Mumbai / Delhi", "BOM / DEL", "USA to India", "ExFreight Air", "per kg", "per kg", 4.00, 8.00, "USD 4.00-8.00", "Estimated", 4, "Dec 2026", "General cargo", extra_note, "Source 7: ExFreight USA-India (2026)"),

        (13, "Sea", "India", "Chennai / Mumbai", "INMAA / JNPT", "Australia", "Sydney / Melbourne", "AUSYD / AUMEL", "India to Australia", "Globy Indicative Offers", "20ft", "20ft", 1500.0, 2983.0, "USD 1,500-2,983", "Estimated", 21, "Nov-Dec 2026", "Listed offers; size split not clear", extra_note, "Source 9: Globy India-Australia (Nov-Dec 2026)"),
        (14, "Sea", "India", "Chennai / Mumbai", "INMAA / JNPT", "Australia", "Sydney / Melbourne", "AUSYD / AUMEL", "India to Australia", "Globy Indicative Offers", "40ft", "40ft", 1500.0, 2983.0, "USD 1,500-2,983", "Estimated", 21, "Nov-Dec 2026", "Listed offers; size split not clear", extra_note, "Source 9: Globy India-Australia (Nov-Dec 2026)"),
        (15, "Air", "India", "Mumbai / Bengaluru", "BOM / BLR", "Australia", "Sydney / Melbourne", "SYD / MEL", "India to Australia", "International Shipping Cargo", "per kg", "per kg", 4.87, 10.28, "USD 4.87-10.28", "Estimated", 3, "Dec 2026", "Indicative air freight", extra_note, "Source 10: International Shipping Cargo (2026)"),
        (16, "Sea", "Australia", "Sydney / Melbourne", "AUSYD / AUMEL", "India", "Chennai", "INMAA", "Australia to India", "CMA CGM (Sample Offer)", "20ft", "20ft", 1404.0, 1404.0, "USD 1,404", "Estimated", 19, "Nov-Dec 2026", "CMA CGM, Sydney/Melbourne to Chennai", extra_note, "Source 11: Globy Australia-India (Nov-Dec 2026)"),
        (17, "Sea", "Australia", "Sydney / Melbourne", "AUSYD / AUMEL", "India", "Chennai", "INMAA", "Australia to India", "Globy Sample Offers", "40ft", "40ft", 1250.0, 1408.0, "USD 1,250-1,408", "Estimated", 19, "Nov-Dec 2026", "Sample offers", extra_note, "Source 11: Globy Australia-India (Nov-Dec 2026)"),
        (18, "Air", "Australia", "Sydney", "SYD", "India", "Chennai / Mumbai", "MAA / BOM", "Australia to India", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 3, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #18"),

        (19, "Sea", "India", "Mumbai / Chennai", "JNPT / INMAA", "Japan", "Tokyo / Osaka", "JPTYO / JPOSA", "India to Japan", "ONE / Hapag / CMA CGM (Expired)", "20ft", "20ft", 345.0, 859.0, "USD 345-859", "Estimated", 18, "Oct 2026 (Expired)", "ONE/Hapag/CMA CGM; expired Oct offers — verify", extra_note, "Source 12: Globy India-Japan (Oct 2026, expired)"),
        (20, "Sea", "India", "Mumbai / Chennai", "JNPT / INMAA", "Japan", "Tokyo / Osaka", "JPTYO / JPOSA", "India to Japan", "Ocean Carrier Desk", "40ft", "40ft", None, None, "Quote needed", "Quote Needed", 18, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #20"),
        (21, "Air", "India", "Mumbai / Bengaluru", "BOM / BLR", "Japan", "Tokyo", "NRT", "India to Japan", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 3, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #21"),
        (22, "Sea", "Japan", "Tokyo / Osaka", "JPTYO / JPOSA", "India", "Chennai / Mumbai", "INMAA / JNPT", "Japan to India", "Ocean Carrier Desk", "20ft", "20ft", None, None, "Quote needed", "Quote Needed", 18, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #22"),
        (23, "Sea", "Japan", "Tokyo / Osaka", "JPTYO / JPOSA", "India", "Chennai / Mumbai", "INMAA / JNPT", "Japan to India", "Ocean Carrier Desk", "40ft", "40ft", None, None, "Quote needed", "Quote Needed", 18, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #23"),
        (24, "Air", "Japan", "Tokyo / Osaka", "NRT / KIX", "India", "Bengaluru", "BLR", "Japan to India", "Sea Air Cargo Systems", "per kg", "per kg", 3.79, 6.49, "USD 3.79-6.49", "Estimated", 3, "Mid 2026 (Verify)", "Tokyo/Osaka to Bengaluru", extra_note, "Source 13: Sea Air Cargo Systems (Mid 2026)"),

        (25, "Sea", "India", "Mumbai / Chennai", "JNPT / INMAA", "China", "Shanghai / Ningbo", "CNSHA / CNNGB", "India to China", "Ocean Carrier Desk", "20ft", "20ft", None, None, "Quote needed", "Quote Needed", 14, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #25"),
        (26, "Sea", "India", "Mumbai / Chennai", "JNPT / INMAA", "China", "Shanghai / Ningbo", "CNSHA / CNNGB", "India to China", "Ocean Carrier Desk", "40ft", "40ft", None, None, "Quote needed", "Quote Needed", 14, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #26"),
        (27, "Air", "India", "Mumbai / Delhi", "BOM / DEL", "China", "Shanghai", "PVG", "India to China", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 3, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #27"),
        (28, "Sea", "China", "Shanghai", "CNSHA", "India", "Mumbai", "JNPT / Nhava Sheva", "China to India", "SINO Shipping / Loadstar", "20ft", "20ft", 2250.0, 2250.0, "USD 2,250", "Estimated", 15, "Dec 2026", "Another source: about USD 3,700 in Sep (src 15)", extra_note, "Sources 14 & 15: SINO Shipping & Loadstar"),
        (29, "Sea", "China", "Shanghai", "CNSHA", "India", "Mumbai", "Nhava Sheva", "China to India", "Loadstar Spot", "40ft", "40ft", 3850.0, 3850.0, "USD 3,850", "Estimated", 15, "28 Sep 2026 (Verify)", "Shanghai to Nhava Sheva, 28 Sep spot", extra_note, "Source 15: Loadstar via Sourcing Center"),
        (30, "Air", "China", "Shanghai", "PVG", "India", "Mumbai / Delhi", "BOM / DEL", "China to India", "SINO Shipping Air", "per kg", "per kg", 6.80, 6.80, "USD 6.80", "Estimated", 3, "Dec 2026", "Published average rate per kg", extra_note, "Source 14: SINO Shipping (Dec 2026)"),

        (31, "Sea", "UK", "London Gateway / Felixstowe", "GBFXT", "India", "Mumbai", "JNPT / Nhava Sheva", "UK to India", "Hapag-Lloyd (Globy Old Listing)", "20ft", "20ft", 487.0, 680.0, "USD 487-680", "Estimated", 23, "Old Indicative (Verify)", "Hapag-Lloyd listing; old indicative, verify", extra_note, "Source 16: Globy UK-India"),
        (32, "Sea", "UK", "London Gateway", "GBFXT", "India", "Mumbai", "JNPT", "UK to India", "Ocean Carrier Desk", "40ft", "40ft", None, None, "Quote needed", "Quote Needed", 23, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #32"),
        (33, "Air", "UK", "London", "LHR", "India", "Mumbai / Delhi", "BOM / DEL", "UK to India", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 2, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #33"),
        (34, "Sea", "France", "Le Havre", "FRLEH", "India", "Mumbai", "JNPT", "France to India", "Deliv France-India", "20ft", "20ft", 2100.0, 4600.0, "USD 2,100-4,600", "Estimated", 24, "Late 2025 (Verify)", "Household goods estimate", extra_note, "Source 17: Deliv France-India"),
        (35, "Sea", "France", "Le Havre", "FRLEH", "India", "Mumbai", "JNPT", "France to India", "Deliv France-India", "40ft", "40ft", 3700.0, 6900.0, "USD 3,700-6,900", "Estimated", 24, "Late 2025 (Verify)", "Household goods estimate", extra_note, "Source 17: Deliv France-India"),
        (36, "Air", "France", "Paris", "CDG", "India", "Mumbai / Delhi", "BOM / DEL", "France to India", "Air Freight Desk", "per kg", "per kg", None, None, "Quote needed", "Quote Needed", 2, "Verify with carrier", "No usable published rate found", extra_note, "Published Sheet Row #36"),
        (37, "Sea", "India", "Mumbai", "JNPT", "USA", "New York", "USNYC", "India to USA", "Suaid Global LCL", "LCL per CBM", "LCL", 85.0, 160.0, "USD 85-160", "Estimated", 30, "Dec 2026", "Port to port LCL per CBM", extra_note, "Source 4: Suaid Global Ocean Rates (Dec 2026)"),

        (38, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: Tata Ace / pickup", "TruckGuru Rate Card", "per km", "Tata Ace / pickup", 0.28, 0.31, "USD 0.28-0.31/km", "Estimated", 1, "Oct 2026", "Domestic India leg rate card (INR @ 92.4)", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (39, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 14ft (3.5 t)", "TruckGuru Rate Card", "per km", "14ft (3.5 t)", 0.34, 0.38, "USD 0.34-0.38/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (40, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 17ft (5 t)", "TruckGuru Rate Card", "per km", "17ft (5 t)", 0.37, 0.40, "USD 0.37-0.40/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (41, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 19ft (7 t)", "TruckGuru Rate Card", "per km", "19ft (7 t)", 0.40, 0.44, "USD 0.40-0.44/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (42, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 20ft container (6.5 t)", "TruckGuru Rate Card", "per km", "20ft", 0.44, 0.49, "USD 0.44-0.49/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (43, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 32ft container (7-8 t)", "TruckGuru Rate Card", "per km", "32ft", 0.60, 0.63, "USD 0.60-0.63/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (44, "Truck", "India", "Domestic Pan-India", "Local Hub", "India", "Domestic Pan-India", "Port / City", "India domestic: 32ft container (16 t)", "TruckGuru Rate Card", "per km", "32ft Heavy", 0.84, 0.92, "USD 0.84-0.92/km", "Estimated", 2, "Oct 2026", "Domestic India leg rate card", toll_note, "Source 18: TruckGuru Rate Card (Oct 2026)"),
        (45, "Truck", "India", "Mumbai", "Mumbai Hub", "India", "Delhi", "Delhi ICD", "Mumbai to Delhi, 14ft", "TruckGuru Freight Index", "per trip", "14ft", 503.0, 547.0, "USD 503-547", "Estimated", 3, "5 Dec 2026", "Toll included", "Toll included; loading/taxes extra", "Source 19: TruckGuru Freight Index (5 Dec 2026)"),
        (46, "Truck", "India", "Mumbai", "Mumbai Hub", "India", "Delhi", "Delhi ICD", "Mumbai to Delhi, 20ft container", "TruckGuru Freight Index", "per trip", "20ft", 647.0, 703.0, "USD 647-703", "Estimated", 3, "5 Dec 2026", "Toll included", "Toll included; loading/taxes extra", "Source 19: TruckGuru Freight Index (5 Dec 2026)"),
        (47, "Truck", "India", "Chennai", "Chennai Port", "India", "Hyderabad", "Hyderabad ICD", "Chennai to Hyderabad, 20ft cont.", "TruckGuru Cost Per Tonne", "per trip", "20ft", 279.0, 307.0, "USD 279-307", "Estimated", 2, "Dec 2026", "6 t load, toll included", "Toll included; loading/taxes extra", "Source 20: TruckGuru Cost Per Tonne (2026)"),

        (48, "Rail", "India", "Domestic Rail", "Rail Siding", "India", "Domestic Rail", "ICD Terminal", "India: bulk cement tank container", "Indian Rail Bulk Rate", "per gross t-km", "Tank Container", 0.0092, 0.0092, "USD 0.0092/t-km", "Estimated", 3, "Early 2026", "Special commodity rate", extra_note, "Source 21: Construction World (Early 2026)"),
        (49, "Rail", "India", "Domestic Rail", "ICD / Port", "India", "Domestic Rail", "JNPT / Mundra ICD", "India: CONCOR export-import", "CONCOR EXIM Rail", "per TEU", "20ft", 292.0, 292.0, "USD 292", "Estimated", 3, "2026", "Average revenue, NOT a tariff (domestic port leg)", extra_note, "Source 22: CONCOR Q2 Earnings Summary"),
        (50, "Rail", "India", "Domestic Rail", "ICD Terminal", "India", "Domestic Rail", "ICD Terminal", "India: CONCOR domestic", "CONCOR Domestic Rail", "per TEU", "20ft", 617.0, 628.0, "USD 617-628", "Estimated", 4, "2026", "Average revenue, NOT a tariff (domestic leg)", extra_note, "Source 22: CONCOR Q2 Earnings Summary"),
    ]

    conn.executemany(
        """
        INSERT INTO freight_rate_entries (
            entry_no, mode, origin_country, origin_city, origin_port,
            dest_country, dest_city, dest_port, lane_label, provider_name,
            unit, container_size, rate_min_usd, rate_max_usd, rate_label,
            rate_type, transit_days, validity_note, confidence_note,
            surcharges_note, source_name, source_type, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Published Rate Sheet', ?)
        """,
        [(*row, now_iso) for row in entries],
    )
