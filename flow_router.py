"""Complete B2C Customer Portal Flow APIs matching the FigJam end-to-end journey.

Covers:
1. Auth & Profile/Address
2. Serviceability & Catalog (categories, products, product detail)
3. Cart management (PATCH/DELETE item), Checkout summary, Payment methods/initiate/verify
4. Order placement, cancellation (with FEFO release & wallet refund), tracking, invoice
5. Warehouse processing & Delivery completion
6. Complaints, Returns (upload-proof, create), Reverse Pickup (assign, view, verify+refund, reject)
7. Subscription lifecycle (plans, slots, validate, get, pause, resume, skip, upgrade, renew, deliveries)
"""

import secrets
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from b2c.flow_schemas import (
    CartItemQtyPatch,
    CheckoutSummaryRequest,
    DeliveryCompleteRequest,
    OrderCancelRequest,
    PaymentInitiateRequest,
    PaymentVerifyRequest,
    ProfileUpdateRequest,
    ReturnAssignRequest,
    ReturnProofUploadRequest,
    ReturnRejectRequest,
    ReturnVerifyRequest,
    SubscriptionPauseRequest,
    SubscriptionRenewRequest,
    SubscriptionSkipRequest,
    SubscriptionUpgradeRequest,
    SubscriptionValidateRequest,
)
from b2c.router import add_address, list_addresses, request_otp, view_cart
from b2c.schemas import AddressCreate, B2CCheckoutRequest, OTPRequest, ReturnClaimCreate
from b2c.service import checkout_b2c_cart, get_or_create_cart
from db.database import get_db
from db.models import (
    Address,
    BatchLot,
    CartItem,
    CustomerProfile,
    Invoice,
    Order,
    Payment,
    Product,
    ProofOfDelivery,
    ReturnClaim,
    ReversePickup,
    Subscription,
    SubscriptionItem,
    User,
)
from domain.rules import (
    calculate_checkout_totals,
    calculate_line_totals,
    compute_earliest_delivery_date,
    preview_subscription_calendar,
)
from shared.config import settings
from shared.security import get_current_user, record_audit, require_role
from shared.services import (
    append_order_status,
    apply_wallet_transaction,
    generate_delivery_otp,
    get_idempotent_response,
    get_variant_or_404,
    record_outbox_event,
    release_batch_reservation,
    save_idempotent_response,
    validate_serviceability,
)

router = APIRouter(prefix="/api/b2c", tags=["B2C Customer Portal Flow"])
v1_router = APIRouter(prefix="/api/v1", tags=["B2C Subscriptions & Payments v1"])


# ---------------------------------------------------------------------------
# 1. Auth, Profile & Addresses
# ---------------------------------------------------------------------------

@router.post("/auth/send-otp")
def send_otp_alias(payload: OTPRequest, db: Session = Depends(get_db)):
    """Alias for /auth/request-otp matching the FigJam Login/Register box."""
    return request_otp(payload=payload, db=db)


@router.get("/users/profile")
def get_user_profile(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == user.id).first()
    return {
        "id": user.id,
        "full_name": user.full_name,
        "mobile": user.mobile,
        "email": user.email,
        "role": user.role,
        "is_verified": user.is_verified,
        "wallet_balance": round(profile.wallet_balance, 2) if profile else 0.0,
        "marketing_consent": profile.marketing_consent if profile else True,
        "preferred_language": profile.preferred_language if profile else "en",
    }


@router.patch("/users/profile")
def update_user_profile(
    payload: ProfileUpdateRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    if payload.full_name is not None:
        user.full_name = payload.full_name
    if payload.email is not None:
        user.email = payload.email
    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == user.id).first()
    if not profile:
        profile = CustomerProfile(user_id=user.id, wallet_balance=0.0)
        db.add(profile)
    if payload.marketing_consent is not None:
        profile.marketing_consent = payload.marketing_consent
    if payload.preferred_language is not None:
        profile.preferred_language = payload.preferred_language
    record_audit(db, user.id, "B2C_PROFILE_UPDATED", "User", user.id)
    db.commit()
    return get_user_profile(user=user, db=db)


