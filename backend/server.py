from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, status as _fastapi_status, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import uuid
import jwt
import bcrypt
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone, timedelta
from emergentintegrations.payments.stripe.checkout import (
    StripeCheckout,
    CheckoutSessionResponse,
    CheckoutStatusResponse,
    CheckoutSessionRequest,
)
import httpx
from fastapi import UploadFile, File, Form
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALGO = os.environ.get("JWT_ALGORITHM", "HS256")
STRIPE_API_KEY = os.environ.get("STRIPE_API_KEY", "")
PAYPAL_MODE = os.environ.get("PAYPAL_MODE", "sandbox")
PAYPAL_CLIENT_ID = os.environ.get("PAYPAL_CLIENT_ID", "")
PAYPAL_CLIENT_SECRET = os.environ.get("PAYPAL_CLIENT_SECRET", "")
PAYPAL_BASE = "https://api-m.sandbox.paypal.com" if PAYPAL_MODE == "sandbox" else "https://api-m.paypal.com"
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
FROM_EMAIL = os.environ.get("FROM_EMAIL", "concierge@luxeconsign.com")
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@luxe.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY", "")

UPLOAD_DIR = ROOT_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(title="JJBSTYLISH API")
api = APIRouter(prefix="/api")
security = HTTPBearer(auto_error=False)


# --------------------------- Models ---------------------------
def now_iso():
    return datetime.now(timezone.utc).isoformat()


class RegisterIn(BaseModel):
    email: EmailStr
    password: str
    name: str


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: str
    email: EmailStr
    name: str
    role: str = "user"


class ProductIn(BaseModel):
    title: str
    designer: str
    category: str
    subcategory: Optional[str] = None
    price: float
    original_price: Optional[float] = None
    currency: str = "USD"
    condition: str  # Pristine, Excellent, Very Good, Good, Fair
    size: Optional[str] = None
    color: Optional[str] = None
    material: Optional[str] = None
    description: str
    measurements: Optional[str] = None
    images: List[str] = []
    authenticated: bool = True
    sku: Optional[str] = None
    in_stock: bool = True


class ConsignmentIn(BaseModel):
    name: str
    email: EmailStr
    phone: Optional[str] = None
    designer: str
    category: str
    description: str
    estimated_value: Optional[float] = None
    photos: List[str] = []


class CartItem(BaseModel):
    product_id: str
    quantity: int = 1


class CheckoutIn(BaseModel):
    items: List[CartItem]
    origin_url: str
    payment_method: str = "stripe"  # stripe | paypal | manual
    shipping_address: Optional[Dict[str, Any]] = None


class PaypalCaptureIn(BaseModel):
    order_id: str
    amount: float
    items: List[CartItem]


# --------------------------- Auth helpers ---------------------------
def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False


def create_token(uid: str, email: str) -> str:
    payload = {
        "sub": uid,
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=14),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


async def get_current_user(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Optional[dict]:
    if not creds:
        return None
    try:
        payload = jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALGO])
        user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "password": 0})
        return user
    except Exception:
        return None


async def require_user(user=Depends(get_current_user)):
    if not user:
        raise HTTPException(401, "Authentication required")
    return user


async def require_admin(user=Depends(require_user)):
    if user.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    return user


# --------------------------- Email helper (Resend) ---------------------------
async def send_email(to: str, subject: str, html: str):
    if not RESEND_API_KEY:
        logging.info(f"[EMAIL stub -> {to}] {subject}")
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as cli:
            r = await cli.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {RESEND_API_KEY}", "Content-Type": "application/json"},
                json={"from": FROM_EMAIL, "to": [to], "subject": subject, "html": html},
            )
            if r.status_code >= 300:
                logging.error(f"Resend failed: {r.status_code} {r.text}")
                return False
            return True
    except Exception as e:
        logging.exception(f"Resend error: {e}")
        return False


# --------------------------- PayPal helpers ---------------------------
async def _paypal_creds():
    """Read credentials from DB first, fall back to env. Always fresh."""
    s = await db.settings.find_one({"_id": "site"}) or {}
    cid = (s.get("paypal_client_id") or PAYPAL_CLIENT_ID or "").strip()
    csec = (s.get("paypal_client_secret") or PAYPAL_CLIENT_SECRET or "").strip()
    mode = (s.get("paypal_mode") or PAYPAL_MODE or "sandbox").strip().lower()
    base = "https://api-m.sandbox.paypal.com" if mode == "sandbox" else "https://api-m.paypal.com"
    return cid, csec, mode, base


async def _paypal_token():
    cid, csec, _mode, base = await _paypal_creds()
    if not (cid and csec):
        raise HTTPException(503, "PayPal not configured. Save both Client ID and Client Secret in Admin → Settings.")
    async with httpx.AsyncClient(timeout=20) as cli:
        r = await cli.post(
            f"{base}/v1/oauth2/token",
            data={"grant_type": "client_credentials"},
            auth=(cid, csec),
            headers={"Accept": "application/json"},
        )
        if r.status_code >= 300:
            # Surface PayPal's real error (invalid_client, etc.) — much better than a generic 500
            try:
                err = r.json()
                detail = err.get("error_description") or err.get("error") or r.text
            except Exception:
                detail = r.text
            raise HTTPException(401, f"PayPal rejected credentials ({r.status_code}): {detail}")
        return r.json()["access_token"]


LANG_NAMES = {"en":"English","fr":"French","es":"Spanish","ht":"Haitian Creole","ru":"Russian","zh":"Simplified Chinese","it":"Italian","hy":"Armenian"}


class TranslateIn(BaseModel):
    texts: List[str]
    target: str
    cache_key: Optional[str] = None


@api.post("/translate")
async def translate(data: TranslateIn):
    if data.target == "en" or not data.texts:
        return {"translations": data.texts}
    if data.cache_key:
        cached = await db.translations.find_one({"key": data.cache_key, "lang": data.target}, {"_id": 0})
        if cached:
            return {"translations": cached["values"]}
    if not EMERGENT_LLM_KEY:
        return {"translations": data.texts}
    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage  # type: ignore
        import json as _json
        import re as _re
        prompt = (
            f"Translate the following items from English into {LANG_NAMES.get(data.target, data.target)}. "
            "Preserve brand and designer names exactly. Return ONLY a JSON array of strings in the same order.\n\n"
            + "\n---\n".join(f"[{i}] {t}" for i, t in enumerate(data.texts))
        )
        chat = LlmChat(api_key=EMERGENT_LLM_KEY, session_id=f"trans-{data.target}", system_message="You are a precise translator. Output only a JSON array of strings.").with_model("anthropic", "claude-haiku-4-5")
        resp = await chat.send_message(UserMessage(text=prompt))
        text = resp if isinstance(resp, str) else getattr(resp, "content", str(resp))
        m = _re.search(r"\[.*\]", text, _re.S)
        arr = _json.loads(m.group(0)) if m else data.texts
        if not isinstance(arr, list) or len(arr) != len(data.texts):
            arr = data.texts
        if data.cache_key:
            await db.translations.update_one(
                {"key": data.cache_key, "lang": data.target},
                {"$set": {"values": arr, "updated_at": now_iso()}},
                upsert=True,
            )
        return {"translations": arr}
    except Exception as e:
        logging.exception(f"translation failed: {e}")
        return {"translations": data.texts}


@api.post("/uploads")
async def upload_file(file: UploadFile = File(...), enhance: bool = True):
    raw_ext = (file.filename.rsplit(".", 1)[-1] if "." in (file.filename or "") else "bin").lower()[:8]
    content = await file.read()
    if len(content) > 12 * 1024 * 1024:
        raise HTTPException(413, "File too large (max 12MB)")
    is_image = raw_ext in ("jpg", "jpeg", "png", "webp", "heic", "heif")
    if not (is_image and enhance):
        fname = f"{uuid.uuid4().hex}.{raw_ext}"
        (UPLOAD_DIR / fname).write_bytes(content)
        return {"url": f"/api/uploads/{fname}", "filename": fname, "enhanced": False}
    # RealReal-style enhancement: bg removal + studio backdrop + 4:5 crop + sharpen + WebP
    try:
        from rembg import remove
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps
        import io
        cutout_bytes = remove(content)
        cut = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
        cut = ImageOps.exif_transpose(cut)
        # Trim to subject bbox with 8% padding
        bbox = cut.getbbox()
        if bbox:
            pad = int(max(cut.width, cut.height) * 0.08)
            x0, y0, x1, y1 = bbox
            x0 = max(0, x0 - pad); y0 = max(0, y0 - pad)
            x1 = min(cut.width, x1 + pad); y1 = min(cut.height, y1 + pad)
            cut = cut.crop((x0, y0, x1, y1))
        # Place on 4:5 off-white studio backdrop
        TARGET = (1200, 1500)  # 4:5
        bg = Image.new("RGB", TARGET, (246, 244, 240))
        scale = min(TARGET[0] * 0.86 / cut.width, TARGET[1] * 0.86 / cut.height)
        new_size = (max(1, int(cut.width * scale)), max(1, int(cut.height * scale)))
        cut = cut.resize(new_size, Image.LANCZOS)
        ox = (TARGET[0] - cut.width) // 2
        oy = (TARGET[1] - cut.height) // 2
        bg.paste(cut, (ox, oy), cut)
        # Auto-balance + subtle sharpen
        bg = ImageEnhance.Color(bg).enhance(1.05)
        bg = ImageEnhance.Contrast(bg).enhance(1.04)
        bg = bg.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=2))
        # Save main + square thumb
        fname = f"{uuid.uuid4().hex}.webp"
        out_path = UPLOAD_DIR / fname
        bg.save(out_path, "WEBP", quality=86, method=6)
        thumb_name = fname.replace(".webp", "_t.webp")
        thumb = bg.copy()
        # 1:1 thumb from center
        side = min(thumb.size)
        l = (thumb.width - side) // 2; t = (thumb.height - side) // 2
        thumb = thumb.crop((l, t, l + side, t + side)).resize((600, 600), Image.LANCZOS)
        thumb.save(UPLOAD_DIR / thumb_name, "WEBP", quality=84, method=6)
        return {"url": f"/api/uploads/{fname}", "thumb_url": f"/api/uploads/{thumb_name}", "filename": fname, "enhanced": True}
    except Exception as e:
        logging.exception(f"image enhance failed, saving raw: {e}")
        fname = f"{uuid.uuid4().hex}.{raw_ext}"
        (UPLOAD_DIR / fname).write_bytes(content)
        return {"url": f"/api/uploads/{fname}", "filename": fname, "enhanced": False, "error": str(e)}


