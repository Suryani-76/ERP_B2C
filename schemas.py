"""Pydantic schemas for B2C Customer App."""

from datetime import date
from typing import Optional
from pydantic import BaseModel, Field


class OTPRequest(BaseModel):
    mobile: str = Field(..., min_length=8, max_length=20)
    full_name: Optional[str] = "Dairy Customer"


class OTPVerifyRequest(BaseModel):
    mobile: str
    otp: str


class AddressCreate(BaseModel):
    label: str = "Home"
    line1: str
    landmark: Optional[str] = None
    city: str
    state: str
    pin_code: str
    contact_name: str
    contact_phone: str
    is_default: bool = True


class CartItemUpdate(BaseModel):
    variant_id: int
    quantity: int = Field(..., ge=0)


class B2CCheckoutRequest(BaseModel):
    address_id: int
    delivery_slot: str
    payment_method: str = "online"
    coupon_code: Optional[str] = None


class SubscriptionItemInput(BaseModel):
    variant_id: int
    quantity: int = Field(..., ge=1)


class SubscriptionCreate(BaseModel):
    address_id: int
    frequency: str = Field(..., pattern="^(daily|alternate_day|selected_days|fortnightly)$")
    selected_days: Optional[str] = None
    delivery_slot: str = "06:00-08:00"
    start_date: date
    end_date: Optional[date] = None
    billing_method: str = "wallet"
    items: list[SubscriptionItemInput]


class SubscriptionPauseSkip(BaseModel):
    paused_from: Optional[date] = None
    paused_to: Optional[date] = None
    skip_date: Optional[date] = None
    resume: bool = False


class ReturnClaimCreate(BaseModel):
    order_id: int
    claim_type: str = Field(..., pattern="^(leakage|damage|wrong_item|shortage|expiry)$")
    description: str
    evidence_url: Optional[str] = None


class WalletTopupRequest(BaseModel):
    amount: float = Field(..., gt=0, le=50000)
    payment_method: str = "upi"
    reference: Optional[str] = None


class SubscriptionPreviewRequest(BaseModel):
    frequency: str = Field(..., pattern="^(daily|alternate_day|selected_days|fortnightly)$")
    selected_days: Optional[str] = None
    start_date: date
    end_date: Optional[date] = None
    horizon_days: int = Field(default=30, ge=7, le=90)
    items: list[SubscriptionItemInput]
