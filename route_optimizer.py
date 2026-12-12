"""Smart Route Planning & Multi-Factor Optimization Engine for RELAY360.

Integrates live public APIs (OpenStreetMap Nominatim geocoding, OSRM routing,
Open-Meteo weather, plus optional OpenWeatherMap / TomTom traffic keys) with
graceful, deterministic simulated fallbacks when offline or in test mode.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Optional

# Major Indian freight & logistics hubs (latitude, longitude)
HUB_COORDINATES: dict[str, tuple[float, float]] = {
    "mumbai": (19.0760, 72.8777),
    "jnpa": (18.9499, 72.9506),
    "nhava sheva": (18.9499, 72.9506),
    "navi mumbai": (19.0330, 73.0297),
    "thane": (19.2183, 72.9781),
    "bhiwandi": (19.2813, 73.0483),
    "panvel": (18.9894, 73.1175),
    "vashi": (19.0771, 72.9986),
    "nashik": (19.9975, 73.7898),
    "igatpuri": (19.6967, 73.5625),
    "sinnar": (19.8453, 73.9985),
    "pune": (18.5204, 73.8567),
    "lonavala": (18.7557, 73.4091),
    "chakan": (18.7606, 73.8636),
    "satara": (17.6805, 74.0183),
    "kolhapur": (16.7050, 74.2433),
    "delhi": (28.6139, 77.2090),
    "new delhi": (28.6139, 77.2090),
    "gurugram": (28.4595, 77.0266),
    "noida": (28.5355, 77.3910),
    "jaipur": (26.9124, 75.7873),
    "agra": (27.1767, 78.0081),
    "surat": (21.1702, 72.8311),
    "vapi": (20.3893, 72.9106),
    "vadodara": (22.3072, 73.1812),
    "bharuch": (21.7051, 72.9959),
    "ahmedabad": (23.0225, 72.5714),
    "rajkot": (22.3039, 70.8022),
    "bengaluru": (12.9716, 77.5946),
    "bangalore": (12.9716, 77.5946),
    "hubballi": (15.3647, 75.1240),
    "belagavi": (15.8497, 74.4977),
    "chennai": (13.0827, 80.2707),
    "vellore": (12.9165, 79.1325),
    "krishnagiri": (12.5186, 78.2137),
    "hyderabad": (17.3850, 78.4867),
    "solapur": (17.6599, 75.9064),
    "nagpur": (21.1458, 79.0882),
    "indore": (22.7196, 75.8577),
    "bhopal": (23.2599, 77.4126),
    "kolkata": (22.5726, 88.3639),
    "kochi": (9.9312, 76.2673),
    "coimbatore": (11.0168, 76.9558),
    "visakhapatnam": (17.6868, 83.2185),
    "chandigarh": (30.7333, 76.7794),
    "ludhiana": (30.9010, 75.8573),
    "lucknow": (26.8467, 80.9462),
}

VEHICLE_SPECS: dict[str, dict[str, Any]] = {
    "Light Commercial (LCV)": {
        "base_kmpl": 11.2,
        "toll_multiplier": 0.65,
        "hourly_op_cost": 320,
        "max_tonnes": 3.5,
        "axle_tonnes": 6.5,
        "speed_factor": 1.06,
        "reefer_l_hr": 0.0,
    },
    "Medium Truck (16T)": {
        "base_kmpl": 5.8,
        "toll_multiplier": 1.0,
        "hourly_op_cost": 480,
        "max_tonnes": 16.0,
        "axle_tonnes": 16.5,
        "speed_factor": 1.0,
        "reefer_l_hr": 0.0,
    },
    "Heavy Trailer (32T)": {
        "base_kmpl": 3.6,
        "toll_multiplier": 1.55,
        "hourly_op_cost": 690,
        "max_tonnes": 32.0,
        "axle_tonnes": 28.0,
        "speed_factor": 0.88,
        "reefer_l_hr": 0.0,
    },
    "Reefer Truck (Cold Chain)": {
        "base_kmpl": 4.6,
        "toll_multiplier": 1.15,
        "hourly_op_cost": 620,
        "max_tonnes": 14.0,
        "axle_tonnes": 16.5,
        "speed_factor": 0.96,
        "reefer_l_hr": 2.2,
    },
}

PRIORITY_WEIGHTS: dict[str, tuple[float, float, float]] = {
    "balanced": (0.40, 0.35, 0.25),      # cost, time, safety
    "lowest_cost": (0.65, 0.20, 0.15),
    "fastest_time": (0.25, 0.60, 0.15),
    "lowest_risk": (0.20, 0.20, 0.60),
}

# Rich multi-route corridor definitions for major Indian freight pairs.
# Keys are frozenset of lowercase city names. Each entry defines 3 candidate routes.
KNOWN_CORRIDOR_ALTERNATIVES: dict[frozenset[str], dict[str, Any]] = {
    frozenset({"nashik", "jnpa"}): {
        "origin": "Nashik",
        "destination": "JNPA",
        "routes": [
            {
                "code": "NH-160",
                "name": "NH-160 Igatpuri Ghat Express",
                "style": "primary",
                "via": ["Igatpuri", "Shahapur", "Bhiwandi", "Panvel"],
                "distance_km": 195.0,
                "base_speed_kmh": 49,
                "base_toll": 680,
                "surface": "4-Lane Asphalt Highway & Ghat",
                "road_quality": 76,
                "road_status": "Ghat Gradient Caution",
                "fuel_grade_factor": 1.07,
                "congestion_base": 58,
                "bottleneck": "Kasara Ghat steep grade & Bhiwandi junction bottleneck",
                "restrictions": ["Heavy vehicle Ghat speed limit 35 km/h", "Bhiwandi peak-hour crawl"],
                "max_axle_tonnes": 26.0,
                "curfew_penalty_min": 22,
            },
            {
                "code": "SAMRUDDHI-JNPT",
                "name": "Samruddhi Freight Bypass Corridor",
                "style": "bypass",
                "via": ["Sinnar", "Ghoti Bypass", "Kalyan Ring", "Panvel"],
                "distance_km": 204.0,
                "base_speed_kmh": 59,
                "base_toll": 840,
                "surface": "6-Lane Concrete Expressway",
                "road_quality": 94,
                "road_status": "Good",
                "fuel_grade_factor": 0.94,
                "congestion_base": 22,
                "bottleneck": "Smooth freight bypass; minimal plaza wait at Panvel",
                "restrictions": ["24x7 Commercial Freight Permitted"],
                "max_axle_tonnes": 36.0,
                "curfew_penalty_min": 0,
            },
            {
                "code": "SH-44-ALT",
                "name": "Thane-Wada Economical State Link",
                "style": "economical",
                "via": ["Trimbak", "Wada", "Thane", "Vashi"],
                "distance_km": 228.0,
                "base_speed_kmh": 38,
                "base_toll": 210,
                "surface": "2-Lane State Highway",
                "road_quality": 58,
                "road_status": "Fair / Surface Patches",
                "fuel_grade_factor": 1.18,
                "congestion_base": 72,
                "bottleneck": "Thane Ghodbunder heavy-truck bottleneck & urban signals",
                "restrictions": ["No-Entry 08:00–11:00 & 17:00–21:00 Thane City", "Max Axle 18.5t"],
                "max_axle_tonnes": 18.5,
                "curfew_penalty_min": 40,
            },
        ],
    },
    frozenset({"mumbai", "delhi"}): {
        "origin": "Mumbai",
        "destination": "Delhi",
        "routes": [
            {
                "code": "NH-48",
                "name": "NH-48 Golden Quadrilateral Mainline",
                "style": "primary",
                "via": ["Vapi", "Surat", "Vadodara", "Jaipur", "Gurugram"],
                "distance_km": 1415.0,
                "base_speed_kmh": 54,
                "base_toll": 3450,
                "surface": "6-Lane Asphalt Highway",
                "road_quality": 82,
                "road_status": "Good / Heavy Freight Volume",
                "fuel_grade_factor": 1.03,
                "congestion_base": 54,
                "bottleneck": "Surat-Bharuch Narmada bridge & Gurugram Kherki Daula toll",
                "restrictions": ["Delhi NCR BS-VI Diesel Restriction (Night Entry)"],
                "max_axle_tonnes": 32.0,
                "curfew_penalty_min": 35,
            },
            {
                "code": "NE-4-DME",
                "name": "Delhi-Mumbai Greenfield Express Corridor",
                "style": "bypass",
                "via": ["Vadodara", "Ratlam", "Kota", "Sohna"],
                "distance_km": 1350.0,
                "base_speed_kmh": 66,
                "base_toll": 4120,
                "surface": "8-Lane Access-Controlled Expressway",
                "road_quality": 96,
                "road_status": "Optimal",
                "fuel_grade_factor": 0.92,
                "congestion_base": 18,
                "bottleneck": "Clear access-controlled highway with dedicated truck bays",
                "restrictions": ["24x7 Freight Corridor (FASTag Mandatory)"],
                "max_axle_tonnes": 40.0,
                "curfew_penalty_min": 0,
            },
            {
                "code": "NH-52-ALT",
                "name": "Indore-Agra Central Toll-Saver Route",
                "style": "economical",
                "via": ["Nashik", "Indore", "Gwalior", "Agra"],
                "distance_km": 1495.0,
                "base_speed_kmh": 45,
                "base_toll": 1890,
                "surface": "4-Lane Mixed Highway",
                "road_quality": 66,
                "road_status": "Fair / Roadwork near Gwalior",
                "fuel_grade_factor": 1.14,
                "congestion_base": 46,
                "bottleneck": "Sendhwa Ghat climb & Agra inner-ring congestion",
                "restrictions": ["Agra No-Entry 07:00–22:00", "Max Axle 22.0t"],
                "max_axle_tonnes": 22.0,
                "curfew_penalty_min": 45,
            },
        ],
    },
    frozenset({"pune", "bengaluru"}): {
        "origin": "Pune",
        "destination": "Bengaluru",
        "routes": [
            {
                "code": "NH-48",
                "name": "NH-48 Satara-Kolhapur-Hubballi Direct",
                "style": "primary",
                "via": ["Satara", "Kolhapur", "Belagavi", "Hubballi"],
                "distance_km": 840.0,
                "base_speed_kmh": 55,
                "base_toll": 2180,
                "surface": "6-Lane Concrete & Asphalt",
                "road_quality": 85,
                "road_status": "Good",
                "fuel_grade_factor": 1.0,
                "congestion_base": 36,
                "bottleneck": "Khed-Shivapur toll plaza & Nelamangala Bengaluru entry",
                "restrictions": ["Bengaluru Outer Ring Peak Restriction 08:00–11:00"],
                "max_axle_tonnes": 32.0,
                "curfew_penalty_min": 18,
            },
            {
                "code": "NH-48-BYPASS",
                "name": "NH-48 Freight Ring & Tumakuru Bypass",
                "style": "bypass",
                "via": ["Satara", "Belagavi", "Hubballi", "Tumakuru Bypass"],
                "distance_km": 856.0,
                "base_speed_kmh": 61,
                "base_toll": 2290,
                "surface": "6-Lane Highway + Dedicated Ring",
                "road_quality": 91,
                "road_status": "Optimal",
                "fuel_grade_factor": 0.95,
                "congestion_base": 20,
                "bottleneck": "Minimal delay via Tumakuru-Dabaspete industrial ring",
                "restrictions": ["24x7 Industrial Freight Permitted"],
                "max_axle_tonnes": 38.0,
                "curfew_penalty_min": 0,
            },
            {
                "code": "NH-65-50",
                "name": "Solapur-Vijayapura Inland Alternate",
                "style": "economical",
                "via": ["Solapur", "Vijayapura", "Chitradurga"],
                "distance_km": 925.0,
                "base_speed_kmh": 46,
                "base_toll": 1240,
                "surface": "2/4-Lane Highway",
                "road_quality": 64,
                "road_status": "Fair / Crosswind Corridor",
                "fuel_grade_factor": 1.12,
                "congestion_base": 32,
                "bottleneck": "Single-carriageway stretches near Vijayapura",
                "restrictions": ["Max Axle 20.0t on Bhima River Bridge"],
                "max_axle_tonnes": 20.0,
                "curfew_penalty_min": 25,
            },
        ],
    },
    frozenset({"mumbai", "pune"}): {
        "origin": "Mumbai",
        "destination": "Pune",
        "routes": [
            {
                "code": "YCEW",
                "name": "Yashwantrao Chavan Mumbai-Pune Expressway",
                "style": "bypass",
                "via": ["Panvel", "Khalapur", "Lonavala"],
                "distance_km": 150.0,
                "base_speed_kmh": 64,
                "base_toll": 680,
                "surface": "6-Lane Concrete Expressway",
                "road_quality": 93,
                "road_status": "Good / Ghat Lane Discipline",
                "fuel_grade_factor": 0.96,
                "congestion_base": 26,
                "bottleneck": "Bor Ghat weekend volume at Khandala",
                "restrictions": ["Heavy vehicles restricted to leftmost lane in Ghat"],
                "max_axle_tonnes": 34.0,
                "curfew_penalty_min": 0,
            },
            {
                "code": "NH-48-OLD",
                "name": "Old Mumbai-Pune Highway (NH-48)",
                "style": "primary",
                "via": ["Thane", "Khopoli", "Lonavala", "Chakan"],
                "distance_km": 164.0,
                "base_speed_kmh": 42,
                "base_toll": 260,
                "surface": "4-Lane Asphalt Highway",
                "road_quality": 70,
                "road_status": "Congested / Mixed Traffic",
                "fuel_grade_factor": 1.11,
                "congestion_base": 64,
                "bottleneck": "Khopoli industrial crossings & steep old ghat hairpin turns",
                "restrictions": ["Peak-Hour City Curfew near Pimpri-Chinchwad"],
                "max_axle_tonnes": 22.0,
                "curfew_penalty_min": 28,
            },
            {
                "code": "SH-79-ALT",
                "name": "Malshej-Chakan Freight Alternate",
                "style": "economical",
                "via": ["Bhiwandi", "Murbad", "Chakan"],
                "distance_km": 198.0,
                "base_speed_kmh": 37,
                "base_toll": 110,
                "surface": "2-Lane Ghat Highway",
                "road_quality": 56,
                "road_status": "Monsoon Landslide Watch",
                "fuel_grade_factor": 1.21,
                "congestion_base": 40,
                "bottleneck": "Steep elevation climb & narrow bridge segments",
                "restrictions": ["Max Axle 16.5t", "Night Fog / Landslide Advisory"],
                "max_axle_tonnes": 16.5,
                "curfew_penalty_min": 20,
            },
        ],
    },
    frozenset({"ahmedabad", "mumbai"}): {
        "origin": "Ahmedabad",
        "destination": "Mumbai",
        "routes": [
            {
                "code": "NE-1-NH48",
                "name": "NE-1 Vadodara Expressway + NH-48",
                "style": "bypass",
                "via": ["Vadodara", "Bharuch", "Surat", "Vapi"],
                "distance_km": 525.0,
                "base_speed_kmh": 60,
                "base_toll": 1540,
                "surface": "6-Lane Concrete & Asphalt",
                "road_quality": 90,
                "road_status": "Good",
                "fuel_grade_factor": 0.96,
                "congestion_base": 28,
                "bottleneck": "Light queue at Bharuch toll plaza",
                "restrictions": ["24x7 Commercial Freight Corridor"],
                "max_axle_tonnes": 36.0,
                "curfew_penalty_min": 0,
            },
            {
                "code": "NH-48-COAST",
                "name": "NH-48 Direct Coastal Freight",
                "style": "primary",
                "via": ["Anand", "Surat", "Navsari", "Thane"],
                "distance_km": 542.0,
                "base_speed_kmh": 48,
                "base_toll": 1180,
                "surface": "4-Lane Asphalt Highway",
                "road_quality": 74,
                "road_status": "Heavy Freight Density",
                "fuel_grade_factor": 1.07,
                "congestion_base": 62,
                "bottleneck": "Valsad-Manor heavy truck convoy & Thane entry curfew",
                "restrictions": ["Mumbai Entry Restriction 07:00–11:00"],
                "max_axle_tonnes": 26.0,
                "curfew_penalty_min": 32,
            },
            {
                "code": "SH-6-ALT",
                "name": "Godhra-Nashik-Bhiwandi Toll-Saver",
                "style": "economical",
                "via": ["Godhra", "Saputara", "Nashik", "Bhiwandi"],
                "distance_km": 612.0,
                "base_speed_kmh": 41,
                "base_toll": 590,
                "surface": "2-Lane State Highway",
                "road_quality": 60,
                "road_status": "Ghat Curves / Fair",
                "fuel_grade_factor": 1.19,
                "congestion_base": 38,
                "bottleneck": "Saputara Ghat gradient increases fuel burn",
                "restrictions": ["Max Axle 18.0t", "No Hazmat through Saputara"],
                "max_axle_tonnes": 18.0,
                "curfew_penalty_min": 25,
            },
        ],
    },
}


def _http_get_json(url: str, timeout: float = 2.5) -> Optional[dict[str, Any] | list[Any]]:
    """Fetch JSON over HTTP/HTTPS with strict timeout and User-Agent; returns None on any error."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "RELAY360-SmartRoute/1.0 (+https://relay360.in)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance between two coordinates in kilometers."""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def _deterministic_coord(name: str) -> tuple[float, float]:
    """Generate deterministic coordinates inside India for unrecognized place names."""
    digest = hashlib.sha256(name.strip().lower().encode("utf-8")).hexdigest()
    lat = 13.0 + (int(digest[:4], 16) / 65535.0) * 15.0
    lng = 73.0 + (int(digest[4:8], 16) / 65535.0) * 11.0
    return round(lat, 4), round(lng, 4)


def geocode_location(location: str, allow_external: bool = True) -> dict[str, Any]:
    """Resolve a city/hub name to coordinates using built-in hubs or Nominatim API."""
    clean = location.strip()
    key = clean.lower()

    if key in HUB_COORDINATES:
        lat, lng = HUB_COORDINATES[key]
        return {"name": clean, "lat": lat, "lng": lng, "source": "Hub Index"}

    for hub_key, coords in HUB_COORDINATES.items():
        if hub_key in key or key in hub_key:
            return {"name": clean, "lat": coords[0], "lng": coords[1], "source": "Hub Index"}

    if allow_external:
        q = urllib.parse.quote(f"{clean}, India")
        url = f"https://nominatim.openstreetmap.org/search?format=json&limit=1&q={q}"
        data = _http_get_json(url, timeout=2.5)
        if isinstance(data, list) and data:
            try:
                lat = float(data[0]["lat"])
                lng = float(data[0]["lon"])
                return {"name": clean, "lat": round(lat, 5), "lng": round(lng, 5), "source": "Nominatim Live"}
            except (KeyError, TypeError, ValueError):
                pass

    lat, lng = _deterministic_coord(clean)
    return {"name": clean, "lat": lat, "lng": lng, "source": "Simulated Geocoder"}


def _downsample_coords(coords: list[list[float]], max_points: int = 90) -> list[list[float]]:
    """Reduce dense OSRM polylines while keeping start/end points exact."""
    if len(coords) <= max_points:
        return coords
    step = (len(coords) - 1) / (max_points - 1)
    sampled = [coords[round(i * step)] for i in range(max_points - 1)]
    sampled.append(coords[-1])
    return sampled


def _fetch_osrm_alternatives(
    orig: dict[str, Any], dest: dict[str, Any], allow_external: bool
) -> tuple[list[dict[str, Any]], str]:
    """Query OSRM public driving API for real road geometry and distances."""
    if not allow_external:
        return [], "Simulated Corridor Graph"

    url = (
        f"https://router.project-osrm.org/route/v1/driving/"
        f"{orig['lng']},{orig['lat']};{dest['lng']},{dest['lat']}"
        f"?alternatives=3&overview=full&geometries=geojson"
    )
    data = _http_get_json(url, timeout=3.0)
    if isinstance(data, dict) and data.get("code") == "Ok" and data.get("routes"):
        parsed = []
        for r in data["routes"][:3]:
            raw_coords = r.get("geometry", {}).get("coordinates", [])
            # OSRM returns [lng, lat]; convert to [lat, lng] for Leaflet
            latlngs = _downsample_coords([[round(c[1], 5), round(c[0], 5)] for c in raw_coords])
            parsed.append(
                {
                    "distance_km": round(float(r.get("distance", 0)) / 1000.0, 1),
                    "duration_min": max(15, round(float(r.get("duration", 0)) / 60.0)),
                    "geometry": latlngs,
                }
            )
        return parsed, "OSRM Live"

    return [], "Simulated Corridor Graph"


def _wmo_to_condition(code: int, rain_mm: float, wind_kmh: float, visibility_km: float) -> str:
    """Map WMO weather interpretation codes to logistics weather categories."""
    if rain_mm >= 8.0 or code in {65, 82, 95, 96, 99}:
        return "Heavy Rain"
    if rain_mm > 0.2 or code in {51, 53, 55, 61, 63, 80, 81}:
        return "Light Rain"
    if visibility_km <= 2.5 or code in {45, 48}:
        return "Fog / Low Visibility"
    if wind_kmh >= 34:
        return "Gusty Winds"
    if code in {1, 2, 3}:
        return "Partly Cloudy"
    return "Clear"


def _fetch_weather_snapshot(
    lat: float,
    lng: float,
    route_style: str,
    scenario: str,
    allow_external: bool,
) -> dict[str, Any]:
    """Fetch live weather from Open-Meteo (or OpenWeatherMap) with simulated fallback."""
    if scenario == "auto" and allow_external:
        ow_key = os.environ.get("OPENWEATHER_API_KEY", "").strip()
        if ow_key:
            ow_url = (
                f"https://api.openweathermap.org/data/2.5/weather?"
                f"lat={lat}&lon={lng}&appid={urllib.parse.quote(ow_key)}&units=metric"
            )
            ow_data = _http_get_json(ow_url, timeout=2.5)
            if isinstance(ow_data, dict) and "main" in ow_data:
                main = ow_data["main"]
                wind_kmh = round(float(ow_data.get("wind", {}).get("speed", 3.5)) * 3.6)
                vis_km = round(float(ow_data.get("visibility", 9500)) / 1000.0, 1)
                rain_mm = float(ow_data.get("rain", {}).get("1h", 0.0))
                desc = str(ow_data.get("weather", [{}])[0].get("main", "Clear"))
                cond = "Heavy Rain" if rain_mm >= 8 else ("Light Rain" if rain_mm > 0 else desc)
                return {
                    "condition": cond,
                    "tempC": round(float(main.get("temp", 28.0)), 1),
                    "windKmh": wind_kmh,
                    "visibilityKm": vis_km,
                    "rainMmHr": round(rain_mm, 1),
                    "source": "OpenWeather Live",
                }

        om_url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lng}"
            f"&current=temperature_2m,relative_humidity_2m,precipitation,rain,weather_code,wind_speed_10m,visibility"
        )
        om_data = _http_get_json(om_url, timeout=2.5)
        if isinstance(om_data, dict) and isinstance(om_data.get("current"), dict):
            cur = om_data["current"]
            temp_c = round(float(cur.get("temperature_2m", 28.5)), 1)
            wind_kmh = round(float(cur.get("wind_speed_10m", 14.0)))
            rain_mm = round(float(cur.get("rain", cur.get("precipitation", 0.0)) or 0.0), 1)
            vis_km = round(float(cur.get("visibility", 9500.0) or 9500.0) / 1000.0, 1)
            code = int(cur.get("weather_code", 0) or 0)
            cond = _wmo_to_condition(code, rain_mm, wind_kmh, vis_km)
            return {
                "condition": cond,
                "tempC": temp_c,
                "windKmh": wind_kmh,
                "visibilityKm": vis_km,
                "rainMmHr": rain_mm,
                "source": "Open-Meteo Live",
            }

    # Simulated realistic weather engine (reacts to scenario and route corridor)
    if scenario == "monsoon":
        if route_style == "bypass":
            return {"condition": "Light Rain", "tempC": 24.8, "windKmh": 22, "visibilityKm": 6.8, "rainMmHr": 3.4, "source": "Simulated Weather"}
        if route_style == "primary":
            return {"condition": "Heavy Rain", "tempC": 22.9, "windKmh": 34, "visibilityKm": 3.2, "rainMmHr": 14.8, "source": "Simulated Weather"}
        return {"condition": "Heavy Monsoon", "tempC": 22.1, "windKmh": 41, "visibilityKm": 2.1, "rainMmHr": 21.5, "source": "Simulated Weather"}

    if scenario == "heatwave":
        return {"condition": "Heatwave", "tempC": 42.4 if route_style != "bypass" else 40.2, "windKmh": 18, "visibilityKm": 8.8, "rainMmHr": 0.0, "source": "Simulated Weather"}

    if scenario == "fog":
        vis = 5.5 if route_style == "bypass" else (2.4 if route_style == "primary" else 1.6)
        return {"condition": "Fog / Low Visibility" if vis < 3.0 else "Light Mist", "tempC": 16.4, "windKmh": 8, "visibilityKm": vis, "rainMmHr": 0.0, "source": "Simulated Weather"}

    # Default auto-fallback / clear corridor conditions with realistic regional nuance
    seed = int(abs(lat * 100 + lng * 10)) % 10
    if route_style == "economical" and seed >= 6:
        return {"condition": "Light Rain", "tempC": 26.2, "windKmh": 21, "visibilityKm": 6.4, "rainMmHr": 2.6, "source": "Simulated Weather"}
    if route_style == "primary" and seed >= 8:
        return {"condition": "Gusty Winds", "tempC": 29.8, "windKmh": 32, "visibilityKm": 7.9, "rainMmHr": 0.0, "source": "Simulated Weather"}
    return {
        "condition": "Clear",
        "tempC": round(27.0 + (seed % 5) * 1.1, 1),
        "windKmh": 11 + (seed % 7),
        "visibilityKm": 9.8,
        "rainMmHr": 0.0,
        "source": "Simulated Weather",
    }