# --------------------------- Virtual Try-On (Nano Banana) ---------------------------
_MODELS = [
    "Black woman",
    "South Asian woman",
    "East Asian woman",
    "White woman",
]


def _tryon_prompts(category: str, variants: int) -> List[str]:
    """Compact prompts for image-to-image (kontext model). The reference image
    already shows the product — the prompt only tells the model to add a human."""
    cat = (category or "").lower()
    if cat in ("handbags", "bag", "handbag"):
        detail = "holding the bag by its handle or wearing it crossbody"
    elif cat in ("jewelry", "necklace", "bracelet", "ring", "earrings"):
        detail = "wearing the piece on the correct body part"
    elif cat in ("watches", "watch"):
        detail = "wearing the watch on the wrist"
    elif cat in ("shoes", "shoe", "sneakers", "heels", "boots"):
        detail = "wearing the shoes on their feet"
    elif cat in ("accessories", "sunglasses", "scarf", "hat", "belt"):
        detail = "wearing the accessory on the correct body part"
    else:
        detail = "wearing the exact garment shown in the reference"

    prompts = []
    for i in range(max(1, min(variants, 4))):
        prompts.append(
            f"Place THIS EXACT product from the reference image on a human fashion model, {detail}. "
            f"Preserve the item's color, pattern, texture, hardware and proportions exactly as in the reference. "
            f"Model: {_MODELS[i % len(_MODELS)]}, natural elegant pose. "
            f"Editorial fashion photography, clean studio backdrop, soft lighting, photorealistic, 4:5 vertical."
        )
    return prompts


def _has_human_subject(png_bytes: bytes) -> bool:
    """Fast human detection using MediaPipe face detection. Returns True if a person is visible.
    Fail-open: any exception returns True so we never silently drop everything."""
    try:
        import mediapipe as mp
        import numpy as np
        import cv2
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return True  # fail-open
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        # model_selection=1 handles a wider variety of face angles/distances
        with mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.3) as det:
            res = det.process(rgb)
            if res.detections:
                return True
        # Fallback: pose detection catches when a body is visible but face isn't
        with mp.solutions.pose.Pose(static_image_mode=True, model_complexity=0, min_detection_confidence=0.3) as pose:
            pres = pose.process(rgb)
            if pres.pose_landmarks:
                return True
        return False
    except Exception as e:
        logging.exception(f"human detection error, fail-open: {e}")
        return True  # never block on detection errors


# In-memory job store for async tryon generation. Jobs are ephemeral by design —
# if the pod restarts, in-flight jobs are lost (frontend will surface a "job not
# found" state on the next poll and the user can retry).
TRYON_JOBS: Dict[str, Dict[str, Any]] = {}

# Royalty-free stock model photos used as the "person" input for IDM-VTON.
# Diverse full-body/half-body shots on neutral backgrounds (Unsplash CC0).
IDM_VTON_MODELS = [
    ("Model A", "https://images.unsplash.com/photo-1524504388940-b1c1722653e1?w=768&auto=format&fit=crop"),
    ("Model B", "https://images.unsplash.com/photo-1488426862026-3ee34a7d66df?w=768&auto=format&fit=crop"),
    ("Model C", "https://images.unsplash.com/photo-1519085360753-af0119f7cbe7?w=768&auto=format&fit=crop"),
]

# Categories where IDM-VTON's clothing-focused try-on works well. Handbags,
# jewelry, watches, shoes fall through to Pollinations text-to-image.
_IDM_VTON_CATEGORIES = {"clothing", "clothes", "dresses", "dress", "tops", "top", "shirts", "shirt", "outerwear", "coats", "jacket", "jackets", "pants", "skirts", "women", "men"}


def _idm_vton_variant(garment_path: str, model_url: str, garment_des: str) -> Optional[bytes]:
    """Blocking call to the free HuggingFace Space `yisol/IDM-VTON`. Returns
    output image bytes or None on failure. Uses public queue — may take
    20-120s depending on load."""
    try:
        from gradio_client import Client, handle_file
        client = Client("yisol/IDM-VTON", verbose=False)
        result = client.predict(
            dict={"background": handle_file(model_url), "layers": [], "composite": None},
            garm_img=handle_file(garment_path),
            garment_des=garment_des,
            is_checked=True,
            is_checked_crop=False,
            denoise_steps=30,
            seed=42,
            api_name="/tryon",
        )
        # result is (output_filepath, masked_filepath) — we take the composite
        out_path = result[0] if isinstance(result, (list, tuple)) else result
        if not out_path:
            return None
        with open(out_path, "rb") as f:
            return f.read()
    except Exception as e:
        logging.exception(f"idm-vton call failed: {e}")
        return None


