from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg

from slotsure.ai.router import MessageRouter
from slotsure.ai.safety import (
    HANDOFF_REPLY,
    LOW_CONFIDENCE_REPLY,
    detect_medical_red_flag,
)
from slotsure.ai.schemas import ClinicContext, RouteDecision, TurnResult
from slotsure.booking.engine import (
    SlotUnavailableError,
    book_slot,
    cancel_appointment,
)
from slotsure.booking.slots import get_available_slots


def load_clinic_context(
    conn: psycopg.Connection,
    clinic_id: UUID,
) -> ClinicContext:
    """Load the clinic metadata needed by the AI message router."""
    with conn.cursor() as cur:
        # Load clinic name, timezone, and synthetic clock offset.
        cur.execute(
            """
            SELECT name, timezone, clock_offset_seconds
            FROM clinics
            WHERE id = %s
            """,
            (clinic_id,),
        )
        clinic_row = cur.fetchone()
        if clinic_row is None:
            raise ValueError("Clinic not found")

        clinic_name, tz_name, clock_offset_seconds = clinic_row

        # Apply the clinic zone and offset to determine the local booking date.
        tz = ZoneInfo(tz_name)
        local_now = datetime.now(tz) + timedelta(seconds=clock_offset_seconds)
        local_today = local_now.date().isoformat()

        # Load active providers in deterministic name order.
        cur.execute(
            """
            SELECT id, name, speciality
            FROM providers
            WHERE clinic_id = %s AND is_active = TRUE
            ORDER BY name
            """,
            (clinic_id,),
        )
        providers = [
            {
                "id": str(provider_id),
                "name": name,
                "speciality": speciality,
            }
            for provider_id, name, speciality in cur.fetchall()
        ]

        # Load services in a stable price/name order.
        cur.execute(
            """
            SELECT id, name, duration_minutes, fee_inr
            FROM services
            WHERE clinic_id = %s
            ORDER BY fee_inr, name
            """,
            (clinic_id,),
        )
        services = [
            {
                "id": str(service_id),
                "name": name,
                "duration_minutes": duration_minutes,
                "fee_inr": fee_inr,
            }
            for service_id, name, duration_minutes, fee_inr in cur.fetchall()
        ]

    return ClinicContext(
        clinic_name=clinic_name,
        timezone=tz_name,
        local_today=local_today,
        providers=providers,
        services=services,
    )


def route_message(
    message_text: str,
    clinic_ctx: ClinicContext,
    conversation_context: dict[str, Any],
    router: MessageRouter,
) -> tuple[RouteDecision | None, TurnResult | None]:
    """Route one patient message through safety, fast-path, or Gemini logic."""
    # Run the deterministic medical and medication safety gate before the LLM.
    flag = detect_medical_red_flag(message_text)
    if flag is not None:
        return None, TurnResult(
            reply_text=HANDOFF_REPLY,
            next_state="HUMAN_HANDOFF",
            context_json={
                **conversation_context,
                "handoff_reason": f"medical_red_flag:{flag}",
            },
        )

    offered_slots = conversation_context.get("offered_slots")
    if offered_slots:
        stripped_message = message_text.strip()
        # A numeric reply is an unambiguous 1-based choice from the offered list.
        if stripped_message.isdigit():
            return RouteDecision(
                intent="book",
                confidence=1.0,
                slot_choice=int(stripped_message),
            ), None

    # Call the injected router implementation; this call is network work, outside DB transactions.
    decision = router.route(
        message_text,
        clinic_ctx,
        conversation_context,
    )

    if decision.intent == "escalate_human" or decision.confidence < 0.8:
        return None, TurnResult(
            reply_text=LOW_CONFIDENCE_REPLY,
            next_state="HUMAN_HANDOFF",
            context_json={
                **conversation_context,
                "handoff_reason": decision.reason or (
                    "requested_human"
                    if decision.intent == "escalate_human"
                    else "low_confidence"
                ),
            },
        )

    return decision, None


def _parse_target_date(value: str | None, local_today: str) -> date:
    """Parse an ISO date, falling back to tomorrow in the clinic timezone."""
    try:
        if value:
            return date.fromisoformat(value)
    except ValueError:
        pass

    today = date.fromisoformat(local_today)
    return today + timedelta(days=1)


