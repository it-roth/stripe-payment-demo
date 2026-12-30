from dataclasses import dataclass, replace
from decimal import Decimal
from threading import RLock

from fastapi import HTTPException


@dataclass
class PaymentRecord:
    id: str
    order_id: str
    amount: Decimal
    currency: str
    method: str
    status: str
    transaction_reference: str | None
    checkout_url: str | None


class PaymentStore:
    def __init__(self) -> None:
        self._lock = RLock()
        self._payments: dict[str, PaymentRecord] = {}
        self._webhook_event_ids: set[str] = set()

    def clear(self) -> None:
        with self._lock:
            self._payments.clear()
            self._webhook_event_ids.clear()

    def create(self, payment: PaymentRecord) -> PaymentRecord:
        with self._lock:
            for existing in self._payments.values():
                if existing.order_id != payment.order_id:
                    continue
                if existing.status == "PAID":
                    raise HTTPException(status_code=409, detail="This order has already been paid")
                if existing.status == "PENDING":
                    raise HTTPException(status_code=409, detail="This order already has a pending payment")
            self._payments[payment.id] = replace(payment)
            return replace(payment)

    def get(self, payment_id: str) -> PaymentRecord | None:
        with self._lock:
            payment = self._payments.get(payment_id)
            return replace(payment) if payment else None

    def set_checkout_session(
        self,
        payment_id: str,
        reference: str,
        checkout_url: str,
    ) -> PaymentRecord:
        with self._lock:
            payment = self._payments.get(payment_id)
            if payment is None:
                raise HTTPException(status_code=404, detail="Payment not found")
            payment.transaction_reference = reference
            payment.checkout_url = checkout_url
            return replace(payment)

    def update_pending(
        self,
        payment_id: str,
        status: str,
        reference: str | None = None,
    ) -> PaymentRecord:
        with self._lock:
            payment = self._payments.get(payment_id)
            if payment is None:
                raise HTTPException(status_code=404, detail="Payment not found")
            if payment.status == "PENDING":
                payment.status = status
                if reference:
                    payment.transaction_reference = reference
            return replace(payment)

    def apply_webhook(
        self,
        event_id: str,
        payment_id: str | None,
        status: str | None,
        reference: str | None,
        success_matches: bool,
    ) -> PaymentRecord | None:
        with self._lock:
            duplicate_event = event_id in self._webhook_event_ids
            self._webhook_event_ids.add(event_id)
            payment = self._payments.get(payment_id) if payment_id else None
            if payment is None or status is None:
                return None
            if status == "PAID" and not success_matches:
                return None
            if status == "PAID":
                already_paid = any(
                    item.id != payment.id
                    and item.order_id == payment.order_id
                    and item.status == "PAID"
                    for item in self._payments.values()
                )
                if already_paid:
                    if payment.status == "PENDING":
                        payment.status = "FAILED"
                    return None
                if payment.status == "PAID":
                    return replace(payment)
            elif payment.status == "PAID":
                return None
            if duplicate_event:
                return None
            payment.status = status
            if reference:
                payment.transaction_reference = reference
            return replace(payment) if status == "PAID" else None

    def webhook_event_count(self) -> int:
        with self._lock:
            return len(self._webhook_event_ids)


payment_store = PaymentStore()