async def _generate_tryons(raw: bytes, variants: int, category: str) -> Dict[str, Any]:
    """Run studio-cleanup + Pollinations on-model generation. Returns
    {"studio": {...}|None, "tryons": [...]}. Never raises."""
    # 1. Studio-cleaned variant (existing rembg pipeline)
    studio_url = None
    studio_public_url = None  # absolute URL, needed for Pollinations image-to-image
    try:
        from rembg import remove
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps
        import io as _io
        cut = ImageOps.exif_transpose(Image.open(_io.BytesIO(remove(raw))).convert("RGBA"))
        bbox = cut.getbbox()
        if bbox:
            pad = int(max(cut.width, cut.height) * 0.08)
            cut = cut.crop((max(0,bbox[0]-pad),max(0,bbox[1]-pad),min(cut.width,bbox[2]+pad),min(cut.height,bbox[3]+pad)))
        bg = Image.new("RGB", (1200,1500), (246,244,240))
        sc = min(1200*0.86/cut.width, 1500*0.86/cut.height)
        cut = cut.resize((int(cut.width*sc), int(cut.height*sc)), Image.LANCZOS)
        bg.paste(cut, ((1200-cut.width)//2,(1500-cut.height)//2), cut)
        bg = ImageEnhance.Contrast(ImageEnhance.Color(bg).enhance(1.05)).enhance(1.04).filter(ImageFilter.UnsharpMask(1.2,110,2))
        studio_fn = f"{uuid.uuid4().hex}_studio.webp"
        bg.save(UPLOAD_DIR / studio_fn, "WEBP", quality=86, method=6)
        studio_url = f"/api/uploads/{studio_fn}"
        # Absolute URL for Pollinations kontext image-to-image reference
        public_base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
        if public_base:
            studio_public_url = f"{public_base}{studio_url}"
    except Exception as e:
        logging.exception(f"studio enhance failed: {e}")

    # 2. On-model try-on variants.
    #   - Clothing categories → IDM-VTON on HuggingFace Space (free, image-to-image,
    #     preserves the actual garment)
    #   - Everything else (bags, jewelry, watches, shoes, accessories) → Pollinations
    #     text-to-image fallback (free, but shows a similar item not the exact one)
    import urllib.parse as _up
    import httpx as _httpx
    import asyncio as _asyncio
    tryons: List[Dict[str, Any]] = []
    prompts = _tryon_prompts(category, variants)
    labels = ["Model A", "Model B", "Model C", "Model D"]

    use_idm = (category or "").strip().lower() in _IDM_VTON_CATEGORIES

    async def _one_idm_variant(i: int, description: str) -> Optional[Dict[str, Any]]:
        """Run one IDM-VTON call in a thread (blocking gradio_client)."""
        # We need a local file path for the garment. Write raw bytes to a temp file.
        try:
            garment_fn = f"{uuid.uuid4().hex}_idmg.png"
            garment_path = str(UPLOAD_DIR / garment_fn)
            (UPLOAD_DIR / garment_fn).write_bytes(raw)
            model_label, model_url = IDM_VTON_MODELS[i % len(IDM_VTON_MODELS)]
            loop = _asyncio.get_event_loop()
            img_bytes = await loop.run_in_executor(
                None, _idm_vton_variant, garment_path, model_url, description
            )
            # remove temp garment file
            try:
                (UPLOAD_DIR / garment_fn).unlink(missing_ok=True)
            except Exception:
                pass
            if not img_bytes:
                return None
            fn = f"{uuid.uuid4().hex}_tryon{i}.png"
            (UPLOAD_DIR / fn).write_bytes(img_bytes)
            return {"url": f"/api/uploads/{fn}", "label": labels[i]}
        except Exception as e:
            logging.exception(f"idm-vton variant {i} error: {e}")
            return None

    async def _one_variant(client: _httpx.AsyncClient, i: int, prompt: str) -> Optional[Dict[str, Any]]:
        for attempt in range(3):
            try:
                seed = uuid.uuid4().int % (2**31)
                encoded = _up.quote(prompt[:1500], safe="")
                if studio_public_url:
                    # image-to-image with the product photo as reference (kontext model)
                    # NOTE: as of 2026, kontext requires an API token from enter.pollinations.ai.
                    # If POLLINATIONS_TOKEN is set in env, we use it; otherwise we fall through
                    # to text-to-image (product will not appear on model in that mode).
                    token = os.environ.get("POLLINATIONS_TOKEN", "").strip()
                    if token:
                        ref = _up.quote(studio_public_url, safe="")
                        url = (
                            f"https://image.pollinations.ai/prompt/{encoded}"
                            f"?model=kontext&image={ref}&width=896&height=1152&seed={seed}"
                            f"&nologo=true&referrer=jjbstylish&token={_up.quote(token, safe='')}"
                        )
                    else:
                        url = (
                            f"https://image.pollinations.ai/prompt/{encoded}"
                            f"?model=flux&width=896&height=1152&seed={seed}"
                            f"&nologo=true&enhance=true&referrer=jjbstylish"
                        )
                else:
                    # fallback: text-to-image if we couldn't build a public URL
                    url = (
                        f"https://image.pollinations.ai/prompt/{encoded}"
                        f"?model=flux&width=896&height=1152&seed={seed}"
                        f"&nologo=true&enhance=true&referrer=jjbstylish"
                    )
                r = await client.get(url)
                if r.status_code == 429:
                    wait = 5 + attempt * 8
                    logging.warning(f"pollinations tryon variant {i} attempt {attempt+1} status=429, waiting {wait}s")
                    await _asyncio.sleep(wait)
                    continue
                if r.status_code != 200 or not r.content or len(r.content) < 5000:
                    logging.warning(f"pollinations tryon variant {i} attempt {attempt+1} status={r.status_code} len={len(r.content or b'')}")
                    await _asyncio.sleep(1)
                    continue
                img_bytes = r.content
                if not _has_human_subject(img_bytes):
                    logging.info(f"tryon variant {i} attempt {attempt+1}: no human detected, retrying")
                    continue
                fn = f"{uuid.uuid4().hex}_tryon{i}.png"
                (UPLOAD_DIR / fn).write_bytes(img_bytes)
                return {"url": f"/api/uploads/{fn}", "label": labels[i]}
            except Exception as ie:
                logging.exception(f"pollinations tryon variant {i} attempt {attempt+1} error: {ie}")
                await _asyncio.sleep(1)
        return None

    if use_idm:
        # Description passed to IDM-VTON: keep it short — the model reads the garment
        # image directly, we just help it label it.
        desc = category or "garment"
        # Run variants sequentially — HF Space queue serializes anyway, no gain
        # from parallelism.
        idm_failed_count = 0
        for i in range(min(variants, len(IDM_VTON_MODELS))):
            r = await _one_idm_variant(i, desc)
            if r:
                tryons.append(r)
            else:
                idm_failed_count += 1
        # If IDM-VTON failed entirely (Space asleep / no GPU), fall back to
        # Pollinations text-to-image so the user always gets SOMETHING on a model.
        if idm_failed_count == variants and not tryons:
            logging.warning("IDM-VTON returned zero variants (Space likely has no GPU) — falling back to Pollinations text-to-image")
            async with _httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                sem = _asyncio.Semaphore(2)
                async def _bounded(idx: int, p: str):
                    async with sem:
                        return await _one_variant(client, idx, p)
                results = await _asyncio.gather(*[_bounded(i, p) for i, p in enumerate(prompts)])
                tryons = [r for r in results if r is not None]
    else:
        async with _httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            sem = _asyncio.Semaphore(2)
            async def _bounded(idx: int, p: str):
                async with sem:
                    return await _one_variant(client, idx, p)
            results = await _asyncio.gather(*[_bounded(i, p) for i, p in enumerate(prompts)])
            tryons = [r for r in results if r is not None]

    return {"studio": {"url": studio_url, "label": "Studio Shot"} if studio_url else None, "tryons": tryons}


async def _run_tryon_job(job_id: str, raw: bytes, variants: int, category: str):
    """Background worker for a tryon job. Updates TRYON_JOBS in place."""
    import asyncio as _asyncio
    try:
        result = await _generate_tryons(raw, variants, category)
        TRYON_JOBS[job_id].update({"status": "done", "result": result, "finished_at": now_iso()})
    except _asyncio.CancelledError:
        TRYON_JOBS[job_id].update({"status": "error", "error": "cancelled"})
        raise
    except Exception as e:
        logging.exception(f"tryon job {job_id} failed: {e}")
        TRYON_JOBS[job_id].update({"status": "error", "error": str(e)[:400]})


@api.post("/admin/images/tryons/start")
async def admin_start_tryon_job(file: UploadFile = File(...), variants: int = 2, category: str = "", _=Depends(require_admin)):
    """Kick off an async tryon job. Returns immediately with a job_id — the
    frontend polls /tryons/status/{job_id} until status=done. This bypasses
    the ~60s Kubernetes ingress timeout on long-running HTTP requests."""
    raw = await file.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "File too large")
    import asyncio as _asyncio
    job_id = uuid.uuid4().hex
    TRYON_JOBS[job_id] = {"status": "pending", "created_at": now_iso(), "variants": variants}
    # Clean up old finished jobs (>1h) to prevent unbounded growth
    cutoff = datetime.now(timezone.utc).timestamp() - 3600
    for k, v in list(TRYON_JOBS.items()):
        try:
            ts = datetime.fromisoformat(v.get("created_at", "").replace("Z", "+00:00")).timestamp()
            if ts < cutoff and v.get("status") in ("done", "error"):
                TRYON_JOBS.pop(k, None)
        except Exception:
            pass
    _asyncio.create_task(_run_tryon_job(job_id, raw, variants, category))
    return {"job_id": job_id, "status": "pending"}


@api.get("/admin/images/tryons/status/{job_id}")
async def admin_tryon_status(job_id: str, _=Depends(require_admin)):
    job = TRYON_JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found (may have expired)")
    return job


@api.post("/admin/images/tryons")
async def admin_generate_tryons(file: UploadFile = File(...), variants: int = 4, category: str = "", _=Depends(require_admin)):
    """Synchronous legacy path (kept for backward compatibility). New callers
    should use /tryons/start + /tryons/status to bypass the ingress timeout."""
    raw = await file.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "File too large")
    return await _generate_tryons(raw, variants, category)



