import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

from slotsure.booking.engine import SlotUnavailableError, book_slot
from slotsure.db.pool import get_connection


def test_five_threads_double_booking(test_db):
    # Release all workers together after each has opened its own connection.
    barrier = threading.Barrier(5, timeout=10)
    start_at = datetime(2024, 6, 3, 17, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    def attempt_booking():
        conn = get_connection()
        try:
            barrier.wait()
            return book_slot(
                conn,
                test_db["clinic_id"],
                test_db["provider_id"],
                test_db["patient_id"],
                test_db["service_id"],
                start_at,
            )
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=5) as executor:
        # Submit all identical booking attempts to the synchronized workers.
        futures = [executor.submit(attempt_booking) for _ in range(5)]

        successes = []
        unavailable_errors = []
        unexpected_errors = []

        # Classify successful bookings, expected conflicts, and other failures.
        for future in futures:
            error = future.exception()
            if isinstance(error, SlotUnavailableError):
                unavailable_errors.append(error)
            elif error is not None:
                unexpected_errors.append(error)
            else:
                successes.append(future.result())

    assert not unexpected_errors
    assert len(successes) == 1
    assert len(unavailable_errors) == 4

    conn = test_db["conn"]
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM appointments
            WHERE clinic_id = %s
              AND provider_id = %s
              AND status = 'CONFIRMED'
            """,
            (test_db["clinic_id"], test_db["provider_id"]),
        )
        confirmed_count = cur.fetchone()[0]

    assert confirmed_count == 1
