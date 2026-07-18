"""Iteration 20 backend tests — MediaPipe-based human detection.

Covers the review request:

(1) _has_human_subject() unit test:
      - True for an image that clearly contains a person (MediaPipe portrait).
      - False for an isolated product photo (synthetic rectangle on a plain bg).

(2) POST /api/admin/images/tryons with a JPEG returns tryons array with at least
    1 entry (fail-open contract: we never return empty even if detection breaks).

(3) Each returned tryon URL is downloadable and image bytes are valid.

(4) Regressions:
      - /api/uploads/{studio} still works (StaticFiles mount intact).
      - PUT /api/admin/settings still saves.
"""
import io
import os
import sys
from pathlib import Path

import pytest
import requests
from PIL import Image, ImageDraw
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Load env
load_dotenv(BACKEND_DIR / ".env")
load_dotenv(BACKEND_DIR.parent / "frontend" / ".env")

BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"

AI_TIMEOUT = 360  # Nano Banana: variants x retries x per-call latency

# Public MediaPipe test asset containing a clear human face
PORTRAIT_URL = "https://storage.googleapis.com/mediapipe-assets/portrait.jpg"


# --------------------------- Fixtures ---------------------------
@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(
        f"{API}/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        timeout=15,
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def admin_headers_auth_only(admin_token):
    """multipart uploads need bare Authorization header (no Content-Type)."""
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture(scope="module")
def admin_headers_json(admin_token):
    return {"Authorization": f"Bearer {admin_token}", "Content-Type": "application/json"}


@pytest.fixture(scope="module")
def product_only_jpeg():
    """A synthetic product photo: rounded rectangle on gradient background — no human."""
    img = Image.new("RGB", (640, 800), (245, 240, 232))
    d = ImageDraw.Draw(img)
    for y in range(800):
        d.line([(0, y), (640, y)], fill=(245 - y // 12, 240 - y // 15, 232 - y // 20))
    d.rounded_rectangle([(180, 240), (460, 560)], radius=40, fill=(120, 30, 40),
                        outline=(60, 10, 20), width=6)
    d.rectangle([(300, 240), (340, 260)], fill=(200, 180, 120))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


@pytest.fixture(scope="module")
def portrait_jpeg():
    """Real photograph of a person (MediaPipe's public test portrait)."""
    r = requests.get(PORTRAIT_URL, timeout=30)
    assert r.status_code == 200, f"could not fetch portrait fixture: {r.status_code}"
    return r.content


# --------------------------- (1) _has_human_subject unit tests ---------------------------
class TestHasHumanSubjectUnit:
    """Directly imports the server function and exercises it in-process."""

    @classmethod
    def setup_class(cls):
        # Make the backend package importable
        if str(BACKEND_DIR) not in sys.path:
            sys.path.insert(0, str(BACKEND_DIR))

    def test_returns_true_for_real_person_image(self, portrait_jpeg):
        from server import _has_human_subject  # imported lazily
        assert _has_human_subject(portrait_jpeg) is True, \
            "MediaPipe should detect the face in the portrait fixture"

    def test_returns_false_for_product_only_image(self, product_only_jpeg):
        from server import _has_human_subject
        assert _has_human_subject(product_only_jpeg) is False, \
            "isolated product photo (rectangle on gradient) must not be classified as a person"

    def test_fail_open_on_bad_bytes(self):
        """Contract: on any exception (e.g. non-image bytes) the function must fail-OPEN (True)."""
        from server import _has_human_subject
        # Random junk decodes to None → early return True (fail-open)
        assert _has_human_subject(b"not-an-image-at-all") is True


# --------------------------- (2)+(3) /api/admin/images/tryons e2e ---------------------------
def _run_tryon(headers, jpeg_bytes: bytes, category: str, variants: int = 2):
    files = {"file": ("product.jpg", jpeg_bytes, "image/jpeg")}
    data = {}
    if category:
        data["category"] = category
    r = requests.post(
        f"{API}/admin/images/tryons?variants={variants}",
        headers=headers, files=files, data=data, timeout=AI_TIMEOUT,
    )
    assert r.status_code == 200, f"HTTP {r.status_code}: {r.text[:400]}"
    body = r.json()
    assert "studio" in body and "tryons" in body, body
    assert isinstance(body["tryons"], list), body
    return body


def _assert_tryons_downloadable_and_valid(body, label: str):
    urls = [t["url"] for t in body["tryons"]]
    print(f"[{label}] returned {len(urls)} tryon variants: {urls}")
    for t in body["tryons"]:
        assert "url" in t and "label" in t, t
        assert t["url"].startswith("/api/uploads/"), t["url"]
        ir = requests.get(f"{BASE_URL}{t['url']}", timeout=45)
        assert ir.status_code == 200, f"{t['url']} not reachable: {ir.status_code}"
        ct = ir.headers.get("content-type", "")
        assert ct.startswith("image/"), f"{t['url']} wrong content-type: {ct}"
        # Bytes must be a decodable image
        try:
            im = Image.open(io.BytesIO(ir.content))
            im.verify()
        except Exception as e:
            pytest.fail(f"{t['url']} bytes are not a valid image: {e}")
        assert len(ir.content) > 1000, f"{t['url']} suspiciously small: {len(ir.content)} bytes"


class TestTryonsEndpoint:
    """Fail-open contract: tryons list must be non-empty and every URL must be a valid image."""

    def test_jewelry_returns_at_least_one_tryon(self, admin_headers_auth_only, product_only_jpeg):
        body = _run_tryon(admin_headers_auth_only, product_only_jpeg, category="Jewelry", variants=2)
        assert body["studio"] is not None, "studio (rembg) should be produced"
        assert body["studio"]["url"].startswith("/api/uploads/")
        assert len(body["tryons"]) >= 1, (
            f"tryons must be non-empty (fail-open contract). Got: {body}"
        )
        _assert_tryons_downloadable_and_valid(body, "Jewelry")

    def test_no_category_returns_at_least_one_tryon(self, admin_headers_auth_only, product_only_jpeg):
        body = _run_tryon(admin_headers_auth_only, product_only_jpeg, category="", variants=2)
        assert body["studio"] is not None
        assert len(body["tryons"]) >= 1, (
            f"tryons must be non-empty (fail-open contract). Got: {body}"
        )
        _assert_tryons_downloadable_and_valid(body, "no-category")


# --------------------------- (4) Regressions ---------------------------
class TestRegressions:
    def test_uploads_static_serves_studio_image(self, admin_headers_auth_only, product_only_jpeg):
        """/api/uploads/... still serves images (StaticFiles mount intact)."""
        body = _run_tryon(admin_headers_auth_only, product_only_jpeg, category="Handbags", variants=1)
        studio_url = body["studio"]["url"]
        r = requests.get(f"{BASE_URL}{studio_url}", timeout=30)
        assert r.status_code == 200
        assert r.headers.get("content-type", "").startswith("image/"), r.headers
        assert len(r.content) > 5000

    def test_admin_settings_put_still_saves(self, admin_headers_json):
        r0 = requests.get(f"{API}/admin/settings", headers=admin_headers_json, timeout=15)
        assert r0.status_code == 200, r0.text
        current = r0.json()

        marker_value = f"iter20-{os.getpid()}"
        w = requests.put(
            f"{API}/admin/settings", headers=admin_headers_json,
            json={"site_name": marker_value}, timeout=15,
        )
        assert w.status_code == 200, w.text
        assert w.json().get("ok") is True

        r1 = requests.get(f"{API}/admin/settings", headers=admin_headers_json, timeout=15).json()
        assert r1.get("site_name") == marker_value, r1

        prior = current.get("site_name")
        if prior and prior != marker_value:
            requests.put(
                f"{API}/admin/settings", headers=admin_headers_json,
                json={"site_name": prior}, timeout=15,
            )