def _provider_for_decision(
    clinic_ctx: ClinicContext,
    provider_name: str | None,
) -> dict[str, str]:
    """Match a provider by case-insensitive name substring."""
    if provider_name:
        needle = provider_name.strip().lower()
        for provider in clinic_ctx.providers:
            if needle in provider["name"].lower():
                return provider
    return clinic_ctx.providers[0]


def _service_for_decision(
    clinic_ctx: ClinicContext,
    service_name: str | None,
) -> dict[str, Any]:
    """Match a service by case-insensitive name substring."""
    if service_name:
        needle = service_name.strip().lower()
        for service in clinic_ctx.services:
            if needle in service["name"].lower():
                return service
    return clinic_ctx.services[0]


def _format_time(value: datetime) -> str:
    """Format a datetime for patient-facing 12-hour text."""
    return value.strftime("%I:%M %p")


def check_slots(
    conn: psycopg.Connection,
    clinic_id: UUID,
    clinic_ctx: ClinicContext,
    conversation_context: dict[str, Any],
    decision: RouteDecision,
) -> TurnResult:
    """Resolve provider/service and return a numbered list of real slots."""
    target_date = _parse_target_date(decision.target_date, clinic_ctx.local_today)
    provider = _provider_for_decision(clinic_ctx, decision.provider_name)
    service = _service_for_decision(clinic_ctx, decision.service_name)

    slots = get_available_slots(
        conn,
        clinic_id,
        UUID(provider["id"]),
        target_date,
        UUID(service["id"]),
    )

    time_fallback_note = ""
    if decision.time_of_day == "morning":
        filtered = [slot for slot in slots if slot[0].hour < 13]
        if filtered:
            slots = filtered
        else:
            time_fallback_note = " No morning slots were available, so here are open times for the whole day."
    elif decision.time_of_day == "evening":
        filtered = [slot for slot in slots if slot[0].hour >= 13]
        if filtered:
            slots = filtered
        else:
            time_fallback_note = " No evening slots were available, so here are open times for the whole day."
    elif decision.preferred_time:
        try:
            pref_t = datetime.strptime(decision.preferred_time, "%H:%M").time()
            filtered = [slot for slot in slots if slot[0].time() >= pref_t]
            if filtered:
                slots = filtered
            else:
                time_fallback_note = (
                    f" No slots were available at or after {decision.preferred_time}, "
                    "so here are open times for the whole day."
                )
        except ValueError:
            pass

    slots = slots[:5]
    offered_slots: list[dict[str, Any]] = []
    lines: list[str] = []

    if not slots:
        reply_text = (
            f"No open {service['name']} slots are available on "
            f"{target_date.isoformat()} with {provider['name']}.{time_fallback_note}"
        )
        return TurnResult(
            reply_text=reply_text,
            next_state="ACTIVE",
            context_json={**conversation_context, "offered_slots": []},
        )

    for index, (start_at, end_at) in enumerate(slots, start=1):
        label = f"{_format_time(start_at)} – {_format_time(end_at)}"
        lines.append(f"{index}. {label}")
        offered_slots.append(
            {
                "provider_id": provider["id"],
                "provider_name": provider["name"],
                "service_id": service["id"],
                "service_name": service["name"],
                "fee_inr": service["fee_inr"],
                "start_at": start_at.isoformat(),
                "label": label,
            }
        )

    reply_text = (
        f"Open slots for {service['name']} with {provider['name']} on "
        f"{target_date.isoformat()}:\n" + "\n".join(lines)
        + time_fallback_note
        + "\nReply with a number (e.g. 1) to book."
    )
    return TurnResult(
        reply_text=reply_text,
        next_state="ACTIVE",
        context_json={**conversation_context, "offered_slots": offered_slots},
    )


