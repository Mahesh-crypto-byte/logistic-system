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
        os.environ["RELAY360_DISABLE_EXTERNAL_APIS"] = "1"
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

    def test_08_smart_route_planning_and_optimization(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        status, meta = client.request("GET", "/api/routes/meta")
        self.assertEqual(status, 200)
        self.assertIn("Medium Truck (16T)", meta["vehicles"])
        self.assertIn("balanced", meta["priorities"])

        # Optimize Nashik -> JNPA with Heavy Trailer (triggers axle limit check on narrow SH)
        status, opt_res = client.request(
            "POST",
            "/api/routes/optimize",
            {
                "origin": "Nashik",
                "destination": "JNPA",
                "vehicle_type": "Heavy Trailer (32T)",
                "cargo_weight_tonnes": 22.0,
                "goods_type": "Industrial Machinery",
                "fuel_price_per_l": 95.0,
                "priority_mode": "balanced",
                "scenario": "monsoon",
                "use_live_apis": False,
                "save": True,
            },
        )
        self.assertEqual(status, 200)
        opt = opt_res["optimization"]
        self.assertIsNotNone(opt["id"])
        self.assertEqual(len(opt["routes"]), 3)
        recommended = [r for r in opt["routes"] if r["isRecommended"]]
        self.assertEqual(len(recommended), 1)
        best = recommended[0]

        for route in opt["routes"]:
            self.assertGreater(route["distanceKm"], 0)
            self.assertGreater(route["estimatedTimeMin"], 0)
            self.assertGreater(route["fuel"]["consumptionLiters"], 0)
            self.assertEqual(
                route["totalCost"],
                route["fuel"]["fuelCost"] + route["tollCharges"] + route["operationalCost"],
            )
            self.assertTrue(len(route["geometry"]) >= 2)
            self.assertIn("condition", route["weather"])
            self.assertIn("level", route["traffic"])
            self.assertIn("surface", route["roadCondition"])

        self.assertEqual(best["complianceStatus"], "Compliant")
        self.assertGreaterEqual(opt["savings"]["costSavings"], 0)

        # Verify persistence in route_plans history
        status, hist = client.request("GET", "/api/routes/history")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(hist["plans"]), 1)
        plan_id = opt["id"]

        # Another user cannot delete demo user's saved route plan (403)
        other = _TestClient()
        other.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "Password123!"},
        )
        status, _ = other.request("DELETE", f"/api/routes/history/{plan_id}")
        self.assertEqual(status, 403)

        # Owner can delete saved route plan
        status, del_res = client.request("DELETE", f"/api/routes/history/{plan_id}")
        self.assertEqual(status, 200)
        self.assertTrue(del_res["deleted"])

        # Same origin & destination rejected
        status, _ = client.request(
            "POST",
            "/api/routes/optimize",
            {"origin": "Mumbai", "destination": "Mumbai"},
        )
        self.assertEqual(status, 400)

    def test_09_connect_directory_profiles_connections_docs_tracking(self) -> None:
        import base64

        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Verify all 30 electrical businesses and 62 transporters (+ initial seeded) imported
        status, all_res = client.request("GET", "/api/providers")
        self.assertEqual(status, 200)
        counts = all_res["counts"]
        self.assertEqual(counts["electrical"], 30)
        self.assertGreaterEqual(counts["transporters"], 62)

        # Filter electrical businesses and verify no invented ratings/prices/verification
        status, elec_res = client.request(
            "GET", "/api/providers?category=Electrical%20Business"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(elec_res["providers"]), 30)
        axis = next(
            p for p in elec_res["providers"] if "Axis Electrical Components" in p["name"]
        )
        self.assertEqual(axis["price"], "Not listed")
        self.assertIsNone(axis["external_rating"])
        self.assertEqual(axis["verification_status"], "Unverified")
        self.assertIn("indiamart.com", axis["source_name"])

        # Filter TrustSEAL & rated transporters
        status, trust_res = client.request("GET", "/api/providers?verification=TrustSEAL")
        self.assertEqual(status, 200)
        self.assertEqual(len(trust_res["providers"]), 4)

        status, rated_res = client.request(
            "GET", "/api/providers?category=Transporter&has_rate=listed&min_rating=4.5"
        )
        self.assertEqual(status, 200)
        self.assertTrue(
            any(p["name"] == "Ekart Express Services" for p in rated_res["providers"])
        )

        # 2. Provider profile + user review + RBAC verification
        ekart = next(
            p for p in rated_res["providers"] if p["name"] == "Ekart Express Services"
        )
        status, prof = client.request("GET", f"/api/providers/{ekart['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(prof["provider"]["external_rating"], 5.0)

        status, rev = client.request(
            "POST",
            f"/api/providers/{ekart['id']}/reviews",
            {"rating": 5, "comment": "Prompt Bhiwandi intra-city pickup."},
        )
        self.assertEqual(status, 201)
        self.assertEqual(rev["review"]["rating"], 5)

        # Business user cannot change verification status (403)
        status, _ = client.request(
            "PATCH",
            f"/api/providers/{ekart['id']}/verification",
            {"verification_status": "Verified"},
        )
        self.assertEqual(status, 403)

        admin_client = _TestClient()
        admin_client.request(
            "POST",
            "/api/auth/login",
            {"email": "admin@relay360.in", "password": "Admin360@123"},
        )
        status, ver = admin_client.request(
            "PATCH",
            f"/api/providers/{ekart['id']}/verification",
            {"verification_status": "Verified", "verification_notes": "GSTIN verified"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(ver["provider"]["verification_status"], "Verified")

        # 3. Connection requests & duplicate guard & RBAC approval
        status, conn_res = client.request(
            "POST",
            "/api/connect/connections",
            {
                "provider_id": axis["id"],
                "connection_type": "Supplier Onboarding",
                "message": "Need copper lugs for Nashik plant",
            },
        )
        self.assertEqual(status, 201)
        conn_id = conn_res["connection"]["id"]

        # Duplicate active connection blocked (409)
        status, _ = client.request(
            "POST",
            "/api/connect/connections",
            {"provider_id": axis["id"]},
        )
        self.assertEqual(status, 409)

        # Business user cannot self-approve Connected (403)
        status, _ = client.request(
            "PATCH",
            f"/api/connect/connections/{conn_id}",
            {"status": "Connected"},
        )
        self.assertEqual(status, 403)

        # Admin approves Connected (200)
        status, conn_ok = admin_client.request(
            "PATCH",
            f"/api/connect/connections/{conn_id}",
            {"status": "Connected"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(conn_ok["connection"]["status"], "Connected")

        # 4. Quotation comparison lifecycle (request -> admin quote -> user accept)
        status, q_res = client.request(
            "POST",
            "/api/quotations",
            {
                "provider_id": ekart["id"],
                "pickup": "Kandivali West",
                "destination": "Bhiwandi",
                "notes": "4t copper lugs FTL",
            },
        )
        self.assertEqual(status, 201)
        qid = q_res["quotation"]["id"]

        status, q_quoted = admin_client.request(
            "PATCH",
            f"/api/quotations/{qid}",
            {
                "status": "Quoted",
                "quoted_amount": 9500,
                "estimated_transit_days": 1,
                "rate_details": "Rs. 15/km + loading",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(q_quoted["quotation"]["quoted_amount"], 9500)

        status, q_acc = client.request(
            "PATCH",
            f"/api/quotations/{qid}",
            {"status": "Accepted"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(q_acc["quotation"]["status"], "Accepted")

        # 5. Shipment tracking checkpoints
        status, ship_res = client.request(
            "POST",
            "/api/shipments",
            {
                "route": "Kandivali West → Bhiwandi",
                "partner_name": "Ekart Express Services",
                "distance_km": 42,
                "status": "Processing",
            },
        )
        self.assertEqual(status, 201)
        sid = ship_res["shipment"]["id"]

        status, tr_res = client.request(
            "POST",
            f"/api/shipments/{sid}/tracking",
            {
                "milestone": "In Transit",
                "location": "Thane Toll Naka",
                "notes": "Cleared checkpoint",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(tr_res["shipment"]["status"], "In Transit")
        self.assertEqual(tr_res["event"]["tracking_mode"], "Manual / Demo Checkpoint")

        status, tr_list = client.request("GET", f"/api/shipments/{sid}/tracking")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(tr_list["events"]), 2)

        # 6. Document management (upload, download, verify, ownership, delete)
        raw_b64 = base64.b64encode(b"LR #402 - Kandivali to Bhiwandi").decode("ascii")
        status, doc_res = client.request(
            "POST",
            "/api/connect/documents",
            {
                "doc_type": "LR / Consignment Note",
                "title": "Dispatch LR #402",
                "reference_no": "LR-402",
                "provider_id": ekart["id"],
                "shipment_id": sid,
                "file_name": "lr402.txt",
                "mime_type": "text/plain",
                "content_base64": raw_b64,
            },
        )
        self.assertEqual(status, 201)
        doc_id = doc_res["document"]["id"]

        status, dl_text = client.request("GET", f"/api/connect/documents/{doc_id}/download")
        self.assertEqual(status, 200)
        self.assertEqual(dl_text, "LR #402 - Kandivali to Bhiwandi")

        status, doc_ver = admin_client.request(
            "PATCH",
            f"/api/connect/documents/{doc_id}",
            {"status": "Verified"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(doc_ver["document"]["status"], "Verified")

        other = _TestClient()
        other.request(
            "POST",
            "/api/auth/login",
            {"email": "rohan@kulkarnispices.in", "password": "Password123!"},
        )
        status, _ = other.request("DELETE", f"/api/connect/documents/{doc_id}")
        self.assertEqual(status, 403)

        status, del_doc = client.request("DELETE", f"/api/connect/documents/{doc_id}")
        self.assertEqual(status, 200)
        self.assertTrue(del_doc["deleted"])

    def test_10_loop_load_chaining_visibility_alerts_escrow_and_edge_cases(self) -> None:
        # 1. Operator logs in and views open demo loads
        op_client = _TestClient()
        status, _ = op_client.request(
            "POST",
            "/api/auth/login",
            {"email": "operator@relay360.in", "password": "Operator@123"},
        )
        self.assertEqual(status, 200)

        status, overview = op_client.request("GET", "/api/loop/overview")
        self.assertEqual(status, 200)
        offers = overview["loadOffers"]
        leg1_offer = next(o for o in offers if o["pickup_location"] == "Pune" and o["drop_location"] == "JNPT")

        # 2. Operator accepts Leg 1 (Pune -> JNPT)
        status, acc1 = op_client.request(
            "POST",
            "/api/loop/accept",
            {"load_offer_id": leg1_offer["id"]},
        )
        self.assertEqual(status, 201)
        loop_id = acc1["loop"]["id"]
        leg1_id = acc1["shipments"][0]["id"]

        # 3. Second operator cannot accept the same load (409 Conflict)
        op2 = _TestClient()
        op2.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Second Operator",
                "business_name": "Kokan Fleet",
                "role": "operator",
                "email": "op2@kokanfleet.in",
                "password": "Password123!",
            },
        )
        status, _ = op2.request("POST", "/api/loop/accept", {"load_offer_id": leg1_offer["id"]})
        self.assertEqual(status, 409)

        # 4. Suggestions rank JNPT -> Bhiwandi (0 km empty) first and exclude >50 km Nashik -> Surat
        status, sugg = op_client.request("GET", f"/api/loop/suggestions?anchor_shipment_id={leg1_id}")
        self.assertEqual(status, 200)
        next_legs = sugg["nextLegs"]
        self.assertEqual(next_legs[0]["pickupLocation"], "JNPT")
        self.assertEqual(next_legs[0]["emptyKm"], 0.0)
        self.assertTrue(all(l["pickupLocation"] != "Nashik" for l in next_legs))

        top_loop = sugg["fullLoops"][0]
        self.assertEqual(top_loop["routeSummary"], "Pune → JNPT → Bhiwandi → Pune")
        self.assertEqual(top_loop["totalLoopLegs"], 3)

        # 5. Operator accepts full remaining loop (JNPT -> Bhiwandi, Bhiwandi -> Pune)
        remaining_offer_ids = [l["loadOfferId"] for l in top_loop["legs"]]
        status, acc_full = op_client.request(
            "POST",
            "/api/loop/accept",
            {"loop_id": loop_id, "load_offer_ids": remaining_offer_ids},
        )
        self.assertEqual(status, 201)
        self.assertEqual(acc_full["loop"]["total_legs"], 3)
        leg2_id = acc_full["shipments"][0]["id"]
        leg3_id = acc_full["shipments"][1]["id"]

        # Exceeding max 3 legs is rejected (400)
        taloja_offer = next(o for o in offers if o["pickup_location"] == "Taloja")
        status, _ = op_client.request(
            "POST",
            "/api/loop/accept",
            {"loop_id": loop_id, "load_offer_ids": [taloja_offer["id"]]},
        )
        self.assertEqual(status, 400)

        # 6. Exporter visibility: demo@relay360.in owns Leg 1, cannot inspect Leg 2 (403)
        exp1 = _TestClient()
        exp1.request("POST", "/api/auth/login", {"email": "demo@relay360.in", "password": "Relay360@123"})
        status, exp1_ov = exp1.request("GET", "/api/loop/overview")
        self.assertEqual(status, 200)
        exp1_leg_ids = [l["id"] for lp in exp1_ov["loops"] for l in lp["legs"]]
        self.assertIn(leg1_id, exp1_leg_ids)
        self.assertNotIn(leg2_id, exp1_leg_ids)
        self.assertNotIn(leg3_id, exp1_leg_ids)

        status, _ = exp1.request("GET", f"/api/loop/legs/{leg2_id}")
        self.assertEqual(status, 403)

        # 7. Per-leg documents, chat, and escrow release on Leg 1
        status, _ = exp1.request(
            "POST",
            f"/api/loop/legs/{leg1_id}/documents",
            {"doc_type": "Packing List", "doc_number": "PKL-991"},
        )
        self.assertEqual(status, 201)
        status, _ = exp1.request(
            "POST",
            f"/api/loop/legs/{leg1_id}/chat",
            {"message": "Truck loaded at Chakan gate 2."},
        )
        self.assertEqual(status, 201)
        status, esc = exp1.request(
            "POST",
            f"/api/loop/legs/{leg1_id}/escrow",
            {"action": "release"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(esc["escrow"]["status"], "Released")

        # 8. Delay on Leg 1 rechecks downstream legs and sends alerts
        status, delay_res = op_client.request(
            "POST",
            f"/api/loop/legs/{leg1_id}/delay",
            {"delay_minutes": 180, "reason": "Expressway fog"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(delay_res["impacts"]), 2)
        self.assertGreaterEqual(len(delay_res["alerts"]), 3)

        # 9. Cancelling Leg 2 keeps Leg 1 & Leg 3 intact and returns replacement (Taloja -> Bhiwandi)
        status, cancel_res = op_client.request("POST", f"/api/loop/legs/{leg2_id}/cancel", {})
        self.assertEqual(status, 200)
        self.assertTrue(any(r["loadOfferId"] == taloja_offer["id"] for r in cancel_res["replacements"]))

        status, rep_res = op_client.request(
            "POST",
            f"/api/loop/legs/{leg2_id}/replace",
            {"load_offer_id": taloja_offer["id"]},
        )
        self.assertEqual(status, 201)
        self.assertEqual(rep_res["replacementLeg"]["pickup_location"], "Taloja")

        # 10. Exporter flexible window discount preview & normal standalone booking fallback
        status, disc = exp1.request(
            "POST",
            "/api/loop/preview-discount",
            {"base_rate": 10000, "is_flexible_window": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(disc["discountedRate"], 8800)

        status, posted = exp1.request(
            "POST",
            "/api/loop/loads",
            {
                "pickup_location": "Mumbai",
                "drop_location": "Delhi",
                "pickup_window_start": "2026-12-20T08:00:00+00:00",
                "pickup_window_end": "2026-12-20T12:00:00+00:00",
                "is_flexible_window": False,
                "weight_tonnes": 5.0,
                "volume_cbm": 16.0,
                "required_vehicle_type": "Closed Container",
                "cargo_type": "Electronics",
                "base_rate": 32000,
            },
        )
        self.assertEqual(status, 201)
        normal_offer_id = posted["loadOffer"]["id"]

        status, normal_ship = exp1.request(
            "POST",
            f"/api/loop/loads/{normal_offer_id}/book-normal",
            {},
        )
        self.assertEqual(status, 201)
        self.assertIsNone(normal_ship["shipment"]["loop_id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
