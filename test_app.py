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

    def test_11_trucklink_map_pricing_otp_epod_and_erp(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Nearby trucks & Mumbai -> Pune intercity quote with zero surge & overload flag
        status, nearby = client.request(
            "GET",
            "/api/trucklink/nearby?route_mode=intercity&booking_mode=shared&material_type=Textiles&weight_tonnes=2.0",
        )
        self.assertEqual(status, 200)
        self.assertEqual(nearby["distanceKm"], 152.0)
        self.assertGreaterEqual(len(nearby["trucks"]), 6)

        tata_ace = next(t for t in nearby["trucks"] if t["vehicleType"] == "Tata Ace")
        self.assertTrue(tata_ace["overloaded"])
        self.assertEqual(tata_ace["surgeMultiplier"], 1.0)

        pickup_truck = next(t for t in nearby["trucks"] if t["vehicleType"] == "Pickup")
        self.assertFalse(pickup_truck["overloaded"])
        self.assertEqual(
            pickup_truck["totalAmount"],
            pickup_truck["baseFare"] + pickup_truck["tollCharges"] + pickup_truck["loadingCharges"] + pickup_truck["gstAmount"],
        )

        # 2. Overload protection blocks booking > truck legal capacity (400)
        status, _ = client.request(
            "POST",
            "/api/trucklink/bookings",
            {
                "truck_id": tata_ace["truckId"],
                "weight_tonnes": 2.0,
                "material_type": "Textiles",
                "route_mode": "intercity",
                "booking_mode": "shared",
            },
        )
        self.assertEqual(status, 400)

        # 3. Hazardous compliance check for Chemicals
        status, _ = client.request(
            "POST",
            "/api/trucklink/bookings",
            {
                "truck_id": pickup_truck["truckId"],
                "weight_tonnes": 1.5,
                "material_type": "Chemicals",
                "hazardous_declared": False,
            },
        )
        self.assertEqual(status, 400)

        hazmat_truck = next(t for t in nearby["trucks"] if "HAZMAT-OK" in t["permits"])
        status, haz_bk = client.request(
            "POST",
            "/api/trucklink/bookings",
            {
                "truck_id": hazmat_truck["truckId"],
                "weight_tonnes": 2.0,
                "material_type": "Chemicals",
                "hazardous_declared": True,
                "route_mode": "intercity",
                "booking_mode": "shared",
                "payment_method": "Credit Net-15",
            },
        )
        self.assertEqual(status, 201)
        bk = haz_bk["booking"]
        inv = haz_bk["invoice"]
        self.assertEqual(inv["payment_status"], "Credit Net-15")
        self.assertTrue(inv["lr_bilty_no"].startswith("LR-"))

        # 4. Pickup OTP & Drop OTP + e-POD verification
        status, _ = client.request(
            "POST",
            f"/api/trucklink/bookings/{bk['id']}/verify-otp",
            {"stage": "pickup", "otp": "0000"},
        )
        self.assertEqual(status, 400)

        status, p_ok = client.request(
            "POST",
            f"/api/trucklink/bookings/{bk['id']}/verify-otp",
            {"stage": "pickup", "otp": bk["pickup_otp"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(p_ok["booking"]["status"], "In Transit")

        status, d_ok = client.request(
            "POST",
            f"/api/trucklink/bookings/{bk['id']}/verify-otp",
            {
                "stage": "drop",
                "otp": bk["drop_otp"],
                "epod_receiver": "R. Deshmukh",
                "epod_notes": "Sealed drums received intact",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(d_ok["booking"]["status"], "Delivered")
        self.assertEqual(d_ok["booking"]["epod_receiver"], "R. Deshmukh")

        # 5. ERP Orders -> Dispatch, Contacts, Payment Reconciliation, Disputes & Reports
        status, ord_res = client.request(
            "POST",
            "/api/erp/orders",
            {
                "customer_name": "Pune Auto Castings",
                "sku": "SKU-CAST-88",
                "material_type": "Steel / Metal",
                "weight_tonnes": 3.0,
                "pickup_address": "Wing-E1, E/1, Malad West, Mumbai",
                "drop_address": "MIDC Pimpri, Pune",
            },
        )
        self.assertEqual(status, 201)
        oid = ord_res["order"]["id"]

        status, disp_res = client.request("POST", f"/api/erp/orders/{oid}/dispatch", {})
        self.assertEqual(status, 200)
        self.assertEqual(disp_res["order"]["order_status"], "Dispatched")

        status, pay_res = client.request(
            "POST",
            "/api/erp/payments",
            {"invoice_id": inv["id"], "method": "UPI"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(pay_res["payment"]["reconciled"], 1)

        status, disp_tkt = client.request(
            "POST",
            "/api/trucklink/disputes",
            {"booking_id": bk["id"], "category": "Fair Billing / Rate", "description": "Verify toll receipt"},
        )
        self.assertEqual(status, 201)

        status, erp_ov = client.request("GET", "/api/erp/overview")
        self.assertEqual(status, 200)
        self.assertGreater(erp_ov["reports"]["costPerTon"], 0)
        self.assertGreater(erp_ov["reports"]["costPerKm"], 0)

    def test_12_mode_a_and_mode_b_multi_transport_collab(self) -> None:
        comp_a = _TestClient()
        comp_a.request("POST", "/api/auth/login", {"email": "operator@relay360.in", "password": "Operator@123"})

        # 1. Mode A: Company A uploads partially loaded truck (8.0t total, 3.0t occupied -> 5.0t free)
        status, t_res = comp_a.request(
            "POST",
            "/api/loop/collab/trucks",
            {
                "company_name": "Sahyadri Fleet Operators",
                "truck_code": "MH-04-TA-5599",
                "vehicle_type": "19ft Container",
                "total_capacity_tonnes": 8.0,
                "occupied_tonnes": 3.0,
                "current_location": "Mumbai",
                "destination": "Pune",
                "route": "Mumbai → Panvel → Pune",
                "rate_per_ton": 2000,
            },
        )
        self.assertEqual(status, 201)
        truck_id = t_res["truck"]["id"]
        self.assertEqual(t_res["truck"]["available_capacity_tonnes"], 5.0)

        # 2. Mode B: Company B searches for suitable transport options
        comp_b = _TestClient()
        comp_b.request("POST", "/api/auth/login", {"email": "demo@relay360.in", "password": "Relay360@123"})

        status, match_res = comp_b.request(
            "POST",
            "/api/loop/collab/match",
            {
                "material_type": "Textiles",
                "quantity_tonnes": 2.0,
                "pickup_location": "Mumbai",
                "delivery_destination": "Pune",
            },
        )
        self.assertEqual(status, 200)
        matched = next(m for m in match_res["matches"] if m["truckId"] == truck_id)
        self.assertEqual(matched["combinedCharge"], 4000)

        # 3. Mode B: Combine cargo into Company A's truck (available space drops 5.0 -> 3.0)
        status, comb_res = comp_b.request(
            "POST",
            "/api/loop/collab/combine",
            {
                "company_truck_id": truck_id,
                "company_b_name": "Mehta Agro Exports",
                "material_type": "Textiles",
                "quantity_tonnes": 2.0,
                "pickup_location": "Mumbai",
                "delivery_destination": "Pune",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(comb_res["truck"]["available_capacity_tonnes"], 3.0)
        bk_id = comb_res["booking"]["id"]

        # 4. Exceeding remaining free space (4.0t > 3.0t) is blocked (400)
        status, _ = comp_b.request(
            "POST",
            "/api/loop/collab/combine",
            {
                "company_truck_id": truck_id,
                "quantity_tonnes": 4.0,
                "pickup_location": "Mumbai",
                "delivery_destination": "Pune",
            },
        )
        self.assertEqual(status, 400)

        # 5. Tracking & delivery confirmation
        status, st1 = comp_a.request(
            "POST",
            f"/api/loop/collab/bookings/{bk_id}/status",
            {"tracking_stage": "In Transit"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(st1["booking"]["tracking_stage"], "In Transit")

        status, st2 = comp_a.request(
            "POST",
            f"/api/loop/collab/bookings/{bk_id}/status",
            {"tracking_stage": "Combined Cargo Delivered"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(st2["booking"]["tracking_stage"], "Combined Cargo Delivered")

    def test_13_connect_projects_multirfq_messaging_ratecards_and_erp_adapter(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Shipping Line filter + logistics_only separation preserves electrical == 30
        status, prov_all = client.request("GET", "/api/providers?logistics_only=1")
        self.assertEqual(status, 200)
        self.assertEqual(prov_all["counts"]["electrical"], 30)
        self.assertGreaterEqual(prov_all["counts"]["shipping_lines"], 2)
        self.assertTrue(all(p["category"] != "Electrical Business" for p in prov_all["providers"]))

        # 2. Partner GST onboarding (reject invalid GST, accept valid GST)
        status, _ = client.request(
            "POST",
            "/api/connect/register-partner",
            {
                "name": "Bad GST Partner",
                "category": "Shipping Line",
                "location": "JNPT",
                "service": "Feeder boxes",
                "gst_number": "INVALID123",
            },
        )
        self.assertEqual(status, 400)

        status, reg_res = client.request(
            "POST",
            "/api/connect/register-partner",
            {
                "name": "West Coast Feeder Line",
                "category": "Shipping Line",
                "location": "JNPT, Navi Mumbai",
                "service": "Weekly container feeder to Mundra",
                "gst_number": "27AAACW1122E1Z5",
                "iec_licence": "IEC-0399001122",
                "ports": "JNPT, Mundra",
                "lanes": "JNPT → Mundra",
                "price": "₹58,000 / 20ft",
            },
        )
        self.assertEqual(status, 201)
        new_partner_id = reg_res["provider"]["id"]
        self.assertEqual(reg_res["provider"]["badge_level"], "Basic KYC")

        # 3. Structured rate card added & exposed on profile
        status, rc_res = client.request(
            "POST",
            "/api/connect/rate-cards",
            {
                "partner_id": new_partner_id,
                "lane_from": "JNPT",
                "lane_to": "Mundra",
                "amount": 58000,
                "unit": "per 20ft container",
                "transit_days": 2,
            },
        )
        self.assertEqual(status, 201)
        status, prof_res = client.request("GET", f"/api/providers/{new_partner_id}")
        self.assertEqual(status, 200)
        self.assertTrue(any(rc["lane_to"] == "Mundra" for rc in prof_res["rateCards"]))

        # 4. Direct messaging on connection + RBAC check
        status, conns = client.request("GET", "/api/connect/connections")
        self.assertEqual(status, 200)
        if not conns["connections"]:
            _, c_res = client.request(
                "POST",
                "/api/connect/connections",
                {"provider_id": new_partner_id, "connection_type": "Partner Inquiry", "message": "Hello"},
            )
            conn_id = c_res["connection"]["id"]
        else:
            conn_id = conns["connections"][0]["id"]

        status, msg_res = client.request(
            "POST",
            f"/api/connect/connections/{conn_id}/messages",
            {"body": "Slot confirmed for Container Stuffing", "sender_role": "Business Owner"},
        )
        self.assertEqual(status, 201)
        status, msgs_get = client.request("GET", f"/api/connect/connections/{conn_id}/messages")
        self.assertEqual(status, 200)
        self.assertTrue(any("Slot confirmed" in m["body"] for m in msgs_get["messages"]))

        other_user = _TestClient()
        other_user.request("POST", "/api/auth/login", {"email": "partner@sahyadrifarms.in", "password": "Sahyadri@123"})
        status, _ = other_user.request("GET", f"/api/connect/connections/{conn_id}/messages")
        self.assertEqual(status, 403)

        # 5. Projects, milestones & expenses
        status, proj_res = client.request(
            "POST",
            "/api/connect/projects",
            {
                "title": "Nashik Export Chain",
                "origin": "Nashik",
                "destination": "JNPT",
                "cargo_type": "Cold Chain",
                "budget_inr": 85000,
                "deadline": "2026-12-28",
            },
        )
        self.assertEqual(status, 201)
        proj = proj_res["project"]
        ms_id = proj["milestones"][0]["id"]

        status, ms_upd = client.request("PATCH", f"/api/connect/milestones/{ms_id}", {"status": "Completed"})
        self.assertEqual(status, 200)
        self.assertEqual(ms_upd["milestone"]["status"], "Completed")

        status, exp_res = client.request(
            "POST",
            f"/api/connect/projects/{proj['id']}/expenses",
            {"category": "Customs", "description": "ICEGATE Filing Fee", "amount_inr": 4200},
        )
        self.assertEqual(status, 201)
        self.assertEqual(exp_res["expense"]["amount_inr"], 4200)

        # 6. ERP-first Multi-RFQ -> Quote comparison -> Accept -> Auto-Booking + ERP landed cost
        status, erp_res = client.request(
            "POST",
            "/api/erp/orders",
            {
                "customer_name": "Bajaj Export House",
                "sku": "EXP-204",
                "material_type": "Machinery",
                "weight_tonnes": 5.0,
                "pickup_address": "Pune",
                "drop_address": "JNPT",
            },
        )
        self.assertEqual(status, 201)
        erp_id = erp_res["order"]["id"]

        status, rfq_res = client.request(
            "POST",
            "/api/connect/rfqs",
            {"erp_order_id": erp_id, "project_id": proj["id"], "target_date": "2026-12-24", "auto_invite": True},
        )
        self.assertEqual(status, 201)
        rfq = rfq_res["rfq"]
        self.assertGreaterEqual(len(rfq["quotes"]), 2)

        status, extra_q = client.request(
            "POST",
            f"/api/connect/rfqs/{rfq['id']}/quote",
            {"provider_id": new_partner_id, "quoted_amount": 9800, "transit_days": 1, "rate_breakdown": "Lowest & Fastest promo"},
        )
        self.assertEqual(status, 201)
        quote_id = extra_q["quote"]["id"]

        status, acc_res = client.request("POST", f"/api/connect/rfqs/quotes/{quote_id}/accept", {})
        self.assertEqual(status, 200)
        self.assertEqual(acc_res["rfq"]["status"], "Booked")
        self.assertEqual(acc_res["shipment"]["status"], "Confirmed")
        self.assertEqual(acc_res["erpOrder"]["landed_cost"], 9800)

        # 7. Analytics & notifications
        status, ana_res = client.request("GET", "/api/connect/analytics")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(ana_res["kpis"]["ongoing_projects"], 1)
        self.assertGreaterEqual(len(ana_res["role_matrix"]), 8)
        self.assertGreaterEqual(len(ana_res["notifications"]), 1)
        notif_id = ana_res["notifications"][0]["id"]
        status, read_res = client.request("POST", f"/api/connect/notifications/{notif_id}/read", {})
        self.assertEqual(status, 200)
        self.assertTrue(read_res["read"])

    def test_14_routerescue_impact_recommendations_assignment_tracking_and_analytics(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Create an active shipment on Pune -> JNPT
        status, ship_res = client.request(
            "POST",
            "/api/shipments",
            {
                "route": "Pune → JNPT",
                "partner_name": "Sahyadri Fleet Operators",
                "goods_type": "Automotive Parts",
                "distance_km": 145,
                "status": "In Transit",
            },
        )
        self.assertEqual(status, 201)
        sid = ship_res["shipment"]["id"]

        # 2. Report Critical disruption linked to shipment (auto route + impact + recommendations)
        status, rep_res = client.request(
            "POST",
            "/api/disruptions",
            {
                "shipment_id": sid,
                "location_point": "Panvel",
                "severity": "Critical",
                "issue": "Expressway landslide bottleneck near Khalapur-Panvel",
            },
        )
        self.assertEqual(status, 201)
        inc = rep_res["disruption"]
        did = inc["id"]
        self.assertEqual(inc["status"], "Reported")
        self.assertEqual(inc["route"], "Pune → JNPT")
        self.assertEqual(inc["location_point"], "Panvel")
        self.assertGreaterEqual(inc["impacted_delivery_count"], 1)
        self.assertTrue(any(imp["id"] == sid for imp in inc["impacted_shipments"]))
        self.assertGreaterEqual(len(inc["recommendations"]), 1)
        self.assertIn("map_points", inc)

        # 3. Verify recommendations endpoint & confirm rescue assignment
        status, rec_res = client.request("GET", f"/api/disruptions/{did}/recommendations")
        self.assertEqual(status, 200)
        top_carrier = rec_res["recommendations"][0]
        self.assertIn("route_score", top_carrier)
        self.assertIn("capacity_tonnes", top_carrier)

        status, assign_res = client.request(
            "POST",
            f"/api/disruptions/{did}/assign",
            {
                "carrier_id": top_carrier["carrier_id"],
                "carrier_name": top_carrier["carrier_name"],
                "vehicle_code": top_carrier["vehicle_code"],
                "notes": "Dispatched bypass shuttle via NH-48",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(assign_res["disruption"]["status"], "Rescue Assigned")
        self.assertEqual(assign_res["disruption"]["assigned_carrier_name"], top_carrier["carrier_name"])

        # 4. RBAC check: unrelated business user cannot assign or update
        other = _TestClient()
        other.request("POST", "/api/auth/login", {"email": "partner@sahyadrifarms.in", "password": "Sahyadri@123"})
        status, _ = other.request("POST", f"/api/disruptions/{did}/assign", {"carrier_name": "Unauthorized"})
        self.assertEqual(status, 403)
        status, _ = other.request("PATCH", f"/api/disruptions/{did}", {"status": "Resolved"})
        self.assertEqual(status, 403)

        # 5. Live workflow progression -> In Transit -> Resolved
        status, st1 = client.request("PATCH", f"/api/disruptions/{did}", {"status": "In Transit"})
        self.assertEqual(status, 200)
        self.assertEqual(st1["disruption"]["status"], "In Transit")

        status, st2 = client.request(
            "PATCH",
            f"/api/disruptions/{did}",
            {"status": "Resolved", "resolution_notes": "Cargo handed over and reached JNPT gate."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(st2["disruption"]["status"], "Resolved")
        self.assertIsNotNone(st2["disruption"]["resolved_at"])
        self.assertGreaterEqual(len(st2["disruption"]["events"]), 4)

        # Linked shipment restored from Disrupted -> In Transit
        status, ships_after = client.request("GET", "/api/shipments")
        self.assertEqual(status, 200)
        linked_ship = next(s for s in ships_after["shipments"] if s["id"] == sid)
        self.assertEqual(linked_ship["status"], "In Transit")

        # 6. Analytics, filters, map hubs, and notifications
        status, list_res = client.request("GET", "/api/disruptions?severity=Critical&search=Panvel")
        self.assertEqual(status, 200)
        self.assertTrue(any(d["id"] == did for d in list_res["disruptions"]))
        self.assertGreaterEqual(list_res["analytics"]["resolved_incidents"], 1)
        self.assertIn("avg_resolution_display", list_res["analytics"])
        self.assertIn("Pune", list_res["hub_coordinates"])
        self.assertGreaterEqual(len(list_res["notifications"]), 1)

        notif_id = list_res["notifications"][0]["id"]
        status, n_read = client.request("POST", f"/api/disruptions/notifications/{notif_id}/read", {})
        self.assertEqual(status, 200)
        self.assertTrue(n_read["read"])

        status, n_all = client.request("POST", "/api/disruptions/notifications/read-all", {})
        self.assertEqual(status, 200)
        self.assertTrue(n_all["readAll"])

    def test_15_complaints_dispute_lifecycle_evidence_escalation_and_filters(self) -> None:
        import base64

        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Fetch initial seeded complaints & summary stats
        status, init_res = client.request("GET", "/api/complaints")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(init_res["stats"]["total"], 3)
        initial_total = init_res["stats"]["total"]
        initial_resolved = init_res["stats"]["resolved"]
        ship_id = init_res["shipments"][0]["id"]

        # 2. Raise a complaint with initial supporting invoice attachment
        invoice_b64 = base64.b64encode(b"GST-INVOICE-8841\nAmount: 18500\n").decode("ascii")
        status, create_res = client.request(
            "POST",
            "/api/complaints",
            {
                "category": "Customs & Clearance Issues",
                "shipment_id": ship_id,
                "against_party": "Customs",
                "against_name": "JNPT EDI Gate 3",
                "title": "Shipping bill container seal hold",
                "description": "Container held 14 hours due to mis-scanned seal manifest at gate.",
                "priority": "Medium",
                "file_name": "seal-invoice.txt",
                "mime_type": "text/plain",
                "content_base64": invoice_b64,
            },
        )
        self.assertEqual(status, 201)
        comp = create_res["complaint"]
        cid = comp["id"]
        code = comp["complaint_code"]
        self.assertTrue(code.startswith("CMP-"))
        self.assertEqual(comp["status"], "Submitted")
        self.assertEqual(len(create_res["evidence"]), 1)
        ev_id = create_res["evidence"][0]["id"]

        # 3. Verify evidence download & filter/search
        raw_status, raw_body = client.request("GET", f"/api/complaints/{cid}/evidence/{ev_id}/download")
        self.assertEqual(raw_status, 200)
        self.assertIn("GST-INVOICE-8841", raw_body)

        today_str = comp["created_at"][:10]
        status, filt_res = client.request(
            "GET",
            f"/api/complaints?search={code}&category=Customs%20%26%20Clearance%20Issues&status=Submitted&priority=Medium&date={today_str}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(filt_res["stats"]["total"], initial_total + 1)
        self.assertEqual(len(filt_res["complaints"]), 1)

        # 4. Communication, additional evidence upload & escalation
        status, msg_res = client.request(
            "POST",
            f"/api/complaints/{cid}/messages",
            {"body": "Submitted corrected gate seal log.", "sender_role": "Shipper / Complainant"},
        )
        self.assertEqual(status, 201)
        self.assertTrue(any("corrected gate seal log" in t["body"] for t in msg_res["timeline"]))

        extra_b64 = base64.b64encode(b"GATE-PHOTO-PROOF").decode("ascii")
        status, ev_res = client.request(
            "POST",
            f"/api/complaints/{cid}/evidence",
            {
                "doc_label": "Gate Seal Photo",
                "file_name": "gate-seal.txt",
                "mime_type": "text/plain",
                "content_base64": extra_b64,
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(len(ev_res["evidence"]), 2)

        status, esc_res = client.request(
            "POST",
            f"/api/complaints/{cid}/escalate",
            {"reason": "No clearance update after 12 hours"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(esc_res["complaint"]["is_escalated"], 1)
        self.assertEqual(esc_res["complaint"]["priority"], "High")

        # 5. RBAC: business user cannot patch status; unrelated user cannot read complaint
        status, _ = client.request("PATCH", f"/api/complaints/{cid}", {"status": "Resolved"})
        self.assertEqual(status, 403)

        other = _TestClient()
        other.request("POST", "/api/auth/login", {"email": "partner@sahyadrifarms.in", "password": "Sahyadri@123"})
        status, _ = other.request("GET", f"/api/complaints/{cid}")
        self.assertEqual(status, 403)

        # 6. Admin resolves complaint and stats update dynamically
        admin = _TestClient()
        admin.request("POST", "/api/auth/login", {"email": "admin@relay360.in", "password": "Admin360@123"})
        status, adm_res = admin.request(
            "PATCH",
            f"/api/complaints/{cid}",
            {
                "status": "Resolved",
                "assigned_to": "System Admin",
                "resolution_summary": "Verified manifest and released container at JNPT gate.",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(adm_res["complaint"]["status"], "Resolved")
        self.assertIsNotNone(adm_res["complaint"]["resolved_at"])

        status, after_res = client.request("GET", "/api/complaints")
        self.assertEqual(status, 200)
        self.assertEqual(after_res["stats"]["resolved"], initial_resolved + 1)

    def test_16_coco_unified_connections_coordination_conflicts_and_shared_activity(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. Partner discovery includes contact info for logistics partners
        status, prov_res = client.request("GET", "/api/providers?logistics_only=1")
        self.assertEqual(status, 200)
        trans = next(p for p in prov_res["providers"] if p["category"] == "Transporter")
        self.assertTrue(bool(trans.get("contact_email")))
        self.assertTrue(bool(trans.get("contact_phone")))

        # 2. Connection Accept / Reject alias lifecycle
        other_prov = next(p for p in prov_res["providers"] if p["id"] != trans["id"] and not p.get("connection_status"))
        status, c_res = client.request(
            "POST",
            "/api/connect/connections",
            {"provider_id": other_prov["id"], "connection_type": "Shipment Tie-up", "message": "Coordinate docks"},
        )
        self.assertEqual(status, 201)
        conn_id = c_res["connection"]["id"]

        admin = _TestClient()
        admin.request("POST", "/api/auth/login", {"email": "admin@relay360.in", "password": "Admin360@123"})
        status, acc_res = admin.request("PATCH", f"/api/connect/connections/{conn_id}", {"status": "Accepted"})
        self.assertEqual(status, 200)
        self.assertEqual(acc_res["connection"]["status"], "Connected")

        # 3. Schedule coordination task & trigger warehouse slot conflict detection
        status, t1_res = client.request(
            "POST",
            "/api/coco/coordination",
            {
                "title": "Chakan Assembly Pickup",
                "task_type": "Pickup Schedule",
                "partner_id": other_prov["id"],
                "assigned_to": "Aarav Mehta",
                "location": "Chakan",
                "warehouse_name": "Chakan Hub",
                "warehouse_slot": "Dock-C09",
                "transporter_schedule": "MH-12-CH-2211",
                "pickup_time": "2027-01-10T09:00",
                "delivery_time": "2027-01-10T13:00",
                "handover_notes": "Gate seal check",
            },
        )
        self.assertEqual(status, 201)
        t1 = t1_res["task"]
        self.assertEqual(t1["conflict_flag"], 0)

        status, t2_res = client.request(
            "POST",
            "/api/coco/coordination",
            {
                "title": "Overlapping Dock-C09 Cross-Dock",
                "task_type": "Warehouse Slot",
                "partner_id": other_prov["id"],
                "assigned_to": "Priya Deshmukh",
                "location": "Chakan",
                "warehouse_name": "Chakan Hub",
                "warehouse_slot": "Dock-C09",
                "pickup_time": "2027-01-10T10:30",
                "delivery_time": "2027-01-10T14:30",
            },
        )
        self.assertEqual(status, 201)
        t2 = t2_res["task"]
        self.assertEqual(t2["conflict_flag"], 1)
        self.assertIn("Dock-C09", t2["conflict_reason"])

        # 4. Update task approval, handover & completion (clearing conflict), plus RBAC guard
        other_user = _TestClient()
        other_user.request("POST", "/api/auth/login", {"email": "partner@sahyadrifarms.in", "password": "Sahyadri@123"})
        status, _ = other_user.request("PATCH", f"/api/coco/coordination/{t2['id']}", {"status": "Completed"})
        self.assertEqual(status, 403)

        status, upd_res = client.request(
            "PATCH",
            f"/api/coco/coordination/{t2['id']}",
            {
                "status": "Handed Over",
                "approval_status": "Approved",
                "handover_notes": "Shifted to Dock-C10 and handed over cleanly.",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(upd_res["task"]["status"], "Handed Over")
        self.assertEqual(upd_res["task"]["approval_status"], "Approved")
        self.assertEqual(upd_res["task"]["conflict_flag"], 0)

        # 5. Shared Activity Dashboard & notifications
        status, act_res = client.request("GET", "/api/coco/activity")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(act_res["stats"]["active_partnerships"], 1)
        self.assertGreaterEqual(act_res["stats"]["ongoing_tasks"], 1)
        self.assertGreaterEqual(len(act_res["notifications"]), 1)

        nid = act_res["notifications"][0]["id"]
        status, nr = client.request("POST", f"/api/coco/notifications/{nid}/read", {})
        self.assertEqual(status, 200)
        self.assertTrue(nr["read"])

        status, na = client.request("POST", "/api/coco/notifications/read-all", {})
        self.assertEqual(status, 200)
        self.assertTrue(na["readAll"])

    def test_17_smart_freight_rate_comparison_sheets_pdf_and_quotes(self) -> None:
        client = _TestClient()
        status, _ = client.request(
            "POST",
            "/api/auth/login",
            {"email": "demo@relay360.in", "password": "Relay360@123"},
        )
        self.assertEqual(status, 200)

        # 1. All 50 published sheet entries present & honest Estimated/Quote Needed labels
        status, all_res = client.request("GET", "/api/freight-compare/rates?mode=all&include_carriers=0")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(all_res["rates"]), 50)
        self.assertEqual(all_res["usd_inr_rate"], 92.4)
        self.assertTrue(any(r["rate_type"] == "Quote Needed" and r["freight_display"] == "Request Quote" for r in all_res["rates"]))

        # 2. India -> Dubai triggers DUBAI WARNING + Sea/Air comparison with Cheapest/Fastest
        status, dubai_res = client.request(
            "GET",
            "/api/freight-compare/rates?origin_country=India&dest_country=UAE&dest_city=Dubai&mode=Sea&include_carriers=1",
        )
        self.assertEqual(status, 200)
        self.assertTrue(any("DUBAI WARNING" in w for w in dubai_res["warnings"]))
        self.assertIsNotNone(dubai_res["cheapest_id"])
        self.assertTrue(any(r["is_cheapest"] for r in dubai_res["rates"]))
        self.assertTrue(any(r["provider_name"] == "Maersk" and r["total_display"] == "Request Quote" for r in dubai_res["rates"]))

        # 3. International Rail/Truck lane warning
        status, rail_res = client.request(
            "GET",
            "/api/freight-compare/rates?origin_country=India&dest_country=USA&mode=Rail",
        )
        self.assertEqual(status, 200)
        self.assertTrue(any("INTERNATIONAL RAIL/TRUCK" in w for w in rail_res["warnings"]))

        # 4. Upload CSV rate sheet with Live itemized charges & verify Total Cost USD calculation
        csv_text = (
            "provider_name,mode,origin_country,origin_city,dest_country,dest_city,container_size,unit,rate_min_usd,rate_max_usd,rate_type,fuel_charge_usd,port_charge_usd,handling_charge_usd,customs_charge_usd,insurance_usd,tax_usd,transit_days,validity_note\n"
            "Maersk Spot Direct API,Sea,India,Mumbai,USA,New York,20ft,20ft,2100,2100,Live,150,200,75,100,40,35,24,2026-12-31\n"
        )
        status, up_res = client.request(
            "POST",
            "/api/freight-compare/rate-sheets",
            {"csv_text": csv_text},
        )
        self.assertEqual(status, 201)
        self.assertEqual(up_res["inserted_count"], 1)

        status, usa_res = client.request(
            "GET",
            "/api/freight-compare/rates?origin_country=India&dest_country=USA&mode=Sea&rate_filter=Live&sort=speed_asc",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(usa_res["rates"]), 1)
        live_row = usa_res["rates"][0]
        self.assertEqual(live_row["rate_type"], "Live")
        self.assertEqual(live_row["total_min_usd"], 2700.0)
        self.assertIn("Fuel $150", live_row["fuel_port_handling_customs"])
        self.assertIn("Ins $40", live_row["insurance_and_taxes"])

        # 5. "Get Quote" button persists a real quotation request
        status, q_res = client.request(
            "POST",
            "/api/freight-compare/quote",
            {
                "provider_name": "CMA CGM",
                "origin": "Sydney, Australia",
                "destination": "Chennai, India",
                "mode": "Sea",
                "cargo_type": "Automotive / Machinery",
                "container_size": "20ft",
                "shipping_date": "2026-12-22",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(q_res["quotation"]["provider_name"], "CMA CGM")

        # 6. Export comparison as genuine PDF binary
        pdf_status, pdf_body = client.request(
            "GET",
            "/api/freight-compare/export-pdf?origin_country=India&dest_country=USA&mode=Sea",
        )
        self.assertEqual(pdf_status, 200)
        self.assertTrue(str(pdf_body).startswith("%PDF-1.4"))

    def test_18_loadloop_two_way_space_requests_and_notifications(self) -> None:
        biz = _TestClient()
        status, _ = biz.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Riya Kulkarni",
                "email": "riya_biz_ll@msme.in",
                "business_name": "Kulkarni Spices Pvt Ltd",
                "role": "business",
                "password": "Password123!",
            },
        )
        self.assertEqual(status, 201)

        trans1 = _TestClient()
        status, _ = trans1.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Manoj Patil",
                "email": "manoj_trans1@fleet.in",
                "business_name": "Patil Highway Carriers",
                "role": "operator",
                "password": "Password123!",
            },
        )
        self.assertEqual(status, 201)

        trans2 = _TestClient()
        status, _ = trans2.request(
            "POST",
            "/api/auth/register",
            {
                "name": "Suresh Verma",
                "email": "suresh_trans2@fleet.in",
                "business_name": "Verma Freight Express",
                "role": "operator",
                "password": "Password123!",
            },
        )
        self.assertEqual(status, 201)

        # Transporter 1 publishes two vehicles
        status, v1_res = trans1.request(
            "POST",
            "/api/loadloop/space/vehicles",
            {
                "truck_code": "MH-12-PT-1010",
                "vehicle_type": "14ft Eicher",
                "total_capacity_tonnes": 6.0,
                "occupied_tonnes": 2.0,
                "current_location": "Pune",
                "destination": "Mumbai",
                "route": "Pune → Lonavala → Mumbai",
                "rate_per_ton": 1800,
            },
        )
        self.assertEqual(status, 201)
        truck1_id = v1_res["truck"]["id"]

        status, v2_res = trans1.request(
            "POST",
            "/api/loadloop/space/vehicles",
            {
                "truck_code": "MH-12-PT-2020",
                "vehicle_type": "19ft Container",
                "total_capacity_tonnes": 8.0,
                "occupied_tonnes": 3.0,
                "current_location": "Nashik",
                "destination": "JNPT",
                "route": "Nashik → Bhiwandi → JNPT",
                "rate_per_ton": 2100,
            },
        )
        self.assertEqual(status, 201)
        truck2_id = v2_res["truck"]["id"]

        # 1. Business views transporters (private email hidden before acceptance)
        status, biz_ov = biz.request("GET", "/api/loadloop/space/overview")
        self.assertEqual(status, 200)
        found_t1 = next(t for t in biz_ov["transporters"] if t["id"] == truck1_id)
        self.assertEqual(found_t1["available_capacity_tonnes"], 4.0)
        self.assertNotIn("transporter_contact_email", found_t1)

        # 2. Validation: invalid excess weight & role restriction
        status, _ = biz.request(
            "POST",
            "/api/loadloop/space/requests",
            {
                "truck_id": truck1_id,
                "requested_route": "Pune → Mumbai",
                "cargo_type": "FMCG / Food",
                "cargo_weight_tonnes": 9.5,
            },
        )
        self.assertEqual(status, 400)

        status, _ = trans1.request(
            "POST",
            "/api/loadloop/space/requests",
            {
                "truck_id": truck1_id,
                "requested_route": "Pune → Mumbai",
                "cargo_type": "Textiles",
                "cargo_weight_tonnes": 1.0,
            },
        )
        self.assertEqual(status, 403)

        # 3. Business sends valid space request with matching place & timing
        status, req_res = biz.request(
            "POST",
            "/api/loadloop/space/requests",
            {
                "truck_id": truck1_id,
                "pickup_place": "Pune",
                "drop_place": "Mumbai",
                "requested_route": "Pune → Mumbai",
                "requested_timing": "Today 19:00",
                "cargo_type": "FMCG / Food",
                "cargo_weight_tonnes": 1.5,
                "cargo_notes": "24 sealed spice pallets",
            },
        )
        self.assertEqual(status, 201)
        req_id = req_res["request"]["id"]
        self.assertEqual(req_res["request"]["status"], "Pending")
        self.assertEqual(req_res["request"]["transporter_contact_email"], "")
        self.assertTrue(req_res["request"]["conditions"]["placeMatch"])
        self.assertTrue(req_res["request"]["conditions"]["timingMatch"])
        self.assertTrue(req_res["request"]["conditions"]["spaceMatch"])
        self.assertTrue(req_res["request"]["conditions"]["allMatched"])

        # 4. Duplicate pending request on same vehicle blocked
        status, _ = biz.request(
            "POST",
            "/api/loadloop/space/requests",
            {
                "truck_id": truck1_id,
                "requested_route": "Pune → Mumbai",
                "cargo_type": "FMCG / Food",
                "cargo_weight_tonnes": 1.5,
            },
        )
        self.assertEqual(status, 409)

        # 5. Transporter 1 receives real unseen notification; Transporter 2 sees none
        status, t2_notif = trans2.request("GET", "/api/loadloop/space/notifications")
        self.assertEqual(status, 200)
        self.assertEqual(t2_notif["pendingCount"], 0)

        status, t1_notif = trans1.request("GET", "/api/loadloop/space/notifications")
        self.assertEqual(status, 200)
        self.assertEqual(t1_notif["pendingCount"], 1)
        self.assertEqual(len(t1_notif["unseenNotifications"]), 1)
        self.assertEqual(t1_notif["unseenNotifications"][0]["business_name"], "Kulkarni Spices Pvt Ltd")
        self.assertEqual(t1_notif["unseenNotifications"][0]["vehicle_code"], "MH-12-PT-1010")
        self.assertTrue(t1_notif["unseenNotifications"][0]["conditions"]["allMatched"])

        # 6. Wrong transporter cannot respond; capacity confirmation required before Accept
        status, _ = trans2.request(
            "POST",
            f"/api/loadloop/space/requests/{req_id}/respond",
            {"decision": "Accepted", "capacity_confirmed": True},
        )
        self.assertEqual(status, 403)

        status, _ = trans1.request(
            "POST",
            f"/api/loadloop/space/requests/{req_id}/respond",
            {"decision": "Accepted", "capacity_confirmed": False},
        )
        self.assertEqual(status, 400)

        # 7. Transporter 1 confirms capacity and accepts -> both sides updated & details shared
        status, acc_res = trans1.request(
            "POST",
            f"/api/loadloop/space/requests/{req_id}/respond",
            {
                "decision": "Accepted",
                "capacity_confirmed": True,
                "confirmed_available_tonnes": 4.0,
                "transporter_response_note": "Dock Gate 2 at 17:30",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(acc_res["request"]["status"], "Accepted")
        self.assertEqual(acc_res["request"]["capacity_confirmed"], 1)
        self.assertEqual(acc_res["truck"]["available_capacity_tonnes"], 2.5)
        self.assertEqual(acc_res["truck"]["occupied_tonnes"], 3.5)

        # Verify persisted two-way connection after fresh re-login / reload
        biz_relog = _TestClient()
        biz_relog.request("POST", "/api/auth/login", {"email": "riya_biz_ll@msme.in", "password": "Password123!"})
        status, biz_after = biz_relog.request("GET", "/api/loadloop/space/overview")
        self.assertEqual(status, 200)
        self.assertEqual(len(biz_after["confirmedConnections"]), 1)
        conn_biz = biz_after["confirmedConnections"][0]
        self.assertEqual(conn_biz["status"], "Accepted")
        self.assertEqual(conn_biz["transporter_contact_email"], "manoj_trans1@fleet.in")
        self.assertEqual(conn_biz["agreed_estimated_charge"], 2700)

        status, t1_after = trans1.request("GET", "/api/loadloop/space/overview")
        self.assertEqual(status, 200)
        self.assertEqual(len(t1_after["confirmedConnections"]), 1)
        conn_t1 = t1_after["confirmedConnections"][0]
        self.assertEqual(conn_t1["business_contact_email"], "riya_biz_ll@msme.in")
        self.assertEqual(conn_t1["cargo_weight_tonnes"], 1.5)

        # Notification should now be marked seen and pendingCount 0
        status, t1_notif_after = trans1.request("GET", "/api/loadloop/space/notifications")
        self.assertEqual(status, 200)
        self.assertEqual(t1_notif_after["pendingCount"], 0)
        self.assertEqual(len(t1_notif_after["unseenNotifications"]), 0)

        # 8. Reject flow on second truck leaves capacity untouched and updates both dashboards
        status, req2 = biz.request(
            "POST",
            "/api/loadloop/space/requests",
            {
                "truck_id": truck2_id,
                "requested_route": "Nashik → JNPT",
                "cargo_type": "Textiles",
                "cargo_weight_tonnes": 2.0,
            },
        )
        self.assertEqual(status, 201)
        req2_id = req2["request"]["id"]

        status, rej_res = trans1.request(
            "POST",
            f"/api/loadloop/space/requests/{req2_id}/respond",
            {
                "decision": "Rejected",
                "transporter_response_note": "Full container reserved on next leg",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(rej_res["request"]["status"], "Rejected")
        self.assertEqual(rej_res["truck"]["available_capacity_tonnes"], 5.0)

        status, biz_final = biz.request("GET", "/api/loadloop/space/overview")
        self.assertEqual(status, 200)
        rej_item = next(r for r in biz_final["requests"] if r["id"] == req2_id)
        self.assertEqual(rej_item["status"], "Rejected")
        self.assertEqual(rej_item["transporter_contact_email"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
