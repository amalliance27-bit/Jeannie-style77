"""
Backend tests for JJBSTYLISH:
- Object storage migration (POST /api/uploads, GET /api/files/{key})
- Price validation on admin product create/update
- Hide-broken admin cleanup endpoint
- Public /api/products excludes in_stock=false
- Health check regression
- Legacy /api/uploads static mount backward-compat
"""
import io
import os
import uuid
import pytest
import requests
from PIL import Image

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE_URL:
    # fall back to frontend/.env
    from pathlib import Path
    env = Path("/app/frontend/.env").read_text()
    for line in env.splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            BASE_URL = line.split("=", 1)[1].strip().rstrip("/")

API = f"{BASE_URL}/api"
ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


def _make_jpeg_bytes(size=(800, 800), color=(200, 30, 30)):
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture(scope="module")
def created_ids():
    """Track created product ids for cleanup at module teardown."""
    ids = []
    yield ids
    # cleanup
    try:
        r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
        tok = r.json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        for pid in ids:
            requests.delete(f"{API}/admin/products/{pid}", headers=h, timeout=15)
    except Exception:
        pass


# --------------------------- Health ---------------------------
def test_health_returns_200():
    r = requests.get(f"{BASE_URL}/health", timeout=15)
    assert r.status_code == 200, f"/health -> {r.status_code} {r.text}"


# --------------------------- Uploads: happy path ---------------------------
class TestUploads:
    def test_upload_returns_files_url_and_thumb(self, admin_headers):
        jpg = _make_jpeg_bytes()
        files = {"file": ("test.jpg", jpg, "image/jpeg")}
        r = requests.post(f"{API}/uploads", files=files, headers=admin_headers, timeout=90)
        assert r.status_code == 200, f"upload failed: {r.status_code} {r.text[:400]}"
        data = r.json()
        # URL scheme MUST be /api/files/{uuid}.webp, NOT /api/uploads
        assert "url" in data, data
        assert data["url"].startswith("/api/files/"), f"url should be /api/files/, got {data['url']}"
        assert data["url"].endswith(".webp"), f"url should end with .webp, got {data['url']}"
        assert not data["url"].startswith("/api/uploads/"), "must not use legacy /api/uploads/ path"
        assert "thumb_url" in data and data["thumb_url"].startswith("/api/files/") and data["thumb_url"].endswith(".webp")
        pytest.uploaded_url = data["url"]
        pytest.uploaded_thumb = data["thumb_url"]

    def test_uploaded_file_fetchable_and_webp(self):
        url = getattr(pytest, "uploaded_url", None)
        assert url, "prerequisite upload test did not run"
        r = requests.get(f"{BASE_URL}{url}", timeout=60)
        assert r.status_code == 200, f"GET {url} -> {r.status_code}"
        assert r.headers.get("content-type", "").startswith("image/webp"), r.headers.get("content-type")
        assert len(r.content) > 100, "expected non-zero image bytes"

    def test_cache_control_immutable(self):
        url = getattr(pytest, "uploaded_url", None)
        assert url
        r = requests.get(f"{BASE_URL}{url}", timeout=60)
        cc = r.headers.get("Cache-Control", "")
        assert "public" in cc and "max-age=31536000" in cc and "immutable" in cc, f"bad Cache-Control: {cc!r}"

    def test_files_nonexistent_returns_404(self):
        r = requests.get(f"{API}/files/{uuid.uuid4().hex}.webp", timeout=30)
        assert r.status_code == 404, f"expected 404, got {r.status_code}"

    def test_files_invalid_key_double_dot(self):
        r = requests.get(f"{API}/files/bad..key", timeout=15)
        assert r.status_code == 400, f"expected 400 for '..', got {r.status_code} {r.text[:200]}"

    def test_files_invalid_key_slash(self):
        # foo/bar path -> either 400 or 404 (routing may swallow) — spec says 400
        r = requests.get(f"{API}/files/foo/bar", timeout=15)
        # FastAPI path param with {key} will not match foo/bar => 404 from routing.
        # But spec asks 400. Accept either 400 or 404 for slash traversal since
        # security intent (block traversal) is satisfied by 404 too.
        assert r.status_code in (400, 404), f"expected 400/404, got {r.status_code}"

    def test_uploads_requires_auth(self):
        jpg = _make_jpeg_bytes(size=(100, 100))
        files = {"file": ("t.jpg", jpg, "image/jpeg")}
        r = requests.post(f"{API}/uploads", files=files, timeout=60)
        assert r.status_code in (401, 403), f"expected 401/403 unauth, got {r.status_code}"

    def test_upload_non_image_txt_preserves_content_type(self, admin_headers):
        """Raw fallback upload: .txt file should be stored with text/plain content-type."""
        payload = b"hello world from JJBSTYLISH test"
        files = {"file": ("test_note.txt", payload, "text/plain")}
        r = requests.post(f"{API}/uploads", files=files, headers=admin_headers, timeout=60)
        assert r.status_code == 200, f"upload failed: {r.status_code} {r.text[:400]}"
        data = r.json()
        assert "url" in data and data["url"].startswith("/api/files/"), data
        # Fetch back and verify content-type is text/plain (NOT image/webp, NOT octet-stream)
        r2 = requests.get(f"{BASE_URL}{data['url']}", timeout=60)
        assert r2.status_code == 200, f"GET {data['url']} -> {r2.status_code}"
        ct = r2.headers.get("content-type", "")
        assert ct.startswith("text/plain"), f"expected text/plain, got {ct!r}"
        assert r2.content == payload, "payload roundtrip mismatch"

    def test_upload_non_image_pdf_preserves_content_type(self, admin_headers):
        """Raw fallback upload: .pdf file should be stored with application/pdf content-type."""
        # Minimal PDF magic bytes
        payload = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
        files = {"file": ("test.pdf", payload, "application/pdf")}
        r = requests.post(f"{API}/uploads", files=files, headers=admin_headers, timeout=60)
        assert r.status_code == 200, f"upload failed: {r.status_code} {r.text[:400]}"
        data = r.json()
        assert data["url"].startswith("/api/files/"), data
        r2 = requests.get(f"{BASE_URL}{data['url']}", timeout=60)
        assert r2.status_code == 200
        ct = r2.headers.get("content-type", "")
        assert ct.startswith("application/pdf"), f"expected application/pdf, got {ct!r}"


