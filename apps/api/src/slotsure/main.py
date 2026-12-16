from fastapi import FastAPI

from .webhooks.twilio import router as twilio_router

# Create the API application and register webhook routes.
app = FastAPI(title="SlotSure API")
app.include_router(twilio_router)


@app.get("/health")
def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}