@api.post("/admin/products/{pid}/reprocess")
async def admin_reprocess_images(pid: str, _=Depends(require_admin)):
    p = await db.products.find_one({"id": pid})
    if not p:
        raise HTTPException(404, "Not found")
    from rembg import remove
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
    import io, httpx as _hx
    new_urls = []
    for src in (p.get("images") or []):
        try:
            if src.startswith("http"):
                async with _hx.AsyncClient(timeout=30) as cli:
                    r = await cli.get(src); content = r.content
            else:
                local = UPLOAD_DIR / src.rsplit("/", 1)[-1]
                content = local.read_bytes()
            cutout = remove(content)
            cut = ImageOps.exif_transpose(Image.open(io.BytesIO(cutout)).convert("RGBA"))
            bbox = cut.getbbox()
            if bbox:
                pad = int(max(cut.width, cut.height) * 0.08)
                cut = cut.crop((max(0,bbox[0]-pad),max(0,bbox[1]-pad),min(cut.width,bbox[2]+pad),min(cut.height,bbox[3]+pad)))
            bg = Image.new("RGB", (1200,1500), (246,244,240))
            sc = min(1200*0.86/cut.width, 1500*0.86/cut.height)
            cut = cut.resize((int(cut.width*sc), int(cut.height*sc)), Image.LANCZOS)
            bg.paste(cut, ((1200-cut.width)//2,(1500-cut.height)//2), cut)
            bg = ImageEnhance.Contrast(ImageEnhance.Color(bg).enhance(1.05)).enhance(1.04)
            bg = bg.filter(ImageFilter.UnsharpMask(1.2, 110, 2))
            fn = f"{uuid.uuid4().hex}.webp"
            bg.save(UPLOAD_DIR / fn, "WEBP", quality=86, method=6)
            new_urls.append(f"/api/uploads/{fn}")
        except Exception as e:
            logging.exception(f"reprocess failed for {src}: {e}")
            new_urls.append(src)
    await db.products.update_one({"id": pid}, {"$set": {"images": new_urls, "updated_at": now_iso()}})
    return {"ok": True, "images": new_urls}



# --------------------------- Catalog Export / Import (cross-environment migration) ---------------------------
@api.get("/admin/export/products")
async def admin_export_products(_=Depends(require_admin)):
    products = await db.products.find({}, {"_id": 0}).to_list(5000)
    designers = await db.designers.find({}, {"_id": 0}).to_list(1000) if "designers" in await db.list_collection_names() else []
    return {"exported_at": now_iso(), "version": 1, "products": products, "designers": designers, "count": len(products)}


@api.get("/admin/export/full")
async def admin_export_full(_=Depends(require_admin)):
    """Full site export: products, orders, consignments, users (email/name only), settings (secrets stripped)."""
    products = await db.products.find({}, {"_id": 0}).to_list(5000)
    orders = await db.orders.find({}, {"_id": 0}).to_list(5000)
    consignments = await db.consignments.find({}, {"_id": 0}).to_list(5000)
    users_raw = await db.users.find({}, {"_id": 0, "password": 0}).to_list(5000)
    settings = await db.settings.find_one({"_id": "site"}) or {}
    # Strip secrets from settings before export
    for k in ("stripe_secret_key", "paypal_client_secret", "resend_api_key"):
        settings.pop(k, None)
    settings.pop("_id", None)
    social = await db.settings.find_one({"_id": "social"}) or {}
    social.pop("_id", None)
    for k in ("fb_page_token", "ig_token", "wa_token", "tt_token"):
        social.pop(k, None)
    return {
        "exported_at": now_iso(),
        "version": 1,
        "counts": {"products": len(products), "orders": len(orders), "consignments": len(consignments), "users": len(users_raw)},
        "products": products,
        "orders": orders,
        "consignments": consignments,
        "users": users_raw,
        "settings": {"site": settings, "social": social},
    }


class ImportProductsIn(BaseModel):
    products: List[Dict[str, Any]]
    replace: bool = False  # if True, wipe existing products first
    skip_existing_ids: bool = True
    confirm: Optional[str] = None  # must equal "REPLACE" to allow replace:true


@api.post("/admin/import/products")
async def admin_import_products(data: ImportProductsIn, _=Depends(require_admin)):
    if data.replace and data.confirm != "REPLACE":
        raise HTTPException(400, "Destructive replace requires confirm:\"REPLACE\" in the body. Refusing to wipe products.")
    total_sent = len(data.products)
    validation_errors: List[Dict[str, Any]] = []
    # Pre-validate ALL rows BEFORE any destructive action. If replace=True
    # and any row fails validation, refuse to wipe — prevents data loss.
    for idx, p in enumerate(data.products):
        if not isinstance(p, dict) or not p.get("title"):
            validation_errors.append({"index": idx, "reason": "missing title or not a dict"})
    if data.replace and validation_errors:
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "reason": "Refusing destructive replace: some input rows are invalid. Fix the payload and retry.",
                "validation_errors": validation_errors[:50],
                "total_sent": total_sent,
                "inserted": 0,
                "backup_collection": None,
            },
        )
    backup_id = None
    if data.replace:
        # Auto-snapshot current catalog before wiping
        existing = await db.products.find({}, {"_id": 0}).to_list(10000)
        backup_id = f"products_backup_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        if existing:
            await db[backup_id].insert_many(existing)
        await db.products.delete_many({})
    inserted = 0
    dedup_skipped = 0            # legitimate dedup (skip_existing_ids=True)
    insert_errors: List[Dict[str, Any]] = []      # DB insert failures — DATA LOSS RISK
    dedup_details: List[Dict[str, Any]] = []      # cap-friendly dedup list
    for idx, p in enumerate(data.products):
        if not isinstance(p, dict) or not p.get("title"):
            # already captured in validation_errors above
            continue
        p.setdefault("id", str(uuid.uuid4()))
        p.setdefault("created_at", now_iso())
        p.setdefault("authenticated", True)
        p.setdefault("in_stock", True)
        p.setdefault("currency", "USD")
        # Drop mongo _id and any non-serializable types
        p.pop("_id", None)
        # Coerce datetime fields to strings
        for k, v in list(p.items()):
            if isinstance(v, datetime):
                p[k] = v.isoformat()
        if data.skip_existing_ids:
            existing = await db.products.find_one({"id": p["id"]}, {"_id": 1})
            if existing:
                dedup_skipped += 1
                if len(dedup_details) < 50:
                    dedup_details.append({"index": idx, "id": p["id"], "reason": "duplicate id"})
                continue
        try:
            await db.products.insert_one(p)
            inserted += 1
        except Exception as e:
            insert_errors.append({"index": idx, "id": p.get("id"), "reason": str(e)[:200]})
            logging.exception(f"import row {idx} ({p.get('id')}) failed: {e}")
    # Fail loudly if any doc failed validation or DB insert. Dedup skips are OK.
    accounted = inserted + dedup_skipped
    body = {
        "ok": len(insert_errors) == 0 and len(validation_errors) == 0,
        "inserted": inserted,
        "dedup_skipped": dedup_skipped,
        # keep legacy 'skipped' key = dedup + validation + insert failures (for old clients)
        "skipped": dedup_skipped + len(validation_errors) + len(insert_errors),
        "total_sent": total_sent,
        "validation_errors": validation_errors[:50],
        "insert_errors": insert_errors[:50],
        # legacy combined 'errors' key (dedup + validation + insert), for old clients
        "errors": (dedup_details + validation_errors + insert_errors)[:50],
        "backup_collection": backup_id,
    }
    if not body["ok"] or accounted != total_sent:
        # Return 400 with body so caller can inspect what failed. FastAPI will
        # surface the JSON payload in detail.
        raise HTTPException(status_code=400, detail=body)
    return body


@api.get("/admin/import/backups")
async def admin_list_backups(_=Depends(require_admin)):
    names = [n for n in await db.list_collection_names() if n.startswith("products_backup_")]
    out = []
    for n in sorted(names, reverse=True):
        try:
            c = await db[n].count_documents({})
            out.append({"name": n, "count": c})
        except Exception:
            continue
    return out


@api.post("/admin/import/restore/{backup_name}")
async def admin_restore_backup(backup_name: str, _=Depends(require_admin)):
    if not backup_name.startswith("products_backup_"):
        raise HTTPException(400, "Invalid backup name")
    if backup_name not in await db.list_collection_names():
        raise HTTPException(404, "Backup not found")
    docs = await db[backup_name].find({}, {"_id": 0}).to_list(10000)
    restored = 0
    for d in docs:
        d.pop("_id", None)
        try:
            await db.products.update_one({"id": d.get("id")}, {"$set": d}, upsert=True)
            restored += 1
        except Exception as e:
            logging.exception(f"restore row failed: {e}")
    return {"ok": True, "restored": restored, "backup": backup_name}


class RecoverOrphansIn(BaseModel):
    dry_run: bool = True  # default preview; must explicitly set false to create


@api.post("/admin/recover/orphan-uploads")
async def admin_recover_orphan_uploads(data: RecoverOrphansIn, _=Depends(require_admin)):
    """Scan /uploads/ for image files that are NOT referenced by any existing
    product doc, group them by base UUID (main + _t + _studio + _tryonN),
    and (unless dry_run) create draft products so an admin can quickly re-list
    items lost to prior DB-metadata corruption. The image FILES themselves
    survived the incident — only the Mongo metadata was lost."""
    import re
    # Collect all image filenames referenced by any current product
    referenced: set = set()
    async for p in db.products.find({}, {"_id": 0, "images": 1}):
        for img in (p.get("images") or []):
            if isinstance(img, str):
                m = re.search(r"/uploads/([^/?#]+)", img)
                if m:
                    referenced.add(m.group(1))
    # Enumerate on-disk files
    try:
        all_files = set(os.listdir(UPLOAD_DIR))
    except FileNotFoundError:
        return {"ok": True, "groups": [], "created": 0, "dry_run": data.dry_run}
    # Group orphans by base UUID (32-hex prefix)
    hex32 = re.compile(r"^([0-9a-f]{32})(?:_(t|studio|tryon\d+))?\.(webp|png|jpg|jpeg)$", re.IGNORECASE)
    groups: Dict[str, Dict[str, Any]] = {}
    for f in all_files:
        if f in referenced:
            continue
        m = hex32.match(f)
        if not m:
            continue
        base = m.group(1)
        suffix = m.group(2) or "main"
        groups.setdefault(base, {"base": base, "files": []})
        groups[base]["files"].append({"name": f, "kind": suffix})
    # Sort files inside each group in preferred display order
    order = {"main": 0, "tryon0": 1, "tryon1": 2, "tryon2": 3, "tryon3": 4, "studio": 5, "t": 9}
    for g in groups.values():
        g["files"].sort(key=lambda x: order.get(x["kind"], 99))
    group_list = sorted(groups.values(), key=lambda g: g["base"])
    if data.dry_run:
        recoverable = [g for g in group_list if any(f["kind"] == "main" for f in g["files"])]
        return {
            "ok": True,
            "dry_run": True,
            "orphan_groups": len(group_list),
            "recoverable_groups": len(recoverable),
            "note": "Only groups with a genuine 'main' upload will be recovered as drafts. Standalone AI derivatives (tryon/studio) with no parent are skipped.",
            "sample": recoverable[:10],
        }
    # Create drafts (only for orphan groups that contain a real "main" upload —
    # AI derivatives like `_tryonN` and `_studio` files have their own random UUIDs
    # and cannot be reliably grouped back to their parent product without DB metadata).
    created = 0
    now = now_iso()
    for g in group_list:
        # skip groups without a genuine main upload (these are orphaned AI outputs)
        has_main = any(f["kind"] == "main" for f in g["files"])
        if not has_main:
            continue
        images = [f"/api/uploads/{f['name']}" for f in g["files"] if f["kind"] not in ("t",)]
        if not images:
            continue
        pid = str(uuid.uuid4())
        doc = {
            "id": pid,
            "title": f"DRAFT — Recovered upload {g['base'][:8]}",
            "designer": "",
            "category": "Women",
            "price": 0.0,
            "condition": "Excellent",
            "description": "This product entry was auto-recovered from an orphaned image upload. Please edit: fill in the real title, designer, price, condition, description, then set in_stock=true.",
            "images": images,
            "authenticated": True,
            "in_stock": False,        # drafts hidden from storefront until admin fills them in
            "currency": "USD",
            "created_at": now,
            "recovered": True,
        }
        try:
            await db.products.insert_one(doc)
            created += 1
        except Exception as e:
            logging.exception(f"orphan recovery insert failed for {g['base']}: {e}")
    return {"ok": True, "dry_run": False, "orphan_groups": len(group_list), "created": created}


