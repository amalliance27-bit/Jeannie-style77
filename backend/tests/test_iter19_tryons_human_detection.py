"""Iteration 19 backend tests.

Covers the review request:

(1) POST /api/admin/images/tryons with a small test JPEG returns {studio, tryons:[...]}
    where every tryon URL is downloadable and contains a visible human subject
    (verified independently with OpenCV Haar cascades — same technique the server
    now uses for its own _has_human_subject() guard).

(2) Response may contain fewer than the requested variants — that is OK. What
    we assert is: every url that IS returned passes cv2 human-detection.

(3) Categories exercised: 'Jewelry', 'Watches', and no category (default garment
    prompt). 'Handbags' regression is already covered by test_iter18.

(4) Regression sanity: /api/uploads/{studio_url} is reachable (StaticFiles works)
    and /api/admin/settings PUT still returns ok:true.

Nano Banana can take 15-45s per attempt and each variant is retried up to 3
times, so we pass variants=1 or 2 and use long timeouts (up to 5 min).
"""
import io
import os
from pathlib import Path

import cv2
import numpy as np
import pytest
import requests
from PIL import Image, ImageDraw
from dotenv import load_dotenv

# Load backend .env so MONGO_URL/DB_NAME are available regardless of pytest cwd
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
# Also load frontend .env (that's where REACT_APP_BACKEND_URL lives)
load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env")

BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"

