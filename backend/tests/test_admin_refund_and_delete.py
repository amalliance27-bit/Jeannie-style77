"""
Backend tests for iteration 17:
- Admin product create/delete round-trip
- Admin order refund (stripe path with test key, and manual/zelle path)
"""
import os
import uuid
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    # Fallback for backend env - read frontend .env
    with open("/app/frontend/.env") as f:
        for ln in f:
            if ln.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = ln.split("=", 1)[1].strip().rstrip("/")


ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"
DEMO_EMAIL = "demo@luxe.com"
DEMO_PASSWORD = "password123"


# ----------------------------- fixtures -----------------------------
@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(f"{BASE_URL}/api/auth/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=20)
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    return r.json()["token"]


@pytest.fixture(scope="module")
def demo_token():
    r = requests.post(f"{BASE_URL}/api/auth/login",
                      json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}, timeout=20)
    if r.status_code != 200:
        # Try to register
        r = requests.post(f"{BASE_URL}/api/auth/register",
                          json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD, "name": "Demo"}, timeout=20)
        assert r.status_code == 200, f"demo register failed: {r.status_code} {r.text}"
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture(scope="module")
def demo_headers(demo_token):
    return {"Authorization": f"Bearer {demo_token}"}


# ----------------------------- Product create/delete -----------------------------
class TestAdminProductDelete:
    def test_create_then_delete_product(self, admin_headers):
        payload = {
            "title": "TEST_DeleteMe Handbag",
            "designer": "TEST_Brand",
            "category": "Handbags",
            "price": 999.0,
            "condition": "Excellent",
            "description": "Temp product to verify delete flow",
            "images": [],
        }
        # CREATE
        r = requests.post(f"{BASE_URL}/api/admin/products", json=payload,
                          headers=admin_headers, timeout=20)
        assert r.status_code == 200, f"create failed: {r.status_code} {r.text}"
        prod = r.json()
        pid = prod["id"]
        assert prod["title"] == "TEST_DeleteMe Handbag"

        # Confirm visible in /products
        listing = requests.get(f"{BASE_URL}/api/products?limit=500", timeout=20).json()
        assert any(p["id"] == pid for p in listing.get("items", [])), "created product missing from /products"

        # DELETE
        r = requests.delete(f"{BASE_URL}/api/admin/products/{pid}",
                            headers=admin_headers, timeout=20)
        assert r.status_code == 200, f"delete failed: {r.status_code} {r.text}"
        body = r.json()
        assert body.get("ok") is True, f"expected ok:true, got {body}"

        # Verify not returned by listing
        listing2 = requests.get(f"{BASE_URL}/api/products?limit=500", timeout=20).json()
        assert not any(p["id"] == pid for p in listing2.get("items", [])), \
            "product still listed after delete"

    def test_delete_nonexistent_returns_ok(self, admin_headers):
        # Current impl returns ok:true for missing id (idempotent). Just document behavior.
        r = requests.delete(f"{BASE_URL}/api/admin/products/{uuid.uuid4()}",
                            headers=admin_headers, timeout=20)
        assert r.status_code == 200
        assert r.json().get("ok") is True

    def test_delete_unauthenticated(self):
        # Should fail without admin token
        r = requests.delete(f"{BASE_URL}/api/admin/products/{uuid.uuid4()}", timeout=20)
        assert r.status_code in (401, 403), f"expected 401/403 got {r.status_code}"


