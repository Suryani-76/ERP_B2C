"""Business logic for B2C Customer App (Catalog, Cart, One-time Checkout, Milk Subscriptions)."""

from datetime import date, timedelta
from fastapi import HTTPException
from sqlalchemy.orm import Session

from db.models import (
    Address,
    Cart,
    CartItem,
    CustomerProfile,
    Invoice,
    Order,
    OrderLine,
    Payment,
    Subscription,
    User,
)
from domain.rules import (
    calculate_checkout_totals,
    calculate_line_totals,
    compute_earliest_delivery_date,
    is_schedule_due_on,
    preview_subscription_calendar,
)
from shared.config import settings
from shared.security import record_audit
from shared.services import (
    allocate_fefo_batch,
    append_order_status,
    apply_wallet_transaction,
    generate_delivery_otp,
    generate_order_number,
    get_variant_or_404,
    record_outbox_event,
    validate_serviceability,
)


def get_or_create_cart(db: Session, user_id: int) -> Cart:
    cart = db.query(Cart).filter(Cart.user_id == user_id, Cart.channel == "b2c").first()
    if not cart:
        cart = Cart(user_id=user_id, channel="b2c")
        db.add(cart)
        db.flush()
    return cart


def checkout_b2c_cart(
    db: Session,
    user: User,
    address_id: int,
    delivery_slot: str,
    payment_method: str,
    coupon_code: str | None = None,
) -> Order:
    cart = get_or_create_cart(db, user.id)
    if not cart.items:
        raise HTTPException(status_code=400, detail="Cart is empty")

    address = db.query(Address).filter(Address.id == address_id, Address.user_id == user.id).first()
    if not address:
        raise HTTPException(status_code=404, detail="Address not found")

    zone = validate_serviceability(db, address.pin_code, delivery_slot)

    subtotal = 0.0
    tax_total = 0.0
    lines_data = []

    for item in cart.items:
        variant, product = get_variant_or_404(db, item.variant_id)
        batch = allocate_fefo_batch(db, variant.id, item.quantity)
        unit_price = variant.b2c_price
        calc = calculate_line_totals(unit_price, item.quantity, product.tax_rate)
        subtotal += calc.subtotal
        tax_total += calc.tax_amount
        lines_data.append(
            {
                "variant_id": variant.id,
                "sku": variant.sku,
                "product_name": f"{product.name} ({variant.pack_size})",
                "quantity": item.quantity,
                "unit_price": unit_price,
                "tax_amount": calc.tax_amount,
                "line_total": calc.line_total,
                "allocated_batch_id": batch.id,
            }
        )

    if subtotal < settings.MIN_B2C_ORDER_AMOUNT:
        raise HTTPException(
            status_code=400,
            detail=f"Minimum B2C order amount is {settings.MIN_B2C_ORDER_AMOUNT}",
        )

    summary = calculate_checkout_totals(
        subtotal=subtotal,
        tax_total=tax_total,
        delivery_fee=zone.delivery_fee,
        free_delivery_threshold=zone.free_delivery_threshold,
        coupon_code=coupon_code,
        channel="b2c",
    )
    discount = summary.discount_amount
    delivery_fee = summary.delivery_fee
    total_amount = summary.total_amount

    order_number = generate_order_number("b2c")
    payment_status = "paid" if payment_method in ("online", "wallet") else "pending"
    if payment_method == "wallet":
        apply_wallet_transaction(
            db,
            user_id=user.id,
            tx_type="debit",
            amount=total_amount,
            reference=f"Order {order_number}",
            idempotency_key=f"order-debit:{order_number}",
        )

    earliest_date, _ = compute_earliest_delivery_date(cutoff_hour_ist=settings.SUBSCRIPTION_CUTOFF_HOUR)
    order = Order(
        order_number=order_number,
        channel="b2c",
        user_id=user.id,
        address_snapshot=f"{address.line1}, {address.city} - {address.pin_code}",
        pin_code=address.pin_code,
        delivery_slot=delivery_slot,
        requested_delivery_date=earliest_date,
        subtotal=summary.subtotal,
        discount_amount=discount,
        delivery_fee=delivery_fee,
        tax_amount=summary.tax_amount,
        total_amount=total_amount,
        payment_method=payment_method,
        payment_status=payment_status,
        approval_status="approved",
        status="confirmed",
        delivery_otp=generate_delivery_otp(),
    )
    db.add(order)
    db.flush()

    for ld in lines_data:
        db.add(OrderLine(order_id=order.id, **ld))

    append_order_status(db, order, "confirmed", "B2C order placed & FEFO stock reserved", user.id)

    db.add(
        Payment(
            order_id=order.id,
            amount=total_amount,
            method=payment_method,
            gateway_ref=f"PAY-{order.order_number}" if payment_method != "cod" else None,
            status="verified" if payment_status == "paid" else "pending",
            verified_server_side=True,
        )
    )
    db.add(
        Invoice(
            invoice_number=f"INV-{order.order_number}",
            order_id=order.id,
            subtotal=order.subtotal,
            tax_amount=order.tax_amount,
            total_amount=order.total_amount,
            status="paid" if payment_status == "paid" else "issued",
        )
    )

    db.query(CartItem).filter(CartItem.cart_id == cart.id).delete()
    record_outbox_event(
        db,
        "b2c.order.placed",
        "Order",
        order.id,
        {"order_number": order.order_number, "user_id": user.id, "total_amount": total_amount},
    )
    record_audit(db, user.id, "B2C_ORDER_CREATED", "Order", order.id, f"Total={total_amount}")
    db.commit()
    db.refresh(order)
    return order


