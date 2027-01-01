import hashlib
import hmac
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import stripe
from fastapi.testclient import TestClient

from core.config import settings
from main import app
from services.payment_store import PaymentStore


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.api = self.enterContext(TestClient(app))
        store = PaymentStore()
        for module in ("services.stripe_service", "routers.payment"):
            self.enterContext(patch(f"{module}.payment_store", store))
        for name, value in {
            "STRIPE_SECRET_KEY": "sk_test_local",
            "STRIPE_WEBHOOK_SECRET": "whsec_local",
            "STRIPE_RETURN_URL": "http://localhost:8000/docs?lang=en#details",
        }.items():
            self.enterContext(patch.object(settings, name, value))
        self.sdk = Mock()
        self.enterContext(patch("services.stripe_service._stripe_client", return_value=self.sdk))
        self.create = self.sdk.v1.checkout.sessions.create
        self.session = SimpleNamespace(id="cs_test_local", url="https://example.test/checkout")
        self.create.return_value = self.session
        self.body = {"order_id": "demo-1", "amount": "4000", "currency": "KHR"}

    def post(self, **updates):
        return self.api.post("/api/payments", json=self.body | updates)

    def webhook(self, payment, amount, event_id="evt_local", signature=True):
        event = {
            "id": event_id,
            "object": "event",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": self.session.id,
                    "object": "checkout.session",
                    "amount_total": amount,
                    "payment_intent": "pi_local",
                    "payment_status": "paid",
                    "currency": "khr",
                    "metadata": {"order_id": payment["order_id"], "payment_id": payment["id"]},
                }
            },
        }
        payload = json.dumps(event).encode()
        timestamp = str(int(time.time()))
        digest = hmac.new(b"whsec_local", timestamp.encode() + b"." + payload, hashlib.sha256)
        headers = (
            {"Stripe-Signature": f"t={timestamp},v1={digest.hexdigest()}"} if signature else {}
        )
        return self.api.post("/api/payments/webhooks/stripe", content=payload, headers=headers)

    def test_currency_and_checkout_parameters(self):
        for order, currency, amount, expected in (
            ("usd", "USD", "5.99", 599),
            ("khr", "KHR", "4000", 400000),
        ):
            response = self.post(order_id=order, currency=currency, amount=amount)
            self.assertEqual(response.status_code, 201)
            body, options = self.create.call_args.args
            self.assertEqual(body["line_items"][0]["price_data"]["unit_amount"], expected)
            self.assertEqual(options["idempotency_key"], response.json()["id"])
            self.assertEqual(body["payment_intent_data"]["metadata"], body["metadata"])
            url = urlsplit(body["success_url"])
            self.assertEqual(parse_qs(url.query)["lang"], ["en"])
            self.assertEqual(parse_qs(url.query)["result"], ["success"])
            self.assertEqual(url.fragment, "details")
        self.assertEqual(self.post(amount="4000.001").status_code, 422)
        self.assertEqual(self.create.call_count, 2)

    def test_uncertain_creation_reuses_key_and_exact_parameters(self):
        self.create.side_effect = [stripe.APIConnectionError("timeout"), self.session]
        first = self.post(order_id=None)
        self.assertEqual(first.status_code, 502)
        detail = first.json()["detail"]
        self.assertEqual(self.post(order_id=detail["order_id"], amount=5000).status_code, 409)
        retry = self.post(order_id=detail["order_id"])
        self.assertEqual(retry.json()["id"], detail["payment_id"])
        self.assertEqual(self.create.call_args_list[0], self.create.call_args_list[1])
        self.assertEqual(self.post(order_id=detail["order_id"]).json(), retry.json())
        self.assertEqual(self.create.call_count, 2)

    def test_inflight_request_creates_one_session(self):
        started, release = Event(), Event()

        def wait_for_retry(*args):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return self.session

        self.create.side_effect = wait_for_retry
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.post().status_code, 409)
            finally:
                release.set()
            self.assertEqual(pending.result().status_code, 201)
        self.assertEqual(self.create.call_count, 1)

    def test_aged_uncertain_key_requires_reconciliation(self):
        self.create.side_effect = stripe.APIConnectionError("timeout")
        self.assertEqual(self.post().status_code, 502)
        with patch("services.payment_store.monotonic", return_value=time.monotonic() + 86401):
            self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.create.call_count, 1)

    def test_definitive_rejection_allows_new_attempt(self):
        self.create.side_effect = [
            stripe.InvalidRequestError("invalid", "currency", http_status=400),
            self.session,
        ]
        self.assertEqual(self.post().status_code, 502)
        self.assertEqual(self.post().status_code, 201)
        self.assertNotEqual(
            self.create.call_args_list[0].args[1], self.create.call_args_list[1].args[1]
        )

    def test_signed_webhook_checks_amount_and_handles_redelivery(self):
        payment = self.post().json()
        url = "/api/payments/" + payment["id"]
        self.assertEqual(self.webhook(payment, 400000, signature=False).status_code, 400)
        self.assertEqual(self.webhook(payment, 4000, event_id="evt_mismatch").status_code, 200)
        self.assertEqual(self.api.get(url).json()["status"], "PENDING")
        for _ in range(2):
            self.assertEqual(self.webhook(payment, 400000).status_code, 200)
        confirmed = self.api.get(url).json()
        self.assertEqual(confirmed["status"], "PAID")
        self.assertEqual(confirmed["transaction_reference"], "pi_local")
        self.assertEqual(self.post().status_code, 409)
