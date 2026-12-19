from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from slotsure.booking.engine import book_slot, cancel_appointment
from slotsure.desk import repository as repo
from slotsure.desk.schemas import (
    CancelAppointmentResponse,
    SimulatorSendRequest,
    WalkInRequest,
)


class DemoClinicNotFoundError(Exception):
    pass


class ConversationNotFoundError(Exception):
    pass


def _demo_clinic(cur):
    clinic = repo.get_demo_clinic(cur)
    if clinic is None:
        raise DemoClinicNotFoundError("Demo clinic not found")
    return clinic


def get_overview(conn: psycopg.Connection, target_date: date | None = None):
    with conn.transaction(), conn.cursor() as cur:
        clinic_id, name, tz_name, offset = _demo_clinic(cur)
        tz = ZoneInfo(tz_name)
        local_today = (
            (datetime.now(UTC) + timedelta(seconds=offset)).astimezone(tz).date()
        )
        target_date = target_date or local_today
        day_start = datetime.combine(target_date, time.min, tzinfo=tz)
        # The Desk shows the selected day and the following day.
        day_end = day_start + timedelta(days=2)
        cur.row_factory = dict_row
        return {
            "clinic": {
                "id": clinic_id,
                "name": name,
                "timezone": tz_name,
                "local_today": local_today,
                "target_date": target_date,
            },
            "providers": repo.list_providers(cur, clinic_id),
            "services": repo.list_services(cur, clinic_id),
            "appointments": repo.list_appointments(cur, clinic_id, day_start, day_end),
            "conversations": repo.list_conversations_with_messages(cur, clinic_id),
            "handoff_count": repo.count_handoffs(cur, clinic_id),
        }


def set_conversation_state(conn: psycopg.Connection, conversation_id: UUID, state: str):
    with conn.transaction(), conn.cursor() as cur:
        clinic_id = _demo_clinic(cur)[0]
        row = repo.update_conversation_state(cur, clinic_id, conversation_id, state)
        if row is None:
            raise ConversationNotFoundError("Conversation not found")
        return {"id": row[0], "state": row[1]}


def send_manual_reply(conn: psycopg.Connection, conversation_id: UUID, body: str):
    with conn.transaction(), conn.cursor() as cur:
        clinic_id = _demo_clinic(cur)[0]
        row = repo.get_conversation_channel_and_phone(cur, clinic_id, conversation_id)
        if row is None:
            raise ConversationNotFoundError("Conversation not found")
        channel, phone = row
        message_id = repo.insert_message(
            cur, clinic_id, conversation_id, "OUTBOUND", body
        )
        queued = channel == "twilio_whatsapp"
        if queued:
            repo.insert_outbox(
                cur, clinic_id, conversation_id, channel, phone, body, message_id
            )
        repo.touch_conversation(cur, clinic_id, conversation_id)
        return {
            "message_id": message_id,
            "channel": channel,
            "queued_for_delivery": queued,
        }


def create_walkin_appointment(conn: psycopg.Connection, req: WalkInRequest):
    with conn.transaction(), conn.cursor() as cur:
        clinic_id = _demo_clinic(cur)[0]
        patient_id = repo.upsert_patient(
            cur, clinic_id, req.patient_name, req.patient_phone_e164
        )
        appointment_id = book_slot(
            conn, clinic_id, req.provider_id, patient_id, req.service_id, req.start_at
        )
        return {"appointment_id": appointment_id, "status": "CONFIRMED"}


def cancel_desk_appointment(conn: psycopg.Connection, appointment_id: UUID):
    with conn.transaction(), conn.cursor() as cur:
        clinic_id = _demo_clinic(cur)[0]
        cancel_appointment(conn, clinic_id, appointment_id)
        return CancelAppointmentResponse(appointment_id=appointment_id)


def send_simulator_message(conn: psycopg.Connection, req: SimulatorSendRequest):
    return store_inbound_message(
        conn,
        channel="web_simulator",
        phone=req.phone_e164,
        name=req.patient_name,
        body=req.body,
    )


def store_inbound_message(
    conn: psycopg.Connection,
    *,
    channel: str,
    phone: str,
    name: str | None,
    body: str,
    message_sid: str | None = None,
):
    """Persist one inbound turn atomically for either the simulator or Twilio."""
    with conn.transaction(), conn.cursor() as cur:
        clinic_id = _demo_clinic(cur)[0]
        patient_id = repo.upsert_patient(cur, clinic_id, name, phone)
        conversation_id = repo.find_or_create_conversation(
            cur, clinic_id, patient_id, channel
        )
        message_id = repo.insert_message(
            cur,
            clinic_id,
            conversation_id,
            "INBOUND",
            body,
            external_message_id=message_sid,
        )
        if message_id is None:
            return None  # Duplicate provider webhook.
        payload = {
            "clinic_id": str(clinic_id),
            "conversation_id": str(conversation_id),
            "message_id": str(message_id),
            "patient_id": str(patient_id),
            "channel": channel,
            "body": body,
            "phone_e164": phone,
        }
        job_id = repo.enqueue_inbound_job(cur, clinic_id, payload)
        return {
            "conversation_id": conversation_id,
            "message_id": message_id,
            "job_id": job_id,
            "status": "QUEUED",
        }