def is_subscription_due_on(sub: Subscription, target_date: date) -> bool:
    if sub.status != "active":
        return False
    skipped = [d.strip() for d in (sub.skipped_dates or "").split(",") if d.strip()]
    return is_schedule_due_on(
        start_date=sub.start_date,
        end_date=sub.end_date,
        frequency=sub.frequency,
        selected_days=sub.selected_days,
        paused_from=sub.paused_from,
        paused_to=sub.paused_to,
        skipped_dates=skipped,
        target_date=target_date,
    )


def build_subscription_preview(db: Session, payload) -> dict:
    """Compute a 30-day calendar preview and monthly cost estimate using pure domain rules."""
    daily_total = 0.0
    items_summary = []
    for item in payload.items:
        variant, product = get_variant_or_404(db, item.variant_id)
        if not variant.is_subscribable:
            raise HTTPException(status_code=400, detail=f"SKU {variant.sku} is not eligible for subscriptions")
        calc = calculate_line_totals(variant.b2c_price, item.quantity, product.tax_rate)
        daily_total += calc.line_total
        items_summary.append(
            {
                "variant_id": variant.id,
                "sku": variant.sku,
                "product_name": f"{product.name} ({variant.pack_size})",
                "quantity": item.quantity,
                "line_total": calc.line_total,
            }
        )

    earliest_date, before_cutoff = compute_earliest_delivery_date(
        cutoff_hour_ist=settings.SUBSCRIPTION_CUTOFF_HOUR
    )
    effective_start = max(payload.start_date, earliest_date)
    preview = preview_subscription_calendar(
        start_date=effective_start,
        end_date=payload.end_date,
        frequency=payload.frequency,
        selected_days=payload.selected_days,
        daily_order_total=daily_total,
        horizon_days=payload.horizon_days,
    )
    preview["effective_start_date"] = effective_start.isoformat()
    preview["earliest_delivery_date"] = earliest_date.isoformat()
    preview["before_cutoff_ist"] = before_cutoff
    preview["items"] = items_summary
    return preview


def run_subscription_scheduler(db: Session, target_date: date, user_id: int | None = None) -> list[Order]:
    query = db.query(Subscription).filter(Subscription.status == "active")
    if user_id:
        query = query.filter(Subscription.user_id == user_id)

    generated: list[Order] = []
    for sub in query.all():
        if not is_subscription_due_on(sub, target_date):
            continue
        existing = (
            db.query(Order)
            .filter(Order.subscription_id == sub.id, Order.requested_delivery_date == target_date)
            .first()
        )
        if existing:
            continue

        address = db.query(Address).filter(Address.id == sub.address_id).first()
        if not address:
            continue
        validate_serviceability(db, address.pin_code, sub.delivery_slot)

        subtotal = 0.0
        tax_total = 0.0
        lines_data = []
        for s_item in sub.items:
            variant, product = get_variant_or_404(db, s_item.variant_id)
            batch = allocate_fefo_batch(db, variant.id, s_item.quantity)
            line_sub = round(variant.b2c_price * s_item.quantity, 2)
            line_tax = round(line_sub * product.tax_rate, 2)
            subtotal += line_sub
            tax_total += line_tax
            lines_data.append(
                {
                    "variant_id": variant.id,
                    "sku": variant.sku,
                    "product_name": f"{product.name} ({variant.pack_size})",
                    "quantity": s_item.quantity,
                    "unit_price": variant.b2c_price,
                    "tax_amount": line_tax,
                    "line_total": round(line_sub + line_tax, 2),
                    "allocated_batch_id": batch.id,
                }
            )

        total_amount = round(subtotal + tax_total, 2)
        order = Order(
            order_number=generate_order_number("sub"),
            channel="b2c",
            user_id=sub.user_id,
            address_snapshot=f"{address.line1}, {address.city} - {address.pin_code}",
            pin_code=address.pin_code,
            delivery_slot=sub.delivery_slot,
            requested_delivery_date=target_date,
            subscription_id=sub.id,
            subtotal=round(subtotal, 2),
            tax_amount=round(tax_total, 2),
            total_amount=total_amount,
            payment_method=sub.billing_method,
            payment_status="paid" if sub.billing_method == "wallet" else "pending",
            approval_status="approved",
            status="confirmed",
            delivery_otp=generate_delivery_otp(),
        )
        db.add(order)
        db.flush()
        for ld in lines_data:
            db.add(OrderLine(order_id=order.id, **ld))
        append_order_status(db, order, "confirmed", f"Auto-generated from subscription #{sub.id}", sub.user_id)
        generated.append(order)

    db.commit()
    return generated