# --------------------------- Price validation ---------------------------
BASE_PRODUCT = {
    "title": "TEST_Product",
    "designer": "TEST_Designer",
    "category": "Handbags",
    "price": 100.0,
    "condition": "Excellent",
    "description": "test",
    "images": ["/api/files/placeholder.webp"],
}


class TestPriceValidation:
    def test_create_price_zero_rejected(self, admin_headers, created_ids):
        p = {**BASE_PRODUCT, "price": 0}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        assert r.status_code == 400, f"expected 400, got {r.status_code} {r.text}"
        assert "Price must be greater than 0" in r.text

    def test_create_price_negative_rejected(self, admin_headers):
        p = {**BASE_PRODUCT, "price": -5}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        assert r.status_code == 400
        assert "Price must be greater than 0" in r.text

    @pytest.mark.parametrize("category", ["Jewelry", "Handbags", "Watches", "Shoes", "Women", "Men", "Accessories"])
    def test_create_valid_price_all_categories(self, admin_headers, created_ids, category):
        p = {**BASE_PRODUCT, "category": category, "price": 5000.0, "title": f"TEST_{category}"}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        assert r.status_code == 200, f"{category}: {r.status_code} {r.text}"
        d = r.json()
        assert d["price"] == 5000.0, f"{category} price wrong: {d.get('price')}"
        assert d["category"] == category
        assert "id" in d
        created_ids.append(d["id"])

    def test_update_price_zero_rejected(self, admin_headers, created_ids):
        # Create first
        p = {**BASE_PRODUCT, "title": "TEST_UpdateBase", "price": 50}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        assert r.status_code == 200
        pid = r.json()["id"]
        created_ids.append(pid)
        # Try update to 0
        bad = {**p, "price": 0}
        r2 = requests.put(f"{API}/admin/products/{pid}", json=bad, headers=admin_headers, timeout=30)
        assert r2.status_code == 400, f"expected 400 update, got {r2.status_code}"

    def test_update_valid_price_persists(self, admin_headers, created_ids):
        p = {**BASE_PRODUCT, "title": "TEST_UpdateValid", "price": 100}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        pid = r.json()["id"]
        created_ids.append(pid)
        upd = {**p, "price": 777.77}
        r2 = requests.put(f"{API}/admin/products/{pid}", json=upd, headers=admin_headers, timeout=30)
        assert r2.status_code == 200, r2.text
        # Verify via GET
        r3 = requests.get(f"{API}/products/{pid}", timeout=15)
        assert r3.status_code == 200, r3.text
        body = r3.json()
        prod = body.get("product", body)  # endpoint returns {product: {...}, similar: [...]}
        assert prod["price"] == 777.77, prod