# ----------------------------- Refund flow -----------------------------
class TestAdminRefund:
    def _seed_product(self, admin_headers) -> str:
        r = requests.post(f"{BASE_URL}/api/admin/products", json={
            "title": "TEST_Refund Product",
            "designer": "TEST_D",
            "category": "Handbags",
            "price": 250.0,
            "condition": "Excellent",
            "description": "For refund tests",
            "images": [],
        }, headers=admin_headers, timeout=20)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def test_refund_manual_zelle_order(self, admin_headers, demo_headers):
        # 1) Create a product
        pid = self._seed_product(admin_headers)
        try:
            # 2) Place a manual (zelle) order as demo user
            r = requests.post(f"{BASE_URL}/api/checkout/manual", json={
                "items": [{"product_id": pid, "quantity": 1}],
                "method": "zelle",
                "contact_email": DEMO_EMAIL,
                "contact_name": "Demo Buyer",
                "note": "test manual order",
            }, headers=demo_headers, timeout=20)
            assert r.status_code == 200, f"manual checkout failed: {r.status_code} {r.text}"
            body = r.json()
            oid = body["order_id"]
            assert body["status"] == "pending_manual_payment"

            # 3) Refund it as admin
            rr = requests.post(f"{BASE_URL}/api/admin/orders/{oid}/refund",
                               json={"reason": "TEST_reason"},
                               headers=admin_headers, timeout=25)
            assert rr.status_code == 200, f"refund failed: {rr.status_code} {rr.text}"
            data = rr.json()
            assert data.get("ok") is True
            assert data.get("amount") == body["amount"], f"expected refund amount {body['amount']}, got {data.get('amount')}"
            # For zelle there should be NO gateway_result / gateway_error
            assert data.get("gateway_result") is None
            assert "gateway_error" not in data

            # 4) Verify order marked refunded in /admin/orders
            olist = requests.get(f"{BASE_URL}/api/admin/orders",
                                 headers=admin_headers, timeout=20).json()
            found = next((o for o in olist if o["id"] == oid), None)
            assert found is not None
            assert found["status"] == "refunded"
            assert found.get("refund_amount") == body["amount"]
            assert found.get("refund_reason") == "TEST_reason"
            assert found.get("refunded_at")

            # 5) Second refund attempt should 400 (already refunded)
            rr2 = requests.post(f"{BASE_URL}/api/admin/orders/{oid}/refund",
                                json={"reason": "duplicate"},
                                headers=admin_headers, timeout=20)
            assert rr2.status_code == 400
        finally:
            requests.delete(f"{BASE_URL}/api/admin/products/{pid}", headers=admin_headers, timeout=20)

    def test_refund_stripe_order_via_direct_db_insert(self, admin_headers):
        """Synthesize a stripe-paid order in mongo then refund it.
        Gateway call is expected to fail silently (test key) but DB status update must succeed.
        """
        import asyncio
        try:
            from motor.motor_asyncio import AsyncIOMotorClient
        except Exception:
            pytest.skip("motor not available in test env")

        mongo_url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
        db_name = os.environ.get("DB_NAME", "test_database")
        # Read from backend .env if not exported
        if not os.environ.get("DB_NAME"):
            try:
                with open("/app/backend/.env") as f:
                    for ln in f:
                        if ln.startswith("DB_NAME="):
                            db_name = ln.split("=", 1)[1].strip().strip('"').strip("'")
                        elif ln.startswith("MONGO_URL="):
                            mongo_url = ln.split("=", 1)[1].strip().strip('"').strip("'")
            except FileNotFoundError:
                pass

        oid = str(uuid.uuid4())

        async def _seed():
            cli = AsyncIOMotorClient(mongo_url)
            db = cli[db_name]
            await db.orders.insert_one({
                "id": oid,
                "user_id": None,
                "user_email": DEMO_EMAIL,
                "amount": 123.45,
                "currency": "usd",
                "items": [],
                "payment_method": "stripe",
                "session_id": "cs_test_fake_session_id_TESTONLY",
                "status": "paid",
                "created_at": "2026-01-01T00:00:00+00:00",
            })
            cli.close()

        async def _cleanup():
            cli = AsyncIOMotorClient(mongo_url)
            db = cli[db_name]
            await db.orders.delete_one({"id": oid})
            cli.close()

        asyncio.run(_seed())
        try:
            r = requests.post(f"{BASE_URL}/api/admin/orders/{oid}/refund",
                              json={"reason": "TEST_stripe"},
                              headers=admin_headers, timeout=40)
            assert r.status_code == 200, f"stripe refund failed: {r.status_code} {r.text}"
            data = r.json()
            assert data.get("ok") is True
            assert data.get("amount") == 123.45
            # Gateway may either return error dict or gateway_error string; DB update must still succeed.
            # Verify via /admin/orders
            olist = requests.get(f"{BASE_URL}/api/admin/orders",
                                 headers=admin_headers, timeout=20).json()
            found = next((o for o in olist if o["id"] == oid), None)
            assert found is not None
            assert found["status"] == "refunded"
            assert found.get("refund_amount") == 123.45
        finally:
            asyncio.run(_cleanup())

    def test_refund_nonexistent_order_returns_404(self, admin_headers):
        r = requests.post(f"{BASE_URL}/api/admin/orders/{uuid.uuid4()}/refund",
                          json={"reason": "x"}, headers=admin_headers, timeout=15)
        assert r.status_code == 404

    def test_refund_requires_admin(self, demo_headers):
        r = requests.post(f"{BASE_URL}/api/admin/orders/{uuid.uuid4()}/refund",
                          json={"reason": "x"}, headers=demo_headers, timeout=15)
        assert r.status_code in (401, 403)
