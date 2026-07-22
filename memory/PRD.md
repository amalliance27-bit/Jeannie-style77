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

### Phase 4 (22 Jul 2026)
- ✅ **Import safety hardening (`/api/admin/import/products`)**: endpoint now surfaces per-document `validation_errors` and `insert_errors` separately from legitimate `dedup_skipped`; returns HTTP 400 with structured `detail` on any failure. **NEW**: with `replace: True` + invalid input, endpoint pre-validates ALL rows and **refuses to wipe** — closes the data-loss vector that lost 50+ products earlier.
- ✅ **Contract tests** added in `/app/backend/tests/test_iter23_export_import.py`: `test_invalid_row_returns_400_with_detail`, `test_replace_refuses_to_wipe_on_invalid_input`, `test_restore_reinserts_all` (strict count match after wipe+restore cycle).
- ✅ **Preview catalog restored** from `products_backup_20260722_213916` (45-row backup) → 34 clean products in DB after removing test artifacts + one empty stub product.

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
