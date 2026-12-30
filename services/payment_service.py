from fastapi import HTTPException

from services.payment_store import PaymentRecord, payment_store


def get_payment(payment_id: str) -> PaymentRecord:
    payment = payment_store.get(payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    return payment
