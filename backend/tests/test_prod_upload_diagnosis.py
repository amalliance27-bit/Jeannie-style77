"""
Diagnose production upload failure vs preview.
Confirms:
  1. GET /api/products?limit=1 works on prod
  2. POST /api/auth/login works on prod
  3. POST /api/uploads fails on prod (even for 70-byte PNG) -> routing/ingress issue
  4. Same POST /api/uploads works on preview
"""
import io
import time
import struct
import zlib
import requests
import pytest

PREVIEW = "https://curated-luxury-goods.preview.emergentagent.com"
PROD = "https://jjbstylish.com"
CREDS = {"email": "admin@luxe.com", "password": "admin123"}
TIMEOUT = 90


def _tiny_png_bytes():
    # 1x1 transparent PNG (~70 bytes)
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    ihdr = b"IHDR" + ihdr_data
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + ihdr + struct.pack(">I", zlib.crc32(ihdr))
    raw = b"\x00" + b"\x00\x00\x00\x00"
    comp = zlib.compress(raw)
    idat = b"IDAT" + comp
    idat_chunk = struct.pack(">I", len(comp)) + idat + struct.pack(">I", zlib.crc32(idat))
    iend = b"IEND"
    iend_chunk = struct.pack(">I", 0) + iend + struct.pack(">I", zlib.crc32(iend))
    return sig + ihdr_chunk + idat_chunk + iend_chunk


TINY_PNG = _tiny_png_bytes()


def _timed(method, url, **kw):
    t0 = time.time()
    try:
        r = requests.request(method, url, timeout=TIMEOUT, **kw)
        elapsed = time.time() - t0
        body = r.text[:300]
        return {"ok": True, "status": r.status_code, "elapsed": round(elapsed, 2), "body": body, "resp": r}
    except requests.exceptions.Timeout:
        return {"ok": False, "status": None, "elapsed": round(time.time() - t0, 2), "body": "TIMEOUT", "resp": None}
    except Exception as e:
        return {"ok": False, "status": None, "elapsed": round(time.time() - t0, 2), "body": f"ERR:{type(e).__name__}:{e}", "resp": None}


def _login(base):
    return _timed("POST", f"{base}/api/auth/login", json=CREDS)


@pytest.fixture(scope="module")
def results():
    return {}


def test_1_prod_products_get(results):
    r = _timed("GET", f"{PROD}/api/products?limit=1")
    results["prod_products"] = r
    print(f"\n[PROD GET /api/products?limit=1] status={r['status']} time={r['elapsed']}s body={r['body'][:120]}")
    assert r["ok"], "prod GET products network error"


def test_2_prod_login(results):
    r = _login(PROD)
    results["prod_login"] = r
    print(f"\n[PROD POST /api/auth/login] status={r['status']} time={r['elapsed']}s body={r['body'][:120]}")
    assert r["ok"] and r["status"] == 200, "prod login failed"
    token = r["resp"].json().get("token") or r["resp"].json().get("access_token")
    results["prod_token"] = token


def test_3_preview_login(results):
    r = _login(PREVIEW)
    results["preview_login"] = r
    print(f"\n[PREVIEW POST /api/auth/login] status={r['status']} time={r['elapsed']}s body={r['body'][:120]}")
    assert r["ok"] and r["status"] == 200
    token = r["resp"].json().get("token") or r["resp"].json().get("access_token")
    results["preview_token"] = token


def test_4_preview_upload_tiny_png(results):
    token = results.get("preview_token")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    files = {"file": ("tiny.png", TINY_PNG, "image/png")}
    # enhance=false bypasses the heavy rembg pipeline -> pure routing/IO test
    r = _timed("POST", f"{PREVIEW}/api/uploads?enhance=false", headers=headers, files=files)
    results["preview_upload"] = r
    print(f"\n[PREVIEW POST /api/uploads?enhance=false {len(TINY_PNG)}B] status={r['status']} time={r['elapsed']}s body={r['body'][:200]}")


def test_5_prod_upload_tiny_png(results):
    token = results.get("prod_token")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    files = {"file": ("tiny.png", TINY_PNG, "image/png")}
    r = _timed("POST", f"{PROD}/api/uploads?enhance=false", headers=headers, files=files)
    results["prod_upload"] = r
    print(f"\n[PROD POST /api/uploads?enhance=false {len(TINY_PNG)}B] status={r['status']} time={r['elapsed']}s body={r['body'][:200]}")


def test_6_summary(results):
    print("\n\n========== DIAGNOSIS SUMMARY ==========")
    for k, v in results.items():
        if isinstance(v, dict):
            print(f"{k:20s} -> status={v.get('status')} time={v.get('elapsed')}s body={str(v.get('body'))[:120]}")
    prod_up = results.get("prod_upload", {})
    prev_up = results.get("preview_upload", {})
    prod_ok = prod_up.get("status") == 200
    prev_ok = prev_up.get("status") == 200
    print(f"\nPRODUCTION upload OK? {prod_ok}")
    print(f"PREVIEW    upload OK? {prev_ok}")
    if prev_ok and not prod_ok:
        print("=> CONFIRMED: Production upload endpoint is broken while preview works with IDENTICAL code.")
        print("=> Payload was 70-byte PNG, so it is NOT a body-size issue.")
        print("=> Root cause is on the production ingress / routing layer (jjbstylish.com deployment).")
    print("=======================================\n")
