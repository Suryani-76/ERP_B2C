"""FastAPI Router for B2C Customer App Persona (/api/b2c)."""

from datetime import date, datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from b2c.schemas import (
    AddressCreate,
    B2CCheckoutRequest,
    CartItemUpdate,
    OTPRequest,
    OTPVerifyRequest,
    ReturnClaimCreate,
    SubscriptionCreate,
    SubscriptionPauseSkip,
    SubscriptionPreviewRequest,
    WalletTopupRequest,
)
from b2c.service import (
    build_subscription_preview,
    checkout_b2c_cart,
    get_or_create_cart,
    run_subscription_scheduler,
)
from db.database import get_db
from db.models import (
    Address,
    CartItem,
    CustomerProfile,
    Order,
    Product,
    ReturnClaim,
    Subscription,
    SubscriptionItem,
    User,
    WalletTransaction,
)
from domain.rules import compute_earliest_delivery_date
from shared.config import settings
from shared.security import create_access_token, generate_otp, record_audit, require_role
from shared.services import (
    apply_wallet_transaction,
    get_idempotent_response,
    get_variant_or_404,
    record_outbox_event,
    save_idempotent_response,
    validate_serviceability,
)

router = APIRouter(prefix="/api/b2c", tags=["B2C Customer App"])


@router.post("/auth/request-otp")
def request_otp(payload: OTPRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.mobile == payload.mobile).first()
    if not user:
        user = User(mobile=payload.mobile, full_name=payload.full_name or "Dairy Customer", role="b2c")
        db.add(user)
        db.flush()
        db.add(CustomerProfile(user_id=user.id, wallet_balance=500.0))

    otp = "1234" if payload.mobile.startswith("900000") else generate_otp()
    user.otp_code = otp
    user.otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.OTP_EXPIRY_MINUTES)
    db.commit()
    return {"message": "OTP sent", "mobile": user.mobile, "demo_otp": otp}


@router.post("/auth/verify-otp")
def verify_otp(payload: OTPVerifyRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.mobile == payload.mobile).first()
    if not user or user.otp_code != payload.otp:
        raise HTTPException(status_code=401, detail="Invalid mobile or OTP")
    if user.otp_expires_at and user.otp_expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="OTP expired")

    user.is_verified = True
    user.otp_code = None
    token = create_access_token(user.id, user.role)
    record_audit(db, user.id, "B2C_LOGIN", "User", user.id)
    db.commit()
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user.id, "full_name": user.full_name, "role": user.role, "mobile": user.mobile},
    }


@router.get("/serviceability/{pin_code}")
def check_serviceability(pin_code: str, db: Session = Depends(get_db)):
    zone = validate_serviceability(db, pin_code)
    return {
        "pin_code": zone.pin_code,
        "zone_name": zone.zone_name,
        "city": zone.city,
        "hub_name": zone.hub_name,
        "delivery_fee": zone.delivery_fee,
        "free_delivery_threshold": zone.free_delivery_threshold,
        "available_slots": [s.strip() for s in zone.available_slots.split(",") if s.strip()],
    }


@router.get("/catalog")
def list_b2c_catalog(category: str | None = None, db: Session = Depends(get_db)):
    query = db.query(Product).filter(Product.status == "active")
    if category:
        query = query.filter(Product.category.ilike(f"%{category}%"))
    products = query.all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "brand": p.brand,
            "category": p.category,
            "fat_percent": p.fat_percent,
            "temp_requirement": p.temp_requirement,
            "shelf_life_days": p.shelf_life_days,
            "tax_rate": p.tax_rate,
            "variants": [
                {
                    "id": v.id,
                    "sku": v.sku,
                    "pack_size": v.pack_size,
                    "pack_type": v.pack_type,
                    "mrp": v.mrp,
                    "b2c_price": v.b2c_price,
                    "is_subscribable": v.is_subscribable,
                }
                for v in p.variants
                if v.status == "active"
            ],
        }
        for p in products
    ]


