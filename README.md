# Stripe Checkout FastAPI Demo

Create a hosted Stripe Checkout Session, pay with a test card, and read the payment status after a signed webhook arrives. The demo supports USD and Cambodian riel (KHR).

## Run locally

Use Python 3.12 or later and `uv`. In PowerShell, run the following from the repository root.

```powershell
uv sync --locked
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

For a pip-managed virtual environment, install the same runtime dependencies with `python -m pip install -r requirements.txt`.

Set `STRIPE_SECRET_KEY` in `.env` to a Stripe test secret key starting with `sk_test_`. To receive payment updates, authenticate the Stripe CLI with `stripe login` and run this listener in a separate terminal.

```powershell
stripe listen --events checkout.session.completed,checkout.session.async_payment_succeeded,checkout.session.async_payment_failed,checkout.session.expired,payment_intent.succeeded --forward-to http://127.0.0.1:8000/api/payments/webhooks/stripe
```

Set `STRIPE_WEBHOOK_SECRET` in `.env` to the signing secret printed by that listener. Then start one local API process and open [Swagger UI](http://127.0.0.1:8000/docs).

```powershell
uv run uvicorn main:app --host 127.0.0.1
```

The payment store, order reservations, and processed webhook IDs live in memory. A reload or restart clears them. Check the Stripe test Dashboard for any outstanding sessions before retrying an order after a restart. [Stripe CLI webhook guide](https://docs.stripe.com/webhooks)

## Make a test payment

Send a unique order ID so you can repeat the request if the connection drops. Omit it for a one-off test to have the API generate one.

```powershell
$api = 'http://127.0.0.1:8000'
$body = @{ order_id='lesson-001'; amount='4000'; currency='KHR' } | ConvertTo-Json
$payment = Invoke-RestMethod -Method Post -Uri "$api/api/payments" -ContentType 'application/json' -Body $body
$payment.checkout_url
```

Open the returned URL. Use test card `4242 4242 4242 4242`, a future expiry, and any three-digit CVC. Stripe redirects the browser to `STRIPE_RETURN_URL`, which defaults to the local Swagger page. The signed webhook updates the payment record. [Stripe test cards](https://docs.stripe.com/testing) · [Checkout fulfillment](https://docs.stripe.com/payments/checkout/fulfill-orders)

```powershell
Invoke-RestMethod -Uri "$api/api/payments/$($payment.id)"
```

Amounts in the request are major units. The API accepts up to two decimal places and sends integer minor units to Stripe. For example, USD 5.99 becomes `599` and KHR 4,000 becomes `400000`. The demo minimums are USD 0.50 and KHR 100. The API accepts up to 12 digits in minor units. Stripe applies the limits for the payment method and settlement currency. [Stripe currency rules](https://docs.stripe.com/currencies)

## Routes

| Method | Path | Result |
| --- | --- | --- |
| POST | `/api/payments` | Create a Checkout Session or retrieve the existing pending Checkout URL for the same order and amount. |
| GET | `/api/payments/{payment_id}` | Return the payment amount, currency, status, transaction reference, and Checkout URL. |
| POST | `/api/payments/webhooks/stripe` | Process signed Stripe events. The existing alias `/api/stripe/webhook` also works. |
| GET | `/health` | Check the local API process. |
| GET | `/` | Return the service name and version. |

Payments start as `PENDING`. Successful payments move to `PAID` after the webhook matches the order, payment ID, amount, and currency. An asynchronous failure gives `FAILED`, and a session expiry gives `EXPIRED`. Repeated webhook deliveries preserve the recorded result.

## Retry a Checkout request

If Checkout creation returns HTTP 502 with an unknown outcome, send the same `order_id`, `amount`, and `currency`. The error includes the order and payment IDs. The running API retries with the original Stripe idempotency key. A simultaneous request, conflicting amount, or already-paid order returns HTTP 409. After 24 hours, an unresolved creation requires checking the Stripe test Dashboard before attempting another session. [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests)

## Run the offline tests

```powershell
uv run python -m unittest discover -s tests -v
```

The suite mocks Checkout creation and verifies locally signed webhook payloads with the installed Stripe SDK. It covers USD and KHR amounts, uncertain outcomes, simultaneous requests, and repeated events.
