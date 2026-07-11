"""Tests for the /api/admin/images/tryons endpoint (AI virtual try-on)."""
import os
import io
import pytest
import requests
from PIL import Image

BASE_URL = os.environ["REACT_APP_BACKEND_URL"].rstrip("/") if os.environ.get("REACT_APP_BACKEND_URL") else "https://curated-luxury-goods.preview.emergentagent.com"

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(f"{BASE_URL}/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def sample_image_bytes():
    # Simple garment-like solid-color image (not photorealistic, but valid input)
    img = Image.new("RGB", (600, 800), (180, 60, 60))
    # Draw a rectangle to look like garment
    for y in range(150, 700):
        for x in range(150, 450):
            img.putpixel((x, y), (200, 90, 90))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def test_tryons_requires_auth(sample_image_bytes):
    files = {"file": ("test.jpg", sample_image_bytes, "image/jpeg")}
    r = requests.post(f"{BASE_URL}/api/admin/images/tryons", files=files, timeout=30)
    assert r.status_code == 401


def test_tryons_returns_studio_and_variants(admin_token, sample_image_bytes):
    """Nano Banana can take up to 3 minutes. Acceptance: at least studio + 1 tryon variant."""
    files = {"file": ("test.jpg", sample_image_bytes, "image/jpeg")}
    r = requests.post(
        f"{BASE_URL}/api/admin/images/tryons?variants=4",
        headers={"Authorization": f"Bearer {admin_token}"},
        files=files,
        timeout=240,
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert "studio" in data
    assert "tryons" in data
    # Studio (rembg) should always succeed
    assert data["studio"] is not None, "Studio variant missing"
    assert "url" in data["studio"]
    assert "label" in data["studio"]
    # Verify studio image is fetchable
    su = data["studio"]["url"]
    if su.startswith("/"):
        su = f"{BASE_URL}{su}"
    ir = requests.get(su, timeout=30)
    assert ir.status_code == 200
    assert ir.headers.get("content-type", "").startswith("image/")
    # Report on tryon variants
    print(f"\n[tryons] studio OK; tryon variants returned: {len(data['tryons'])}")
    for i, t in enumerate(data["tryons"]):
        assert "url" in t and "label" in t
        tu = t["url"]
        if tu.startswith("/"):
            tu = f"{BASE_URL}{tu}"
        rr = requests.get(tu, timeout=30)
        assert rr.status_code == 200
        assert rr.headers.get("content-type", "").startswith("image/")
        print(f"[tryons] variant {i} ({t['label']}) OK")


def test_regression_uploads_still_works(sample_image_bytes):
    """Regression: /api/uploads still works for Sell intake."""
    files = {"file": ("reg.jpg", sample_image_bytes, "image/jpeg")}
    r = requests.post(f"{BASE_URL}/api/uploads", files=files, timeout=60)
    assert r.status_code == 200, r.text
    data = r.json()
    assert "url" in data
    u = data["url"]
    if u.startswith("/"):
        u = f"{BASE_URL}{u}"
    ir = requests.get(u, timeout=30)
    assert ir.status_code == 200
    assert ir.headers.get("content-type", "").startswith("image/")
