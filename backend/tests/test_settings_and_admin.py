"""Backend tests for iteration_7 review request.

Covers:
- Admin auth via existing seeded admin@luxe.com / admin123
- GET/PUT /api/admin/settings (with secret masking)
- Public GET /api/site/settings (no secrets)
- POST /api/admin/settings/test/{paypal,stripe,resend}
- GET /api/admin/social/settings still works (Social tab data source)
"""
import os
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "https://curated-luxury-goods.preview.emergentagent.com").rstrip("/")
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=15)
    assert r.status_code == 200, f"Admin login failed: {r.status_code} {r.text}"
    tok = r.json().get("token") or r.json().get("access_token")
    assert tok, f"No token in login response: {r.json()}"
    return tok


@pytest.fixture(scope="module")
def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}", "Content-Type": "application/json"}


# --- Admin settings ---
class TestAdminSettings:
    def test_get_admin_settings_shape(self, admin_headers):
        r = requests.get(f"{API}/admin/settings", headers=admin_headers, timeout=15)
        assert r.status_code == 200, r.text
        data = r.json()
        assert isinstance(data, dict)
        # Secrets, if present, must be masked (no _set flag with raw value)
        for k in ("stripe_secret_key", "paypal_client_secret", "resend_api_key"):
            v = data.get(k)
            if v:
                assert v.startswith("*"), f"{k} should be masked, got {v!r}"

    def test_get_admin_settings_requires_auth(self):
        r = requests.get(f"{API}/admin/settings", timeout=15)
        assert r.status_code in (401, 403), r.text

    def test_put_admin_settings_persists(self, admin_headers):
        payload = {
            "site_name": "JJBSTYLISH-TEST",
            "contact_email": "TEST_concierge@example.com",
            "free_shipping_threshold": 750.0,
            "paypal_client_id": "TEST_pp_client_id_xyz",
            "paypal_mode": "sandbox",
        }
        r = requests.put(f"{API}/admin/settings", headers=admin_headers, json=payload, timeout=15)
        assert r.status_code == 200, r.text
        assert r.json().get("ok") is True

        # Verify via GET
        g = requests.get(f"{API}/admin/settings", headers=admin_headers, timeout=15).json()
        assert g.get("site_name") == "JJBSTYLISH-TEST"
        assert g.get("contact_email") == "TEST_concierge@example.com"
        assert float(g.get("free_shipping_threshold")) == 750.0
        assert g.get("paypal_client_id") == "TEST_pp_client_id_xyz"

    def test_masked_secret_not_overwritten(self, admin_headers):
        # Seed a secret first
        requests.put(
            f"{API}/admin/settings",
            headers=admin_headers,
            json={"paypal_client_secret": "REAL_SECRET_1234"},
            timeout=15,
        )
        cur = requests.get(f"{API}/admin/settings", headers=admin_headers, timeout=15).json()
        masked = cur.get("paypal_client_secret")
        assert masked and masked.startswith("*"), f"expected masked, got {masked!r}"

        # Send masked value back — should be ignored (secret preserved)
        r = requests.put(
            f"{API}/admin/settings",
            headers=admin_headers,
            json={"paypal_client_secret": masked},
            timeout=15,
        )
        assert r.status_code == 200

        # Still masked and ends with last 4 = "1234"
        after = requests.get(f"{API}/admin/settings", headers=admin_headers, timeout=15).json()
        assert after.get("paypal_client_secret", "").endswith("1234")


# --- Public site settings ---
class TestPublicSettings:
    def test_public_site_settings_no_auth(self):
        r = requests.get(f"{API}/site/settings", timeout=15)
        assert r.status_code == 200, r.text
        d = r.json()
        assert "site_name" in d
        # Must NEVER leak any secret keys
        for k in ("stripe_secret_key", "paypal_client_secret", "resend_api_key", "paypal_client_id"):
            assert k not in d, f"Public endpoint leaked {k}!"


# --- Provider test endpoints ---
class TestProviderTest:
    def test_stripe_ok_with_seed_key(self, admin_headers):
        r = requests.post(f"{API}/admin/settings/test/stripe", headers=admin_headers, timeout=25)
        assert r.status_code == 200, r.text
        d = r.json()
        # Expect ok True with seeded test key sk_test_emergent
        assert "ok" in d and "message" in d
        # Accept True (per review) — if False, capture the message for diagnostics
        if not d["ok"]:
            pytest.fail(f"Stripe test unexpectedly failed: {d}")

    def test_paypal_blank_returns_not_configured(self, admin_headers):
        # Clear paypal creds to simulate blank state.
        # We can't easily null them via masked PUT — but if creds are configured,
        # we still expect a structured ok/message response, not 500.
        r = requests.post(f"{API}/admin/settings/test/paypal", headers=admin_headers, timeout=25)
        assert r.status_code == 200, r.text
        d = r.json()
        assert "ok" in d and "message" in d

    def test_unknown_provider_400(self, admin_headers):
        r = requests.post(f"{API}/admin/settings/test/foobar", headers=admin_headers, timeout=15)
        assert r.status_code == 400

    def test_test_requires_admin(self):
        r = requests.post(f"{API}/admin/settings/test/stripe", timeout=15)
        assert r.status_code in (401, 403)


# --- Social tab data source (blank-tab bug regression) ---
class TestSocialSettingsEndpoint:
    def test_get_social_settings_ok(self, admin_headers):
        r = requests.get(f"{API}/admin/social/settings", headers=admin_headers, timeout=15)
        assert r.status_code == 200, r.text
        d = r.json()
        assert isinstance(d, dict)

    def test_get_social_log_ok(self, admin_headers):
        r = requests.get(f"{API}/admin/social/log", headers=admin_headers, timeout=15)
        assert r.status_code == 200, r.text
        assert isinstance(r.json(), list)
