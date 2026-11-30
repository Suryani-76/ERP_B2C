# ERP_B2C — B2C Customer App (`b2c/`)

Repository: `https://github.com/Suryani-76/ERP_B2C`

This module implements the **B2C Household Customer** persona for ordering fresh milk and dairy products, managing recurring subscriptions, checking delivery serviceability, and tracking orders.

## Folder Contents

| File | Purpose |
| :--- | :--- |
| `schemas.py` | Pydantic request/response models for OTP auth, addresses, cart items, checkout, subscriptions, and return claims. |
| `service.py` | Core B2C business logic: cart management, server-side checkout validation, wallet deduction, FEFO batch reservation, and the **Fresh Milk Subscription Engine**. |
| `router.py` | FastAPI router mounted at `/api/b2c/*` enforcing `b2c` RBAC role checks. |
| `ui/index.html` | Tailwind CSS web portal for B2C customers. |
| `ui/app.js` | Frontend controller calling `/api/b2c/*` endpoints via `shared/api.js`. |

## Key Capabilities & Code Flow

1. **OTP Authentication (`/auth/request-otp`, `/auth/verify-otp`)**
   - Creates or fetches a `User` with `role="b2c"` and a linked `CustomerProfile` (with demo wallet balance).
   - Issues an HMAC-signed bearer token (`shared/security.py`).
2. **Location & Serviceability (`/serviceability/{pin_code}`, `/addresses`)**
   - Calls `validate_serviceability()` so customers cannot add addresses or check out in non-serviceable PIN codes.
   - Returns available cold-chain delivery slots and free-delivery thresholds.
3. **Catalog, Cart & One-Time Checkout (`/catalog`, `/cart/items`, `/checkout`)**
   - `checkout_b2c_cart()` enforces minimum order amount (`MIN_B2C_ORDER_AMOUNT`), reserves stock via `allocate_fefo_batch()` (First-Expired, First-Out), applies coupon `FRESH10` (10% off), calculates tax & delivery fee, records `Payment` + `Invoice`, and generates a 4-digit `delivery_otp`.
4. **Fresh Milk Subscription Engine (`/subscriptions`, `/subscriptions/{id}/schedule`, `/subscriptions/generate-due`)**
   - Supports `daily`, `alternate_day`, `selected_days`, and `fortnightly` schedules.
   - Supports vacation pauses (`paused_from` / `paused_to`), single-day skips (`skipped_dates`), and resume.
   - `run_subscription_scheduler()` generates orders for due dates without duplicating existing orders for the same date.
5. **Claims (`/claims`)**
   - Allows customers to report `leakage`, `damage`, `wrong_item`, `shortage`, or `expiry` issues.

## Demo Credentials
- **Mobile:** `9000000001` | **OTP:** `1234`
- **UI URL:** `/b2c/ui/index.html`
