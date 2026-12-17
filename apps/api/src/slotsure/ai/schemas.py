from typing import Any, Literal

from pydantic import BaseModel, Field

Intent = Literal[
    "faq",
    "check_slots",
    "book",
    "reschedule",
    "cancel",
    "escalate_human",
]


class RouteDecision(BaseModel):
    """Typed routing decision produced by the language model."""

    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    target_date: str | None = None
    preferred_time: str | None = None
    time_of_day: Literal["morning", "evening"] | None = None
    provider_name: str | None = None
    service_name: str | None = None
    slot_choice: int | None = None
    reason: str | None = None


class ClinicContext(BaseModel):
    """Clinic metadata supplied to the language-model router."""

    clinic_name: str
    timezone: str
    local_today: str
    providers: list[dict[str, str]]
    services: list[dict[str, Any]]


class TurnResult(BaseModel):
    """Model-generated reply and conversation state update."""

    reply_text: str
    next_state: Literal["ACTIVE", "HUMAN_HANDOFF"] = "ACTIVE"
    context_json: dict[str, Any]