@api.get("/admin/stats")
async def admin_stats(_=Depends(require_admin)):
    return {
        "products": await db.products.count_documents({}),
        "users": await db.users.count_documents({}),
        "orders": await db.orders.count_documents({}),
        "consignments": await db.consignments.count_documents({}),
        "pending_consignments": await db.consignments.count_documents({"status": "submitted"}),
    }


@api.post("/admin/products")
async def admin_create_product(data: ProductIn, request: Request, share_to_social: bool = False, _=Depends(require_admin)):
    doc = data.model_dump()
    doc.update({"id": str(uuid.uuid4()), "created_at": now_iso()})
    await db.products.insert_one(doc)
    doc.pop("_id", None)
    if share_to_social:
        base = os.environ.get("PUBLIC_SITE_URL") or str(request.base_url).rstrip("/").replace("/api","")
        try:
            await share_to_socials(doc, base)
        except Exception as e:
            logging.exception(f"social share failed: {e}")
    return doc


@api.put("/admin/products/{pid}")
async def admin_update_product(pid: str, data: ProductIn, _=Depends(require_admin)):
    upd = data.model_dump()
    upd["updated_at"] = now_iso()
    res = await db.products.update_one({"id": pid}, {"$set": upd})
    if res.matched_count == 0:
        raise HTTPException(404, "Not found")
    return await db.products.find_one({"id": pid}, {"_id": 0})


@api.delete("/admin/products/{pid}")
async def admin_delete_product(pid: str, _=Depends(require_admin)):
    await db.products.delete_one({"id": pid})
    return {"ok": True}


@api.get("/admin/products")
async def admin_list_products(_=Depends(require_admin)):
    """Admin sees ALL products including drafts (in_stock=false) and sold items.
    Public /products filters those out; admin needs the unfiltered view."""
    items = await db.products.find({}, {"_id": 0}).sort([("created_at", -1)]).to_list(1000)
    return {"items": items, "total": len(items)}


@api.get("/admin/consignments")
async def admin_list_consignments(_=Depends(require_admin)):
    return await db.consignments.find({}, {"_id": 0}).sort([("created_at", -1)]).to_list(500)


@api.put("/admin/consignments/{cid}/status")
async def admin_set_consignment_status(cid: str, new_status: str = Query("", alias="status"), _=Depends(require_admin)):
    if new_status not in ("submitted", "approved", "rejected", "listed", "paid_out"):
        raise HTTPException(400, "Invalid status")
    c = await db.consignments.find_one({"id": cid})
    if not c:
        raise HTTPException(404, "Not found")
    await db.consignments.update_one({"id": cid}, {"$set": {"status": new_status, "updated_at": now_iso()}})
    await send_email(c["email"], f"Your JJBSTYLISH consignment is now {new_status}", f"<p>Hi {c.get('name','there')},</p><p>Your consignment of <strong>{c.get('designer')}</strong> ({c.get('category')}) has been updated to <strong>{new_status}</strong>.</p><p>— JJBSTYLISH Concierge</p>")
    return {"ok": True}


@api.get("/admin/orders")
async def admin_list_orders(_=Depends(require_admin)):
    return await db.orders.find({}, {"_id": 0}).sort([("created_at", -1)]).to_list(500)


class RefundIn(BaseModel):
    reason: Optional[str] = "Requested by customer"
    amount: Optional[float] = None  # partial refund; None = full


@api.post("/admin/orders/{oid}/refund")
async def admin_refund_order(oid: str, data: RefundIn, _=Depends(require_admin)):
    order = await db.orders.find_one({"id": oid})
    if not order:
        raise HTTPException(404, "Order not found")
    if order.get("status") in ("refunded", "cancelled"):
        raise HTTPException(400, f"Order already {order['status']}")

    method = order.get("payment_method", "manual")
    amount = data.amount if data.amount and data.amount > 0 else order.get("amount", 0)
    result: Dict[str, Any] = {"gateway_result": None}

    try:
        if method == "stripe":
            session_id = order.get("session_id")
            if session_id and STRIPE_API_KEY:
                # Retrieve payment_intent from session, then refund
                async with httpx.AsyncClient(timeout=25) as cli:
                    r = await cli.get(f"https://api.stripe.com/v1/checkout/sessions/{session_id}", auth=(STRIPE_API_KEY, ""))
                    pi = r.json().get("payment_intent") if r.status_code < 300 else None
                    if pi:
                        rr = await cli.post(
                            "https://api.stripe.com/v1/refunds",
                            auth=(STRIPE_API_KEY, ""),
                            data={"payment_intent": pi, "amount": int(round(amount * 100)), "reason": "requested_by_customer"},
                        )
                        result["gateway_result"] = rr.json()
        elif method == "paypal":
            pp_order_id = order.get("paypal_order_id")
            cid, cs, mode, base = await _paypal_creds()
            if pp_order_id and cid and cs:
                token = await _paypal_token()
                # Get capture id from the order
                async with httpx.AsyncClient(timeout=25) as cli:
                    o = await cli.get(f"{base}/v2/checkout/orders/{pp_order_id}", headers={"Authorization": f"Bearer {token}"})
                    if o.status_code < 300:
                        pus = o.json().get("purchase_units", [])
                        caps = pus[0].get("payments", {}).get("captures", []) if pus else []
                        if caps:
                            cap_id = caps[0]["id"]
                            body = {"amount": {"value": f"{amount:.2f}", "currency_code": "USD"}, "note_to_payer": data.reason}
                            rr = await cli.post(f"{base}/v2/payments/captures/{cap_id}/refund", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=body)
                            result["gateway_result"] = rr.json()
        # zelle/venmo/cashapp/manual: no automatic gateway refund — mark manually and email buyer
    except Exception as e:
        logging.exception(f"refund gateway call failed: {e}")
        result["gateway_error"] = str(e)

    await db.orders.update_one({"id": oid}, {"$set": {
        "status": "refunded",
        "refund_amount": amount,
        "refund_reason": data.reason,
        "refunded_at": now_iso(),
    }})
    if order.get("user_email"):
        await send_email(
            order["user_email"],
            f"Your JJBSTYLISH order has been refunded",
            f"<p>Hi,</p><p>We have processed a refund of <strong>${amount:.2f}</strong> for your order <strong>#{oid[:8].upper()}</strong>.</p><p>Reason: {data.reason}</p><p>For {method.upper()} payments the refund typically appears in 5–10 business days.</p><p>— JJBSTYLISH Concierge</p>",
        )
    return {"ok": True, "amount": amount, **result}



@api.post("/checkout/paypal/create-order")
async def paypal_create_order(items: List[CartItem], user=Depends(get_current_user)):
    order = await _compute_order(items)
    token = await _paypal_token()
    _cid, _cs, _mode, base = await _paypal_creds()
    async with httpx.AsyncClient(timeout=30) as cli:
        r = await cli.post(
            f"{base}/v2/checkout/orders",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"intent": "CAPTURE", "purchase_units": [{"amount": {"currency_code": "USD", "value": f"{order['total']:.2f}"}}]},
        )
        if r.status_code >= 300:
            raise HTTPException(400, f"PayPal create failed: {r.text}")
        data = r.json()
    await db.payment_transactions.insert_one({
        "id": str(uuid.uuid4()),
        "session_id": data["id"],
        "user_id": user["id"] if user else None,
        "user_email": user["email"] if user else None,
        "amount": order["total"],
        "currency": "usd",
        "items": order["items"],
        "payment_status": "initiated",
        "status": "open",
        "gateway": "paypal",
        "created_at": now_iso(),
    })
    return {"id": data["id"]}


