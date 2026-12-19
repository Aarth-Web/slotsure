from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from slotsure.desk.routes import router as desk_router

from .webhooks.twilio import router as twilio_router

# Create the API application.
app = FastAPI(title="SlotSure API")

# Allow requests from the local Next.js development server.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Desk-Key", "X-Desk-API-Key"],
)

# Register API routers.
app.include_router(twilio_router)
app.include_router(desk_router)


@app.get("/health")
def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}