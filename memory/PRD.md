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

## What's Implemented (24 Jun 2026)
- ✅ 20 seeded luxury products (Chanel, Hermès, Dior, LV, Gucci, Rolex, AP, Omega, Tiffany, Mikimoto, Cartier, Louboutin, Max Mara, Ray-Ban, Celine)
- ✅ Full auth (register/login/me) with JWT + bcrypt
- ✅ Products API with filters + sort + pagination
- ✅ Wishlist & consignment APIs (user-scoped)
- ✅ Stripe Checkout integration (emergentintegrations) with payment_transactions tracking + status polling page
- ✅ Manual P2P checkout creating pending orders with reference code & per-method instructions
- ✅ 8-language UI dictionary across all major pages, persistent lang switcher in header
- ✅ Editorial luxury design (Playfair + Outfit, camel accent, glassmorphism, ken-burns hovers)
- ✅ Homepage, Shop, Product, Cart, Checkout, Sell (3-step), Account (tabs), Designers (A–Z), Editorial, About+FAQ, Login, Register
- ✅ Testing agent verified: backend 100%, frontend 100%

## Mocked / Test Mode
- PayPal button shows toast only (no real PayPal SDK integration yet)
- Manual P2P (Zelle/Venmo/CashApp) creates `pending_manual_payment` orders — no real bank verification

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