@router.get("/users/addresses")
def get_user_addresses(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    return list_addresses(user=user, db=db)


@router.post("/users/addresses")
def create_user_address(
    payload: AddressCreate,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return add_address(payload=payload, user=user, db=db)


# ---------------------------------------------------------------------------
# 2. Serviceability & Product Catalog
# ---------------------------------------------------------------------------

@router.get("/serviceability/check")
def check_serviceability_query(pin_code: str, db: Session = Depends(get_db)):
    zone = validate_serviceability(db, pin_code)
    earliest_date, before_cutoff = compute_earliest_delivery_date(
        cutoff_hour_ist=settings.SUBSCRIPTION_CUTOFF_HOUR
    )
    return {
        "serviceable": True,
        "pin_code": zone.pin_code,
        "zone_name": zone.zone_name,
        "city": zone.city,
        "hub_name": zone.hub_name,
        "delivery_fee": zone.delivery_fee,
        "free_delivery_threshold": zone.free_delivery_threshold,
        "available_slots": [s.strip() for s in zone.available_slots.split(",") if s.strip()],
        "earliest_delivery_date": earliest_date.isoformat(),
        "before_cutoff_ist": before_cutoff,
    }


@router.get("/catalog/categories")
def list_catalog_categories(db: Session = Depends(get_db)):
    rows = db.query(Product.category).filter(Product.status == "active").distinct().all()
    return {"categories": sorted([r[0] for r in rows])}


@router.get("/catalog/products")
def list_catalog_products(
    category: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
):
    query = db.query(Product).filter(Product.status == "active")
    if category:
        query = query.filter(Product.category.ilike(f"%{category}%"))
    if q:
        query = query.filter(Product.name.ilike(f"%{q}%"))
    today = date.today()
    out = []
    for p in query.all():
        variants = []
        for v in p.variants:
            if v.status != "active":
                continue
            stock = sum(
                b.available_qty
                for b in db.query(BatchLot)
                .filter(BatchLot.variant_id == v.id, BatchLot.qc_status == "passed", BatchLot.expiry_date >= today)
                .all()
            )
            variants.append(
                {
                    "id": v.id,
                    "sku": v.sku,
                    "pack_size": v.pack_size,
                    "pack_type": v.pack_type,
                    "mrp": v.mrp,
                    "b2c_price": v.b2c_price,
                    "is_subscribable": v.is_subscribable,
                    "available_stock": stock,
                }
            )
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "brand": p.brand,
                "category": p.category,
                "fat_percent": p.fat_percent,
                "temp_requirement": p.temp_requirement,
                "shelf_life_days": p.shelf_life_days,
                "tax_rate": p.tax_rate,
                "variants": variants,
            }
        )
    return out


@router.get("/catalog/products/{product_id}")
def get_catalog_product_detail(product_id: int, db: Session = Depends(get_db)):
    p = db.query(Product).filter(Product.id == product_id, Product.status == "active").first()
    if not p:
        raise HTTPException(status_code=404, detail="Product not found")
    today = date.today()
    return {
        "id": p.id,
        "name": p.name,
        "brand": p.brand,
        "category": p.category,
        "description": p.description,
        "fat_percent": p.fat_percent,
        "temp_requirement": p.temp_requirement,
        "shelf_life_days": p.shelf_life_days,
        "ingredients": p.ingredients,
        "allergens": p.allergens,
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
                "available_stock": sum(
                    b.available_qty
                    for b in db.query(BatchLot)
                    .filter(BatchLot.variant_id == v.id, BatchLot.qc_status == "passed", BatchLot.expiry_date >= today)
                    .all()
                ),
            }
            for v in p.variants
            if v.status == "active"
        ],
    }


# ---------------------------------------------------------------------------
# 3. Cart Management, Checkout Summary & Payments
# ---------------------------------------------------------------------------

