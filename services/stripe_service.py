import logging
import uuid
from decimal import Decimal
from functools import lru_cache
from typing import Any

import stripe
from fastapi import HTTPException

from core.config import settings
from schemas.payment import PaymentResponse
from services.payment_store import PaymentRecord, payment_store


logger = logging.getLogger(__name__)


@lru_cache(maxsize=2)
def _stripe_client(secret_key: str, api_version: str) -> stripe.StripeClient:
    return stripe.StripeClient(
        secret_key,
        stripe_version=api_version,
        max_network_retries=2,
    )


def _require_stripe_settings() -> stripe.StripeClient:
    if not settings.STRIPE_SECRET_KEY.startswith("sk_test_"):
        raise HTTPException(status_code=503, detail="This test API requires Stripe test-mode keys")
    return _stripe_client(settings.STRIPE_SECRET_KEY, settings.STRIPE_API_VERSION)


def _minor_units(amount: Decimal, currency: str) -> int:
    factor = Decimal("1") if currency == "KHR" else Decimal("100")
    minor = amount * factor
    if minor != minor.to_integral_value():
        raise HTTPException(status_code=422, detail=f"Amount has too many decimal places for {currency}")
    return int(minor)


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _payment_response(payment: PaymentRecord) -> dict[str, Any]:
    return PaymentResponse.model_validate(payment).model_dump(mode="json")


def create_stripe_payment(
    order_id: str | None,
    currency: str,
    requested_amount: Decimal,
) -> dict[str, Any]:
    amount = Decimal(str(requested_amount))
    if not amount.is_finite() or amount <= 0:
        raise HTTPException(status_code=422, detail="amount must be a positive finite number")
    minimum = Decimal("0.50") if currency == "USD" else Decimal("100")
    if amount < minimum:
        raise HTTPException(status_code=422, detail=f"Stripe minimum amount is {minimum} {currency}")
    amount_minor = _minor_units(amount, currency)
    stripe_client = _require_stripe_settings()
    order_id = order_id or f"TEST-{uuid.uuid4().hex[:12]}"
    payment_id = str(uuid.uuid4())
    payment = payment_store.create(PaymentRecord(
        id=payment_id,
        order_id=order_id,
        amount=amount,
        currency=currency,
        method="STRIPE",
        status="PENDING",
        transaction_reference=None,
        checkout_url=None,
    ))

    metadata = {"payment_id": payment_id, "order_id": order_id}
    try:
        session = stripe_client.v1.checkout.sessions.create(
            {
                "mode": "payment",
                "ui_mode": "hosted_page",
                "line_items": [{
                    "quantity": 1,
                    "price_data": {
                        "currency": currency.lower(),
                        "unit_amount": amount_minor,
                        "product_data": {"name": f"Test payment {order_id}"},
                    },
                }],
                "metadata": metadata,
                "payment_intent_data": {"metadata": metadata},
                "success_url": f"{settings.STRIPE_RETURN_URL}?payment_id={payment_id}&result=success",
                "cancel_url": f"{settings.STRIPE_RETURN_URL}?payment_id={payment_id}&result=cancelled",
            },
            {"idempotency_key": payment_id},
        )
    except stripe.StripeError as error:
        logger.warning(
            "Stripe test session creation failed (type=%s code=%s request_id=%s message=%s)",
            type(error).__name__,
            error.code,
            error.request_id,
            error.user_message,
        )
        payment_store.update_pending(payment_id, "FAILED")
        raise HTTPException(status_code=502, detail="Stripe could not create the test checkout") from error

    session_id = _value(session, "id")
    checkout_url = _value(session, "url")
    if not session_id or not checkout_url:
        payment_store.update_pending(payment_id, "FAILED")
        raise HTTPException(status_code=502, detail="Stripe returned an incomplete Checkout Session")
    payment = payment_store.set_checkout_session(payment_id, str(session_id), str(checkout_url))
    return _payment_response(payment)


def handle_stripe_webhook(payload: bytes, signature: str | None) -> dict[str, Any]:
    if not settings.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Stripe webhook is not configured")
    if not signature:
        raise HTTPException(status_code=400, detail="Missing Stripe-Signature header")
    try:
        event = stripe.Webhook.construct_event(payload, signature, settings.STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError) as error:
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature or payload") from error

    event_id = _value(event, "id")
    event_type = _value(event, "type", "")
    if not event_id:
        raise HTTPException(status_code=400, detail="Stripe event is missing its event ID")
    obj = _value(_value(event, "data", {}), "object", {})
    metadata = _value(obj, "metadata", {}) or {}
    payment_id = _value(metadata, "payment_id")
    order_id = _value(metadata, "order_id")
    status: str | None = None
    reference = _value(obj, "id")
    amount_minor = _value(obj, "amount_total")
    currency = _value(obj, "currency")

    if event_type == "checkout.session.completed":
        if _value(obj, "payment_status") == "paid":
            status = "PAID"
        reference = _value(obj, "payment_intent") or reference
    elif event_type == "checkout.session.async_payment_succeeded":
        status = "PAID"
        reference = _value(obj, "payment_intent") or reference
    elif event_type == "checkout.session.async_payment_failed":
        status = "FAILED"
    elif event_type == "checkout.session.expired":
        status = "EXPIRED"
    elif event_type == "payment_intent.succeeded":
        status = "PAID"
        amount_minor = _value(obj, "amount_received") or _value(obj, "amount")

    if isinstance(_value(obj, "payment_intent"), dict):
        reference = _value(obj, "payment_intent").get("id") or reference

    payment = payment_store.get(str(payment_id)) if payment_id and status == "PAID" else None
    try:
        amount_matches = (
            payment is not None
            and amount_minor is not None
            and int(amount_minor) == _minor_units(payment.amount, payment.currency)
        )
    except (TypeError, ValueError, HTTPException):
        amount_matches = False
    success_matches = bool(
        payment
        and str(order_id) == payment.order_id
        and amount_matches
        and str(currency).lower() == payment.currency.lower()
    )
    if status == "PAID" and payment and not success_matches:
        logger.error("Ignoring Stripe success event with mismatched payment, amount, or currency")

    confirmed = payment_store.apply_webhook(
        event_id=str(event_id),
        payment_id=str(payment_id) if payment_id else None,
        status=status,
        reference=str(reference) if reference else None,
        success_matches=success_matches,
    )
    if status == "PAID" and not success_matches:
        return {"received": True, "payment_id": None}
    return {
        "received": True,
        "payment_id": confirmed.id if confirmed else None,
    }
