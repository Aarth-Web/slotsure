from datetime import datetime, timedelta
from uuid import UUID

import psycopg
from psycopg.types.range import Range


class SlotUnavailableError(Exception):
    pass


class AppointmentNotFoundError(Exception):
    pass


def book_slot(
    conn: psycopg.Connection,
    clinic_id: UUID,
    provider_id: UUID,
    patient_id: UUID,
    service_id: UUID,
    start_at: datetime,
) -> UUID:
    """Book an appointment slot for a service."""
    if start_at.tzinfo is None:
        raise ValueError("start_at must be a timezone-aware datetime.")

    try:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM providers
                WHERE clinic_id = %s AND id = %s
                FOR UPDATE
                """,
                (clinic_id, provider_id),
            )
            if cur.fetchone() is None:
                raise ValueError("Provider not found.")
                
            cur.execute(
                """
                SELECT duration_minutes
                FROM services
                WHERE clinic_id = %s AND id = %s
                """,
                (clinic_id, service_id),
            )
            result = cur.fetchone()
            if not result:
                raise ValueError("Service not found.")

            duration_minutes = result[0]
            end_at = start_at + timedelta(minutes=duration_minutes)
            slot_range = Range(start_at, end_at, bounds="[)")

            cur.execute(
                """
                SELECT 1
                FROM blocked_times
                WHERE clinic_id = %s AND provider_id = %s
                  AND blocked_range && %s
                """,
                (clinic_id, provider_id, slot_range),
            )
            if cur.fetchone():
                raise SlotUnavailableError(
                    "The requested slot is unavailable due to a blocked time."
                )

            cur.execute(
                """
                INSERT INTO appointments
                    (clinic_id, provider_id, patient_id, service_id, slot_range, status)
                VALUES (%s, %s, %s, %s, %s, 'CONFIRMED')
                RETURNING id
                """,
                (clinic_id, provider_id, patient_id, service_id, slot_range),
            )
            appointment_id = cur.fetchone()[0]
            return appointment_id
    except psycopg.errors.ExclusionViolation as exc:
        raise SlotUnavailableError(
            "The requested slot is unavailable due to a conflicting appointment."
        ) from exc


def cancel_appointment(
    conn: psycopg.Connection,
    clinic_id: UUID,
    appointment_id: UUID,
) -> None:
    """Cancel a confirmed appointment for a clinic."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            UPDATE appointments
            SET status = 'CANCELLED', updated_at = now()
            WHERE clinic_id = %s AND id = %s AND status = 'CONFIRMED'
            RETURNING id
            """,
            (clinic_id, appointment_id),
        )
        if cur.fetchone() is None:
            raise AppointmentNotFoundError(
                "The appointment does not exist or is not confirmed."
            )