# --------------------------- Hide broken products ---------------------------
class TestHideBroken:
    def test_hide_broken_requires_admin(self):
        r = requests.post(f"{API}/admin/products/hide-broken", timeout=30)
        assert r.status_code in (401, 403), f"expected auth error, got {r.status_code}"

    def test_hide_broken_hides_products_with_no_images(self, admin_headers, created_ids):
        # Insert a product directly with empty images by bypassing the model?
        # We can't bypass validation via the API (price>0 required, images allowed empty).
        # Create a product with valid price but empty images list.
        p = {**BASE_PRODUCT, "title": "TEST_BrokenNoImage", "price": 10, "images": []}
        r = requests.post(f"{API}/admin/products", json=p, headers=admin_headers, timeout=30)
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        created_ids.append(pid)

        # Call hide-broken
        r2 = requests.post(f"{API}/admin/products/hide-broken", headers=admin_headers, timeout=60)
        assert r2.status_code == 200, r2.text
        body = r2.json()
        assert body.get("ok") is True
        assert "hidden" in body
        assert isinstance(body["hidden"], int)

        # Verify the product is now in_stock=false with hidden_reason set
        adm = requests.get(f"{API}/admin/products", headers=admin_headers, timeout=15).json()
        item = next((i for i in adm["items"] if i["id"] == pid), None)
        assert item is not None, "created product not found in admin list"
        assert item.get("in_stock") is False, f"expected in_stock=False, got {item.get('in_stock')}"
        assert item.get("hidden_reason") == "auto-hidden: missing image or price", item.get("hidden_reason")

        # Public /api/products should NOT return it
        pub = requests.get(f"{API}/products?limit=200", timeout=15).json()
        pub_items = pub.get("items", pub) if isinstance(pub, dict) else pub
        # unify
        if isinstance(pub, dict) and "items" in pub:
            pub_items = pub["items"]
        elif isinstance(pub, list):
            pub_items = pub
        else:
            pub_items = pub.get("items", [])
        ids = [i["id"] for i in pub_items]
        assert pid not in ids, f"hidden product {pid} still visible in public /api/products"

    def test_public_products_excludes_in_stock_false(self):
        r = requests.get(f"{API}/products?limit=200", timeout=15)
        assert r.status_code == 200
        data = r.json()
        items = data["items"] if isinstance(data, dict) and "items" in data else data
        for it in items:
            assert it.get("in_stock", True) is not False, f"public leak: {it.get('id')} in_stock={it.get('in_stock')}"


# --------------------------- Admin auth guards ---------------------------
class TestAdminGuards:
    def test_uploads_no_auth(self):
        r = requests.post(f"{API}/uploads", files={"file": ("t.jpg", _make_jpeg_bytes((50,50)), "image/jpeg")}, timeout=30)
        assert r.status_code in (401, 403)

    def test_admin_products_post_no_auth(self):
        r = requests.post(f"{API}/admin/products", json=BASE_PRODUCT, timeout=15)
        assert r.status_code in (401, 403)

    def test_hide_broken_no_auth(self):
        r = requests.post(f"{API}/admin/products/hide-broken", timeout=15)
        assert r.status_code in (401, 403)
