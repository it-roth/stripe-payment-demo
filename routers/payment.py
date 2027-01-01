from fastapi import APIRouter, Header, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from schemas.payment import CreatePaymentRequest, PaymentResponse
from services.payment_store import payment_store
from services.stripe_service import create_stripe_payment, handle_stripe_webhook

router = APIRouter(prefix="/api/payments", tags=["Payments"])
stripe_router = APIRouter(tags=["Stripe"])


@router.post("", response_model=PaymentResponse, status_code=201)
def create_payment(request: CreatePaymentRequest):
    return create_stripe_payment(request.order_id, request.currency, request.amount)


@router.get("/{payment_id}", response_model=PaymentResponse)
def payment_status(payment_id: str):
    payment = payment_store.get(payment_id)
    if payment is None:
        raise HTTPException(404, "Payment not found")
    return payment


@stripe_router.post("/api/stripe/webhook")
@stripe_router.post("/api/payments/webhooks/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
):
    await run_in_threadpool(handle_stripe_webhook, await request.body(), stripe_signature)
    return {"received": True}
