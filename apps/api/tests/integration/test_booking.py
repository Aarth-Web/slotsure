from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from slotsure.booking.engine import (
    SlotUnavailableError,
    book_slot,
    cancel_appointment,
)
from slotsure.booking.slots import get_available_slots


# get_available_slots excludes both blocked_times and existing CONFIRMED bookings.
def test_get_available_slots_excludes_blocked_and_confirmed(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    provider_id = test_db["provider_id"]
    service_id = test_db["service_id"]
    patient_id = test_db["patient_id"]

    # Insert a blocked time for the provider
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO blocked_times (clinic_id, provider_id, blocked_range, reason)
            VALUES (
                %s,
                %s,
                tstzrange(
                    '2024-06-03 16:00:00+05:30',
                    '2024-06-03 17:00:00+05:30',
                    '[)'
                ),
                'Test blocked time'
            )
            """,
            (clinic_id, provider_id),
        )

        # Insert a confirmed appointment for the provider
        cur.execute(
            """
            INSERT INTO appointments (clinic_id, provider_id, patient_id, service_id, slot_range, status)
            VALUES (%s, %s, %s, %s, tstzrange('2024-06-03 17:00:00+05:30', '2024-06-03 17:45:00+05:30'), 'CONFIRMED')
            """,
            (clinic_id, provider_id, patient_id, service_id),
        )

    # Now fetch available slots for the same day
    target_date = date(2024, 6, 3)
    available_slots = get_available_slots(conn, clinic_id, provider_id, target_date, service_id)

    # The available slots should exclude the blocked and confirmed ranges.
    tz = ZoneInfo("Asia/Kolkata")
    assert available_slots == [
        (
            datetime(2024, 6, 3, 18, 15, tzinfo=tz),
            datetime(2024, 6, 3, 19, 0, tzinfo=tz),
        )
    ]

# Back-to-back bookings (17:00–17:45 and 17:45–18:30) both succeed.
def test_back_to_back_bookings(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    provider_id = test_db["provider_id"]
    service_id = test_db["service_id"]
    patient_id = test_db["patient_id"]

    # Book the first slot
    start_at_1 = datetime(2024, 6, 3, 17, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    appointment_id_1 = book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_1)
    assert appointment_id_1 is not None

    # Book the second slot immediately after the first
    start_at_2 = datetime(2024, 6, 3, 17, 45, tzinfo=ZoneInfo("Asia/Kolkata"))
    appointment_id_2 = book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_2)
    assert appointment_id_2 is not None


# Overlapping booking (17:30–18:15 against 17:00–17:45) raises SlotUnavailableError.
def test_overlapping_booking_raises_error(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    provider_id = test_db["provider_id"]
    service_id = test_db["service_id"]
    patient_id = test_db["patient_id"]

    # Book the first slot
    start_at_1 = datetime(2024, 6, 3, 17, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    appointment_id_1 = book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_1)
    assert appointment_id_1 is not None

    # Attempt to book an overlapping slot
    start_at_2 = datetime(2024, 6, 3, 17, 30, tzinfo=ZoneInfo("Asia/Kolkata"))

    with pytest.raises(SlotUnavailableError):
        book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_2)

# Cancelling 17:00–17:45 frees the slot to be booked again.
def test_cancelling_frees_slot(test_db):
    conn = test_db["conn"]
    clinic_id = test_db["clinic_id"]
    provider_id = test_db["provider_id"]
    service_id = test_db["service_id"]
    patient_id = test_db["patient_id"]

    # Book the first slot
    start_at_1 = datetime(2024, 6, 3, 17, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    appointment_id_1 = book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_1)
    assert appointment_id_1 is not None

    # Cancel the appointment
    cancel_appointment(conn, clinic_id, appointment_id_1)

    # Now attempt to book the same slot again
    appointment_id_2 = book_slot(conn, clinic_id, provider_id, patient_id, service_id, start_at_1)
    assert appointment_id_2 is not None
    assert appointment_id_2 != appointment_id_1