@router.patch("/cart/items/{item_id}")
def patch_cart_item(
    item_id: int,
    payload: CartItemQtyPatch,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    cart = get_or_create_cart(db, user.id)
    item = (
        db.query(CartItem)
        .filter(CartItem.cart_id == cart.id, (CartItem.id == item_id) | (CartItem.variant_id == item_id))
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Cart item not found")
    if payload.quantity == 0:
        db.delete(item)
    else:
        item.quantity = payload.quantity
    db.commit()
    return view_cart(user=user, db=db)


@router.delete("/cart/items/{item_id}")
def delete_cart_item(
    item_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    cart = get_or_create_cart(db, user.id)
    item = (
        db.query(CartItem)
        .filter(CartItem.cart_id == cart.id, (CartItem.id == item_id) | (CartItem.variant_id == item_id))
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Cart item not found")
    db.delete(item)
    db.commit()
    return view_cart(user=user, db=db)


@router.post("/checkout/summary")
def checkout_summary(
    payload: CheckoutSummaryRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    cart = get_or_create_cart(db, user.id)
    if not cart.items:
        raise HTTPException(status_code=400, detail="Cart is empty")
    addr = db.query(Address).filter(Address.id == payload.address_id, Address.user_id == user.id).first()
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")

    zone = validate_serviceability(db, addr.pin_code, payload.delivery_slot)
    today = date.today()
    subtotal = 0.0
    tax_total = 0.0
    lines = []
    for ci in cart.items:
        v, p = get_variant_or_404(db, ci.variant_id)
        batch = (
            db.query(BatchLot)
            .filter(
                BatchLot.variant_id == v.id,
                BatchLot.qc_status == "passed",
                BatchLot.expiry_date >= today,
                BatchLot.available_qty >= ci.quantity,
            )
            .order_by(BatchLot.expiry_date.asc())
            .first()
        )
        if not batch:
            raise HTTPException(status_code=400, detail=f"Insufficient stock for {v.sku}")
        calc = calculate_line_totals(v.b2c_price, ci.quantity, p.tax_rate)
        subtotal += calc.subtotal
        tax_total += calc.tax_amount
        lines.append(
            {
                "variant_id": v.id,
                "sku": v.sku,
                "product_name": f"{p.name} ({v.pack_size})",
                "quantity": ci.quantity,
                "unit_price": v.b2c_price,
                "tax_amount": calc.tax_amount,
                "line_total": calc.line_total,
            }
        )

    if subtotal < settings.MIN_B2C_ORDER_AMOUNT:
        raise HTTPException(status_code=400, detail=f"Minimum B2C order amount is {settings.MIN_B2C_ORDER_AMOUNT}")

    summary = calculate_checkout_totals(
        subtotal=subtotal,
        tax_total=tax_total,
        delivery_fee=zone.delivery_fee,
        free_delivery_threshold=zone.free_delivery_threshold,
        coupon_code=payload.coupon_code,
        channel="b2c",
    )
    return {
        "address_id": addr.id,
        "pin_code": addr.pin_code,
        "hub_name": zone.hub_name,
        "delivery_slot": payload.delivery_slot,
        "subtotal": summary.subtotal,
        "discount_amount": summary.discount_amount,
        "delivery_fee": summary.delivery_fee,
        "tax_amount": summary.tax_amount,
        "total_amount": summary.total_amount,
        "lines": lines,
    }


@router.get("/payments/methods")
def get_payment_methods(user: User = Depends(require_role("b2c")), db: Session = Depends(get_db)):
    profile = db.query(CustomerProfile).filter(CustomerProfile.user_id == user.id).first()
    bal = round(profile.wallet_balance, 2) if profile else 0.0
    return {
        "wallet_balance": bal,
        "methods": [
            {"code": "wallet", "label": "Prepaid Wallet", "eligible": bal > 0},
            {"code": "online", "label": "UPI / Card (Razorpay)", "eligible": True},
            {"code": "autopay", "label": "UPI AutoPay (Subscriptions)", "eligible": True},
            {"code": "cod", "label": "Cash on Delivery", "eligible": True},
        ],
    }


@router.post("/payments/initiate")
def initiate_payment(
    payload: PaymentInitiateRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    ref = f"RZP-ORD-{secrets.token_hex(4).upper()}"
    if payload.order_id:
        db.add(
            Payment(
                order_id=payload.order_id,
                amount=payload.amount,
                method=payload.method,
                gateway_ref=ref,
                status="pending",
                verified_server_side=False,
            )
        )
        db.commit()
    return {
        "payment_ref": ref,
        "amount": payload.amount,
        "method": payload.method,
        "currency": "INR",
        "status": "initiated",
    }


@router.post("/payments/verify")
def verify_payment(
    payload: PaymentVerifyRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    payment = db.query(Payment).filter(Payment.gateway_ref == payload.payment_ref).first()
    if payment:
        payment.status = payload.status
        payment.verified_server_side = payload.status == "verified"
        if payload.status == "verified":
            order = db.query(Order).filter(Order.id == payment.order_id).first()
            if order:
                order.payment_status = "paid"
        db.commit()
    return {
        "payment_ref": payload.payment_ref,
        "status": payload.status,
        "verified_server_side": payload.status == "verified",
    }


# ---------------------------------------------------------------------------
# 4. Orders: Place, Cancel (FEFO release + Wallet Refund), Track & Invoice
# ---------------------------------------------------------------------------

@router.post("/orders")
def create_b2c_order(
    payload: B2CCheckoutRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    """Place a one-time B2C order (matches POST /orders in FigJam)."""
    scope = f"b2c_orders:{user.id}"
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


@router.post("/orders/{order_id}/cancel")
def cancel_b2c_order(
    order_id: int,
    payload: OrderCancelRequest = OrderCancelRequest(),
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status in ("dispatched", "out_for_delivery", "delivered", "cancelled"):
        raise HTTPException(status_code=400, detail=f"Order cannot be cancelled in status '{order.status}'")

    for line in order.lines:
        release_batch_reservation(db, line.allocated_batch_id, line.quantity)

    refunded_to_wallet = False
    if order.payment_status == "paid":
        apply_wallet_transaction(
            db,
            user_id=user.id,
            tx_type="refund",
            amount=order.total_amount,
            reference=f"Cancel Refund {order.order_number}",
            idempotency_key=f"cancel-refund:{order.id}",
        )
        refunded_to_wallet = True

    append_order_status(db, order, "cancelled", payload.reason or "Cancelled by customer", user.id)
    record_outbox_event(
        db,
        "b2c.order.cancelled",
        "Order",
        order.id,
        {"order_number": order.order_number, "refunded_to_wallet": refunded_to_wallet},
    )
    record_audit(db, user.id, "B2C_ORDER_CANCELLED", "Order", order.id, payload.reason)
    db.commit()
    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "refunded_to_wallet": refunded_to_wallet,
    }


@router.get("/orders/{order_id}/track")
def track_b2c_order(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if user.role not in ("admin", "delivery") and order.user_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorized to track this order")
    pod = db.query(ProofOfDelivery).filter(ProofOfDelivery.order_id == order.id).first()
    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "delivery_slot": order.delivery_slot,
        "delivery_otp": order.delivery_otp,
        "pod": (
            {
                "otp_verified": pod.otp_verified,
                "signature_name": pod.signature_name,
                "photo_url": pod.photo_url,
                "delivered_temp_c": pod.delivered_temp_c,
                "delivered_at": pod.delivered_at.isoformat(),
            }
            if pod
            else None
        ),
        "timeline": [
            {"status": h.status, "notes": h.notes, "created_at": h.created_at.isoformat()}
            for h in order.status_history
        ],
    }


@router.get("/orders/{order_id}/invoice")
def get_order_invoice(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if user.role != "admin" and order.user_id != user.id:
        raise HTTPException(status_code=403, detail="Not authorized to view this invoice")
    inv = db.query(Invoice).filter(Invoice.order_id == order.id).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not generated yet")
    return {
        "invoice_number": inv.invoice_number,
        "order_number": order.order_number,
        "subtotal": inv.subtotal,
        "tax_amount": inv.tax_amount,
        "total_amount": inv.total_amount,
        "status": inv.status,
        "issued_at": inv.created_at.isoformat(),
        "lines": [
            {
                "sku": l.sku,
                "product_name": l.product_name,
                "quantity": l.quantity,
                "unit_price": l.unit_price,
                "line_total": l.line_total,
            }
            for l in order.lines
        ],
    }


# ---------------------------------------------------------------------------
# 5. Warehouse Processing & Delivery Order Endpoints (from FigJam middle lane)
# ---------------------------------------------------------------------------

@router.get("/warehouse/orders")
def list_warehouse_orders(user: User = Depends(require_role("admin", "warehouse")), db: Session = Depends(get_db)):
    orders = db.query(Order).order_by(Order.id.desc()).all()
    return [
        {
            "order_id": o.id,
            "order_number": o.order_number,
            "channel": o.channel,
            "status": o.status,
            "delivery_slot": o.delivery_slot,
            "pin_code": o.pin_code,
        }
        for o in orders
    ]


@router.patch("/warehouse/orders/{order_id}/pack")
def warehouse_pack_order(
    order_id: int,
    user: User = Depends(require_role("admin", "warehouse")),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    append_order_status(db, order, "packed", "Warehouse picking, QC & packing completed", user.id)
    record_audit(db, user.id, "WAREHOUSE_ORDER_PACKED", "Order", order.id)
    db.commit()
    return {"order_id": order.id, "status": order.status}


@router.patch("/delivery/orders/{order_id}/out-for-delivery")
def delivery_mark_out_for_delivery(
    order_id: int,
    rider: User = Depends(require_role("delivery", "admin")),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    append_order_status(db, order, "out_for_delivery", f"Out for delivery with {rider.full_name}", rider.id)
    db.commit()
    return {"order_id": order.id, "status": order.status}


@router.post("/delivery/orders/{order_id}/complete")
def delivery_complete_order(
    order_id: int,
    payload: DeliveryCompleteRequest,
    rider: User = Depends(require_role("delivery", "admin")),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if db.query(ProofOfDelivery).filter(ProofOfDelivery.order_id == order.id).first():
        raise HTTPException(status_code=400, detail="Immutable POD already recorded for this order")
    if payload.otp != order.delivery_otp:
        raise HTTPException(status_code=400, detail="Invalid delivery OTP")

    pod = ProofOfDelivery(
        order_id=order.id,
        rider_user_id=rider.id,
        otp_verified=True,
        signature_name=payload.signature_name,
        photo_url=payload.photo_url,
        delivered_temp_c=payload.delivered_temp_c,
    )
    db.add(pod)
    for line in order.lines:
        if line.allocated_batch_id:
            batch = db.query(BatchLot).filter(BatchLot.id == line.allocated_batch_id).first()
            if batch and batch.reserved_qty >= line.quantity:
                batch.reserved_qty -= line.quantity
    if order.payment_method == "cod" and payload.cash_collected >= order.total_amount:
        order.payment_status = "paid"

    append_order_status(db, order, "delivered", f"Delivered with OTP POD by {rider.full_name}", rider.id)
    record_outbox_event(db, "order.delivered", "Order", order.id, {"order_number": order.order_number})
    record_audit(db, rider.id, "ORDER_DELIVERED_POD", "Order", order.id)
    db.commit()
    return {"order_id": order.id, "status": order.status, "otp_verified": True}


# ---------------------------------------------------------------------------
# 6. Complaints, Returns & Reverse Pickup (Verify+Refund / Void Claim)
# ---------------------------------------------------------------------------

@router.post("/returns/upload-proof")
def upload_return_proof(
    payload: ReturnProofUploadRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    order = db.query(Order).filter(Order.id == payload.order_id, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    token = secrets.token_hex(6)
    return {
        "evidence_url": f"https://storage.puredairy.local/returns/{order.id}/{token}-{payload.filename}",
        "content_type": payload.content_type,
        "status": "uploaded",
    }


@router.post("/returns")
def create_return_request(
    payload: ReturnClaimCreate,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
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
        status="open",
    )
    db.add(claim)
    db.flush()
    record_outbox_event(
        db,
        "return.requested",
        "ReturnClaim",
        claim.id,
        {"order_id": order.id, "claim_type": payload.claim_type, "action": "return_and_refund_only"},
    )
    record_audit(db, user.id, "RETURN_REQUESTED", "ReturnClaim", claim.id, payload.claim_type)
    db.commit()
    db.refresh(claim)
    return {"return_id": claim.id, "order_id": claim.order_id, "status": claim.status, "policy": "return_and_refund_only"}


@router.post("/returns/{claim_id}/assign")
def assign_reverse_pickup(
    claim_id: int,
    payload: ReturnAssignRequest,
    admin: User = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    claim = db.query(ReturnClaim).filter(ReturnClaim.id == claim_id).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Return claim not found")
    rider = db.query(User).filter(User.id == payload.rider_user_id, User.role == "delivery").first()
    if not rider:
        raise HTTPException(status_code=404, detail="Delivery partner not found")

    existing = db.query(ReversePickup).filter(ReversePickup.claim_id == claim.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Reverse pickup already assigned")

    pickup = ReversePickup(
        claim_id=claim.id,
        rider_user_id=rider.id,
        status="assigned",
        verification_otp=generate_delivery_otp(),
        notes=payload.notes,
    )
    claim.status = "qa_review"
    db.add(pickup)
    record_audit(db, admin.id, "REVERSE_PICKUP_ASSIGNED", "ReturnClaim", claim.id, f"Rider={rider.id}")
    db.commit()
    db.refresh(pickup)
    return {
        "pickup_id": pickup.id,
        "return_id": claim.id,
        "rider_user_id": rider.id,
        "verification_otp": pickup.verification_otp,
        "status": pickup.status,
    }


@router.get("/delivery/returns/{claim_id}")
def get_delivery_return_details(
    claim_id: int,
    user: User = Depends(require_role("delivery", "admin")),
    db: Session = Depends(get_db),
):
    claim = db.query(ReturnClaim).filter(ReturnClaim.id == claim_id).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Return claim not found")
    pickup = db.query(ReversePickup).filter(ReversePickup.claim_id == claim.id).first()
    order = db.query(Order).filter(Order.id == claim.order_id).first()
    return {
        "return_id": claim.id,
        "order_id": claim.order_id,
        "order_number": order.order_number if order else None,
        "address": order.address_snapshot if order else None,
        "claim_type": claim.claim_type,
        "description": claim.description,
        "evidence_url": claim.evidence_url,
        "claim_status": claim.status,
        "pickup": (
            {
                "pickup_id": pickup.id,
                "rider_user_id": pickup.rider_user_id,
                "status": pickup.status,
                "verification_otp": pickup.verification_otp,
            }
            if pickup
            else None
        ),
    }


@router.post("/returns/{claim_id}/verify")
def verify_return_and_refund(
    claim_id: int,
    payload: ReturnVerifyRequest,
    actor: User = Depends(require_role("delivery", "admin")),
    db: Session = Depends(get_db),
):
    """Genuine return: collect item, quarantine batch, approve refund to wallet & notify customer."""
    claim = db.query(ReturnClaim).filter(ReturnClaim.id == claim_id).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Return claim not found")
    order = db.query(Order).filter(Order.id == claim.order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    pickup = db.query(ReversePickup).filter(ReversePickup.claim_id == claim.id).first()
    if pickup and payload.otp and payload.otp != pickup.verification_otp:
        raise HTTPException(status_code=400, detail="Invalid reverse pickup verification OTP")

    refund_amt = round(payload.refund_amount if payload.refund_amount is not None else order.total_amount, 2)
    tx = apply_wallet_transaction(
        db,
        user_id=claim.user_id,
        tx_type="refund",
        amount=refund_amt,
        reference=f"Return Refund Claim #{claim.id}",
        idempotency_key=f"return-refund:{claim.id}",
    )

    # Quarantine returned food batch (never returned directly to saleable stock)
    for line in order.lines:
        if line.allocated_batch_id:
            batch = db.query(BatchLot).filter(BatchLot.id == line.allocated_batch_id).first()
            if batch:
                batch.qc_status = "quarantine"

    claim.status = "approved_refund"
    claim.resolution_notes = payload.notes
    if pickup:
        pickup.status = "verified_refunded"
        pickup.verification_photo_url = payload.verification_photo_url
        pickup.refund_amount = refund_amt
        pickup.notes = payload.notes

    record_outbox_event(
        db,
        "return.verified_refunded",
        "ReturnClaim",
        claim.id,
        {"user_id": claim.user_id, "refund_amount": refund_amt, "wallet_balance": tx.balance_after},
    )
    record_audit(db, actor.id, "RETURN_VERIFIED_REFUNDED", "ReturnClaim", claim.id, f"Refund={refund_amt}")
    db.commit()
    return {
        "return_id": claim.id,
        "status": claim.status,
        "refund_amount": refund_amt,
        "wallet_balance_after": tx.balance_after,
    }


@router.post("/returns/{claim_id}/reject")
def reject_return_claim(
    claim_id: int,
    payload: ReturnRejectRequest,
    actor: User = Depends(require_role("delivery", "admin")),
    db: Session = Depends(get_db),
):
    """Void claim: reject item, refuse pickup, no refund given."""
    claim = db.query(ReturnClaim).filter(ReturnClaim.id == claim_id).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Return claim not found")
    pickup = db.query(ReversePickup).filter(ReversePickup.claim_id == claim.id).first()
    claim.status = "rejected"
    claim.resolution_notes = payload.reason
    if pickup:
        pickup.status = "rejected"
        pickup.notes = payload.reason
    record_outbox_event(db, "return.rejected", "ReturnClaim", claim.id, {"reason": payload.reason})
    record_audit(db, actor.id, "RETURN_REJECTED", "ReturnClaim", claim.id, payload.reason)
    db.commit()
    return {"return_id": claim.id, "status": claim.status, "reason": payload.reason}


# ---------------------------------------------------------------------------
# 7. Fresh Milk Subscription Lifecycle (Screenshot 4)
# ---------------------------------------------------------------------------

@router.get("/subscription/plans")
def get_subscription_plans():
    return {
        "plans": [
            {"code": "1M", "months": 1, "label": "1 Month Fresh Plan", "discount_pct": 0},
            {"code": "3M", "months": 3, "label": "3 Months Value Plan", "discount_pct": 5},
            {"code": "12M", "months": 12, "label": "12 Months Annual Plan", "discount_pct": 10},
        ]
    }


@router.get("/subscriptions/delivery-slots")
def get_subscription_delivery_slots(pin_code: str = "560001", db: Session = Depends(get_db)):
    zone = validate_serviceability(db, pin_code)
    return {
        "pin_code": zone.pin_code,
        "hub_name": zone.hub_name,
        "delivery_slots": [s.strip() for s in zone.available_slots.split(",") if s.strip()],
    }


def _validate_subscription_logic(payload: SubscriptionValidateRequest, user: User, db: Session) -> dict:
    addr = db.query(Address).filter(Address.id == payload.address_id, Address.user_id == user.id).first()
    if not addr:
        raise HTTPException(status_code=404, detail="Address not found")
    zone = validate_serviceability(db, addr.pin_code, payload.delivery_slot)

    daily_total = 0.0
    for item in payload.items:
        v, p = get_variant_or_404(db, item.variant_id)
        if not v.is_subscribable:
            raise HTTPException(status_code=400, detail=f"SKU {v.sku} is not eligible for subscriptions")
        daily_total += calculate_line_totals(v.b2c_price, item.quantity, p.tax_rate).line_total

    earliest_date, before_cutoff = compute_earliest_delivery_date(
        cutoff_hour_ist=settings.SUBSCRIPTION_CUTOFF_HOUR
    )
    effective_start = max(payload.start_date, earliest_date)
    horizon_days = payload.plan_months * 30
    preview = preview_subscription_calendar(
        start_date=effective_start,
        frequency=payload.frequency,
        selected_days=payload.selected_days,
        daily_order_total=daily_total,
        horizon_days=horizon_days,
    )
    return {
        "valid": True,
        "hub_name": zone.hub_name,
        "delivery_slot": payload.delivery_slot,
        "plan_months": payload.plan_months,
        "effective_start_date": effective_start.isoformat(),
        "before_cutoff_ist": before_cutoff,
        **preview,
    }


@router.post("/subscriptions/validate")
def validate_subscription(
    payload: SubscriptionValidateRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _validate_subscription_logic(payload, user, db)


def _get_subscription_detail_logic(sub_id: int, user: User, db: Session) -> dict:
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return {
        "id": sub.id,
        "address_id": sub.address_id,
        "frequency": sub.frequency,
        "selected_days": sub.selected_days,
        "delivery_slot": sub.delivery_slot,
        "start_date": sub.start_date.isoformat(),
        "end_date": sub.end_date.isoformat() if sub.end_date else None,
        "paused_from": sub.paused_from.isoformat() if sub.paused_from else None,
        "paused_to": sub.paused_to.isoformat() if sub.paused_to else None,
        "skipped_dates": [d for d in (sub.skipped_dates or "").split(",") if d],
        "billing_method": sub.billing_method,
        "status": sub.status,
        "items": [{"variant_id": i.variant_id, "quantity": i.quantity} for i in sub.items],
    }


@router.get("/subscriptions/{sub_id}")
def get_subscription_detail(
    sub_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _get_subscription_detail_logic(sub_id, user, db)


@router.post("/subscriptions/{sub_id}/pause")
def pause_subscription(
    sub_id: int,
    payload: SubscriptionPauseRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    sub.status = "paused"
    sub.paused_from = payload.paused_from
    sub.paused_to = payload.paused_to
    record_audit(db, user.id, "SUBSCRIPTION_PAUSED", "Subscription", sub.id)
    db.commit()
    return {"subscription_id": sub.id, "status": sub.status, "paused_from": sub.paused_from.isoformat(), "paused_to": sub.paused_to.isoformat()}


@router.post("/subscriptions/{sub_id}/resume")
def resume_subscription(
    sub_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    sub.status = "active"
    sub.paused_from = None
    sub.paused_to = None
    record_audit(db, user.id, "SUBSCRIPTION_RESUMED", "Subscription", sub.id)
    db.commit()
    return {"subscription_id": sub.id, "status": sub.status}


@router.post("/subscriptions/{sub_id}/skip")
def skip_subscription_delivery(
    sub_id: int,
    payload: SubscriptionSkipRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    existing = {d for d in (sub.skipped_dates or "").split(",") if d}
    existing.add(payload.skip_date.isoformat())
    sub.skipped_dates = ",".join(sorted(existing))
    record_audit(db, user.id, "SUBSCRIPTION_SKIPPED", "Subscription", sub.id, payload.skip_date.isoformat())
    db.commit()
    return {"subscription_id": sub.id, "skipped_dates": sorted(existing)}


@router.post("/subscriptions/{sub_id}/upgrade")
def upgrade_subscription(
    sub_id: int,
    payload: SubscriptionUpgradeRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    if payload.frequency:
        sub.frequency = payload.frequency
    if payload.selected_days is not None:
        sub.selected_days = payload.selected_days
    if payload.delivery_slot:
        addr = db.query(Address).filter(Address.id == sub.address_id).first()
        if addr:
            validate_serviceability(db, addr.pin_code, payload.delivery_slot)
        sub.delivery_slot = payload.delivery_slot
    if payload.items:
        db.query(SubscriptionItem).filter(SubscriptionItem.subscription_id == sub.id).delete()
        for it in payload.items:
            v, _ = get_variant_or_404(db, it.variant_id)
            if not v.is_subscribable:
                raise HTTPException(status_code=400, detail=f"SKU {v.sku} is not subscribable")
            db.add(SubscriptionItem(subscription_id=sub.id, variant_id=v.id, quantity=it.quantity))
    record_audit(db, user.id, "SUBSCRIPTION_UPGRADED", "Subscription", sub.id)
    db.commit()
    return _get_subscription_detail_logic(sub.id, user, db)


@router.post("/subscriptions/{sub_id}/renew")
def renew_subscription(
    sub_id: int,
    payload: SubscriptionRenewRequest = SubscriptionRenewRequest(),
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    base_end = sub.end_date if (sub.end_date and sub.end_date >= date.today()) else date.today()
    sub.end_date = base_end + timedelta(days=payload.extend_days)
    sub.status = "active"
    record_audit(db, user.id, "SUBSCRIPTION_RENEWED", "Subscription", sub.id, f"NewEnd={sub.end_date}")
    db.commit()
    return {"subscription_id": sub.id, "status": sub.status, "end_date": sub.end_date.isoformat()}


def _get_subscription_deliveries_logic(sub_id: int, user: User, db: Session) -> dict:
    sub = db.query(Subscription).filter(Subscription.id == sub_id, Subscription.user_id == user.id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")
    daily_total = 0.0
    for it in sub.items:
        v, p = get_variant_or_404(db, it.variant_id)
        daily_total += calculate_line_totals(v.b2c_price, it.quantity, p.tax_rate).line_total
    skipped = [d for d in (sub.skipped_dates or "").split(",") if d]
    upcoming = preview_subscription_calendar(
        start_date=max(sub.start_date, date.today()),
        end_date=sub.end_date,
        frequency=sub.frequency,
        selected_days=sub.selected_days,
        paused_from=sub.paused_from,
        paused_to=sub.paused_to,
        skipped_dates=skipped,
        daily_order_total=daily_total,
        horizon_days=14,
    )
    generated_orders = (
        db.query(Order)
        .filter(Order.subscription_id == sub.id)
        .order_by(Order.requested_delivery_date.desc())
        .limit(10)
        .all()
    )
    return {
        "subscription_id": sub.id,
        "status": sub.status,
        "upcoming_dates": upcoming["delivery_dates"],
        "generated_orders": [
            {
                "order_id": o.id,
                "order_number": o.order_number,
                "delivery_date": o.requested_delivery_date.isoformat(),
                "status": o.status,
                "total_amount": o.total_amount,
            }
            for o in generated_orders
        ],
    }


@router.get("/subscriptions/{sub_id}/deliveries")
def get_subscription_deliveries(
    sub_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _get_subscription_deliveries_logic(sub_id, user, db)


# ---------------------------------------------------------------------------
# Exact /api/v1/* aliases shown in FigJam Screenshot 4
# ---------------------------------------------------------------------------

@v1_router.post("/subscription/validate")
def v1_validate_subscription(
    payload: SubscriptionValidateRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _validate_subscription_logic(payload, user, db)


@v1_router.post("/payment/create-order")
def v1_payment_create_order(
    payload: PaymentInitiateRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return initiate_payment(payload=payload, user=user, db=db)


@v1_router.post("/payments/verify")
def v1_payments_verify(
    payload: PaymentVerifyRequest,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return verify_payment(payload=payload, user=user, db=db)


@v1_router.get("/subscriptions/{sub_id}")
def v1_get_subscription(
    sub_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _get_subscription_detail_logic(sub_id, user, db)


@v1_router.get("/subscriptions/{sub_id}/deliveries")
def v1_get_subscription_deliveries(
    sub_id: int,
    user: User = Depends(require_role("b2c")),
    db: Session = Depends(get_db),
):
    return _get_subscription_deliveries_logic(sub_id, user, db)
