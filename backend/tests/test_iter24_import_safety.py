"""
Iteration 24 - Backend tests for safe destructive import endpoints.

Verifies:
- POST /admin/import/products with replace:true and no confirm -> 400
- POST /admin/import/products with replace:true + confirm=REPLACE snapshots + wipes
- Response includes backup_collection name
- GET /admin/import/backups lists snapshots
- POST /admin/import/restore/{name} restores products via upsert
- Bad rows produce errors[] entries with reason
- Regression: replace:false still adds without confirm and does not touch existing data

SAFETY: The destructive replace test snapshots the current catalog first, then
immediately restores it from the auto-generated backup collection. Test rows
are cleaned up in the fixture teardown.
"""
import os
import uuid
import pytest
import requests

# Load REACT_APP_BACKEND_URL from frontend/.env (test running outside frontend context)
def _load_backend_url():
    v = os.environ.get("REACT_APP_BACKEND_URL")
    if v:
        return v.rstrip("/")
    env_path = "/app/frontend/.env"
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line.startswith("REACT_APP_BACKEND_URL="):
                    return line.split("=", 1)[1].strip().rstrip("/")
    raise RuntimeError("REACT_APP_BACKEND_URL not set")


BASE_URL = _load_backend_url()
ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(
        f"{BASE_URL}/api/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        timeout=15,
    )
    assert r.status_code == 200, f"Admin login failed: {r.status_code} {r.text}"
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_client(admin_token):
    s = requests.Session()
    s.headers.update({
        "Authorization": f"Bearer {admin_token}",
        "Content-Type": "application/json",
    })
    return s


@pytest.fixture(scope="module")
def created_test_ids():
    return []


@pytest.fixture(scope="module", autouse=True)
def cleanup(admin_client, created_test_ids):
    """Ensure any TEST_ prefixed products are removed after the module runs."""
    yield
    # Remove test rows we added
    for pid in list(set(created_test_ids)):
        try:
            admin_client.delete(f"{BASE_URL}/api/admin/products/{pid}", timeout=10)
        except Exception:
            pass


