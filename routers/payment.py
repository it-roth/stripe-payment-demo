import asyncio

from fastapi import APIRouter, Header, Request

from schemas.payment import CreatePaymentRequest, PaymentResponse
from services.payment_service import get_payment
from services.stripe_service import (
    create_stripe_payment,
    handle_stripe_webhook,
)


router = APIRouter(prefix="/api/payments", tags=["Payments"])


@router.post("", response_model=PaymentResponse, status_code=201)
async def create_payment(
    request: CreatePaymentRequest,
):
    stripe_payment = await asyncio.to_thread(
        create_stripe_payment,
        request.order_id,
        request.currency,
        request.amount,
    )
    return PaymentResponse.model_validate(stripe_payment)


@router.get("/{payment_id}", response_model=PaymentResponse)
async def payment_status(
    payment_id: str,
):
    payment = await asyncio.to_thread(get_payment, payment_id)
    return PaymentResponse.model_validate(payment)


stripe_router = APIRouter(tags=["Stripe"])


@stripe_router.post("/api/stripe/webhook")
@stripe_router.post("/api/payments/webhooks/stripe")
async def stripe_webhook(request: Request, stripe_signature: str | None = Header(default=None, alias="Stripe-Signature")):
    result = await asyncio.to_thread(handle_stripe_webhook, await request.body(), stripe_signature)
    return {"received": result["received"]}