# Long timeout for AI generation (variants x retries x per-call latency)
AI_TIMEOUT = 360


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
def sample_jpeg():
    """Deterministic non-trivial JPEG: colored rectangle over gradient background.
    Represents an arbitrary product photo. Small enough to keep upload quick.
    """
    img = Image.new("RGB", (640, 800), (245, 240, 232))
    d = ImageDraw.Draw(img)
    # gradient
    for y in range(800):
        d.line([(0, y), (640, y)], fill=(245 - y // 12, 240 - y // 15, 232 - y // 20))
    # product rectangle (bag / watch face / pendant surrogate)
    d.rounded_rectangle([(180, 240), (460, 560)], radius=40, fill=(120, 30, 40), outline=(60, 10, 20), width=6)
    # small hardware detail
    d.rectangle([(300, 240), (340, 260)], fill=(200, 180, 120))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# --------------------------- Helper: independent cv2 human check ---------------------------
def cv2_has_human(image_bytes: bytes) -> tuple[bool, str]:
    """Independent Haar-cascade check. Returns (found, cascade_that_matched)."""
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return False, "decode_failed"
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    for cascade_file in (
        "haarcascade_frontalface_default.xml",
        "haarcascade_profileface.xml",
        "haarcascade_upperbody.xml",
        "haarcascade_fullbody.xml",
    ):
        path = cv2.data.haarcascades + cascade_file
        clf = cv2.CascadeClassifier(path)
        if clf.empty():
            continue
        hits = clf.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(60, 60))
        if len(hits) > 0:
            return True, cascade_file
    return False, "none"


def _run_tryon_category(admin_headers_auth_only, jpeg_bytes: bytes, category: str, variants: int = 2):
    """Common runner: POST /admin/images/tryons and return parsed body."""
    files = {"file": ("product.jpg", jpeg_bytes, "image/jpeg")}
    data = {}
    if category:
        data["category"] = category
    url = f"{API}/admin/images/tryons?variants={variants}"
    r = requests.post(url, headers=admin_headers_auth_only, files=files, data=data, timeout=AI_TIMEOUT)
    assert r.status_code == 200, f"HTTP {r.status_code}: {r.text[:400]}"
    body = r.json()
    assert "studio" in body and "tryons" in body, body
    assert isinstance(body["tryons"], list), body
    return body


def _verify_tryon_urls_have_humans(body: dict, category_label: str):
    """For each returned tryon: URL reachable, image content-type, and cv2 finds a human.
    An empty tryons list is acceptable (server dropped all failures)."""
    urls = [t["url"] for t in body["tryons"]]
    print(f"[{category_label}] returned {len(urls)} tryon variants: {urls}")
    for t in body["tryons"]:
        assert "url" in t and "label" in t, t
        assert t["url"].startswith("/api/uploads/"), t["url"]
        ir = requests.get(f"{BASE_URL}{t['url']}", timeout=45)
        assert ir.status_code == 200, f"{t['url']} not reachable: {ir.status_code}"
        ct = ir.headers.get("content-type", "")
        assert ct.startswith("image/"), f"{t['url']} wrong content-type: {ct}"

        found, matched = cv2_has_human(ir.content)
        assert found, (
            f"[{category_label}] tryon {t['label']} at {t['url']} did NOT pass cv2 "
            f"human detection — server should have retried or dropped it. size={len(ir.content)}"
        )
        print(f"[{category_label}] {t['label']} -> human detected via {matched}")


# --------------------------- (A) Jewelry: every returned image must have a human ---------------------------
class TestTryonsJewelry:
    def test_jewelry_returned_images_all_contain_human(self, admin_headers_auth_only, sample_jpeg):
        body = _run_tryon_category(admin_headers_auth_only, sample_jpeg, category="Jewelry", variants=2)
        # Studio is produced by deterministic rembg pipeline (no AI) — should exist.
        assert body["studio"] is not None
        assert body["studio"]["url"].startswith("/api/uploads/")
        _verify_tryon_urls_have_humans(body, "Jewelry")


# --------------------------- (B) Watches: every returned image must have a human ---------------------------
class TestTryonsWatches:
    def test_watches_returned_images_all_contain_human(self, admin_headers_auth_only, sample_jpeg):
        body = _run_tryon_category(admin_headers_auth_only, sample_jpeg, category="Watches", variants=2)
        assert body["studio"] is not None
        _verify_tryon_urls_have_humans(body, "Watches")


# --------------------------- (C) No category (default garment prompt) ---------------------------
class TestTryonsNoCategory:
    def test_no_category_returned_images_all_contain_human(self, admin_headers_auth_only, sample_jpeg):
        body = _run_tryon_category(admin_headers_auth_only, sample_jpeg, category="", variants=2)
        assert body["studio"] is not None
        _verify_tryon_urls_have_humans(body, "no-category")


# --------------------------- (D) Regressions ---------------------------
class TestRegressions:
    def test_uploads_static_serves_studio_image(self, admin_headers_auth_only, sample_jpeg):
        """/api/uploads/... still serves images (StaticFiles mount intact)."""
        # Trigger a lightweight generation just to get a fresh studio path — use variants=1 to keep it fast.
        body = _run_tryon_category(admin_headers_auth_only, sample_jpeg, category="Handbags", variants=1)
        studio_url = body["studio"]["url"]
        r = requests.get(f"{BASE_URL}{studio_url}", timeout=30)
        assert r.status_code == 200
        assert r.headers.get("content-type", "").startswith("image/"), r.headers
        assert len(r.content) > 5000  # non-trivial image size

        # Also spot-check any produced tryon on this call passes human detection (regression w/ Handbags).
        _verify_tryon_urls_have_humans(body, "Handbags-regression")

    def test_admin_settings_put_still_saves(self, admin_headers_json):
        # Read → mutate a harmless field → write → read back
        r0 = requests.get(f"{API}/admin/settings", headers=admin_headers_json, timeout=15)
        assert r0.status_code == 200, r0.text
        current = r0.json()

        marker_value = f"iter19-{os.getpid()}"
        # site_name is a safe editable field that's echoed back verbatim
        payload = {"site_name": marker_value}
        w = requests.put(f"{API}/admin/settings", headers=admin_headers_json, json=payload, timeout=15)
        assert w.status_code == 200, w.text
        assert w.json().get("ok") is True

        r1 = requests.get(f"{API}/admin/settings", headers=admin_headers_json, timeout=15).json()
        assert r1.get("site_name") == marker_value, r1

        # Restore prior value if it was set to avoid polluting DB for next iteration
        prior = current.get("site_name")
        if prior and prior != marker_value:
            requests.put(
                f"{API}/admin/settings",
                headers=admin_headers_json,
                json={"site_name": prior},
                timeout=15,
            )
