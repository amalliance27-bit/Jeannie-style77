"""Regression tests for /api/admin/images/tryons after adding `category` form field.

Verifies:
1. category='Handbags'  -> 200, studio + tryons list
2. category='Jewelry'   -> 200, studio + tryons list
3. no category (blank)  -> 200, studio + tryons list (fallback prompt)

Nano Banana generation is slow (up to ~60s per variant), so we request `variants=1`
for each category test to keep total wall time bounded (< ~4 minutes).
Acceptance = 200 status and a well-formed payload with `studio` present.
Individual tryon variants may occasionally fail silently (best-effort by design),
so we do NOT assert len(tryons) > 0 — only that the key exists and is a list.
"""
import io
import os
import pytest
import requests
from PIL import Image

BASE_URL = (
    os.environ["REACT_APP_BACKEND_URL"].rstrip("/")
    if os.environ.get("REACT_APP_BACKEND_URL")
    else "https://curated-luxury-goods.preview.emergentagent.com"
)

ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASSWORD = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(
        f"{BASE_URL}/api/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        timeout=30,
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def sample_image_bytes():
    img = Image.new("RGB", (600, 800), (180, 60, 60))
    for y in range(150, 700):
        for x in range(150, 450):
            img.putpixel((x, y), (200, 90, 90))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _post_tryons(token, image_bytes, category, variants=1):
    """POST helper. category is sent as a multipart form field (matches frontend)."""
    files = {"file": ("test.jpg", image_bytes, "image/jpeg")}
    # category is a form field per problem statement / Admin.jsx handleFile
    data = {"category": category} if category is not None else {}
    return requests.post(
        f"{BASE_URL}/api/admin/images/tryons?variants={variants}",
        headers={"Authorization": f"Bearer {token}"},
        files=files,
        data=data,
        timeout=240,
    )


def _assert_ok_payload(resp):
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text[:400]}"
    data = resp.json()
    assert "studio" in data, f"Missing 'studio' key in response: {data}"
    assert "tryons" in data, f"Missing 'tryons' key in response: {data}"
    assert data["studio"] is not None, "Studio variant should not be None (rembg pipeline is deterministic)"
    assert "url" in data["studio"] and "label" in data["studio"]
    assert isinstance(data["tryons"], list), "tryons must be a list"
    # If any tryon was produced, spot-check the first one is well-formed and fetchable
    if data["tryons"]:
        t = data["tryons"][0]
        assert "url" in t and "label" in t
        tu = t["url"]
        if tu.startswith("/"):
            tu = f"{BASE_URL}{tu}"
        ir = requests.get(tu, timeout=30)
        assert ir.status_code == 200
        assert ir.headers.get("content-type", "").startswith("image/")
    return data


# Feature: category-aware try-on prompt (Handbags)
def test_tryons_with_handbags_category(admin_token, sample_image_bytes):
    r = _post_tryons(admin_token, sample_image_bytes, category="Handbags", variants=1)
    data = _assert_ok_payload(r)
    print(f"[handbags] studio OK, tryons returned: {len(data['tryons'])}")


# Feature: category-aware try-on prompt (Jewelry)
def test_tryons_with_jewelry_category(admin_token, sample_image_bytes):
    r = _post_tryons(admin_token, sample_image_bytes, category="Jewelry", variants=1)
    data = _assert_ok_payload(r)
    print(f"[jewelry] studio OK, tryons returned: {len(data['tryons'])}")


# Feature: fallback (no category) still works
def test_tryons_without_category_falls_back(admin_token, sample_image_bytes):
    r = _post_tryons(admin_token, sample_image_bytes, category="", variants=1)
    data = _assert_ok_payload(r)
    print(f"[no-category fallback] studio OK, tryons returned: {len(data['tryons'])}")