def _fetch_traffic_snapshot(
    lat: float,
    lng: float,
    base_congestion: int,
    route_style: str,
    scenario: str,
    allow_external: bool,
) -> dict[str, Any]:
    """Fetch live TomTom traffic flow if configured, else use time-of-day simulated model."""
    if scenario == "auto" and allow_external:
        tomtom_key = os.environ.get("TOMTOM_API_KEY", "").strip()
        if tomtom_key:
            url = (
                f"https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/json"
                f"?point={lat},{lng}&key={urllib.parse.quote(tomtom_key)}"
            )
            data = _http_get_json(url, timeout=2.5)
            flow = data.get("flowSegmentData") if isinstance(data, dict) else None
            if isinstance(flow, dict) and flow.get("freeFlowSpeed"):
                cur_spd = float(flow.get("currentSpeed", flow["freeFlowSpeed"]))
                free_spd = max(1.0, float(flow["freeFlowSpeed"]))
                ratio = max(0.0, min(1.0, 1.0 - (cur_spd / free_spd)))
                pct = int(round(ratio * 100))
                level = "Severe" if pct >= 65 else ("Heavy" if pct >= 45 else ("Moderate" if pct >= 25 else "Low"))
                return {"congestionPct": pct, "level": level, "source": "TomTom Live"}

    # Time-of-day realistic traffic multiplier
    hour = datetime.now(timezone.utc).hour
    peak_boost = 14 if hour in {3, 4, 5, 11, 12, 13, 14} else 0
    if scenario == "peak_traffic":
        peak_boost = 28 if route_style != "bypass" else 6
    elif scenario == "clear":
        peak_boost = -10

    pct = max(8, min(92, base_congestion + peak_boost))
    level = "Severe" if pct >= 68 else ("Heavy" if pct >= 48 else ("Moderate" if pct >= 26 else "Low"))
    return {"congestionPct": pct, "level": level, "source": "Simulated Live Traffic"}


