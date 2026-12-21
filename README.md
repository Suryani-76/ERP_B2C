# ERP_B2C — B2C Customer App (`b2c/`)

Repository: `https://github.com/Suryani-76/ERP_B2C`

The **B2C Household Customer** module of the **PureDairy Platform (v2.0)** for one-time dairy orders, prepaid wallet management, recurring fresh milk subscriptions, live SSE order tracking, and quality claims. Designed with strict B2C/B2B isolation (`b2c/` imports only from `domain/`, `shared/`, and `db/` — never `b2b/`).

---

## Architecture & Module Layout

```text
b2c/
├── schemas.py       # Core Pydantic v2 models (OTP, Addresses, Cart, Checkout, Wallet, Subscriptions, Claims)
├── service.py       # Core B2C logic (Cart, Checkout, Append-only Wallet, Subscription Preview & Scheduler, Outbox)
├── router.py        # Core FastAPI router mounted at /api/b2c/* with RBAC & Idempotency-Key
├── flow_schemas.py  # Extended FigJam B2C Customer Portal flow schemas
├── flow_router.py   # Complete FigJam B2C flow routes (/api/b2c/* + /api/v1/* subscription/payment aliases, reverse pickup, cancel & refund)
└── ui/
    ├── index.html   # Tailwind CSS B2C Customer Storefront & Subscription Portal
    └── app.js       # Edge catalog search, hot-path validation, wallet ledger, 30-day preview & SSE tracking
```

---

## Key Capabilities (v2.0)

1. **OTP Authentication (`/api/b2c/auth/request-otp`, `/verify-otp`)**
   - Auto-provisions `User (role="b2c")` + `CustomerProfile` and issues HMAC-signed bearer tokens (`shared/security.py`).
2. **Edge Serviceability & Searchable Catalog (`/edge/public/serviceability/{pin}`, `/edge/public/catalog`)**
   - High-throughput Edge endpoints return delivery zone, cold-chain hub, slots, **IST cut-off earliest delivery date**, and live FEFO QC-passed stock counts.
3. **Append-Only Prepaid Wallet Ledger (`/api/b2c/wallet`, `/api/b2c/wallet/topup`)**
   - Every balance change (`topup`, `debit`, `refund`) is recorded as an immutable `WalletTransaction` with unique `idempotency_key` (also supports verified Razorpay webhooks via `/edge/webhooks/razorpay`).
4. **Hot-Path Validation & Idempotent Checkout (`/edge/checkout/validate`, `/api/b2c/checkout`)**
   - Validates `serviceability → price → FEFO stock → tax → wallet/payment` on the Edge before committing.
   - Checkout accepts `Idempotency-Key`, applies `FRESH10` (10% off), enforces `MIN_B2C_ORDER_AMOUNT`, reserves FEFO batches, debits wallet via ledger, generates `Invoice` + `Payment` + 4-digit `delivery_otp`, and writes a transactional `OutboxEvent`.
5. **Fresh Milk Subscriptions & 30-Day Calendar Preview (`/api/b2c/subscriptions/preview`, `/subscriptions`)**
   - Uses framework-free `domain/rules.py` to compute IST cut-off (`22:00 IST`), preview upcoming delivery dates and estimated 30-day cost, and schedule `daily`, `alternate_day`, `selected_days`, or `fortnightly` deliveries with pause/skip/resume.
6. **Live Order Tracking via SSE (`/edge/orders/{order_id}/stream`) & Claims (`/api/b2c/claims`)**
   - Streams live order status and append-only `OrderStatusHistory` events over Server-Sent Events (`text/event-stream`), plus damage/leakage/expiry claim submission.

---

## API Endpoints Summary

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/b2c/auth/request-otp` / `verify-otp` | OTP login & auto-registration |
| `GET` | `/api/b2c/serviceability/{pin_code}` | PIN serviceability & delivery slots |
| `GET` | `/api/b2c/catalog` | Active B2C dairy catalog |
| `GET` / `POST` | `/api/b2c/addresses` | Saved delivery addresses (PIN-validated) |
| `GET` / `POST` | `/api/b2c/cart` / `/cart/items` | Persistent shopping cart |
| `POST` | `/api/b2c/checkout` | Idempotent checkout (`Idempotency-Key`, FEFO, wallet/online/COD) |
| `GET` / `POST` | `/api/b2c/wallet` / `/wallet/topup` | Append-only wallet ledger & idempotent top-up |
| `POST` | `/api/b2c/subscriptions/preview` | 30-day calendar preview & monthly cost estimate (IST cut-off) |
| `GET` / `POST` | `/api/b2c/subscriptions` | Create & list active milk subscriptions |
| `PATCH` | `/api/b2c/subscriptions/{id}/schedule` | Pause, skip date, or resume (returns IST `applies_from`) |
| `POST` | `/api/b2c/subscriptions/generate-due` | Generate due subscription orders (idempotent per date) |
| `GET` | `/api/b2c/orders` | Order history with delivery OTP |
| `POST` | `/api/b2c/claims` | Submit quality/damage/leakage/expiry return claim |

---

## Running Locally (via Core Repo)

```powershell
docker compose up --build -d
```

- **B2C Customer App UI:** `http://localhost:8001/b2c/ui/index.html`
- **Swagger / OpenAPI Docs:** `http://localhost:8001/docs`
- **Demo Credentials:** Mobile `9000000001` | OTP `1234` (**Ananya Sharma**)
