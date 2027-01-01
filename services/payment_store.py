from dataclasses import dataclass, field, replace
from decimal import Decimal
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException


@dataclass
class PaymentRecord:
    id: str
    order_id: str
    amount: Decimal
    currency: str
    method: str = "STRIPE"
    status: str = "PENDING"
    transaction_reference: str | None = None
    checkout_url: str | None = None
    creating: bool = True
    started_at: float = field(default_factory=monotonic)


class PaymentStore:
    def __init__(self) -> None:
        self._lock = Lock()
        self._payments: dict[str, PaymentRecord] = {}
        self._webhook_event_ids: set[str] = set()

    def reserve(self, order_id: str, amount: Decimal, currency: str) -> PaymentRecord:
        """Reuse a pending attempt and allow only one creator per order."""
        with self._lock:
            for payment in self._payments.values():
                if payment.order_id != order_id:
                    continue
                if payment.status == "PAID":
                    raise HTTPException(409, "This order has already been paid")
                if payment.status != "PENDING":
                    continue
                if (payment.amount, payment.currency) != (amount, currency):
                    raise HTTPException(409, "Pending order has a different amount or currency")
                if payment.checkout_url:
                    return replace(payment)
                if payment.creating:
                    raise HTTPException(409, "Checkout creation in progress. Retry the same order.")
                if monotonic() - payment.started_at >= 24 * 3600:
                    raise HTTPException(
                        409, "Check this order in Stripe before creating another session"
                    )
                payment.creating = True
                return replace(payment)

            payment = PaymentRecord(str(uuid4()), order_id, amount, currency)
            self._payments[payment.id] = payment
            return replace(payment)

    def get(self, payment_id: str) -> PaymentRecord | None:
        with self._lock:
            payment = self._payments.get(payment_id)
            return replace(payment) if payment else None

    def finish_creation(
        self,
        payment_id: str,
        *,
        session_id: str | None = None,
        checkout_url: str | None = None,
        rejected: bool = False,
    ) -> PaymentRecord:
        with self._lock:
            payment = self._payments[payment_id]
            payment.creating = False
            if checkout_url:
                payment.checkout_url = checkout_url
                if payment.transaction_reference is None:
                    payment.transaction_reference = session_id
            if rejected and payment.status == "PENDING":
                payment.status = "FAILED"
            return replace(payment)

    def apply_webhook(
        self,
        event_id: str,
        payment_id: str,
        status: str,
        reference: str | None,
    ) -> None:
        with self._lock:
            payment = self._payments.get(payment_id)
            if payment is None or event_id in self._webhook_event_ids:
                return
            self._webhook_event_ids.add(event_id)
            if payment.status == "PAID":
                return
            if status == "PAID" and any(
                other.order_id == payment.order_id and other.status == "PAID"
                for other in self._payments.values()
            ):
                if payment.status == "PENDING":
                    payment.status = "FAILED"
                return
            if status == "PAID" or payment.status == "PENDING":
                payment.status = status
                if reference:
                    payment.transaction_reference = reference


payment_store = PaymentStore()
