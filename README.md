# Simple Stripe Test API

A small FastAPI app for learning Stripe Checkout and webhooks. It uses no database, Docker, frontend, IAM, or Order Service. Payment data is held in memory and is cleared when the API restarts.

## Stripe Environment Setup

1. Copy `.env.example` to `.env`.
2. Set `STRIPE_SECRET_KEY` to a test secret key (`sk_test_...`). The API rejects live keys.
3. Keep `STRIPE_WEBHOOK_SECRET` empty until you start Stripe CLI below. Never commit `.env`.
4. Start the API locally:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1
   ```

5. Open `http://127.0.0.1:8000/docs`.

## Stripe API Integration

The API uses Stripe's Python SDK to create a hosted Checkout Session. In Swagger, call `POST /api/payments`:

```json
{
  "order_id": "lesson-001",
  "amount": 5.00,
  "currency": "USD"
}
```

`order_id` is an optional test label. Currency can be `USD` or `KHR`. Minimums are `0.50 USD` and `100 KHR`. The response contains the payment ID and Stripe `checkout_url`.

## Payment Processing

Open the returned `checkout_url` and use Stripe test card `4242 4242 4242 4242`, any future expiry date, and any 3-digit CVC. To try error cases, use `4000 0000 0000 0002` for a decline or `4000 0025 0000 3155` for 3D Secure authentication.

The initial status is `PENDING`. Stripe's signed event updates it to `PAID`, `FAILED`, or `EXPIRED`; a return to the docs page alone does not prove payment.

## Webhook Integration

Install and authenticate Stripe CLI. In a separate terminal, forward events to the local webhook:

```powershell
stripe listen --events checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,checkout.session.expired --forward-to http://127.0.0.1:8000/api/payments/webhooks/stripe
```

Copy the `whsec_...` value printed by Stripe CLI into `.env` as `STRIPE_WEBHOOK_SECRET`, then restart FastAPI. The endpoint verifies `Stripe-Signature`, ignores duplicate event IDs, and checks payment ID, test label, amount, and currency before accepting success. A missing or invalid signature returns HTTP 400.

## Payment Management

- `POST /api/payments` — create a test Checkout Session
- `GET /api/payments/{id}` — read its in-memory status
- `POST /api/payments/webhooks/stripe` — verify and process Stripe events
- `GET /health` — health check

Use the payment ID returned by `POST /api/payments` with the GET endpoint. Restarting FastAPI clears all test payment and webhook records. This unauthenticated API is for local testing only; keep it bound to loopback and never expose it publicly.
