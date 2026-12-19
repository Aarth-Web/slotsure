"""Desk queries. The caller supplies a cursor and owns the transaction."""

from psycopg.types.json import Jsonb


def get_demo_clinic(cur):
    cur.execute("""
        SELECT id, name, timezone, clock_offset_seconds
        FROM clinics WHERE is_demo = TRUE LIMIT 1
    """)
    return cur.fetchone()


def list_providers(cur, clinic_id):
    cur.execute(
        """SELECT id, name, speciality FROM providers
           WHERE clinic_id = %s AND is_active = TRUE ORDER BY name""",
        (clinic_id,),
    )
    return cur.fetchall()


def list_services(cur, clinic_id):
    cur.execute(
        """SELECT id, name, duration_minutes, fee_inr FROM services
           WHERE clinic_id = %s ORDER BY fee_inr, name""",
        (clinic_id,),
    )
    return cur.fetchall()


def list_appointments(cur, clinic_id, day_start, day_end):
    cur.execute(
        """
        SELECT a.id, a.provider_id, pr.name AS provider_name, p.name AS patient_name,
               p.phone_e164 AS patient_phone_e164, s.name AS service_name, s.fee_inr,
               lower(a.slot_range) AS start_at, upper(a.slot_range) AS end_at, a.status
        FROM appointments a
        JOIN providers pr ON pr.id = a.provider_id
        JOIN patients p ON p.id = a.patient_id
        JOIN services s ON s.id = a.service_id
        WHERE a.clinic_id = %s AND a.slot_range && tstzrange(%s, %s, '[)')
        ORDER BY lower(a.slot_range)
        """,
        (clinic_id, day_start, day_end),
    )
    return cur.fetchall()


def list_conversations_with_messages(cur, clinic_id):
    cur.execute(
        """
        SELECT c.id, c.patient_id, p.name AS patient_name, p.phone_e164 AS patient_phone_e164,
               c.channel, c.state, c.context_json ->> 'handoff_reason' AS handoff_reason,
               c.updated_at, (
                   SELECT COALESCE(jsonb_agg(to_jsonb(m) ORDER BY m.created_at, m.id), '[]'::jsonb)
                   FROM (
                       SELECT id, direction, body, external_message_id, created_at
                       FROM messages
                       WHERE conversation_id = c.id AND clinic_id = c.clinic_id
                       ORDER BY created_at DESC, id DESC LIMIT 25
                   ) m
               ) AS messages
        FROM conversations c JOIN patients p ON p.id = c.patient_id
        WHERE c.clinic_id = %s
        ORDER BY (c.state = 'HUMAN_HANDOFF') DESC, c.updated_at DESC LIMIT 30
        """,
        (clinic_id,),
    )
    return cur.fetchall()


def count_handoffs(cur, clinic_id):
    cur.execute(
        """SELECT count(*) AS handoff_count FROM conversations
           WHERE clinic_id = %s AND state = 'HUMAN_HANDOFF'""",
        (clinic_id,),
    )
    return cur.fetchone()["handoff_count"]


def update_conversation_state(cur, clinic_id, conversation_id, state):
    cur.execute(
        """
        UPDATE conversations SET state = %s, updated_at = now(),
            context_json = CASE WHEN %s = 'ACTIVE' THEN context_json - 'handoff_reason'
                                ELSE context_json END
        WHERE clinic_id = %s AND id = %s RETURNING id, state
        """,
        (state, state, clinic_id, conversation_id),
    )
    return cur.fetchone()


def get_conversation_channel_and_phone(cur, clinic_id, conversation_id):
    cur.execute(
        """SELECT c.channel, p.phone_e164 FROM conversations c
           JOIN patients p ON p.id = c.patient_id
           WHERE c.clinic_id = %s AND c.id = %s""",
        (clinic_id, conversation_id),
    )
    return cur.fetchone()


def insert_message(
    cur, clinic_id, conversation_id, direction, body, *, external_message_id=None
):
    cur.execute(
        """
        INSERT INTO messages (clinic_id, conversation_id, direction, body, external_message_id)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (clinic_id, external_message_id) WHERE external_message_id IS NOT NULL
        DO NOTHING RETURNING id
        """,
        (clinic_id, conversation_id, direction, body, external_message_id),
    )
    row = cur.fetchone()
    return row[0] if row else None


def insert_outbox(
    cur, clinic_id, conversation_id, channel, recipient, body, message_id
):
    cur.execute(
        """INSERT INTO outbox (clinic_id, conversation_id, channel, recipient, payload, status)
           VALUES (%s, %s, %s, %s, %s, 'PENDING')""",
        (
            clinic_id,
            conversation_id,
            channel,
            recipient,
            Jsonb({"body": body, "message_id": str(message_id)}),
        ),
    )


def touch_conversation(cur, clinic_id, conversation_id):
    cur.execute(
        "UPDATE conversations SET updated_at = now() WHERE clinic_id = %s AND id = %s",
        (clinic_id, conversation_id),
    )


def upsert_patient(cur, clinic_id, name, phone_e164):
    cur.execute(
        """INSERT INTO patients (clinic_id, name, phone_e164) VALUES (%s, %s, %s)
           ON CONFLICT (clinic_id, phone_e164)
           DO UPDATE SET name = COALESCE(EXCLUDED.name, patients.name) RETURNING id""",
        (clinic_id, name, phone_e164),
    )
    return cur.fetchone()[0]


def find_or_create_conversation(cur, clinic_id, patient_id, channel):
    cur.execute(
        """SELECT id FROM conversations
           WHERE clinic_id = %s AND patient_id = %s AND channel = %s
             AND state IN ('ACTIVE', 'HUMAN_HANDOFF')
           ORDER BY updated_at DESC LIMIT 1""",
        (clinic_id, patient_id, channel),
    )
    row = cur.fetchone()
    if row:
        touch_conversation(cur, clinic_id, row[0])
        return row[0]

    cur.execute(
        """INSERT INTO conversations (clinic_id, patient_id, channel, state, context_json)
           VALUES (%s, %s, %s, 'ACTIVE', '{}'::jsonb) RETURNING id""",
        (clinic_id, patient_id, channel),
    )
    return cur.fetchone()[0]


def enqueue_inbound_job(cur, clinic_id, payload):
    cur.execute(
        """INSERT INTO jobs (clinic_id, job_type, payload, status)
           VALUES (%s, 'PROCESS_INBOUND_MESSAGE', %s, 'PENDING') RETURNING id""",
        (clinic_id, Jsonb(payload)),
    )
    return cur.fetchone()[0]
