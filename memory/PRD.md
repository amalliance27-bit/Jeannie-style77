# LUXE Consign — PRD

## Original Problem Statement
Generate a comprehensive e-commerce website for a luxury consignment model, inspired by realreal.com, with multi-language support (8 languages: EN, FR, ES, Haitian Creole, RU, ZH, IT, HY) and diverse payment options (Stripe, PayPal, CashApp, Venmo, Zelle).

## Architecture
- **Backend**: FastAPI + MongoDB (Motor) + emergentintegrations Stripe checkout + PyJWT/bcrypt auth
- **Frontend**: React + React Router + Tailwind + shadcn/ui + sonner + axios
- **Design**: Editorial luxury (light theme, Playfair Display + Outfit, camel accent #8C7355, glassmorphism header)

## User Personas
1. **Buyer** — Browses authenticated luxury, filters by designer/category/condition, checks out via Stripe/PayPal/manual transfer.
2. **Consignor (Seller)** — Submits items through multi-step intake form, tracks consignment status.
3. **Guest** — Browses freely; account required only for wishlist, order history, consignment tracking.

## Core Requirements (static)
- Multi-language UI (8 langs, persistent in localStorage)
- JWT email/password auth
- Product catalog with rich filtering (category, designer, condition, price, search)
- Multi-image product pages with condition reports, measurements, authentication badge
- Cart + checkout (Stripe Checkout, PayPal placeholder, Manual P2P: Zelle/Venmo/CashApp with reference codes)
- Consignment intake (3-step stepper)
- Account dashboard (orders, wishlist, consignments)
- Designer index (A–Z grouped), editorial pages, about/FAQ

## What's Implemented
### Phase 1 (24 Jun 2026)
- ✅ 20 seeded luxury products
- ✅ Auth (register/login/me) JWT + bcrypt
- ✅ Products API + Wishlist + Consignment + Cart + Stripe + Manual P2P
- ✅ 8-language UI dictionary, editorial luxury design
- ✅ All buyer pages + Sell intake + Account dashboard

### Phase 5 (25 Jul 2026) — Low-memory production optimization
- ✅ **Removed all AI image-processing code and dependencies** (rembg, onnxruntime, u2net.onnx, mediapipe, opencv variants, Nano Banana try-on)
- ✅ **Simplified `/api/uploads`** to a Pillow-only resize (1600px longest edge) + WebP compress (quality 82) + 600x600 thumbnail pipeline. No background removal, no AI. **~14× faster** (357ms vs 5000ms).
- ✅ **Simplified `/api/admin/products/{pid}/reprocess`** to Pillow-only reprocess (no rembg)
- ✅ **Deleted** `/root/.u2net/u2net.onnx` model file (168 MB)
- ✅ **Removed from `requirements.txt`**: `rembg`, `onnxruntime`, `mediapipe`, `opencv-contrib-python`, `opencv-python-headless`
- ✅ **Uninstalled orphaned transitive deps**: `jax`, `jaxlib`, `flatbuffers`, `absl-py`, `sounddevice`, `imageio`, `scikit-image`, `tifffile`, `pymatting`, `pooch`
- ✅ **Frontend cleanup** (`Admin.jsx`): removed AI Studio button, try-on preview modal, `handleFile` (270+ lines), `toggleSel`, `commitPreview`, `genLoading` state, AI-related toast branching
- ✅ **Kept**: Pillow (light image resize), emergentintegrations (still used for translation + Stripe), all core storefront/cart/checkout/consignments/admin functionality

**Memory savings estimate:**
- Disk: venv 1.6 GB → 972 MB (**-628 MB**) + deleted u2net.onnx (**-168 MB**) = **~800 MB freed**
- Runtime RAM: previously loaded ~1.1 GB (u2net UNet model 500-700 MB + mediapipe pose 100-200 MB + opencv+onnxruntime ~200 MB); now **~350-400 MB** total for 2 uvicorn workers with FastAPI + Motor + Pillow only. **~700 MB RAM saved.**
- Docker image will shrink similarly on next build.

### Phase 4 (22–24 Jul 2026) — Data-loss Hardening + Try-on UX Fix + Recovery Tool + Nano Banana consolidation
- ✅ **Import safety** (`/api/admin/import/products`): surfaces per-doc `validation_errors` + `insert_errors`, returns HTTP 400 on mismatch, and with `replace: True` **pre-validates all rows and refuses to wipe** if any is invalid. Contract tests added.
- ✅ **AI Try-On UX fix** (`Admin.jsx`): studio "no model" shot no longer pre-selected; first ON MODEL variant is default. Added colored badges (`ON MODEL` green / `NO MODEL` amber) on every variant. Warning banner when zero on-model shots generated.
- ✅ **Orphan-uploads recovery tool** (`POST /api/admin/recover/orphan-uploads`): scans `/uploads/` for image files unlinked to any product, groups by base UUID (needs a `main` upload), creates DRAFT products (`in_stock: false`, hidden from storefront) with placeholder title so admin can edit + publish. UI button added in `AdminSettings.jsx`.
- ✅ **Public product endpoints filter** (`GET /api/products` + `/featured`): only return `in_stock: true` items → drafts + sold-outs hidden from storefront. Admin endpoints still see everything.
- ✅ **Admin sees all products**: added `GET /api/admin/products` (bypasses `in_stock` filter). `Admin.jsx` product list uses it.
- ✅ **Async job try-on** (`POST /admin/images/tryons/start` + `GET /admin/images/tryons/status/{job_id}`): bypasses the ~60s Kubernetes ingress cutoff by returning a job_id immediately and having the frontend poll for results.
- ✅ **Nano Banana as sole try-on engine** (24 Jul 2026): user chose Nano Banana over free alternatives (Pollinations text-to-image was inaccurate; Pollinations kontext moved paid; HF Space IDM-VTON's GPU is unreliable). `_generate_tryons` now calls only `gemini-3.1-flash-image-preview` via `emergentintegrations`. **Requires user to top up Emergent LLM key balance** (was exhausted at $21.66 / $21.50 cap).
- ✅ **Recovered 43 draft products** from orphan uploads in the preview DB.

### Phase 2 (24 Jun 2026)
- ✅ **Admin Console** at `/admin` (login `admin@luxe.com` / `admin123`): dashboard stats, products CRUD with image upload, consignment approval workflow (submitted → approved/rejected/listed/paid_out), orders view
- ✅ **PayPal Smart Buttons** wired via @paypal/react-paypal-js + httpx server-side capture. **Drop-in ready**: paste `PAYPAL_CLIENT_ID` + `PAYPAL_CLIENT_SECRET` in `backend/.env`, restart, done. Until then shows clean "Not Yet Configured" placeholder.
- ✅ **Resend transactional emails** wired (order confirmation + consignment received + consignment status updates). Paste `RESEND_API_KEY` in `backend/.env` to activate.
- ✅ **Object storage** via `/api/uploads` + `/uploads` static mount — used by Sell intake photo grid AND Admin product images.
- ✅ **Wishlist heart** toggle on every ProductCard.
- ✅ **On-the-fly Claude translation** for product titles + descriptions via `/api/translate`, cached in MongoDB `translations` collection + in-memory.

## Test Credentials
- Admin: `admin@luxe.com` / `admin123`
- Buyer: `demo@luxe.com` / `password123`

## Mocked / Pending Activation
- **PayPal**: keys blank → endpoint returns 503, UI shows placeholder. Paste keys to activate.
- **Resend**: key blank → emails logged to stdout instead of sent. Paste key to activate.

## Backlog (P0 → P2)
- **P1** Admin panel for product CRUD + consignment approval workflow
- **P1** Real PayPal Smart Buttons integration
- **P1** Translation of dynamic product titles/descriptions (currently EN only; UI chrome is fully localized)
- **P2** Wishlist toggle on product cards (currently detail page only)
- **P2** Email transactional notifications (order confirmation, consignment update)
- **P2** Advanced filters: size, color, material multi-select
- **P2** Editorial CMS / blog posts as DB-driven
- **P2** Real-time live chat widget
- **P2** Image upload for consignment intake (object storage)

## Next Tasks
1. Implement real PayPal Smart Buttons
2. Build minimal admin panel (product CRUD + consignment approve/reject)
3. Add Resend/SendGrid order confirmation emails

## Test Credentials
See `/app/memory/test_credentials.md` — demo@luxe.com / password123
