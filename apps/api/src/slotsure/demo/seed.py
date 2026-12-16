from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from psycopg.types.range import Range

from slotsure.booking.engine import book_slot
from slotsure.db.pool import get_connection

CLINIC_NAME = "Demo Physio Clinic"
CLINIC_TZ = "Asia/Kolkata"


def seed_demo() -> None:
    # Resolve the clinic timezone once for all seeded appointment timestamps.
    tz = ZoneInfo(CLINIC_TZ)

    with get_connection() as conn, conn.transaction():
        with conn.cursor() as cur:
            # Avoid duplicating demo data when the seed script is rerun.
            cur.execute(
                "SELECT id FROM clinics WHERE name = %s AND is_demo = TRUE",
                (CLINIC_NAME,),
            )
            existing = cur.fetchone()
            if existing:
                print(f"{CLINIC_NAME} already seeded ({existing[0]}). Skipping.")
                return

            cur.execute(
                """
                INSERT INTO clinics (name, timezone, is_demo)
                VALUES (%s, %s, TRUE)
                RETURNING id
                """,
                (CLINIC_NAME, CLINIC_TZ),
            )
            clinic_id = cur.fetchone()[0]

            # Create providers and retain IDs for their schedules and bookings.
            providers = []
            for name, speciality in [
                ("Dr. Ananya Kulkarni", "Orthopedic Physiotherapy"),
                ("Dr. Rohan Deshmukh", "Sports Rehab"),
            ]:
                cur.execute(
                    """
                    INSERT INTO providers (clinic_id, name, speciality)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (clinic_id, name, speciality),
                )
                providers.append(cur.fetchone()[0])

            # Mon–Sat working hours: morning (09:00–13:00) and evening (16:00–20:00)
            for provider_id in providers:
                for dow in range(6):
                    for start_t, end_t in [
                        (time(9, 0), time(13, 0)),
                        (time(16, 0), time(20, 0)),
                    ]:
                        cur.execute(
                            """
                            INSERT INTO providers_hours
                                (clinic_id, provider_id, day_of_week, start_time, end_time)
                            VALUES (%s, %s, %s, %s, %s)
                            """,
                            (clinic_id, provider_id, dow, start_t, end_t),
                        )

            # Add services and retain IDs for sample appointments.
            services = []
            for name, duration, fee in [
                ("Initial Physio Assessment", 45, 800),
                ("Follow-up Rehab Session", 30, 600),
                ("Sports Injury Therapy", 45, 1000),
            ]:
                cur.execute(
                    """
                    INSERT INTO services (clinic_id, name, duration_minutes, fee_inr)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (clinic_id, name, duration, fee),
                )
                services.append(cur.fetchone()[0])

            # Add example patients used by seeded appointments.
            patients = []
            for phone, name in [
                ("+919820100001", "Aarav Mehta"),
                ("+919820100002", "Priya Nair"),
                ("+919820100003", "Siddharth Joshi"),
                ("+919820100004", "Meera Iyer"),
                ("+919820100005", "Kabir Sharma"),
            ]:
                cur.execute(
                    """
                    INSERT INTO patients (clinic_id, phone_e164, name)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (clinic_id, phone, name),
                )
                patients.append(cur.fetchone()[0])

            # Seed lunch blocks and ~50% booked slots across the next 5 working days
            today = datetime.now(tz).date()
            booked = 0
            working_days = 0
            day_offset = 0

            while working_days < 5:
                # Advance through dates while skipping Sunday.
                day = today + timedelta(days=day_offset)
                day_offset += 1
                if day.weekday() == 6:  # Skip Sunday
                    continue
                working_days += 1

                lunch_start = datetime.combine(day, time(13, 0), tzinfo=tz)
                lunch_end = datetime.combine(day, time(14, 0), tzinfo=tz)
                for provider_id in providers:
                    cur.execute(
                        """
                        INSERT INTO blocked_times
                            (clinic_id, provider_id, blocked_range, reason)
                        VALUES (%s, %s, %s, 'Lunch break')
                        """,
                        (
                            clinic_id,
                            provider_id,
                            Range(lunch_start, lunch_end, bounds="[)"),
                        ),
                    )

                sample_starts = [
                    time(9, 0),
                    time(10, 30),
                    time(16, 0),
                    time(17, 30),
                ]
                for p_idx, provider_id in enumerate(providers):
                    for s_idx, slot_t in enumerate(sample_starts):
                        start_at = datetime.combine(day, slot_t, tzinfo=tz)
                        patient_id = patients[(working_days + p_idx + s_idx) % len(patients)]
                        service_id = services[(p_idx + s_idx) % len(services)]
                        book_slot(
                            conn,
                            clinic_id,
                            provider_id,
                            patient_id,
                            service_id,
                            start_at,
                        )
                        booked += 1

        print(f"Seeded {CLINIC_NAME} ({clinic_id}) with {booked} appointments.")


if __name__ == "__main__":
    seed_demo()