import logging
import uuid
from decimal import Decimal
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import stripe
from fastapi import HTTPException

from core.config import settings
from services.payment_store import PaymentRecord, payment_store

logger = logging.getLogger(__name__)


@lru_cache(maxsize=2)
def _stripe_client(secret_key: str, api_version: str) -> stripe.StripeClient:
    return stripe.StripeClient(secret_key, stripe_version=api_version, max_network_retries=2)


def _minor_units(amount: Decimal) -> int:
    # Stripe uses two decimal places for both currencies supported by this API.
    numerator, denominator = amount.as_integer_ratio()
    minor, remainder = divmod(numerator * 100, denominator)
    if remainder:
        raise HTTPException(422, "Amount supports up to two decimal places")
    return minor


def _return_url(payment_id: str, result: str) -> str:
    url = urlsplit(settings.STRIPE_RETURN_URL)
    query = [
        (k, v)
        for k, v in parse_qsl(url.query, keep_blank_values=True)
        if k not in ("payment_id", "result")
    ]
    query.extend([("payment_id", payment_id), ("result", result)])
    return urlunsplit(url._replace(query=urlencode(query)))


def create_stripe_payment(order_id: str | None, currency: str, amount: Decimal) -> PaymentRecord:
    minimum = Decimal("0.50") if currency == "USD" else Decimal(100)
    if amount < minimum:
        raise HTTPException(422, f"The demo minimum is {minimum} {currency}")
    amount_minor = _minor_units(amount)
    if not settings.STRIPE_SECRET_KEY.startswith("sk_test_"):
        raise HTTPException(503, "Configure a Stripe test secret key")

    client = _stripe_client(settings.STRIPE_SECRET_KEY, settings.STRIPE_API_VERSION)
    order_id = order_id or f"TEST-{uuid.uuid4().hex[:12]}"
    payment = payment_store.reserve(order_id, amount, currency)
    if payment.checkout_url:
        return payment

    metadata = {"payment_id": payment.id, "order_id": order_id}
    rejected = False
    session_id = checkout_url = None
    retry_detail = {
        "message": "Checkout outcome is unknown. Retry the same order, amount and currency.",
        "order_id": order_id,
        "payment_id": payment.id,
    }
    try:
        session = client.v1.checkout.sessions.create(
            {
                "mode": "payment",
                "line_items": [
                    {
                        "quantity": 1,
                        "price_data": {
                            "currency": currency.lower(),
                            "unit_amount": amount_minor,
                            "product_data": {"name": f"Test payment {order_id}"},
                        },
                    }
                ],
                "metadata": metadata,
                "payment_intent_data": {"metadata": metadata},
                "success_url": _return_url(payment.id, "success"),
                "cancel_url": _return_url(payment.id, "cancelled"),
            },
            {"idempotency_key": payment.id},
        )
        if not getattr(session, "id", None) or not getattr(session, "url", None):
            raise HTTPException(502, retry_detail)
        session_id, checkout_url = session.id, session.url
    except stripe.StripeError as error:
        # A connection failure, conflict or server error can hide an existing Session.
        rejected = error.http_status in (400, 401, 402, 403, 404) and not isinstance(
            error, stripe.IdempotencyError
        )
        logger.warning(
            "Stripe Checkout error %s, request %s", type(error).__name__, error.request_id
        )
        detail = "Stripe rejected the Checkout request" if rejected else retry_detail
        raise HTTPException(502, detail) from error
    finally:
        payment = payment_store.finish_creation(
            payment.id, session_id=session_id, checkout_url=checkout_url, rejected=rejected
        )
    return payment


def handle_stripe_webhook(payload: bytes, signature: str | None) -> None:
    if not settings.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(503, "Stripe webhook is not configured")
    if not signature:
        raise HTTPException(400, "Missing Stripe-Signature header")
    try:
        event = stripe.Webhook.construct_event(payload, signature, settings.STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError) as error:
        raise HTTPException(400, "Invalid Stripe signature or payload") from error

    if not getattr(event, "id", None):
        raise HTTPException(400, "Stripe event is missing its event ID")
    obj = event.data.object
    metadata = getattr(obj, "metadata", None)
    payment_id = getattr(metadata, "payment_id", None)
    payment = payment_store.get(payment_id) if payment_id else None
    if payment is None or getattr(metadata, "order_id", None) != payment.order_id:
        return

    amount = getattr(obj, "amount_total", None)
    reference = getattr(obj, "payment_intent", None) or obj.id
    if event.type == "checkout.session.completed":
        if getattr(obj, "payment_status", None) != "paid":
            return
        status = "PAID"
    elif event.type == "checkout.session.async_payment_succeeded":
        status = "PAID"
    elif event.type == "payment_intent.succeeded":
        status = "PAID"
        amount, reference = getattr(obj, "amount_received", None), obj.id
    elif event.type == "checkout.session.async_payment_failed":
        status = "FAILED"
    elif event.type == "checkout.session.expired":
        status = "EXPIRED"
    else:
        return

    if status == "PAID" and (
        amount != _minor_units(payment.amount)
        or getattr(obj, "currency", "") != payment.currency.lower()
    ):
        logger.warning("Ignoring mismatched Stripe payment confirmation for %s", payment.id)
        return

    payment_store.apply_webhook(event.id, payment.id, status, getattr(reference, "id", reference))