@api.post("/checkout/paypal/capture/{order_id}")
async def paypal_capture_order(order_id: str, user=Depends(get_current_user)):
    token = await _paypal_token()
    _cid, _cs, _mode, base = await _paypal_creds()
    async with httpx.AsyncClient(timeout=30) as cli:
        r = await cli.post(
            f"{base}/v2/checkout/orders/{order_id}/capture",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        if r.status_code >= 300:
            raise HTTPException(400, f"PayPal capture failed: {r.text}")
        data = r.json()
    txn = await db.payment_transactions.find_one({"session_id": order_id}, {"_id": 0})
    if txn and txn.get("payment_status") != "paid" and data.get("status") == "COMPLETED":
        await db.payment_transactions.update_one({"session_id": order_id}, {"$set": {"payment_status": "paid", "status": "completed", "updated_at": now_iso()}})
        await db.orders.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": txn.get("user_id"),
            "user_email": txn.get("user_email"),
            "amount": txn.get("amount"),
            "currency": "usd",
            "items": txn.get("items", []),
            "payment_method": "paypal",
            "paypal_order_id": order_id,
            "status": "paid",
            "created_at": now_iso(),
        })
        if txn.get("user_email"):
            await send_email(txn["user_email"], "Your JJBSTYLISH order is confirmed", f"<p>Thank you for your purchase of ${txn['amount']:.2f}.</p><p>— JJBSTYLISH Concierge</p>")
    return {"status": data.get("status")}


@api.get("/config/public")
async def public_config():
    cid, csec, _mode, _base = await _paypal_creds()
    return {"paypal_client_id": cid, "paypal_enabled": bool(cid and csec)}


# --------------------------- Social posting ---------------------------
async def _get_social():
    s = await db.settings.find_one({"_id": "social"})
    return s or {}


async def _post_to_facebook(creds, caption, image_url, link):
    page_id = creds.get("fb_page_id"); tok = creds.get("fb_page_token")
    if not (page_id and tok):
        return {"ok": False, "skipped": "missing fb_page_id/fb_page_token"}
    try:
        async with httpx.AsyncClient(timeout=25) as cli:
            r = await cli.post(f"https://graph.facebook.com/v20.0/{page_id}/photos",
                data={"url": image_url, "caption": f"{caption}\n{link}", "access_token": tok})
            return {"ok": r.status_code < 300, "resp": r.json() if r.headers.get("content-type","" ).startswith("application/json") else r.text}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def _post_to_instagram(creds, caption, image_url, link):
    ig_id = creds.get("ig_user_id"); tok = creds.get("ig_token") or creds.get("fb_page_token")
    if not (ig_id and tok):
        return {"ok": False, "skipped": "missing ig_user_id/ig_token"}
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            create = await cli.post(f"https://graph.facebook.com/v20.0/{ig_id}/media",
                data={"image_url": image_url, "caption": f"{caption}\n{link}", "access_token": tok})
            if create.status_code >= 300:
                return {"ok": False, "step": "create", "resp": create.text}
            cid = create.json().get("id")
            pub = await cli.post(f"https://graph.facebook.com/v20.0/{ig_id}/media_publish",
                data={"creation_id": cid, "access_token": tok})
            return {"ok": pub.status_code < 300, "resp": pub.text}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def _post_to_whatsapp(creds, caption, image_url, link):
    phone_id = creds.get("wa_phone_id"); tok = creds.get("wa_token"); recipients = creds.get("wa_recipients", [])
    if not (phone_id and tok and recipients):
        return {"ok": False, "skipped": "missing wa_phone_id/wa_token/wa_recipients"}
    results = []
    try:
        async with httpx.AsyncClient(timeout=20) as cli:
            for to in recipients:
                r = await cli.post(f"https://graph.facebook.com/v20.0/{phone_id}/messages",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={"messaging_product": "whatsapp", "to": to, "type": "image",
                          "image": {"link": image_url, "caption": f"{caption}\n{link}"}})
                results.append({"to": to, "ok": r.status_code < 300})
        return {"ok": all(x["ok"] for x in results), "results": results}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def _post_to_tiktok(creds, caption, image_url, link):
    tok = creds.get("tt_token")
    if not tok:
        return {"ok": False, "skipped": "missing tt_token"}
    # TikTok PHOTO post via Content Posting API (sandbox or live)
    try:
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post("https://open.tiktokapis.com/v2/post/publish/content/init/",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json={"post_info": {"title": caption, "description": f"{caption}\n{link}", "privacy_level": "SELF_ONLY"},
                      "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0, "photo_images": [image_url]},
                      "post_mode": "DIRECT_POST", "media_type": "PHOTO"})
            return {"ok": r.status_code < 300, "resp": r.text}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def share_to_socials(product: dict, base_url: str):
    creds = await _get_social()
    if not creds.get("enabled", True):
        return {"skipped": "disabled"}
    image = (product.get("images") or [None])[0]
    if not image:
        return {"skipped": "no image"}
    if image.startswith("/"):
        image = f"{base_url.rstrip('/')}{image}"
    caption = f"NEW: {product['designer']} {product['title']} — ${int(product['price']):,}\nShop now:"
    link = f"{base_url.rstrip('/')}/product/{product['id']}"
    fb = await _post_to_facebook(creds, caption, image, link)
    ig = await _post_to_instagram(creds, caption, image, link)
    wa = await _post_to_whatsapp(creds, caption, image, link)
    tt = await _post_to_tiktok(creds, caption, image, link)
    log = {"id": str(uuid.uuid4()), "product_id": product["id"], "facebook": fb, "instagram": ig, "whatsapp": wa, "tiktok": tt, "created_at": now_iso()}
    await db.social_posts.insert_one(log)
    log.pop("_id", None)
    return log


@api.get("/admin/social/settings")
async def admin_get_social(_=Depends(require_admin)):
    s = await _get_social()
    s.pop("_id", None)
    return s


class SocialSettingsIn(BaseModel):
    handles: Optional[Dict[str, str]] = None  # public footer links (ig, fb, tt, wa)
    fb_page_id: Optional[str] = None
    fb_page_token: Optional[str] = None
    ig_user_id: Optional[str] = None
    ig_token: Optional[str] = None
    wa_phone_id: Optional[str] = None
    wa_token: Optional[str] = None
    wa_recipients: Optional[List[str]] = None
    tt_token: Optional[str] = None
    enabled: Optional[bool] = True


@api.put("/admin/social/settings")
async def admin_set_social(data: SocialSettingsIn, _=Depends(require_admin)):
    payload = {k: v for k, v in data.model_dump().items() if v is not None}
    payload["updated_at"] = now_iso()
    await db.settings.update_one({"_id": "social"}, {"$set": payload}, upsert=True)
    return {"ok": True}


@api.get("/social/handles")
async def public_social_handles():
    s = await _get_social()
    return s.get("handles", {})


# --------------------------- Site Settings (branding, payments, policies) ---------------------------
async def _get_site_settings():
    s = await db.settings.find_one({"_id": "site"}) or {}
    s.pop("_id", None)
    return s


class SiteSettingsIn(BaseModel):
    # branding
    site_name: Optional[str] = None
    logo_url: Optional[str] = None
    accent_color: Optional[str] = None
    footer_tagline: Optional[str] = None
    # policies / contact
    free_shipping_threshold: Optional[float] = None
    return_window_days: Optional[int] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    contact_hours: Optional[str] = None
    # payments (encrypted-at-rest by MongoDB; treated as write-only from client)
    stripe_secret_key: Optional[str] = None
    paypal_client_id: Optional[str] = None
    paypal_client_secret: Optional[str] = None
    paypal_mode: Optional[str] = None  # sandbox|live
    resend_api_key: Optional[str] = None
    from_email: Optional[str] = None
    # P2P transfer handles (customer-facing manual payment)
    zelle_handle: Optional[str] = None
    zelle_label: Optional[str] = None
    venmo_handle: Optional[str] = None
    venmo_label: Optional[str] = None
    cashapp_handle: Optional[str] = None
    cashapp_label: Optional[str] = None
    # Optional: crypto/wire additions
    bank_wire_details: Optional[str] = None


def _mask(v: Optional[str]) -> Optional[str]:
    if not v:
        return v
    return f"{'*' * max(0, len(v) - 4)}{v[-4:]}"


@api.get("/admin/settings")
async def admin_get_settings(_=Depends(require_admin)):
    s = await _get_site_settings()
    # mask secret fields so they don't leak back
    for k in ("stripe_secret_key", "paypal_client_secret", "resend_api_key"):
        if s.get(k):
            s[k + "_set"] = True
            s[k] = _mask(s.get(k))
    return s


