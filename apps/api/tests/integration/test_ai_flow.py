from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from slotsure.ai.safety import HANDOFF_REPLY, LOW_CONFIDENCE_REPLY
from slotsure.ai.schemas import RouteDecision
from slotsure.booking.engine import book_slot
from slotsure.workers.runner import dispatch_next_outbox, process_next_job


class FakeRouter:
    """Return queued route decisions and record whether Gemini was called."""

    def __init__(self, decisions: list[RouteDecision]) -> None:
        self.decisions = list(decisions)
        self.calls: list[tuple[str, dict]] = []

    def route(self, message_text, clinic_ctx, conversation_context):
        self.calls.append((message_text, conversation_context))
        if not self.decisions:
            raise AssertionError("FakeRouter received an unexpected LLM call")
        return self.decisions.pop(0)


class FakeChannelAdapter:
    """Capture outbound deliveries without contacting Twilio."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_text(self, to_e164: str, body: str) -> str:
        self.sent.append((to_e164, body))
        return f"SM_FAKE_{len(self.sent)}"


def enqueue_inbound(
    conn,
    clinic_id,
    patient_id,
    conversation_id,
    phone_e164,
    body,
) -> None:
    """Insert one inbound message and its pending processing job."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO messages
                (clinic_id, conversation_id, direction, body)
            VALUES (%s, %s, 'INBOUND', %s)
            RETURNING id
            """,
            (clinic_id, conversation_id, body),
        )
        message_id = cur.fetchone()[0]

        cur.execute(
            """
            INSERT INTO jobs (clinic_id, job_type, payload)
            VALUES (%s, 'PROCESS_INBOUND_MESSAGE', %s)
            """,
            (
                clinic_id,
                Jsonb(
                    {
                        "conversation_id": str(conversation_id),
                        "message_id": str(message_id),
                        "patient_id": str(patient_id),
                        "phone_e164": phone_e164,
                        "body": body,
                    }
                ),
            ),
        )


def create_conversation(conn, clinic_id, patient_id):
    """Create an active WhatsApp conversation for an AI flow test."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO conversations
                (clinic_id, patient_id, channel, state, context_json)
            VALUES (%s, %s, 'twilio_whatsapp', 'ACTIVE', '{}'::jsonb)
            RETURNING id
            """,
            (clinic_id, patient_id),
        )
        return cur.fetchone()[0]


def latest_outbound_body(conn, clinic_id, conversation_id):
    """Fetch the most recently created outbound message body."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT body
            FROM messages
            WHERE clinic_id = %s
              AND conversation_id = %s
              AND direction = 'OUTBOUND'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (clinic_id, conversation_id),
        )
        row = cur.fetchone()
        return row[0] if row else None


def test_faq_returns_clinic_info(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)

    router = FakeRouter([RouteDecision(intent="faq", confidence=0.96)])
    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "What is the consultation fee?",
    )

    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply is not None
    assert "Test Provider" in reply
    assert "₹" in reply

    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        assert cur.fetchone()[0] == "ACTIVE"
    assert len(router.calls) == 1


def test_two_turn_evening_slots_and_numeric_fast_path_booking(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)

    router = FakeRouter([
        RouteDecision(
            intent="check_slots",
            confidence=0.95,
            target_date="2026-12-21",
            time_of_day="evening",
        )
    ])

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "tomorrow evening slots?",
    )
    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply is not None
    assert "1. 04:00 PM – 04:45 PM" in reply

    with conn.cursor() as cur:
        cur.execute(
            "SELECT context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        context_json = cur.fetchone()[0]
    assert context_json["offered_slots"]

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "1",
    )
    assert process_next_job(conn, router=router) is True
    assert dispatch_next_outbox(conn, adapter) is True

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply is not None
    assert reply.startswith("Booked with")
    assert len(router.calls) == 1

    with conn.cursor() as cur:
        cur.execute(
            "SELECT context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        context_json = cur.fetchone()[0]
        assert context_json["offered_slots"] == []

        cur.execute(
            """
            SELECT count(*)
            FROM appointments
            WHERE clinic_id = %s AND status = 'CONFIRMED'
            """,
            (clinic_id,),
        )
        assert cur.fetchone()[0] == 1


def test_slot_race_during_booking_recovers_with_fresh_slots(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)

    router = FakeRouter([
        RouteDecision(
            intent="check_slots",
            confidence=0.95,
            target_date="2026-12-21",
            time_of_day="evening",
        )
    ])

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "tomorrow evening slots?",
    )
    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    with conn.cursor() as cur:
        cur.execute(
            "SELECT context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        offered_slots = cur.fetchone()[0]["offered_slots"]

    stolen_slot = offered_slots[0]
    stolen_start = datetime.fromisoformat(stolen_slot["start_at"])
    book_slot(
        conn,
        clinic_id,
        UUID(stolen_slot["provider_id"]),
        patient_id,
        UUID(stolen_slot["service_id"]),
        stolen_start,
    )

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "1",
    )
    assert process_next_job(conn, router=router) is True
    assert dispatch_next_outbox(conn, adapter) is True

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply is not None
    assert "That slot was just booked!" in reply
    assert "1." in reply

    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        assert cur.fetchone()[0] == "ACTIVE"


