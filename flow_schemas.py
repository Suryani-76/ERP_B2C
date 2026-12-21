"""Pydantic v2 schemas for the complete B2C Customer Portal FigJam flow APIs."""

from datetime import date
from typing import Optional
from pydantic import BaseModel, Field

from b2c.schemas import SubscriptionItemInput


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    marketing_consent: Optional[bool] = None
    preferred_language: Optional[str] = None


class CartItemQtyPatch(BaseModel):
    quantity: int = Field(..., ge=0)


class CheckoutSummaryRequest(BaseModel):
    address_id: int
    delivery_slot: str
    coupon_code: Optional[str] = None


class PaymentInitiateRequest(BaseModel):
    amount: float = Field(..., gt=0)
    method: str = Field(default="online", pattern="^(online|upi|card|wallet|cod|autopay)$")
    order_id: Optional[int] = None
    subscription_id: Optional[int] = None


class PaymentVerifyRequest(BaseModel):
    payment_ref: str
    gateway_signature: Optional[str] = "verified-demo-sig"
    status: str = Field(default="verified", pattern="^(verified|failed)$")


class OrderCancelRequest(BaseModel):
    reason: Optional[str] = "Cancelled by customer"


class DeliveryCompleteRequest(BaseModel):
    otp: str
    signature_name: Optional[str] = None
    photo_url: Optional[str] = None
    delivered_temp_c: Optional[float] = 3.8
    cash_collected: float = 0.0


class ReturnProofUploadRequest(BaseModel):
    order_id: int
    filename: str
    content_type: str = "image/jpeg"


class ReturnAssignRequest(BaseModel):
    rider_user_id: int
    notes: Optional[str] = None


class ReturnVerifyRequest(BaseModel):
    otp: Optional[str] = None
    verification_photo_url: Optional[str] = None
    refund_amount: Optional[float] = None
    notes: Optional[str] = "Item verified & collected; refund credited to wallet"


class ReturnRejectRequest(BaseModel):
    reason: str = "Item did not pass return inspection"


class SubscriptionValidateRequest(BaseModel):
    address_id: int
    delivery_slot: str = "06:00-08:00"
    frequency: str = Field(..., pattern="^(daily|alternate_day|selected_days|fortnightly)$")
    selected_days: Optional[str] = None
    start_date: date
    plan_months: int = Field(default=1, ge=1, le=12)
    items: list[SubscriptionItemInput]


class SubscriptionPauseRequest(BaseModel):
    paused_from: date
    paused_to: date


class SubscriptionSkipRequest(BaseModel):
    skip_date: date


class SubscriptionUpgradeRequest(BaseModel):
    frequency: Optional[str] = Field(default=None, pattern="^(daily|alternate_day|selected_days|fortnightly)$")
    selected_days: Optional[str] = None
    delivery_slot: Optional[str] = None
    items: Optional[list[SubscriptionItemInput]] = None


class SubscriptionRenewRequest(BaseModel):
    extend_days: int = Field(default=30, ge=7, le=365)
