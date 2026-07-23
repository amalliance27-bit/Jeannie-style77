"""Iter23 — Catalog Export / Import (cross-environment migration).
Tests:
- GET /api/admin/export/products (admin auth) — shape + count matches DB
- GET /api/admin/export/full — required top-level keys + secrets stripped
- POST /api/admin/import/products (add) — inserts unique rows
- POST /api/admin/import/products (dedup) — same ID => skipped
- POST /api/admin/import/products (replace:true) — wipes & re-inserts
"""
import os
import uuid
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    # fallback to prod-like URL from frontend .env
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip().rstrip("/")
                break

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(
        f"{BASE_URL}/api/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        timeout=20,
    )
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}", "Content-Type": "application/json"}


@pytest.fixture(scope="module")
def initial_product_count(admin_headers):
    """Capture baseline count so we can restore/verify."""
    r = requests.get(f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20)
    assert r.status_code == 200
    return r.json().get("products", 0)


# ----------------------------- Export tests -----------------------------
class TestExportProducts:
    def test_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/admin/export/products", timeout=20)
        assert r.status_code in (401, 403)

    def test_export_shape_and_count(self, admin_headers, initial_product_count):
        r = requests.get(
            f"{BASE_URL}/api/admin/export/products", headers=admin_headers, timeout=30
        )
        assert r.status_code == 200
        data = r.json()
        # required top-level keys
        for k in ("exported_at", "version", "products", "count"):
            assert k in data, f"missing key {k} in {list(data.keys())}"
        assert data["version"] == 1
        assert isinstance(data["products"], list)
        assert isinstance(data["count"], int)
        assert data["count"] == len(data["products"])
        # count matches admin/stats
        assert data["count"] == initial_product_count


class TestExportFull:
    def test_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/admin/export/full", timeout=20)
        assert r.status_code in (401, 403)

    def test_full_export_no_secrets(self, admin_headers):
        r = requests.get(
            f"{BASE_URL}/api/admin/export/full", headers=admin_headers, timeout=30
        )
        assert r.status_code == 200
        data = r.json()
        for k in ("exported_at", "version", "counts", "products", "orders",
                  "consignments", "users", "settings"):
            assert k in data, f"missing key {k}"
        # settings must be split into site + social; secrets stripped
        site = data["settings"].get("site", {})
        social = data["settings"].get("social", {})
        forbidden_site = ("stripe_secret_key", "paypal_client_secret", "resend_api_key")
        forbidden_social = ("fb_page_token", "ig_token", "wa_token", "tt_token")
        for k in forbidden_site:
            assert k not in site, f"secret {k} leaked in site settings"
        for k in forbidden_social:
            assert k not in social, f"secret {k} leaked in social settings"
        # users must not include password
        for u in data["users"]:
            assert "password" not in u, "password leaked in users export"


# ----------------------------- Import tests -----------------------------
TEST_PRODUCT_ID = f"TEST_iter23_{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
def import_payload():
    return {
        "products": [
            {
                "id": TEST_PRODUCT_ID,
                "title": "TEST_iter23_HandbagOne",
                "designer": "TEST_iter23",
                "category": "Handbags",
                "price": 100,
                "condition": "Excellent",
                "description": "iter23 import dedup test",
            }
        ],
        "replace": False,
        "skip_existing_ids": True,
    }


