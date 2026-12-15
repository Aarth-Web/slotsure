# Add a pytest fixture that connects via get_connection(), runs TRUNCATE clinics CASCADE for a clean slate, and inserts one test clinic (Asia/Kolkata), provider, 45-min service, patient, and Monday providers_hours (16:00–19:00).

import pytest

from slotsure.db.pool import get_connection


@pytest.fixture
def test_db():
    conn = get_connection()

    try:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("TRUNCATE clinics CASCADE")

            cur.execute(
                """
                INSERT INTO clinics (name, timezone)
                VALUES ('Test Clinic', 'Asia/Kolkata')
                RETURNING id
                """
            )
            clinic_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO providers (clinic_id, name, speciality)
                VALUES (%s, 'Test Provider', 'General Practice')
                RETURNING id
                """,
                (clinic_id,),
            )
            provider_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO services (clinic_id, name, duration_minutes, fee_inr)
                VALUES (%s, 'Test Service', 45, 0)
                RETURNING id
                """,
                (clinic_id,),
            )
            service_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO patients (clinic_id, phone_e164, name)
                VALUES (%s, '+919999999999', 'Test Patient')
                RETURNING id
                """,
                (clinic_id,),
            )
            patient_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO providers_hours
                    (clinic_id, provider_id, day_of_week, start_time, end_time)
                VALUES (%s, %s, 0, '16:00', '19:00')
                """,
                (clinic_id, provider_id),
            )

        yield {
            "conn": conn,
            "clinic_id": clinic_id,
            "provider_id": provider_id,
            "service_id": service_id,
            "patient_id": patient_id,
        }
    finally:
        conn.close()

