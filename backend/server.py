from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, status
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

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALGO = os.environ.get("JWT_ALGORITHM", "HS256")
STRIPE_API_KEY = os.environ.get("STRIPE_API_KEY", "")

app = FastAPI(title="LUXE Consign API")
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
    query: Dict[str, Any] = {}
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
        query["$or"] = [
            {"title": {"$regex": q, "$options": "i"}},
            {"designer": {"$regex": q, "$options": "i"}},
            {"description": {"$regex": q, "$options": "i"}},
        ]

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
    items = await db.products.find({"_id": 0} and {}, {"_id": 0}).sort([("created_at", -1)]).limit(8).to_list(8)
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
    instructions = {
        "zelle": {"handle": "payments@luxeconsign.com", "label": "Zelle to payments@luxeconsign.com"},
        "venmo": {"handle": "@luxeconsign", "label": "Venmo @luxeconsign"},
        "cashapp": {"handle": "$luxeconsign", "label": "CashApp $luxeconsign"},
    }.get(data.method, {})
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
    return {"service": "LUXE Consign API", "version": "1.0"}


# --------------------------- Setup ---------------------------
app.include_router(api)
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