@router.get("/addresses")
def list_addresses(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    return db.query(Address).filter(Address.user_id == user.id).all()


@router.post("/addresses")
def add_address(payload: AddressCreate, user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    validate_serviceability(db, payload.pin_code)
    addr = Address(user_id=user.id, **payload.model_dump())
    db.add(addr)
    db.commit()
    db.refresh(addr)
    return addr


@router.get("/cart")
def view_cart(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    cart = get_or_create_cart(db, user.id)
    items = []
    subtotal = 0.0
    for ci in cart.items:
        v, p = get_variant_or_404(db, ci.variant_id)
        line_sub = round(v.b2c_price * ci.quantity, 2)
        subtotal += line_sub
        items.append(
            {
                "variant_id": v.id,
                "sku": v.sku,
                "product_name": f"{p.name} ({v.pack_size})",
                "unit_price": v.b2c_price,
                "quantity": ci.quantity,
                "line_subtotal": line_sub,
            }
        )
    return {"cart_id": cart.id, "items": items, "subtotal": round(subtotal, 2)}


@router.post("/cart/items")
def update_cart_item(
    payload: CartItemUpdate, user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)
):
    get_variant_or_404(db, payload.variant_id)
    cart = get_or_create_cart(db, user.id)
    existing = (
        db.query(CartItem)
        .filter(CartItem.cart_id == cart.id, CartItem.variant_id == payload.variant_id)
        .first()
    )
    if payload.quantity == 0:
        if existing:
            db.delete(existing)
    elif existing:
        existing.quantity = payload.quantity
    else:
        db.add(CartItem(cart_id=cart.id, variant_id=payload.variant_id, quantity=payload.quantity))
    db.commit()
    return view_cart(user=user, db=db)


@router.post("/checkout")
def b2c_checkout(
    payload: B2CCheckoutRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    scope = f"b2c_checkout:{user.id}"
    cached = get_idempotent_response(db, idempotency_key, scope)
    if cached:
        return cached

    order = checkout_b2c_cart(
        db=db,
        user=user,
        address_id=payload.address_id,
        delivery_slot=payload.delivery_slot,
        payment_method=payload.payment_method,
        coupon_code=payload.coupon_code,
    )
    resp = {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "total_amount": order.total_amount,
        "delivery_otp": order.delivery_otp,
        "payment_status": order.payment_status,
    }
    if idempotency_key:
        save_idempotent_response(db, idempotency_key, scope, resp)
        db.commit()
    return resp


@router.get("/wallet")
def get_wallet_ledger(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == user.id).first()
    balance = profile.wallet_balance if profile else 0.0
    txs = (
        db.query(WalletTransaction)
        .filter(WalletTransaction.user_id == user.id)
        .order_by(WalletTransaction.id.desc())
        .limit(30)
        .all()
    )
    return {
        "wallet_balance": round(balance, 2),
        "transactions": [
            {
                "id": t.id,
                "tx_type": t.tx_type,
                "amount": t.amount,
                "balance_after": t.balance_after,
                "reference": t.reference,
                "created_at": t.created_at.isoformat(),
            }
            for t in txs
        ],
    }


@router.post("/wallet/topup")
def topup_wallet(
    payload: WalletTopupRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    key = idempotency_key or f"topup-{user.id}-{int(datetime.now(timezone.utc).timestamp() * 1000)}"
    tx = apply_wallet_transaction(
        db,
        user_id=user.id,
        tx_type="topup",
        amount=payload.amount,
        reference=payload.reference or f"Wallet Top-up ({payload.payment_method.upper()})",
        idempotency_key=f"wallet-topup:{key}",
    )
    record_outbox_event(
        db,
        "wallet.topup",
        "WalletTransaction",
        tx.id,
        {"user_id": user.id, "amount": tx.amount, "balance_after": tx.balance_after},
    )
    record_audit(db, user.id, "WALLET_TOPUP", "WalletTransaction", tx.id, f"Amount={tx.amount}")
    db.commit()
    return {
        "transaction_id": tx.id,
        "amount": tx.amount,
        "wallet_balance": tx.balance_after,
        "reference": tx.reference,
    }


@router.post("/subscriptions/preview")
def preview_b2c_subscription(
    payload: SubscriptionPreviewRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return build_subscription_preview(db, payload)


@router.get("/orders")
def list_b2c_orders(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    orders = db.query(Order).filter(Order.user_id == user.id, Order.channel == "b2c").order_by(Order.id.desc()).all()
    return [
        {
            "id": o.id,
            "order_number": o.order_number,
            "status": o.status,
            "total_amount": o.total_amount,
            "delivery_slot": o.delivery_slot,
            "delivery_otp": o.delivery_otp,
            "requested_delivery_date": o.requested_delivery_date.isoformat(),
            "lines": [
                {"sku": l.sku, "product_name": l.product_name, "quantity": l.quantity, "line_total": l.line_total}
                for l in o.lines
            ],
        }
        for o in orders
    ]


@router.post("/subscriptions")
def create_subscription(
    payload: SubscriptionCreate, user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)
):
    addr = db.query(Address).filter(Address.id == payload.address_id, Address.user_id == user.id).first()
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")
    validate_serviceability(db, addr.pin_code, payload.delivery_slot)

    sub = Subscription(
        user_id=user.id,
        address_id=addr.id,
        frequency=payload.frequency,
        selected_days=payload.selected_days,
        delivery_slot=payload.delivery_slot,
        start_date=payload.start_date,
        end_date=payload.end_date,
        billing_method=payload.billing_method,
        status="active",
    )
    db.add(sub)
    db.flush()

    for item in payload.items:
        variant, _ = get_variant_or_404(db, item.variant_id)
        if not variant.is_subscribable:
            raise HTTPException(status_code=400, detail=f"SKU {variant.sku} is not eligible for subscriptions")
        db.add(SubscriptionItem(subscription_id=sub.id, variant_id=variant.id, quantity=item.quantity))

    record_audit(db, user.id, "SUBSCRIPTION_CREATED", "Subscription", sub.id)
    db.commit()
    db.refresh(sub)
    return {"subscription_id": sub.id, "frequency": sub.frequency, "status": sub.status}


@router.get("/subscriptions")
def list_subscriptions(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    subs = db.query(Subscription).filter(Subscription.user_id == user.id).all()
    return [
        {
            "id": s.id,
            "frequency": s.frequency,
            "delivery_slot": s.delivery_slot,
            "start_date": s.start_date.isoformat(),
            "status": s.status,
            "paused_from": s.paused_from.isoformat() if s.paused_from else None,
            "paused_to": s.paused_to.isoformat() if s.paused_to else None,
            "skipped_dates": [d for d in (s.skipped_dates or "").split(",") if d],
            "items": [{"variant_id": i.variant_id, "quantity": i.quantity} for i in s.items],
        }
        for s in subs
    ]


@router.patch("/subscriptions/{sub_id}/schedule")
def update_subscription_schedule(
    sub_id: int,
    payload: SubscriptionPauseSkip,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")

    if payload.resume:
        sub.status = "active"
        sub.paused_from = None
        sub.paused_to = None
    if payload.paused_from and payload.paused_to:
        sub.paused_from = payload.paused_from
        sub.paused_to = payload.paused_to
    if payload.skip_date:
        existing = {d for d in (sub.skipped_dates or "").split(",") if d}
        existing.add(payload.skip_date.isoformat())
        sub.skipped_dates = ",".join(sorted(existing))

    earliest_date, before_cutoff = compute_earliest_delivery_date(
        cutoff_hour_ist=settings.SUBSCRIPTION_CUTOFF_HOUR
    )
    db.commit()
    return {
        "subscription_id": sub.id,
        "status": sub.status,
        "skipped_dates": sub.skipped_dates,
        "applies_from": earliest_date.isoformat(),
        "before_cutoff_ist": before_cutoff,
    }


@router.post("/subscriptions/generate-due")
def trigger_due_subscriptions(
    target_date: date | None = None,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    run_date = target_date or date.today()
    orders = run_subscription_scheduler(db, run_date, user_id=user.id)
    return {"generated_count": len(orders), "orders": [o.order_number for o in orders]}


@router.post("/claims")
def create_claim(
    payload: ReturnClaimCreate, user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)
):
    order = db.query(Order).filter(Order.id == payload.order_id, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    claim = ReturnClaim(
        order_id=order.id,
        user_id=user.id,
        claim_type=payload.claim_type,
        description=payload.description,
        evidence_url=payload.evidence_url,
    )
    db.add(claim)
    db.commit()
    db.refresh(claim)
    return {"claim_id": claim.id, "status": claim.status}