def _resolve_booking_slot(
    clinic_ctx: ClinicContext,
    conversation_context: dict[str, Any],
    decision: RouteDecision,
) -> dict[str, Any] | None:
    """Resolve a slot from a numbered choice, offered preferred time, or explicit date/time."""
    offered_slots = conversation_context.get("offered_slots", [])

    if decision.slot_choice:
        index = decision.slot_choice - 1
        if 0 <= index < len(offered_slots):
            slot = offered_slots[index]
            return {
                **slot,
                "start_at": datetime.fromisoformat(slot["start_at"]),
            }

    if decision.preferred_time and offered_slots:
        for slot in offered_slots:
            start_at = datetime.fromisoformat(slot["start_at"])
            if start_at.strftime("%H:%M") == decision.preferred_time:
                return {**slot, "start_at": start_at}

    if decision.target_date and decision.preferred_time:
        try:
            target_date = date.fromisoformat(decision.target_date)
            preferred_time = datetime.strptime(decision.preferred_time, "%H:%M").time()
        except ValueError:
            return None

        tz = ZoneInfo(clinic_ctx.timezone)
        start_at = datetime.combine(target_date, preferred_time, tzinfo=tz)
        provider = _provider_for_decision(clinic_ctx, decision.provider_name)
        service = _service_for_decision(clinic_ctx, decision.service_name)
        return {
            "provider_id": provider["id"],
            "provider_name": provider["name"],
            "service_id": service["id"],
            "service_name": service["name"],
            "fee_inr": service["fee_inr"],
            "start_at": start_at,
            "label": _format_time(start_at),
        }

    return None