def test_medical_red_flag_bypasses_llm_and_hands_off(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)
    router = FakeRouter([])

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "My tooth has been bleeding since morning, what painkiller should I take?",
    )
    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    assert len(router.calls) == 0
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state, context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        state, context_json = cur.fetchone()
    assert state == "HUMAN_HANDOFF"
    assert context_json["handoff_reason"].startswith("medical_red_flag:")

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply == HANDOFF_REPLY


def test_low_confidence_hands_off_and_stays_silent_afterward(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)
    router = FakeRouter([
        RouteDecision(intent="faq", confidence=0.45)
    ])

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "Can you help with something weird?",
    )
    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    with conn.cursor() as cur:
        cur.execute(
            "SELECT state, context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        state, context_json = cur.fetchone()
    assert state == "HUMAN_HANDOFF"
    assert context_json["handoff_reason"] == "low_confidence"
    assert latest_outbound_body(conn, clinic_id, conversation_id) == LOW_CONFIDENCE_REPLY

    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM messages WHERE conversation_id = %s AND direction = 'OUTBOUND'",
            (conversation_id,),
        )
        outbound_before = cur.fetchone()[0]

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "Hello? Are you there?",
    )
    assert process_next_job(conn, router=router) is True
    assert dispatch_next_outbox(conn, adapter) is False

    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM messages WHERE conversation_id = %s AND direction = 'OUTBOUND'",
            (conversation_id,),
        )
        outbound_after = cur.fetchone()[0]
    assert outbound_after == outbound_before
    assert len(router.calls) == 1


def test_two_turn_reschedule_and_cancel(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    patient_id = test_db["patient_id"]
    provider_id = test_db["provider_id"]
    service_id = test_db["service_id"]
    conversation_id = create_conversation(conn, clinic_id, patient_id)

    old_start = datetime(2026, 12, 21, 16, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    old_appt_id = book_slot(
        conn,
        clinic_id,
        provider_id,
        patient_id,
        service_id,
        old_start,
    )

    router = FakeRouter([
        RouteDecision(
            intent="reschedule",
            confidence=0.95,
            target_date="2026-12-21",
        )
    ])
    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "I need to reschedule",
    )
    assert process_next_job(conn, router=router) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    with conn.cursor() as cur:
        cur.execute(
            "SELECT context_json FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        context_json = cur.fetchone()[0]
    assert context_json["pending_reschedule_appointment_id"]

    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "1",
    )
    assert process_next_job(conn, router=router) is True
    assert dispatch_next_outbox(conn, adapter) is True

    reply = latest_outbound_body(conn, clinic_id, conversation_id)
    assert reply is not None
    assert reply.startswith("Rescheduled")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT status FROM appointments WHERE id = %s",
            (old_appt_id,),
        )
        assert cur.fetchone()[0] == "CANCELLED"

        cur.execute(
            "SELECT count(*) FROM appointments WHERE clinic_id = %s AND status = 'CONFIRMED'",
            (clinic_id,),
        )
        assert cur.fetchone()[0] == 1

    router = FakeRouter([
        RouteDecision(intent="cancel", confidence=0.96)
    ])
    enqueue_inbound(
        conn,
        clinic_id,
        patient_id,
        conversation_id,
        "+919999999999",
        "Please cancel my appointment",
    )
    assert process_next_job(conn, router=router) is True
    assert dispatch_next_outbox(conn, adapter) is True

    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM appointments WHERE clinic_id = %s AND status = 'CONFIRMED'",
            (clinic_id,),
        )
        assert cur.fetchone()[0] == 0
