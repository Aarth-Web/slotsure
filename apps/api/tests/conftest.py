# Shared database fixtures for the API test suite.

import pytest

from slotsure.db.pool import get_connection


@pytest.fixture
def test_db():
    # Open a database connection for this test's isolated fixture data.
    conn = get_connection()

    try:
        # Seed the clinic and its related records in one transaction.
        with conn.transaction(), conn.cursor() as cur:
            # Remove prior clinic data and dependent rows before seeding.
            cur.execute("TRUNCATE clinics CASCADE")

            # Create a clinic and use its ID for all related fixture rows.
            cur.execute(
                """
                INSERT INTO clinics (name, timezone, is_demo)
                VALUES ('Test Clinic', 'Asia/Kolkata', TRUE)
                RETURNING id
                """
            )
            clinic_id = cur.fetchone()[0]

            # Create the provider attached to this clinic.
            cur.execute(
                """
                INSERT INTO providers (clinic_id, name, speciality)
                VALUES (%s, 'Test Provider', 'General Practice')
                RETURNING id
                """,
                (clinic_id,),
            )
            provider_id = cur.fetchone()[0]

            # Create the 45-minute service used by booking tests.
            cur.execute(
                """
                INSERT INTO services (clinic_id, name, duration_minutes, fee_inr)
                VALUES (%s, 'Test Service', 45, 0)
                RETURNING id
                """,
                (clinic_id,),
            )
            service_id = cur.fetchone()[0]

            # Create the patient referenced by test bookings.
            cur.execute(
                """
                INSERT INTO patients (clinic_id, phone_e164, name)
                VALUES (%s, '+919999999999', 'Test Patient')
                RETURNING id
                """,
                (clinic_id,),
            )
            patient_id = cur.fetchone()[0]

            # Seed Monday's provider availability window.
            cur.execute(
                """
                INSERT INTO providers_hours
                    (clinic_id, provider_id, day_of_week, start_time, end_time)
                VALUES (%s, %s, 0, '16:00', '19:00')
                """,
                (clinic_id, provider_id),
            )

        # Yield the connection and IDs required by tests.
        yield {
            "conn": conn,
            "clinic_id": clinic_id,
            "provider_id": provider_id,
            "service_id": service_id,
            "patient_id": patient_id,
        }
    finally:
        # Close the database connection.
        conn.close()