def _build_curved_polyline(
    orig: dict[str, Any],
    dest: dict[str, Any],
    waypoints: list[dict[str, Any]],
    arc_offset: float,
) -> list[list[float]]:
    """Build a smooth multi-point polyline through waypoints for interactive mapping."""
    points = [{"lat": orig["lat"], "lng": orig["lng"]}, *waypoints, {"lat": dest["lat"], "lng": dest["lng"]}]
    poly: list[list[float]] = []
    for idx in range(len(points) - 1):
        p1, p2 = points[idx], points[idx + 1]
        steps = 8
        dlat = p2["lat"] - p1["lat"]
        dlng = p2["lng"] - p1["lng"]
        # Perpendicular vector for gentle road curvature
        norm = math.hypot(dlat, dlng) or 1.0
        perp_lat = -dlng / norm
        perp_lng = dlat / norm
        for s in range(steps):
            t = s / steps
            bend = math.sin(t * math.pi) * arc_offset * 0.08
            poly.append([
                round(p1["lat"] + dlat * t + perp_lat * bend, 5),
                round(p1["lng"] + dlng * t + perp_lng * bend, 5),
            ])
    poly.append([round(points[-1]["lat"], 5), round(points[-1]["lng"], 5)])
    return poly


def _resolve_waypoints(
    orig: dict[str, Any],
    dest: dict[str, Any],
    via_names: list[str],
    arc_offset: float,
) -> list[dict[str, Any]]:
    """Resolve waypoint coordinates from hub index or interpolate smoothly along arc."""
    waypoints: list[dict[str, Any]] = []
    total = len(via_names)
    dlat = dest["lat"] - orig["lat"]
    dlng = dest["lng"] - orig["lng"]
    norm = math.hypot(dlat, dlng) or 1.0
    perp_lat = -dlng / norm
    perp_lng = dlat / norm

    for i, name in enumerate(via_names):
        low = name.lower()
        matched = None
        for hub_key, coords in HUB_COORDINATES.items():
            if hub_key == low or hub_key in low:
                matched = coords
                break
        if matched:
            waypoints.append({"name": name, "lat": matched[0], "lng": matched[1]})
        else:
            frac = (i + 1) / (total + 1)
            bend = math.sin(frac * math.pi) * arc_offset * max(0.25, norm * 0.14)
            waypoints.append(
                {
                    "name": name,
                    "lat": round(orig["lat"] + dlat * frac + perp_lat * bend, 5),
                    "lng": round(orig["lng"] + dlng * frac + perp_lng * bend, 5),
                }
            )
    return waypoints


