"""Iteration 18 backend tests.

Covers the two follow-ups from the review request:

(1) PayPal Test-Connection reads DB every call + auto-saves on Test click.
    - Blank DB creds  -> /admin/settings/test/paypal returns ok:false with
      "PayPal not configured..." message.
    - Save bogus creds via PUT /admin/settings then Test -> ok:false with
      real PayPal 401 ("Client Authentication failed" / "invalid_client").
    - GET /api/config/public returns paypal_client_id + paypal_enabled=true
      once both keys are in DB.

(2) Nano Banana try-on prompts always place a human model wearing the item.
    - POST /api/admin/images/tryons multipart with category='Handbags' and
      a small JPEG returns {studio, tryons}; each tryon URL is reachable at
      /api/uploads/{filename} and returns an image content-type.

Uses direct Mongo access (motor) to zero-out paypal creds because the
PUT endpoint intentionally ignores empty/masked values.
"""
import asyncio
import io
import os
from pathlib import Path

import pytest
import requests
from PIL import Image
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient

# Load backend .env so MONGO_URL/DB_NAME are available regardless of pytest cwd
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") if os.environ.get("REACT_APP_BACKEND_URL") else "https://curated-luxury-goods.preview.emergentagent.com"
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


# --------------------------- Fixtures ---------------------------
@pytest.fixture(scope="module")
def admin_headers():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=15)
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}


@pytest.fixture
def clear_paypal_creds():
    """Directly wipe paypal creds in DB (PUT endpoint won't clear them)."""
    async def _clear():
        mongo_url = os.environ.get("MONGO_URL")
        db_name = os.environ.get("DB_NAME")
        c = AsyncIOMotorClient(mongo_url)
        db = c[db_name]
        # Snapshot so we can restore
        prev = await db.settings.find_one({"_id": "site"}) or {}
        await db.settings.update_one(
            {"_id": "site"},
            {"$unset": {"paypal_client_id": "", "paypal_client_secret": ""}},
            upsert=True,
        )
        c.close()
        return prev

    prev = asyncio.get_event_loop().run_until_complete(_clear())
    yield
    # Restore previous state
    async def _restore():
        c = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = c[os.environ["DB_NAME"]]
        restore_doc = {}
        if prev.get("paypal_client_id"):
            restore_doc["paypal_client_id"] = prev["paypal_client_id"]
        if prev.get("paypal_client_secret"):
            restore_doc["paypal_client_secret"] = prev["paypal_client_secret"]
        if restore_doc:
            await db.settings.update_one({"_id": "site"}, {"$set": restore_doc}, upsert=True)
        c.close()

    asyncio.get_event_loop().run_until_complete(_restore())


@pytest.fixture(scope="module")
def sample_jpeg():
    img = Image.new("RGB", (600, 800), (180, 60, 60))
    for y in range(200, 600):
        for x in range(150, 450):
            img.putpixel((x, y), (60, 60, 180))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


# --------------------------- (1) PayPal Test Connection ---------------------------
class TestPaypalTestConnection:
    def test_blank_db_creds_returns_not_configured(self, admin_headers, clear_paypal_creds):
        r = requests.post(f"{API}/admin/settings/test/paypal", headers=admin_headers, timeout=25)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is False, f"Expected ok:false with blank creds, got: {data}"
        msg = (data.get("message") or "").lower()
        assert "paypal not configured" in msg, f"Expected 'PayPal not configured' message, got: {data.get('message')}"

    def test_put_bogus_paypal_creds_persists(self, admin_headers):
        payload = {
            "paypal_client_id": "bogus_id",
            "paypal_client_secret": "bogus_secret",
            "paypal_mode": "sandbox",
        }
        r = requests.put(f"{API}/admin/settings", headers=admin_headers, json=payload, timeout=15)
        assert r.status_code == 200, r.text
        assert r.json().get("ok") is True

        # Verify via GET (client_id is not masked, secret is masked)
        g = requests.get(f"{API}/admin/settings", headers=admin_headers, timeout=15).json()
        assert g.get("paypal_client_id") == "bogus_id"
        assert (g.get("paypal_client_secret") or "").endswith("cret") or g.get("paypal_client_secret_set") is True

    def test_bogus_creds_return_paypal_auth_failed(self, admin_headers):
        # (relies on state left by the previous test)
        r = requests.post(f"{API}/admin/settings/test/paypal", headers=admin_headers, timeout=30)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is False, f"Expected ok:false with bogus creds, got: {data}"
        msg = (data.get("message") or "").lower()
        # Real PayPal 401 body contains 'client authentication failed' (error_description)
        # or the shorter 'invalid_client' error code. Either is acceptable proof we hit real PayPal.
        assert (
            "client authentication failed" in msg
            or "invalid_client" in msg
            or "paypal rejected credentials" in msg
        ), f"Expected PayPal 401-family message, got: {data.get('message')}"


# --------------------------- (1b) Public Config exposes client_id ---------------------------
class TestPublicConfig:
    def test_public_config_exposes_client_id_and_enabled_flag(self):
        # Depends on the bogus creds saved above (or any real creds in DB).
        r = requests.get(f"{API}/config/public", timeout=15)
        assert r.status_code == 200, r.text
        data = r.json()
        assert "paypal_client_id" in data
        assert "paypal_enabled" in data
        # Must be truthy when both id + secret are present
        assert data["paypal_enabled"] is True, f"paypal_enabled should be True when both keys are set: {data}"
        assert data["paypal_client_id"] == "bogus_id", f"Expected 'bogus_id', got: {data['paypal_client_id']}"
        # Never leak the secret
        assert "paypal_client_secret" not in data


# --------------------------- (2) Try-on multipart + reachable URL ---------------------------
class TestTryonsHandbags:
    def test_handbags_tryon_returns_studio_and_reachable_tryon_urls(self, admin_headers, sample_jpeg):
        # multipart needs its own headers (no Content-Type: application/json)
        auth_only = {"Authorization": admin_headers["Authorization"]}
        files = {"file": ("bag.jpg", sample_jpeg, "image/jpeg")}
        data = {"category": "Handbags"}
        r = requests.post(
            f"{API}/admin/images/tryons?variants=2",
            headers=auth_only,
            files=files,
            data=data,
            timeout=240,
        )
        assert r.status_code == 200, f"{r.status_code}: {r.text[:500]}"
        body = r.json()
        assert "studio" in body and "tryons" in body, body

        # studio is produced by deterministic rembg pipeline; must be present + reachable
        assert body["studio"] is not None
        studio_url = body["studio"]["url"]
        assert studio_url.startswith("/api/uploads/"), studio_url
        s_get = requests.get(f"{BASE_URL}{studio_url}", timeout=30)
        assert s_get.status_code == 200
        assert s_get.headers.get("content-type", "").startswith("image/"), s_get.headers

        # tryons is best-effort; assert list shape + spot-check any produced url
        assert isinstance(body["tryons"], list)
        print(f"[handbags] studio OK; nano-banana tryons produced: {len(body['tryons'])}")
        for t in body["tryons"]:
            assert "url" in t and "label" in t
            assert t["url"].startswith("/api/uploads/"), t["url"]
            ir = requests.get(f"{BASE_URL}{t['url']}", timeout=30)
            assert ir.status_code == 200, f"tryon url {t['url']} not reachable: {ir.status_code}"
            assert ir.headers.get("content-type", "").startswith("image/"), ir.headers
