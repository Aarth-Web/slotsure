import json
import logging
import os
import time
from typing import Any, Protocol

import httpx

from slotsure.ai.schemas import ClinicContext, RouteDecision

logger = logging.getLogger(__name__)


class MessageRouter(Protocol):
    """Protocol for deterministic or model-backed message routers."""

    def route(
        self,
        message_text: str,
        clinic_ctx: ClinicContext,
        conversation_context: dict[str, Any],
    ) -> RouteDecision:
        """Return a typed route decision for an inbound message."""
        ...


class GeminiRouter:
    """Gemini-backed implementation of the MessageRouter protocol."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-3.5-flash-lite",
    ) -> None:
        # Resolve the API key explicitly first, then fall back to the environment.
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        self.model = model

    def route(
        self,
        message_text: str,
        clinic_ctx: ClinicContext,
        conversation_context: dict[str, Any],
    ) -> RouteDecision:
        """Call Gemini for a strict route decision, failing safely on any error."""
        try:
            if not self.api_key:
                raise RuntimeError("GEMINI_API_KEY is not set")

            offered_slots = conversation_context.get("offered_slots", [])
            system_prompt = f"""You route WhatsApp messages for a physiotherapy clinic.

Clinic context:
- Clinic name: {clinic_ctx.clinic_name}
- Timezone: {clinic_ctx.timezone}
- Today's local date: {clinic_ctx.local_today}

Providers:
{json.dumps(clinic_ctx.providers, ensure_ascii=False, default=str)}

Services:
{json.dumps(clinic_ctx.services, ensure_ascii=False)}

Currently offered slots:
{json.dumps(offered_slots, ensure_ascii=False, default=str)}

Resolve relative dates such as tomorrow, kal, or this Friday into exact YYYY-MM-DD dates using today's local date and timezone. Return only JSON with exactly these fields:
- intent: one of faq, check_slots, book, reschedule, cancel, escalate_human
- confidence: number between 0.0 and 1.0
- target_date: YYYY-MM-DD or null
- preferred_time: HH:MM or null
- time_of_day: morning, evening, or null
- provider_name: string or null
- service_name: string or null
- slot_choice: 1-based integer when the patient chooses from offered_slots, or null
- reason: string or null

Safety rules:
- If the user asks for medical advice, symptoms triage, or a human, return intent escalate_human and confidence 1.0.
- If the request is unclear or cannot be mapped confidently, return a low confidence below 0.8.
- If the user sends a simple greeting (e.g. "Hi", "Hello", "Hey", "Namaste", "Good morning"), return intent "faq" with confidence 0.95 so the clinic sends its welcome info and timings.
- When offered slots are present, interpret phrases such as "6 pm works" or "the second one" as book with preferred_time or slot_choice as appropriate.
- Never invent providers, services, dates, times, or slot choices that are absent from the provided context."""

            payload = {
                "systemInstruction": {
                    "parts": [{"text": system_prompt}],
                },
                "contents": [
                    {
                        "role": "user",
                        "parts": [{"text": message_text}],
                    }
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                },
            }

            response: httpx.Response | None = None
            for attempt in range(2):
                try:
                    response = httpx.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                        headers={"x-goog-api-key": self.api_key},
                        json=payload,
                        timeout=25.0,
                    )
                    if (
                        response.status_code in {429, 500, 502, 503, 504}
                        and attempt == 0
                    ):
                        logger.warning(
                            "Gemini returned %s; retrying once",
                            response.status_code,
                        )
                        time.sleep(1.0)
                        continue
                    break
                except (httpx.TimeoutException, httpx.ConnectError):
                    if attempt == 0:
                        logger.warning("Gemini request timed out; retrying once")
                        time.sleep(1.0)
                        continue
                    raise

            assert response is not None
            if response.is_error:
                raise RuntimeError(
                    f"Gemini API error {response.status_code}: {response.text}"
                )

            raw_json = response.json()["candidates"][0]["content"]["parts"][0]["text"]
            return RouteDecision.model_validate_json(raw_json)
        except Exception:
            logger.exception("Gemini route decision failed; escalating safely")
            return RouteDecision(
                intent="escalate_human",
                confidence=0.0,
                reason="router_error",
            )