def _build_dynamic_templates(
    orig: dict[str, Any],
    dest: dict[str, Any],
    straight_km: float,
) -> list[dict[str, Any]]:
    """Synthesize 3 distinct corridor route candidates for any origin-destination pair."""
    base_road_km = max(35.0, round(straight_km * 1.18, 1))
    return [
        {
            "code": "NH-MAIN",
            "name": f"{orig['name']}–{dest['name']} National Highway Mainline",
            "style": "primary",
            "via": ["Central Junction", "Metro Ring Entry"],
            "distance_km": base_road_km,
            "base_speed_kmh": 51,
            "base_toll": round(base_road_km * 2.4),
            "surface": "4-Lane Asphalt Highway",
            "road_quality": 78,
            "road_status": "Moderate Freight Density",
            "fuel_grade_factor": 1.04,
            "congestion_base": 52,
            "bottleneck": "Metro entry toll & urban arterial merge",
            "restrictions": ["City Peak Curfew 08:00–11:00"],
            "max_axle_tonnes": 24.0,
            "curfew_penalty_min": 24,
        },
        {
            "code": "EXPRESS-BYPASS",
            "name": f"{orig['name']}–{dest['name']} Smart Freight Bypass",
            "style": "bypass",
            "via": ["Industrial Corridor", "Outer Freight Ring"],
            "distance_km": round(base_road_km * 1.03, 1),
            "base_speed_kmh": 62,
            "base_toll": round(base_road_km * 2.75),
            "surface": "6-Lane Concrete Expressway",
            "road_quality": 93,
            "road_status": "Optimal",
            "fuel_grade_factor": 0.94,
            "congestion_base": 20,
            "bottleneck": "Smooth bypass with automated FASTag lanes",
            "restrictions": ["24x7 Commercial Freight Permitted"],
            "max_axle_tonnes": 36.0,
            "curfew_penalty_min": 0,
        },
        {
            "code": "SH-ECON",
            "name": f"{orig['name']}–{dest['name']} Economical State Link",
            "style": "economical",
            "via": ["District Bypass", "State Corridor"],
            "distance_km": round(base_road_km * 1.14, 1),
            "base_speed_kmh": 41,
            "base_toll": round(base_road_km * 0.85),
            "surface": "2-Lane State Highway",
            "road_quality": 61,
            "road_status": "Fair / Uneven Surface",
            "fuel_grade_factor": 1.16,
            "congestion_base": 44,
            "bottleneck": "2-lane town crossings & slower overtake zones",
            "restrictions": ["Max Axle 18.0t", "No-Entry 17:00–20:30 Town Market"],
            "max_axle_tonnes": 18.0,
            "curfew_penalty_min": 32,
        },
    ]