class TestImportProducts:
    def test_requires_auth(self, import_payload):
        r = requests.post(
            f"{BASE_URL}/api/admin/import/products", json=import_payload, timeout=20
        )
        assert r.status_code in (401, 403)

    def test_first_import_inserts(self, admin_headers, import_payload):
        r = requests.post(
            f"{BASE_URL}/api/admin/import/products",
            headers=admin_headers,
            json=import_payload,
            timeout=30,
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("ok") is True
        assert data.get("inserted") == 1, f"expected 1 insert, got {data}"
        assert data.get("skipped") == 0
        # verify GET /products/{id}
        g = requests.get(f"{BASE_URL}/api/products/{TEST_PRODUCT_ID}", timeout=20)
        assert g.status_code == 200
        prod = g.json()["product"]
        assert prod["title"] == "TEST_iter23_HandbagOne"
        assert prod["designer"] == "TEST_iter23"
        assert prod["price"] == 100

    def test_second_import_dedupes(self, admin_headers, import_payload):
        r = requests.post(
            f"{BASE_URL}/api/admin/import/products",
            headers=admin_headers,
            json=import_payload,
            timeout=30,
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("inserted") == 0
        assert data.get("skipped") == 1


class TestReplaceImport:
    """replace:true must wipe existing then import — DESTRUCTIVE.

    We snapshot the full export first, then restore it after so we do NOT
    lose the user's actual 50+ catalog during testing.
    """

    def test_replace_flow_with_restore(self, admin_headers):
        # 1. snapshot current
        snap = requests.get(
            f"{BASE_URL}/api/admin/export/products", headers=admin_headers, timeout=30
        )
        assert snap.status_code == 200
        snap_data = snap.json()
        original_count = snap_data["count"]
        original_products = snap_data["products"]
        assert original_count >= 1
        # SAFETY GUARD: if any product in the DB is missing a title, our
        # validated restore would fail and leave the DB in a wiped state.
        # Skip this destructive test in that scenario rather than lose data.
        bad = [p for p in original_products if not p.get("title")]
        if bad:
            pytest.skip(
                f"Skipping destructive replace test — {len(bad)} product(s) in "
                f"current DB have missing/empty titles and would fail validated "
                f"restore. Fix them in the Admin panel first."
            )

        # 2. replace with a tiny 2-product payload
        tiny = {
            "products": [
                {
                    "id": f"TEST_iter23_repl_A_{uuid.uuid4().hex[:6]}",
                    "title": "TEST_iter23_replA",
                    "designer": "TEST_iter23",
                    "category": "Handbags",
                    "price": 10,
                    "condition": "Excellent",
                    "description": "replace test A",
                },
                {
                    "id": f"TEST_iter23_repl_B_{uuid.uuid4().hex[:6]}",
                    "title": "TEST_iter23_replB",
                    "designer": "TEST_iter23",
                    "category": "Handbags",
                    "price": 20,
                    "condition": "Excellent",
                    "description": "replace test B",
                },
            ],
            "replace": True,
            "confirm": "REPLACE",
            "skip_existing_ids": False,
        }
        try:
            r = requests.post(
                f"{BASE_URL}/api/admin/import/products",
                headers=admin_headers,
                json=tiny,
                timeout=30,
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body.get("inserted") == 2
            # 3. verify DB now has only these 2
            stats = requests.get(
                f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20
            ).json()
            assert stats["products"] == 2, f"replace failed to wipe, got {stats}"
        finally:
            # 4. ALWAYS restore original catalog
            restore = requests.post(
                f"{BASE_URL}/api/admin/import/products",
                headers=admin_headers,
                json={
                    "products": original_products,
                    "replace": True,
                    "confirm": "REPLACE",
                    "skip_existing_ids": False,
                },
                timeout=120,
            )
            assert restore.status_code == 200, restore.text
            after = requests.get(
                f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20
            ).json()
            assert after["products"] == original_count, (
                f"restore failed: expected {original_count}, got {after['products']}"
            )


# ----------------------------- Insert-failure semantics -----------------------------
class TestImportFailureSurfacing:
    """The endpoint MUST fail loudly (non-2xx) if any document fails to
    validate or insert. Dedup skips are still legitimate (200)."""

    def test_invalid_row_returns_400_with_detail(self, admin_headers):
        valid_id = f"TEST_iter23_valid_{uuid.uuid4().hex[:6]}"
        payload = {
            "products": [
                # valid row
                {
                    "id": valid_id,
                    "title": "TEST_iter23_valid",
                    "designer": "TEST_iter23",
                    "category": "Handbags",
                    "price": 5,
                    "condition": "Excellent",
                    "description": "valid row",
                },
                # invalid row — no title
                {"id": f"TEST_iter23_bad_{uuid.uuid4().hex[:6]}", "designer": "x"},
            ],
            "replace": False,
            "skip_existing_ids": True,
        }
        try:
            r = requests.post(
                f"{BASE_URL}/api/admin/import/products",
                headers=admin_headers,
                json=payload,
                timeout=30,
            )
            assert r.status_code == 400, f"expected 400 on bad row, got {r.status_code}: {r.text}"
            body = r.json()
            # FastAPI wraps HTTPException(detail=dict) as {"detail": {...}}
            detail = body.get("detail", body)
            assert detail.get("ok") is False
            assert detail.get("inserted") == 1
            assert len(detail.get("validation_errors", [])) == 1
            assert detail["validation_errors"][0]["reason"].startswith("missing title")
        finally:
            # cleanup the valid row that DID get inserted before the failure
            requests.delete(
                f"{BASE_URL}/api/admin/products/{valid_id}",
                headers=admin_headers, timeout=20,
            )

    def test_replace_refuses_to_wipe_on_invalid_input(self, admin_headers):
        """CRITICAL: with replace=True, if ANY row fails validation, the
        endpoint must refuse to wipe the catalog. Prevents partial-restore
        data loss (the same category of bug that lost 50+ products earlier)."""
        # snapshot count BEFORE the destructive call
        pre = requests.get(
            f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20
        ).json()["products"]
        assert pre >= 1
        payload = {
            "products": [
                {
                    "id": f"TEST_iter23_ok_{uuid.uuid4().hex[:6]}",
                    "title": "TEST_iter23_ok",
                    "designer": "TEST_iter23",
                    "category": "Handbags",
                    "price": 5,
                    "condition": "Excellent",
                    "description": "valid",
                },
                # invalid — no title
                {"id": f"TEST_iter23_bad_{uuid.uuid4().hex[:6]}", "designer": "x"},
            ],
            "replace": True,
            "confirm": "REPLACE",
            "skip_existing_ids": False,
        }
        r = requests.post(
            f"{BASE_URL}/api/admin/import/products",
            headers=admin_headers,
            json=payload,
            timeout=30,
        )
        assert r.status_code == 400, r.text
        detail = r.json().get("detail", {})
        assert "Refusing destructive replace" in detail.get("reason", ""), detail
        # DB must be UNCHANGED
        post = requests.get(
            f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20
        ).json()["products"]
        assert post == pre, (
            f"catalog was mutated despite invalid input: pre={pre} post={post} — DATA LOSS"
        )


class TestRestorePathReinsertsEveryDocument:
    """Contract test: after replace-wipe, the restore payload must re-insert
    EVERY document (count strictly matches). Guards against the data-loss
    incident that wiped 50+ products silently."""

    def test_restore_reinserts_all(self, admin_headers):
        # 1. snapshot
        snap = requests.get(
            f"{BASE_URL}/api/admin/export/products", headers=admin_headers, timeout=30
        ).json()
        original_count = snap["count"]
        original_products = snap["products"]
        assert original_count >= 1, "need >=1 product to run restore contract test"
        # SAFETY GUARD: same as above
        bad = [p for p in original_products if not p.get("title")]
        if bad:
            pytest.skip(
                f"Skipping restore contract test — {len(bad)} product(s) have "
                f"missing/empty titles. Fix them before re-running."
            )

        # 2. destructive wipe with a single sentinel row (requires confirm=REPLACE)
        sentinel_id = f"TEST_iter23_sentinel_{uuid.uuid4().hex[:6]}"
        wipe = requests.post(
            f"{BASE_URL}/api/admin/import/products",
            headers=admin_headers,
            json={
                "products": [{
                    "id": sentinel_id,
                    "title": "TEST_iter23_sentinel",
                    "designer": "TEST_iter23",
                    "category": "Handbags",
                    "price": 1,
                    "condition": "Excellent",
                    "description": "sentinel",
                }],
                "replace": True,
                "confirm": "REPLACE",
                "skip_existing_ids": False,
            },
            timeout=30,
        )
        assert wipe.status_code == 200, wipe.text
        try:
            # 3. restore ALL originals; assert inserted count == original_count
            restore = requests.post(
                f"{BASE_URL}/api/admin/import/products",
                headers=admin_headers,
                json={
                    "products": original_products,
                    "replace": True,
                    "confirm": "REPLACE",
                    "skip_existing_ids": False,
                },
                timeout=120,
            )
            assert restore.status_code == 200, (
                f"restore returned non-2xx — DATA LOSS RISK: {restore.status_code} {restore.text}"
            )
            body = restore.json()
            assert body["ok"] is True, f"restore reported ok=false: {body}"
            assert body["inserted"] == original_count, (
                f"restore re-inserted {body['inserted']} of {original_count} — MISSING DOCS: "
                f"insert_errors={body.get('insert_errors')} "
                f"validation_errors={body.get('validation_errors')}"
            )
            assert not body.get("insert_errors"), (
                f"restore had insert_errors: {body['insert_errors']}"
            )
            assert not body.get("validation_errors"), (
                f"restore had validation_errors: {body['validation_errors']}"
            )
            # 4. cross-check via /admin/stats
            stats = requests.get(
                f"{BASE_URL}/api/admin/stats", headers=admin_headers, timeout=20
            ).json()
            assert stats["products"] == original_count, (
                f"post-restore stats mismatch: expected {original_count}, got {stats['products']}"
            )
        finally:
            # best-effort cleanup: if the loop above left the DB in a partial
            # state, force a final restore (idempotent because skip_existing_ids)
            requests.post(
                f"{BASE_URL}/api/admin/import/products",
                headers=admin_headers,
                json={
                    "products": original_products,
                    "replace": False,
                    "skip_existing_ids": True,
                },
                timeout=120,
            )


# ----------------------------- Cleanup -----------------------------
def test_zzz_cleanup_test_product(admin_headers):
    """Best-effort cleanup of the TEST_iter23_ product inserted above."""
    r = requests.delete(
        f"{BASE_URL}/api/admin/products/{TEST_PRODUCT_ID}",
        headers=admin_headers,
        timeout=20,
    )
    # 200 or 404 both acceptable; do not fail suite on cleanup
    assert r.status_code in (200, 404)
