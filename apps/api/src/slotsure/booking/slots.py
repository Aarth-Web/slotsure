from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.range import Range


def get_available_slots(
    conn: psycopg.Connection,
    clinic_id: UUID,
    provider_id: UUID,
    target_date: date,
    service_id: UUID,
) -> list[tuple[datetime, datetime]]:
    """Get available slots for a clinic, provider, date, and service."""
    # Load the clinic timezone and requested service duration.
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.timezone, s.duration_minutes
            FROM clinics c
            JOIN services s ON s.clinic_id = c.id
            WHERE c.id = %s AND s.id = %s
            """,
            (clinic_id, service_id),
        )
        metadata = cur.fetchone()
        if not metadata:
            raise ValueError("Clinic or service not found.")

        day_of_week = target_date.weekday()
        # Load all provider work windows for the requested weekday in time order.
        cur.execute(
            """
            SELECT start_time, end_time
            FROM providers_hours
            WHERE clinic_id = %s AND provider_id = %s AND day_of_week = %s
            ORDER BY start_time ASC
            """,
            (clinic_id, provider_id, day_of_week),
        )
        provider_hours = cur.fetchall()
        if not provider_hours:
            return []

        # Convert the clinic timezone and service length for slot construction.
        clinic_timezone = metadata[0]
        # Use the clinic's local timezone for every candidate and query boundary.
        tz = ZoneInfo(clinic_timezone)
        duration_minutes = metadata[1]
        available_slots = []

        # Generate all possible slots within the provider's available hours.
        for start_time, end_time in provider_hours:
            window_start = datetime.combine(target_date, start_time, tzinfo=tz)
            window_end = datetime.combine(target_date, end_time, tzinfo=tz)
            slot_start = window_start

            while slot_start + timedelta(minutes=duration_minutes) <= window_end:
                slot_end = slot_start + timedelta(minutes=duration_minutes)
                available_slots.append((slot_start, slot_end))
                slot_start = slot_end

        day_start = datetime.combine(target_date, time.min, tzinfo=tz)
        # Use the next local midnight as the exclusive end of the day window.
        day_end = day_start + timedelta(days=1)
        day_range = Range(day_start, day_end, bounds="[)")

        # Filter out slots that fall within blocked times or existing appointments.
        cur.execute(
            """
            SELECT blocked_range
            FROM blocked_times
            WHERE clinic_id = %s AND provider_id = %s
              AND blocked_range && %s::tstzrange
            """,
            (clinic_id, provider_id, day_range),
        )
        blocked_ranges = cur.fetchall()

        cur.execute(
            """
            SELECT slot_range
            FROM appointments
            WHERE clinic_id = %s AND provider_id = %s
              AND status = 'CONFIRMED'
              AND slot_range && %s::tstzrange
            """,
            (clinic_id, provider_id, day_range),
        )
        confirmed_ranges = cur.fetchall()

        busy_ranges = [row[0] for row in blocked_ranges + confirmed_ranges]
        available_slots = [
            slot
            for slot in available_slots
            if not any(
                slot[0] < busy.upper and busy.lower < slot[1]
                for busy in busy_ranges
            )
        ]

    return available_slots