def optimize_routes(
    origin: str,
    destination: str,
    vehicle_type: str = "Medium Truck (16T)",
    cargo_weight_tonnes: float = 8.0,
    goods_type: str = "General Goods",
    fuel_price_per_l: float = 94.5,
    priority_mode: str = "balanced",
    scenario: str = "auto",
    use_live_apis: bool = True,
) -> dict[str, Any]:
    """Compare candidate routes across cost, time, fuel, tolls, traffic, weather, road & restrictions."""
    allow_external = (
        use_live_apis
        and scenario == "auto"
        and os.environ.get("RELAY360_DISABLE_EXTERNAL_APIS", "0") != "1"
    )

    vehicle = VEHICLE_SPECS.get(vehicle_type, VEHICLE_SPECS["Medium Truck (16T)"])
    if priority_mode not in PRIORITY_WEIGHTS:
        priority_mode = "balanced"

    orig = geocode_location(origin, allow_external=allow_external)
    dest = geocode_location(destination, allow_external=allow_external)
    straight_km = _haversine_km(orig["lat"], orig["lng"], dest["lat"], dest["lng"])

    corridor_key = frozenset({origin.strip().lower(), destination.strip().lower()})
    corridor_def = KNOWN_CORRIDOR_ALTERNATIVES.get(corridor_key)

    osrm_routes, maps_source = _fetch_osrm_alternatives(orig, dest, allow_external=allow_external)

    if corridor_def:
        is_reversed = origin.strip().lower() == corridor_def["destination"].lower()
        templates = []
        for tpl in corridor_def["routes"]:
            copied = dict(tpl)
            copied["via"] = list(reversed(tpl["via"])) if is_reversed else list(tpl["via"])
            templates.append(copied)
    else:
        templates = _build_dynamic_templates(orig, dest, straight_km)

    arc_offsets = {"primary": 0.0, "bypass": 0.85, "economical": -0.95}
    evaluated_routes: list[dict[str, Any]] = []
    weather_sources: set[str] = set()
    traffic_sources: set[str] = set()

    for idx, tpl in enumerate(templates):
        style = tpl["style"]
        arc = arc_offsets.get(style, 0.5)
        waypoints = _resolve_waypoints(orig, dest, tpl["via"], arc)

        # Blend real OSRM geometry & distance when available
        osrm_match = osrm_routes[idx] if idx < len(osrm_routes) else None
        if osrm_match and osrm_match["geometry"]:
            geometry = osrm_match["geometry"]
            distance_km = osrm_match["distance_km"] if not corridor_def else tpl["distance_km"]
        else:
            geometry = _build_curved_polyline(orig, dest, waypoints, arc)
            distance_km = tpl["distance_km"]

        mid_pt = geometry[len(geometry) // 2] if geometry else [orig["lat"], orig["lng"]]
        weather = _fetch_weather_snapshot(mid_pt[0], mid_pt[1], style, scenario, allow_external)
        traffic = _fetch_traffic_snapshot(
            mid_pt[0], mid_pt[1], tpl["congestion_base"], style, scenario, allow_external
        )
        weather_sources.add(weather["source"])
        traffic_sources.add(traffic["source"])

        # Travel time calculation factoring traffic, weather, road quality & restrictions
        effective_speed = tpl["base_speed_kmh"] * vehicle["speed_factor"]
        traffic_speed_mult = max(0.48, 1.0 - (traffic["congestionPct"] / 100.0) * 0.42)

        weather_risk = 6
        weather_speed_mult = 1.0
        weather_fuel_mult = 1.0
        if weather["condition"] in {"Heavy Rain", "Heavy Monsoon"}:
            weather_risk = 28
            weather_speed_mult = 0.76
            weather_fuel_mult = 1.11
        elif weather["condition"] == "Fog / Low Visibility":
            weather_risk = 26
            weather_speed_mult = 0.78
            weather_fuel_mult = 1.06
        elif weather["condition"] == "Light Rain":
            weather_risk = 14
            weather_speed_mult = 0.90
            weather_fuel_mult = 1.04
        elif weather["condition"] == "Gusty Winds":
            weather_risk = 16
            weather_speed_mult = 0.92
            weather_fuel_mult = 1.07
        elif weather["condition"] == "Heatwave":
            weather_risk = 19
            weather_speed_mult = 0.94
            weather_fuel_mult = 1.08

        # Road restrictions & compliance check
        restrictions = list(tpl["restrictions"])
        restriction_penalty_min = int(tpl["curfew_penalty_min"])
        restriction_risk = 4 if restriction_penalty_min == 0 else 14
        compliance_status = "Compliant" if restriction_penalty_min == 0 else "Time Window Caution"

        effective_axle_load = cargo_weight_tonnes + (vehicle["axle_tonnes"] * 0.35)
        if effective_axle_load > tpl["max_axle_tonnes"]:
            compliance_status = "Axle Limit Exceeded"
            restrictions.append(f"Exceeds {tpl['max_axle_tonnes']}t axle cap")
            restriction_risk += 32
            restriction_penalty_min += 45

        if "refrigerated" in goods_type.lower() and weather["condition"] == "Heatwave":
            weather_risk += 8

        adj_speed = max(18.0, effective_speed * traffic_speed_mult * weather_speed_mult)
        base_drive_min = round((distance_km / effective_speed) * 60)
        traffic_delay_min = max(0, round((distance_km / adj_speed) * 60) - base_drive_min)
        estimated_time_min = max(20, base_drive_min + traffic_delay_min + restriction_penalty_min)
        travel_hours = estimated_time_min / 60.0

        # Fuel consumption & cost
        weight_ratio = min(1.3, cargo_weight_tonnes / max(1.0, vehicle["max_tonnes"]))
        weight_penalty = 1.0 + weight_ratio * 0.22
        traffic_idle_factor = 1.0 + (traffic["congestionPct"] / 100.0) * 0.26
        effective_kmpl = round(
            vehicle["base_kmpl"]
            / (weight_penalty * tpl["fuel_grade_factor"] * traffic_idle_factor * weather_fuel_mult),
            2,
        )
        fuel_liters = round(
            (distance_km / max(1.5, effective_kmpl)) + vehicle["reefer_l_hr"] * travel_hours,
            1,
        )
        fuel_cost = int(round(fuel_liters * fuel_price_per_l))
        toll_charges = int(round(tpl["base_toll"] * vehicle["toll_multiplier"]))
        operational_cost = int(round(travel_hours * vehicle["hourly_op_cost"]))
        total_cost = fuel_cost + toll_charges + operational_cost

        road_risk = max(2, round((100 - tpl["road_quality"]) * 0.55))
        traffic_risk = round(traffic["congestionPct"] * 0.32)
        risk_score = min(98, weather_risk + road_risk + traffic_risk + restriction_risk)
        risk_level = "High" if risk_score >= 55 else ("Medium" if risk_score >= 32 else "Low")

        hours_part = estimated_time_min // 60
        mins_part = estimated_time_min % 60
        time_formatted = f"{hours_part}h {mins_part:02d}m" if hours_part > 0 else f"{mins_part}m"

        evaluated_routes.append(
            {
                "id": f"route-{idx + 1}",
                "code": tpl["code"],
                "name": tpl["name"],
                "style": style,
                "routePath": f"{orig['name']} → {' → '.join(tpl['via'])} → {dest['name']}",
                "waypoints": waypoints,
                "geometry": geometry,
                "distanceKm": round(distance_km, 1),
                "baseDurationMin": base_drive_min,
                "estimatedTimeMin": estimated_time_min,
                "estimatedTimeFormatted": time_formatted,
                "traffic": {
                    "level": traffic["level"],
                    "congestionPct": traffic["congestionPct"],
                    "delayMinutes": traffic_delay_min,
                    "bottleneckNote": tpl["bottleneck"],
                    "source": traffic["source"],
                },
                "fuel": {
                    "consumptionLiters": fuel_liters,
                    "fuelCost": fuel_cost,
                    "efficiencyKmPerL": effective_kmpl,
                    "fuelPricePerL": fuel_price_per_l,
                },
                "tollCharges": toll_charges,
                "operationalCost": operational_cost,
                "totalCost": total_cost,
                "weather": {
                    **weather,
                    "riskLevel": "High" if weather_risk >= 24 else ("Moderate" if weather_risk >= 14 else "Low"),
                },
                "roadCondition": {
                    "surface": tpl["surface"],
                    "qualityScore": tpl["road_quality"],
                    "status": tpl["road_status"],
                },
                "roadRestrictions": restrictions,
                "restrictionPenaltyMin": restriction_penalty_min,
                "complianceStatus": compliance_status,
                "riskScore": risk_score,
                "riskLevel": risk_level,
                "efficiencyScore": 0,
                "isRecommended": False,
                "recommendationReason": "",
            }
        )

    # Normalize metrics across candidate routes to compute efficiency score
    min_cost = min(r["totalCost"] for r in evaluated_routes)
    max_cost = max(r["totalCost"] for r in evaluated_routes)
    min_time = min(r["estimatedTimeMin"] for r in evaluated_routes)
    max_time = max(r["estimatedTimeMin"] for r in evaluated_routes)
    min_risk = min(r["riskScore"] for r in evaluated_routes)
    max_risk = max(r["riskScore"] for r in evaluated_routes)

    w_cost, w_time, w_safety = PRIORITY_WEIGHTS[priority_mode]

    for r in evaluated_routes:
        cost_norm = 1.0 if max_cost == min_cost else 1.0 - (r["totalCost"] - min_cost) / (max_cost - min_cost)
        time_norm = 1.0 if max_time == min_time else 1.0 - (r["estimatedTimeMin"] - min_time) / (max_time - min_time)
        safety_norm = 1.0 if max_risk == min_risk else 1.0 - (r["riskScore"] - min_risk) / (max_risk - min_risk)
        raw_score = (w_cost * cost_norm + w_time * time_norm + w_safety * safety_norm) * 100.0
        # Slight penalty if compliance has axle limit exceeded
        if r["complianceStatus"] == "Axle Limit Exceeded":
            raw_score = max(5.0, raw_score - 35.0)
        r["efficiencyScore"] = round(raw_score, 1)

    evaluated_routes.sort(
        key=lambda r: (-r["efficiencyScore"], r["totalCost"], r["estimatedTimeMin"])
    )
    best = evaluated_routes[0]
    best["isRecommended"] = True

    worst_cost = max(r["totalCost"] for r in evaluated_routes)
    worst_time = max(r["estimatedTimeMin"] for r in evaluated_routes)
    worst_fuel = max(r["fuel"]["consumptionLiters"] for r in evaluated_routes)
    worst_risk = max(r["riskScore"] for r in evaluated_routes)

    cost_savings = max(0, worst_cost - best["totalCost"])
    cost_savings_pct = round((cost_savings / max(1, worst_cost)) * 100, 1)
    time_savings_min = max(0, worst_time - best["estimatedTimeMin"])
    fuel_savings_liters = round(max(0.0, worst_fuel - best["fuel"]["consumptionLiters"]), 1)
    co2_savings_kg = round(fuel_savings_liters * 2.68, 1)
    risk_reduction_pct = max(0, round(((worst_risk - best["riskScore"]) / max(1, worst_risk)) * 100))

    best["recommendationReason"] = (
        f"Optimal {priority_mode.replace('_', ' ')} balance: saves ₹{cost_savings:,} "
        f"and {time_savings_min} min vs high-friction alternatives with {best['riskLevel'].lower()} "
        f"route risk ({best['riskScore']}/100) and {best['complianceStatus'].lower()} status."
    )

    return {
        "origin": orig,
        "destination": dest,
        "vehicleType": vehicle_type,
        "cargoWeightTonnes": round(cargo_weight_tonnes, 2),
        "goodsType": goods_type,
        "fuelPricePerL": fuel_price_per_l,
        "priorityMode": priority_mode,
        "scenario": scenario,
        "recommendedRouteId": best["id"],
        "routes": evaluated_routes,
        "savings": {
            "costSavings": cost_savings,
            "costSavingsPct": cost_savings_pct,
            "timeSavingsMin": time_savings_min,
            "fuelSavingsLiters": fuel_savings_liters,
            "co2SavingsKg": co2_savings_kg,
            "riskReductionPct": risk_reduction_pct,
            "baselineWorstCost": worst_cost,
            "baselineWorstTimeMin": worst_time,
        },
        "dataSources": {
            "geocoding": orig["source"] if orig["source"] == dest["source"] else f"{orig['source']} / {dest['source']}",
            "maps": maps_source,
            "weather": ", ".join(sorted(weather_sources)),
            "traffic": ", ".join(sorted(traffic_sources)),
        },
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
