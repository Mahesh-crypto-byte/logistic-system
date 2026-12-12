"""End-to-end integration tests for RELAY360 backend API, auth, RBAC, and SQLite DB."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from http.cookies import SimpleCookie
from pathlib import Path

from db import init_db
from server import Relay360Handler


class _InMemorySocket:
    """In-memory socket adapter to exercise Relay360Handler without network/port binding."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


class _TestClient:
    """Stateful HTTP client keeping cookies across calls against Relay360Handler."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, body=None) -> tuple[int, dict | str]:
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = [
            f"{method} {path} HTTP/1.1",
            "Host: localhost",
        ]
        if body is not None:
            headers.append("Content-Type: application/json")
            headers.append(f"Content-Length: {len(payload)}")
        if self.cookies:
            cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            headers.append(f"Cookie: {cookie_str}")
        raw_req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload

        sock = _InMemorySocket(raw_req)
        Relay360Handler(sock, ("127.0.0.1", 0), None)

        raw_resp = sock.raw_response
        head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
        head_lines = head_bytes.decode("utf-8").split("\r\n")
        status_code = int(head_lines[0].split(" ", 2)[1])

        content_type = ""
        for line in head_lines[1:]:
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k_lower = k.strip().lower()
            v_strip = v.strip()
            if k_lower == "content-type":
                content_type = v_strip
            elif k_lower == "set-cookie":
                c = SimpleCookie()
                c.load(v_strip)
                for name, morsel in c.items():
                    if morsel["max-age"] == "0" or morsel.value == "":
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = morsel.value

        text = body_bytes.decode("utf-8")
        if "application/json" in content_type and text:
            return status_code, json.loads(text)
        return status_code, text


class Relay360IntegrationTest(unittest.TestCase):
    """Tests the full HTTP handler, auth/session cookies, RBAC, and SQLite DB."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls._db_path = Path(cls._tmp_dir.name) / "test_relay360.db"
        os.environ["RELAY360_DB_PATH"] = str(cls._db_path)
        os.environ["RELAY360_QUIET"] = "1"
        init_db(cls._db_path)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp_dir.cleanup()

    def test_01_static_and_health(self) -> None:
        client = _TestClient()
        status, data = client.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["database"], "connected")

        status, html = client.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("RELAY<span>360</span>", html)

        status, js = client.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("apiRequest", js)

    def test_02_unauthenticated_blocked(self) -> None:
        client = _TestClient()
        for method, path in [
            ("GET", "/api/auth/me"),
            ("GET", "/api/dashboard"),
            ("GET", "/api/providers"),
            ("GET", "/api/cargo"),
            ("POST", "/api/cargo"),
        ]:
            status, _ = client.request(method, path, {} if method == "POST" else None)
            self.assertEqual(status, 401, f"Expected 401 for {method} {path}")

    def test_03_register_login_logout_flow(self) -> None:
        client = _TestClient()
        status, reg = client.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Rohan Kulkarni",
                "business_name": "Kulkarni Spices",
                "email": "rohan@kulkarnispices.in",
                "password": "Password123!",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(reg["user"]["role"], "business")

        status, me = client.request("GET", "/api/auth/me")
        self.assertEqual(status, 200)
        self.assertEqual(me["user"]["email"], "rohan@kulkarnispices.in")

        status, _ = client.request("POST", "/api/auth/logout", {})
        self.assertEqual(status, 200)

        status, _ = client.request("GET", "/api/auth/me")
        self.assertEqual(status, 401)

        # Wrong password rejected
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "WrongPassword"},
        )
        self.assertEqual(status, 401)

        # Valid login succeeds
        status, login = client.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "Password123!"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(login["user"]["business_name"], "Kulkarni Spices")

    def test_04_rbac_and_ownership_authorization(self) -> None:
        biz_client = _TestClient()
        status, _ = biz_client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # Business user cannot create provider (403)
        status, _ = biz_client.request(
            "POST",
            "/api/providers",
            {
                "name": "Unauthorized Transport",
                "category": "Transporter",
                "location": "Pune",
                "service": "Road freight",
            },
        )
        self.assertEqual(status, 403)

        # Business user posts cargo
        status, created_cargo = biz_client.request(
            "POST",
            "/api/cargo",
            {
                "business": "Mehta Agro Exports",
                "pickup": "Nashik",
                "destination": "JNPA",
                "weight": 2.0,
                "date": "2026-12-20",
                "type": "Food",
                "handling": "Refrigerated",
            },
        )
        self.assertEqual(status, 201)
        cargo_id = created_cargo["cargo"]["id"]

        # Another business user cannot delete demo user's cargo (403)
        other_client = _TestClient()
        status, _ = other_client.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "Password123!"},
        )
        self.assertEqual(status, 200)
        status, _ = other_client.request("DELETE", f"/api/cargo/{cargo_id}")
        self.assertEqual(status, 403)

        # Matching & shared cost calculation works for demo user
        status, matches = biz_client.request("POST", "/api/cargo/matches", {})
        self.assertEqual(status, 200)
        self.assertTrue(len(matches["results"]) >= 1)
        first_match = matches["results"][0]["matches"][0]
        self.assertTrue(first_match["sharedEligible"])

        status, share = biz_client.request(
            "POST",
            "/api/cargo/share",
            {"cargo_id": cargo_id, "vehicle_id": first_match["id"]},
        )
        self.assertEqual(status, 200)
        self.assertGreater(share["estimate"]["estimatedSavings"], 0)

        # Admin user can create and delete provider
        admin_client = _TestClient()
        status, _ = admin_client.request(
            "POST",
            "/api/auth/login",
            {"email": "admin@relay360.in", "password": "Admin360@123"},
        )
        self.assertEqual(status, 200)
        status, prov = admin_client.request(
            "POST",
            "/api/providers",
            {
                "name": "Deccan Cold Chain",
                "category": "Transporter",
                "location": "Pune",
                "service": "Cold-chain transport",
                "price": "₹19,500",
            },
        )
        self.assertEqual(status, 201)
        prov_id = prov["provider"]["id"]

        status, _ = admin_client.request("DELETE", f"/api/providers/{prov_id}")
        self.assertEqual(status, 200)

    def test_05_quotations_shipments_disruptions_and_insights(self) -> None:
        client = _TestClient()
        client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )

        # Request quotation for provider 1
        status, q_res = client.request("POST", "/api/quotations", {"provider_id": 1})
        self.assertEqual(status, 201)
        qid = q_res["quotation"]["id"]

        # Business user cannot set status to Quoted (admin only)
        status, _ = client.request("PATCH", f"/api/quotations/{qid}", {"status": "Quoted"})
        self.assertEqual(status, 403)

        # Create shipment and report disruption
        status, s_res = client.request(
            "POST",
            "/api/shipments",
            {
                "route": "Surat → JNPA",
                "partner_name": "Western Transport Services",
                "status": "In Transit",
                "estimated_savings": 3500,
            },
        )
        self.assertEqual(status, 201)
        sid = s_res["shipment"]["id"]

        status, d_res = client.request(
            "POST",
            "/api/disruptions",
            {
                "shipment_id": sid,
                "route": "Surat → JNPA",
                "severity": "High",
                "issue": "Port congestion delay",
            },
        )
        self.assertEqual(status, 201)
        did = d_res["disruption"]["id"]

        status, d_patch = client.request(
            "PATCH", f"/api/disruptions/{did}", {"status": "Resolved"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(d_patch["disruption"]["status"], "Resolved")

        status, insights = client.request("GET", "/api/insights")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(insights["insights"]["totalShipments"], 4)

    def test_06_freight_route_and_rate_per_km(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        status, corridors = client.request("GET", "/api/freight/corridors")
        self.assertEqual(status, 200)
        self.assertTrue(len(corridors["corridors"]) >= 5)

        status, calc_res = client.request(
            "POST",
            "/api/freight/calculate",
            {
                "goods_type": "Refrigerated Goods",
                "weight_tonnes": 2.0,
                "origin": "Nashik",
                "destination": "JNPA",
                "medium": "Road",
                "save": True,
            },
        )
        self.assertEqual(status, 200)
        calc = calc_res["calculation"]
        self.assertEqual(calc["distanceKm"], 195.0)
        self.assertEqual(calc["medium"], "Road")
        self.assertIn("Igatpuri", calc["routePath"])
        self.assertGreater(calc["chargePerKm"], 30.0)
        self.assertEqual(calc["totalCharge"], int(round(calc["chargePerKm"] * 195.0)))

        status, hist = client.request("GET", "/api/freight/history")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(hist["calculations"]), 1)

        # Dashboard returns avgRatePerKm instead of estimatedSavings
        status, dash = client.request("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        self.assertIn("avgRatePerKm", dash["stats"])
        self.assertGreater(dash["stats"]["avgRatePerKm"], 0)

    def test_07_telemetry_weather_and_vehicle_sensors(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        status, tel = client.request("GET", "/api/telemetry")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(tel["telemetry"]), 3)
        self.assertIn("avgCargoTempC", tel["summary"])

        first_item = tel["telemetry"][0]
        tid = first_item["id"]
        sid = first_item["shipment_id"]

        # Simulate heatwave triggers thermal alert
        status, sim_heat = client.request(
            "POST",
            "/api/telemetry/simulate",
            {"shipment_id": sid, "preset": "heatwave"},
        )
        self.assertEqual(status, 200)
        updated_item = next(i for i in sim_heat["telemetry"] if i["id"] == tid)
        self.assertEqual(updated_item["weather_condition"], "Heatwave")
        self.assertIn(updated_item["vehicle_condition"], {"Attention Needed", "Critical"})

        # Diagnostic restores Optimal condition
        status, sim_diag = client.request(
            "POST",
            "/api/telemetry/simulate",
            {"shipment_id": sid, "preset": "diagnostic"},
        )
        self.assertEqual(status, 200)
        restored_item = next(i for i in sim_diag["telemetry"] if i["id"] == tid)
        self.assertEqual(restored_item["vehicle_condition"], "Optimal")

        # Manual PATCH updates weather & equipment readings
        status, patched = client.request(
            "PATCH",
            f"/api/telemetry/{tid}",
            {
                "current_location": "Bhiwandi Logistics Park",
                "weather_condition": "Heavy Monsoon",
                "ambient_temp_c": 24.5,
                "cargo_temp_c": 4.0,
                "engine_temp_c": 86.0,
                "tire_pressure_psi": 104,
                "equipment_health_pct": 92,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(patched["telemetry"]["weather_condition"], "Heavy Monsoon")
        self.assertEqual(patched["telemetry"]["current_location"], "Bhiwandi Logistics Park")

        # Another business user cannot modify demo user's telemetry (403)
        other = _TestClient()
        other.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "Password123!"},
        )
        status, _ = other.request(
            "PATCH",
            f"/api/telemetry/{tid}",
            {"weather_condition": "Clear"},
        )
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