def execute_decision(
    conn: psycopg.Connection,
    clinic_id: UUID,
    patient_id: UUID,
    clinic_ctx: ClinicContext,
    conversation_context: dict[str, Any],
    decision: RouteDecision,
) -> TurnResult:
    """Execute a validated actionable intent inside the caller's DB transaction."""
    if decision.intent == "faq":
        provider_lines = [
            f"- {provider['name']} ({provider['speciality']})"
            for provider in clinic_ctx.providers
        ]
        service_lines = [
            f"- {service['name']} (₹{service['fee_inr']})"
            for service in clinic_ctx.services
        ]
        reply_text = (
            f"{clinic_ctx.clinic_name} — timings: Mon–Sat, 9:00 AM–1:00 PM & 4:00 PM–8:00 PM.\n"
            "Doctors:\n" + "\n".join(provider_lines)
            + "\nServices:\n" + "\n".join(service_lines)
            + "\nReply with a day and time (e.g. 'tomorrow evening') to see open slots."
        )
        return TurnResult(
            reply_text=reply_text,
            next_state="ACTIVE",
            context_json={**conversation_context},
        )

    if decision.intent == "check_slots":
        return check_slots(
            conn,
            clinic_id,
            clinic_ctx,
            conversation_context,
            decision,
        )

    if decision.intent == "cancel":
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slot_range
                FROM appointments
                WHERE clinic_id = %s
                  AND patient_id = %s
                  AND status = 'CONFIRMED'
                ORDER BY lower(slot_range) ASC
                LIMIT 1
                """,
                (clinic_id, patient_id),
            )
            appointment_row = cur.fetchone()

        if appointment_row is None:
            context_json = {**conversation_context}
            context_json.pop("pending_reschedule_appointment_id", None)
            return TurnResult(
                reply_text="No confirmed appointment was found to cancel.",
                next_state="ACTIVE",
                context_json=context_json,
            )

        appt_id = appointment_row[0]
        cancel_appointment(conn, clinic_id, appt_id)
        context_json = {**conversation_context}
        context_json.pop("last_appointment_id", None)
        context_json.pop("pending_reschedule_appointment_id", None)
        return TurnResult(
            reply_text="Your confirmed appointment has been cancelled.",
            next_state="ACTIVE",
            context_json=context_json,
        )

    if decision.intent == "reschedule":
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slot_range
                FROM appointments
                WHERE clinic_id = %s
                  AND patient_id = %s
                  AND status = 'CONFIRMED'
                ORDER BY lower(slot_range) ASC
                LIMIT 1
                """,
                (clinic_id, patient_id),
            )
            old_appointment = cur.fetchone()

        if old_appointment is None:
            return TurnResult(
                reply_text="No confirmed appointment was found to reschedule.",
                next_state="ACTIVE",
                context_json={**conversation_context},
            )

        old_appt_id = old_appointment[0]
        has_new_time = (
            decision.slot_choice is not None
            or decision.preferred_time is not None
            or decision.target_date is not None
        )

        if not has_new_time:
            result = check_slots(
                conn,
                clinic_id,
                clinic_ctx,
                conversation_context,
                decision,
            )
            context_json = dict(result.context_json)
            context_json["pending_reschedule_appointment_id"] = str(old_appt_id)
            return TurnResult(
                reply_text=result.reply_text,
                next_state="ACTIVE",
                context_json=context_json,
            )

        slot = _resolve_booking_slot(
            clinic_ctx,
            conversation_context,
            decision,
        )
        if slot is None:
            result = check_slots(
                conn,
                clinic_id,
                clinic_ctx,
                conversation_context,
                decision,
            )
            context_json = dict(result.context_json)
            context_json["pending_reschedule_appointment_id"] = str(old_appt_id)
            return TurnResult(
                reply_text=result.reply_text,
                next_state="ACTIVE",
                context_json=context_json,
            )

        try:
            new_appt_id = book_slot(
                conn,
                clinic_id,
                UUID(slot["provider_id"]),
                patient_id,
                UUID(slot["service_id"]),
                slot["start_at"],
            )
        except SlotUnavailableError:
            fallback_decision = decision.model_copy(
                update={"target_date": slot["start_at"].date().isoformat()}
            )
            result = check_slots(
                conn,
                clinic_id,
                clinic_ctx,
                conversation_context,
                fallback_decision,
            )
            fallback_context = dict(result.context_json)
            fallback_context["pending_reschedule_appointment_id"] = str(old_appt_id)
            return TurnResult(
                reply_text="That slot was just booked! Here are the next open times:\n"
                + result.reply_text,
                next_state="ACTIVE",
                context_json=fallback_context,
            )

        cancel_appointment(conn, clinic_id, old_appt_id)
        context_json = {
            **conversation_context,
            "last_appointment_id": str(new_appt_id),
            "offered_slots": [],
        }
        context_json.pop("pending_reschedule_appointment_id", None)
        start_at = slot["start_at"]
        return TurnResult(
            reply_text=(
                f"Rescheduled to {slot['provider_name']} for {slot['service_name']} on "
                f"{start_at.strftime('%Y-%m-%d')} at {_format_time(start_at)} "
                f"(₹{slot['fee_inr']})."
            ),
            next_state="ACTIVE",
            context_json=context_json,
        )

    if decision.intent == "book":
        slot = _resolve_booking_slot(
            clinic_ctx,
            conversation_context,
            decision,
        )
        if slot is None:
            return check_slots(
                conn,
                clinic_id,
                clinic_ctx,
                conversation_context,
                decision,
            )

        try:
            appt_id = book_slot(
                conn,
                clinic_id,
                UUID(slot["provider_id"]),
                patient_id,
                UUID(slot["service_id"]),
                slot["start_at"],
            )
        except SlotUnavailableError:
            fallback_decision = decision.model_copy(
                update={"target_date": slot["start_at"].date().isoformat()}
            )
            result = check_slots(
                conn,
                clinic_id,
                clinic_ctx,
                conversation_context,
                fallback_decision,
            )
            return TurnResult(
                reply_text="That slot was just booked! Here are the next open times:\n"
                + result.reply_text,
                next_state="ACTIVE",
                context_json=result.context_json,
            )

        pending_old_id = conversation_context.get("pending_reschedule_appointment_id")
        if pending_old_id:
            cancel_appointment(conn, clinic_id, UUID(pending_old_id))

        context_json = {
            **conversation_context,
            "last_appointment_id": str(appt_id),
            "offered_slots": [],
        }
        context_json.pop("pending_reschedule_appointment_id", None)
        start_at = slot["start_at"]
        action = "Rescheduled" if pending_old_id else "Booked"
        return TurnResult(
            reply_text=(
                f"{action} with {slot['provider_name']} for {slot['service_name']} on "
                f"{start_at.strftime('%Y-%m-%d')} at {_format_time(start_at)} "
                f"(₹{slot['fee_inr']})."
            ),
            next_state="ACTIVE",
            context_json=context_json,
        )

    return TurnResult(
        reply_text="I could not determine how to handle that request.",
        next_state="HUMAN_HANDOFF",
        context_json={**conversation_context},
    )