@api.put("/admin/settings")
async def admin_put_settings(data: SiteSettingsIn, _=Depends(require_admin)):
    payload = {k: v for k, v in data.model_dump().items() if v is not None and v != ""}
    # Ignore masked round-trips (frontend sends '****abcd' if user didn't change it)
    for k in ("stripe_secret_key", "paypal_client_secret", "resend_api_key"):
        if k in payload and str(payload[k]).startswith("****"):
            payload.pop(k)
    payload["updated_at"] = now_iso()
    await db.settings.update_one({"_id": "site"}, {"$set": payload}, upsert=True)
    # Live-apply payment/email keys to running process (so restart isn't required for user-pasted keys)
    global PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET, PAYPAL_MODE, PAYPAL_BASE, RESEND_API_KEY, FROM_EMAIL, STRIPE_API_KEY
    if payload.get("paypal_client_id") is not None:
        PAYPAL_CLIENT_ID = payload["paypal_client_id"]
    if payload.get("paypal_client_secret") is not None:
        PAYPAL_CLIENT_SECRET = payload["paypal_client_secret"]
    if payload.get("paypal_mode"):
        PAYPAL_MODE = payload["paypal_mode"]
        PAYPAL_BASE = "https://api-m.sandbox.paypal.com" if PAYPAL_MODE == "sandbox" else "https://api-m.paypal.com"
    if payload.get("resend_api_key") is not None:
        RESEND_API_KEY = payload["resend_api_key"]
    if payload.get("from_email"):
        FROM_EMAIL = payload["from_email"]
    if payload.get("stripe_secret_key") is not None:
        STRIPE_API_KEY = payload["stripe_secret_key"]
    return {"ok": True}


@api.get("/site/settings")
async def public_site_settings():
    s = await _get_site_settings()
    # only expose public-safe fields
    return {
        "site_name": s.get("site_name") or "JJBSTYLISH",
        "logo_url": s.get("logo_url"),
        "accent_color": s.get("accent_color"),
        "footer_tagline": s.get("footer_tagline"),
        "free_shipping_threshold": s.get("free_shipping_threshold"),
        "return_window_days": s.get("return_window_days"),
        "contact_email": s.get("contact_email"),
        "contact_phone": s.get("contact_phone"),
        "contact_hours": s.get("contact_hours"),
    }


@api.post("/admin/settings/test/{provider}")
async def admin_test_provider(provider: str, _=Depends(require_admin)):
    if provider == "paypal":
        try:
            await _paypal_token()
            return {"ok": True, "message": "PayPal credentials valid"}
        except HTTPException as e:
            return {"ok": False, "message": e.detail}
        except Exception as e:
            return {"ok": False, "message": str(e)}
    if provider == "resend":
        ok = await send_email(FROM_EMAIL, "JJBSTYLISH — Resend connection test", "<p>If you can read this, Resend is working.</p>")
        return {"ok": ok, "message": "Test email dispatched to sender address" if ok else "Failed — check RESEND_API_KEY"}
    if provider == "stripe":
        # A soft check — creating a $1 session against real API costs nothing pre-payment.
        try:
            stripe = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url="https://example.com/webhook")
            req = CheckoutSessionRequest(amount=1.0, currency="usd", success_url="https://example.com/s", cancel_url="https://example.com/c", metadata={"test": "1"})
            s = await stripe.create_checkout_session(req)
            return {"ok": bool(s.session_id), "message": "Stripe key accepted"}
        except Exception as e:
            return {"ok": False, "message": str(e)[:200]}
    raise HTTPException(400, "Unknown provider")


@api.get("/admin/social/log")
async def admin_social_log(_=Depends(require_admin)):
    return await db.social_posts.find({}, {"_id": 0}).sort([("created_at", -1)]).limit(50).to_list(50)


@api.post("/admin/products/{pid}/share")
async def admin_reshare_product(pid: str, request: Request, _=Depends(require_admin)):
    p = await db.products.find_one({"id": pid}, {"_id": 0})
    if not p:
        raise HTTPException(404, "Not found")
    base = os.environ.get("PUBLIC_SITE_URL") or str(request.base_url).rstrip("/").replace("/api","")
    return await share_to_socials(p, base)






# --------------------------- Auth routes ---------------------------
@api.post("/auth/register")
async def register(data: RegisterIn):
    existing = await db.users.find_one({"email": data.email})
    if existing:
        raise HTTPException(400, "Email already registered")
    uid = str(uuid.uuid4())
    doc = {
        "id": uid,
        "email": data.email,
        "name": data.name,
        "password": hash_password(data.password),
        "role": "user",
        "created_at": now_iso(),
    }
    await db.users.insert_one(doc)
    token = create_token(uid, data.email)
    return {"token": token, "user": {"id": uid, "email": data.email, "name": data.name, "role": "user"}}


@api.post("/auth/login")
async def login(data: LoginIn):
    user = await db.users.find_one({"email": data.email})
    if not user or not verify_password(data.password, user["password"]):
        raise HTTPException(401, "Invalid credentials")
    token = create_token(user["id"], user["email"])
    return {
        "token": token,
        "user": {"id": user["id"], "email": user["email"], "name": user["name"], "role": user.get("role", "user")},
    }


@api.get("/auth/me")
async def me(user=Depends(require_user)):
    return user


# --------------------------- Products ---------------------------
@api.get("/products")
async def list_products(
    category: Optional[str] = None,
    designer: Optional[str] = None,
    condition: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    q: Optional[str] = None,
    sort: str = "newest",
    limit: int = 60,
    skip: int = 0,
):
    # Public storefront only shows items that are actively in_stock (sold-out
    # and draft/recovered items with in_stock=false are hidden). Missing field
    # is treated as True for backward compatibility with legacy seed data.
    query: Dict[str, Any] = {"$or": [{"in_stock": True}, {"in_stock": {"$exists": False}}]}
    if category:
        query["category"] = category
    if designer:
        query["designer"] = designer
    if condition:
        query["condition"] = condition
    if min_price is not None or max_price is not None:
        rng: Dict[str, Any] = {}
        if min_price is not None:
            rng["$gte"] = min_price
        if max_price is not None:
            rng["$lte"] = max_price
        query["price"] = rng
    if q:
        query["$and"] = [{"$or": [
            {"title": {"$regex": q, "$options": "i"}},
            {"designer": {"$regex": q, "$options": "i"}},
            {"description": {"$regex": q, "$options": "i"}},
        ]}]

    sort_map = {
        "newest": [("created_at", -1)],
        "price_asc": [("price", 1)],
        "price_desc": [("price", -1)],
    }
    cursor = db.products.find(query, {"_id": 0}).sort(sort_map.get(sort, sort_map["newest"])).skip(skip).limit(limit)
    items = await cursor.to_list(limit)
    total = await db.products.count_documents(query)
    return {"items": items, "total": total}


@api.get("/products/featured")
async def featured():
    items = await db.products.find(
        {"$or": [{"in_stock": True}, {"in_stock": {"$exists": False}}]},
        {"_id": 0},
    ).sort([("created_at", -1)]).limit(8).to_list(8)
    return items


@api.get("/products/{pid}")
async def get_product(pid: str):
    p = await db.products.find_one({"id": pid}, {"_id": 0})
    if not p:
        raise HTTPException(404, "Not found")
    similar = await db.products.find(
        {"category": p["category"], "id": {"$ne": pid}}, {"_id": 0}
    ).limit(4).to_list(4)
    return {"product": p, "similar": similar}


