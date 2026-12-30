from fastapi import FastAPI

from core.config import settings
from routers import payment


app = FastAPI(
    title=settings.APP_NAME,
    description="Local Stripe test API. Requires Stripe test-mode keys and must not be exposed publicly.",
    version="1.0.0",
    debug=settings.DEBUG,
)


# Register API routers
app.include_router(payment.router)
app.include_router(payment.stripe_router)

@app.get("/")
async def root():
    return {
        "message": "Stripe Payment API is running",
        "version": "1.0.0",
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
    }