def _stats(admin_client):
    r = admin_client.get(f"{BASE_URL}/api/admin/stats", timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Non-destructive tests first
# ---------------------------------------------------------------------------

class TestImportSafety:
    def test_replace_true_without_confirm_rejected(self, admin_client):
        """replace:true with missing confirm must return 400 and never touch DB."""
        before = _stats(admin_client)["products"]
        payload = {
            "products": [{"title": "TEST_should_not_persist", "price": 1}],
            "replace": True,
            # confirm intentionally omitted
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/products", json=payload, timeout=15
        )
        assert r.status_code == 400, f"expected 400, got {r.status_code} {r.text}"
        body = r.json()
        detail = body.get("detail", "") or body.get("message", "")
        assert "confirm" in detail.lower() or "replace" in detail.lower(), body
        after = _stats(admin_client)["products"]
        assert before == after, f"product count changed: {before} -> {after}"

    def test_replace_true_wrong_confirm_value_rejected(self, admin_client):
        """confirm must exactly equal 'REPLACE'."""
        before = _stats(admin_client)["products"]
        payload = {
            "products": [{"title": "TEST_wrong_confirm"}],
            "replace": True,
            "confirm": "replace",  # wrong case
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/products", json=payload, timeout=15
        )
        assert r.status_code == 400, r.text
        after = _stats(admin_client)["products"]
        assert before == after

    def test_import_bad_row_returns_errors(self, admin_client, created_test_ids):
        """A row missing 'title' must be reported in errors[] with reason."""
        good_id = f"TEST_{uuid.uuid4()}"
        payload = {
            "products": [
                {"id": good_id, "title": "TEST_good_row", "price": 10, "category": "test"},
                {"price": 5},  # missing title -> should error
            ],
            "replace": False,
            "skip_existing_ids": True,
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/products", json=payload, timeout=15
        )
        assert r.status_code == 200, r.text
        body = r.json()
        created_test_ids.append(good_id)
        assert body["ok"] is True
        assert body["inserted"] == 1, body
        assert body["skipped"] >= 1, body
        assert isinstance(body.get("errors"), list) and len(body["errors"]) >= 1
        err = body["errors"][0]
        assert "reason" in err
        assert "title" in err["reason"].lower()
        assert err.get("index") == 1

    def test_replace_false_regression_adds_without_confirm(
        self, admin_client, created_test_ids
    ):
        """Default (non-destructive) add must succeed with no confirm and preserve data."""
        before = _stats(admin_client)["products"]
        pid = f"TEST_{uuid.uuid4()}"
        payload = {
            "products": [{"id": pid, "title": "TEST_regression_add", "price": 42}],
            "replace": False,
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/products", json=payload, timeout=15
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["inserted"] == 1
        assert body.get("backup_collection") in (None, "")
        created_test_ids.append(pid)
        after = _stats(admin_client)["products"]
        assert after == before + 1, f"expected +1, got {before}->{after}"

    def test_backups_listing_endpoint_ok(self, admin_client):
        """GET /admin/import/backups returns a list (may be empty initially)."""
        r = admin_client.get(f"{BASE_URL}/api/admin/import/backups", timeout=15)
        assert r.status_code == 200, r.text
        data = r.json()
        assert isinstance(data, list)
        for item in data:
            assert "name" in item and item["name"].startswith("products_backup_")
            assert "count" in item and isinstance(item["count"], int)


# ---------------------------------------------------------------------------
# SAFE destructive flow: snapshot -> replace -> restore (single test)
# ---------------------------------------------------------------------------

class TestDestructiveReplaceWithAutoRestore:
    def test_replace_with_confirm_snapshots_then_restore(
        self, admin_client, created_test_ids
    ):
        """
        End-to-end safety flow:
          1. Capture current product count.
          2. Send replace:true + confirm:REPLACE with 2 test products.
          3. Verify: DB now has exactly the 2 test products (or matching set),
             backup_collection is populated, GET /backups lists it with the
             original count.
          4. Immediately POST /admin/import/restore/{backup} -> restored == original.
          5. Verify DB count is back to original + any leftover test rows we can
             clean up in teardown.
        """
        # 1) Snapshot original count
        stats0 = _stats(admin_client)
        original_count = stats0["products"]
        assert original_count >= 0

        # Save current product ids so we can validate restore
        list_r = admin_client.get(f"{BASE_URL}/api/products?limit=1000", timeout=15)
        assert list_r.status_code == 200, list_r.text
        payload_json = list_r.json()
        original_products = (
            payload_json["items"] if isinstance(payload_json, dict) and "items" in payload_json else payload_json
        )
        original_ids = {p["id"] for p in original_products if isinstance(p, dict) and "id" in p}
        assert len(original_ids) == original_count, (
            f"listing size {len(original_ids)} != stats count {original_count}"
        )

        # 2) Destructive replace with 2 controlled TEST rows
        test_id_1 = f"TEST_{uuid.uuid4()}"
        test_id_2 = f"TEST_{uuid.uuid4()}"
        created_test_ids.extend([test_id_1, test_id_2])
        payload = {
            "products": [
                {"id": test_id_1, "title": "TEST_replace_row_1", "price": 1, "category": "test"},
                {"id": test_id_2, "title": "TEST_replace_row_2", "price": 2, "category": "test"},
            ],
            "replace": True,
            "confirm": "REPLACE",
        }
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/products", json=payload, timeout=30
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["inserted"] == 2, body
        backup_name = body.get("backup_collection")
        # If original_count>0 we MUST have a backup name.
        if original_count > 0:
            assert backup_name and backup_name.startswith("products_backup_"), body
        # 3a) DB currently only has the 2 test rows
        mid_stats = _stats(admin_client)
        assert mid_stats["products"] == 2, mid_stats

        # 3b) Backup is listed
        backups_r = admin_client.get(
            f"{BASE_URL}/api/admin/import/backups", timeout=15
        )
        assert backups_r.status_code == 200
        backups = backups_r.json()
        found = [b for b in backups if b["name"] == backup_name]
        assert found, f"backup {backup_name} not in list: {backups}"
        assert found[0]["count"] == original_count, found[0]

        # 4) Restore immediately from the auto-generated backup
        rest_r = admin_client.post(
            f"{BASE_URL}/api/admin/import/restore/{backup_name}", timeout=30
        )
        assert rest_r.status_code == 200, rest_r.text
        rest_body = rest_r.json()
        assert rest_body["ok"] is True
        assert rest_body["restored"] == original_count, rest_body
        assert rest_body.get("backup") == backup_name

        # 5) Verify original ids are all present again
        list2_r = admin_client.get(f"{BASE_URL}/api/products?limit=1000", timeout=15)
        assert list2_r.status_code == 200
        payload2 = list2_r.json()
        after_products = (
            payload2["items"] if isinstance(payload2, dict) and "items" in payload2 else payload2
        )
        after_ids = {p["id"] for p in after_products if isinstance(p, dict) and "id" in p}
        missing = original_ids - after_ids
        assert not missing, f"products missing after restore: {missing}"

        # Final count should be original + the 2 TEST rows (still present after upsert restore)
        final_stats = _stats(admin_client)
        assert final_stats["products"] == original_count + 2, final_stats

    def test_restore_invalid_backup_name_400(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/restore/not_a_backup", timeout=10
        )
        assert r.status_code == 400, r.text

    def test_restore_nonexistent_backup_404(self, admin_client):
        r = admin_client.post(
            f"{BASE_URL}/api/admin/import/restore/products_backup_19990101_000000",
            timeout=10,
        )
        assert r.status_code == 404, r.text