@api.get("/designers")
async def designers():
    pipeline = [
        {"$group": {"_id": "$designer", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]
    rows = await db.products.aggregate(pipeline).to_list(200)
    return [{"name": r["_id"], "count": r["count"]} for r in rows if r["_id"]]


@api.get("/categories")
async def categories():
    pipeline = [
        {"$group": {"_id": "$category", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]
    rows = await db.products.aggregate(pipeline).to_list(50)
    return [{"name": r["_id"], "count": r["count"]} for r in rows if r["_id"]]


# --------------------------- Consignment ---------------------------
@api.post("/consignments")
async def submit_consignment(data: ConsignmentIn, user=Depends(get_current_user)):
    cid = str(uuid.uuid4())
    doc = data.model_dump()
    doc.update(
        {
            "id": cid,
            "status": "submitted",
            "user_id": user["id"] if user else None,
            "created_at": now_iso(),
        }
    )
    await db.consignments.insert_one(doc)
    doc.pop("_id", None)
    await send_email(data.email, "We received your consignment submission", f"<p>Hi {data.name},</p><p>Thank you for submitting your <strong>{data.designer}</strong> {data.category}. Our specialists will reach out within 48 hours.</p><p>— JJBSTYLISH Concierge</p>")
    return doc


@api.get("/consignments/mine")
async def my_consignments(user=Depends(require_user)):
    rows = await db.consignments.find({"user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(100)
    return rows


# --------------------------- Wishlist ---------------------------
@api.post("/wishlist/{pid}")
async def add_wishlist(pid: str, user=Depends(require_user)):
    await db.users.update_one({"id": user["id"]}, {"$addToSet": {"wishlist": pid}})
    return {"ok": True}


@api.delete("/wishlist/{pid}")
async def remove_wishlist(pid: str, user=Depends(require_user)):
    await db.users.update_one({"id": user["id"]}, {"$pull": {"wishlist": pid}})
    return {"ok": True}


@api.get("/wishlist")
async def get_wishlist(user=Depends(require_user)):
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0, "wishlist": 1})
    ids = (u or {}).get("wishlist", []) or []
    if not ids:
        return []
    rows = await db.products.find({"id": {"$in": ids}}, {"_id": 0}).to_list(200)
    return rows


# --------------------------- Orders / Stripe ---------------------------
async def _compute_order(items: List[CartItem]) -> Dict[str, Any]:
    ids = [i.product_id for i in items]
    products = await db.products.find({"id": {"$in": ids}}, {"_id": 0}).to_list(200)
    pmap = {p["id"]: p for p in products}
    total = 0.0
    line_items = []
    for ci in items:
        p = pmap.get(ci.product_id)
        if not p:
            raise HTTPException(400, f"Product {ci.product_id} not available")
        line_total = float(p["price"]) * ci.quantity
        total += line_total
        line_items.append(
            {
                "product_id": p["id"],
                "title": p["title"],
                "designer": p["designer"],
                "price": float(p["price"]),
                "quantity": ci.quantity,
                "image": (p.get("images") or [None])[0],
            }
        )
    return {"total": round(total, 2), "items": line_items}


@api.post("/checkout/stripe")
async def checkout_stripe(data: CheckoutIn, request: Request, user=Depends(get_current_user)):
    order = await _compute_order(data.items)
    if order["total"] <= 0:
        raise HTTPException(400, "Invalid order")
    host = data.origin_url.rstrip("/")
    success_url = f"{host}/checkout/return?session_id={{CHECKOUT_SESSION_ID}}"
    cancel_url = f"{host}/cart"

    stripe = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url=f"{str(request.base_url).rstrip('/')}/api/webhook/stripe")
    metadata = {
        "user_id": user["id"] if user else "guest",
        "user_email": user["email"] if user else "guest",
    }
    req = CheckoutSessionRequest(
        amount=float(order["total"]),
        currency="usd",
        success_url=success_url,
        cancel_url=cancel_url,
        metadata=metadata,
    )
    session: CheckoutSessionResponse = await stripe.create_checkout_session(req)

    txn_id = str(uuid.uuid4())
    await db.payment_transactions.insert_one(
        {
            "id": txn_id,
            "session_id": session.session_id,
            "user_id": user["id"] if user else None,
            "user_email": user["email"] if user else None,
            "amount": order["total"],
            "currency": "usd",
            "metadata": metadata,
            "items": order["items"],
            "payment_status": "initiated",
            "status": "open",
            "gateway": "stripe",
            "created_at": now_iso(),
        }
    )
    return {"url": session.url, "session_id": session.session_id}


@api.get("/checkout/status/{session_id}")
async def checkout_status(session_id: str, request: Request):
    stripe = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url=f"{str(request.base_url).rstrip('/')}/api/webhook/stripe")
    s: CheckoutStatusResponse = await stripe.get_checkout_status(session_id)

    txn = await db.payment_transactions.find_one({"session_id": session_id}, {"_id": 0})
    if not txn:
        raise HTTPException(404, "Transaction not found")

    # Only update if not already processed (idempotent)
    if txn.get("payment_status") != "paid" and s.payment_status == "paid":
        await db.payment_transactions.update_one(
            {"session_id": session_id},
            {"$set": {"payment_status": s.payment_status, "status": s.status, "updated_at": now_iso()}},
        )
        # create order record
        order_id = str(uuid.uuid4())
        await db.orders.insert_one(
            {
                "id": order_id,
                "user_id": txn.get("user_id"),
                "user_email": txn.get("user_email"),
                "amount": txn.get("amount"),
                "currency": txn.get("currency", "usd"),
                "items": txn.get("items", []),
                "payment_method": "stripe",
                "session_id": session_id,
                "status": "paid",
                "created_at": now_iso(),
            }
        )
        if txn.get("user_email"):
            await send_email(txn["user_email"], "Your JJBSTYLISH order is confirmed", f"<p>Thank you for your purchase of ${txn['amount']:.2f}.</p><p>We will email shipment details shortly.</p><p>— JJBSTYLISH Concierge</p>")
    else:
        await db.payment_transactions.update_one(
            {"session_id": session_id},
            {"$set": {"payment_status": s.payment_status, "status": s.status, "updated_at": now_iso()}},
        )

    return {
        "status": s.status,
        "payment_status": s.payment_status,
        "amount_total": s.amount_total,
        "currency": s.currency,
    }


@api.post("/webhook/stripe")
async def stripe_webhook(request: Request):
    body = await request.body()
    sig = request.headers.get("Stripe-Signature", "")
    stripe = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url=f"{str(request.base_url).rstrip('/')}/api/webhook/stripe")
    try:
        evt = await stripe.handle_webhook(body, sig)
        if evt.session_id:
            await db.payment_transactions.update_one(
                {"session_id": evt.session_id},
                {"$set": {"payment_status": evt.payment_status, "webhook_event": evt.event_type, "updated_at": now_iso()}},
            )
        return {"received": True}
    except Exception as e:
        logging.exception("stripe webhook failed")
        raise HTTPException(400, str(e))


# --------------------------- PayPal (manual capture flow) ---------------------------
@api.post("/checkout/paypal/capture")
async def paypal_capture(data: PaypalCaptureIn, user=Depends(get_current_user)):
    order = await _compute_order(data.items)
    if abs(order["total"] - data.amount) > 0.5:
        raise HTTPException(400, "Amount mismatch")
    order_id = str(uuid.uuid4())
    await db.orders.insert_one(
        {
            "id": order_id,
            "user_id": user["id"] if user else None,
            "user_email": user["email"] if user else None,
            "amount": order["total"],
            "currency": "usd",
            "items": order["items"],
            "payment_method": "paypal",
            "paypal_order_id": data.order_id,
            "status": "paid",
            "created_at": now_iso(),
        }
    )
    return {"order_id": order_id, "status": "paid"}


# --------------------------- Manual Payments (Zelle/Venmo/CashApp) ---------------------------
class ManualOrderIn(BaseModel):
    items: List[CartItem]
    method: str  # zelle | venmo | cashapp
    contact_email: EmailStr
    contact_name: str
    note: Optional[str] = None


@api.post("/checkout/manual")
async def manual_order(data: ManualOrderIn, user=Depends(get_current_user)):
    order = await _compute_order(data.items)
    order_id = str(uuid.uuid4())
    await db.orders.insert_one(
        {
            "id": order_id,
            "user_id": user["id"] if user else None,
            "user_email": data.contact_email,
            "contact_name": data.contact_name,
            "amount": order["total"],
            "currency": "usd",
            "items": order["items"],
            "payment_method": data.method,
            "note": data.note,
            "status": "pending_manual_payment",
            "created_at": now_iso(),
        }
    )
    instructions_defaults = {
        "zelle": {"handle": "payments@jjbstylish.com", "label": "Zelle to payments@jjbstylish.com"},
        "venmo": {"handle": "@jjbstylish", "label": "Venmo @jjbstylish"},
        "cashapp": {"handle": "$jjbstylish", "label": "CashApp $jjbstylish"},
    }
    site = await _get_site_settings()
    override = {
        "zelle": {"handle": site.get("zelle_handle"), "label": site.get("zelle_label")},
        "venmo": {"handle": site.get("venmo_handle"), "label": site.get("venmo_label")},
        "cashapp": {"handle": site.get("cashapp_handle"), "label": site.get("cashapp_label")},
    }
    chosen = override.get(data.method) or {}
    fallback = instructions_defaults.get(data.method, {})
    instructions = {
        "handle": chosen.get("handle") or fallback.get("handle"),
        "label": chosen.get("label") or (f"{data.method.title()} to {chosen.get('handle')}" if chosen.get("handle") else fallback.get("label")),
    }
    if site.get("bank_wire_details"):
        instructions["bank_wire_details"] = site["bank_wire_details"]
    return {
        "order_id": order_id,
        "amount": order["total"],
        "reference": order_id[:8].upper(),
        "instructions": instructions,
        "status": "pending_manual_payment",
    }


@api.get("/orders/mine")
async def my_orders(user=Depends(require_user)):
    rows = await db.orders.find({"user_id": user["id"]}, {"_id": 0}).sort([("created_at", -1)]).to_list(100)
    return rows


# --------------------------- Health ---------------------------
@api.get("/")
async def root():
    return {"service": "JJBSTYLISH API", "version": "1.0"}


# --------------------------- Setup ---------------------------
app.include_router(api)
app.mount("/api/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


@app.on_event("startup")
async def seed_on_start():
    # Seed admin user
    existing_admin = await db.users.find_one({"email": ADMIN_EMAIL})
    if not existing_admin:
        await db.users.insert_one({
            "id": str(uuid.uuid4()),
            "email": ADMIN_EMAIL,
            "name": "JJBSTYLISH Admin",
            "password": hash_password(ADMIN_PASSWORD),
            "role": "admin",
            "created_at": now_iso(),
        })
        logger.info(f"Seeded admin: {ADMIN_EMAIL}")

    count = await db.products.count_documents({})
    if count > 0:
        return
    from seed_data import SEED_PRODUCTS

    docs = []
    for p in SEED_PRODUCTS:
        d = dict(p)
        d["id"] = str(uuid.uuid4())
        d["created_at"] = now_iso()
        d["authenticated"] = True
        d["in_stock"] = True
        d["currency"] = "USD"
        docs.append(d)
    if docs:
        await db.products.insert_many(docs)
        logger.info(f"Seeded {len(docs)} products")


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
