"""Regression tests for admin product action endpoints (iter21).
Covers: POST /api/admin/products, DELETE /api/admin/products/{id},
POST /api/admin/products/{id}/share, POST /api/admin/products/{id}/reprocess.
"""
import os
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
ADMIN_EMAIL = "admin@luxe.com"
ADMIN_PASS = "admin123"


@pytest.fixture(scope="module")
def admin_token():
    r = requests.post(f"{BASE_URL}/api/auth/login",
                      json={"email": ADMIN_EMAIL, "password": ADMIN_PASS},
                      timeout=30)
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    tok = r.json().get("access_token") or r.json().get("token")
    assert tok, r.json()
    return tok


@pytest.fixture(scope="module")
def admin_client(admin_token):
    s = requests.Session()
    s.headers.update({
        "Authorization": f"Bearer {admin_token}",
        "Content-Type": "application/json",
    })
    return s


@pytest.fixture(scope="module")
def sample_product(admin_client):
    payload = {
        "title": "TEST_iter21 Product",
        "designer": "TEST_Designer",
        "category": "Handbags",
        "price": 100.0,
        "condition": "Excellent",
        "description": "iter21 regression test product",
        "images": [],
        "authenticated": True,
        "in_stock": True,
    }
    r = admin_client.post(f"{BASE_URL}/api/admin/products?share_to_social=false",
                          json=payload, timeout=30)
    assert r.status_code in (200, 201), f"create failed: {r.status_code} {r.text}"
    data = r.json()
    assert "id" in data
    assert data["title"] == payload["title"]
    yield data
    # cleanup: DELETE if still exists
    try:
        admin_client.delete(f"{BASE_URL}/api/admin/products/{data['id']}", timeout=15)
    except Exception:
        pass


# Backend: create product
def test_create_and_get_persists(admin_client, sample_product):
    pid = sample_product["id"]
    r = admin_client.get(f"{BASE_URL}/api/products/{pid}", timeout=15)
    assert r.status_code == 200
    body = r.json()
    prod = body.get("product") or body
    assert prod["title"] == sample_product["title"]


# Backend: share endpoint
def test_share_product(admin_client, sample_product):
    pid = sample_product["id"]
    r = admin_client.post(f"{BASE_URL}/api/admin/products/{pid}/share", timeout=30)
    # share may return ok even with no channels enabled
    assert r.status_code in (200, 201), f"share status={r.status_code} body={r.text}"


# Backend: reprocess endpoint (may be slow if images present; ours has 0 images)
def test_reprocess_product(admin_client, sample_product):
    pid = sample_product["id"]
    r = admin_client.post(f"{BASE_URL}/api/admin/products/{pid}/reprocess", timeout=60)
    assert r.status_code in (200, 201), f"reprocess status={r.status_code} body={r.text}"


# Backend: delete + verify 404 after
def test_delete_product_removes(admin_client):
    payload = {
        "title": "TEST_iter21 To Delete",
        "designer": "TEST",
        "category": "Handbags",
        "price": 10.0,
        "condition": "Good",
        "description": "temp",
        "images": [],
        "authenticated": True,
        "in_stock": True,
    }
    c = admin_client.post(f"{BASE_URL}/api/admin/products?share_to_social=false",
                          json=payload, timeout=30)
    assert c.status_code in (200, 201)
    pid = c.json()["id"]
    d = admin_client.delete(f"{BASE_URL}/api/admin/products/{pid}", timeout=15)
    assert d.status_code in (200, 204)
    # verify gone
    g = admin_client.get(f"{BASE_URL}/api/products/{pid}", timeout=15)
    assert g.status_code == 404


# Backend: unauthorized access rejected
def test_admin_requires_auth():
    r = requests.post(f"{BASE_URL}/api/admin/products/whatever/share", timeout=15)
    assert r.status_code in (401, 403)
