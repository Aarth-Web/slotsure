import os
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

from slotsure.channels.twilio_sandbox import verify_twilio_signature
from slotsure.db.pool import get_connection

router = APIRouter()


@router.post("/webhooks/twilio")
async def receive_twilio_webhook(request: Request) -> Response:
    # Parse Twilio's URL-encoded form body for signature checks and message fields.
    raw_body = (await request.body()).decode("utf-8")
    params = dict(parse_qsl(raw_body, keep_blank_values=True))

    public_base_url = os.environ.get("PUBLIC_BASE_URL")
    # Use the configured public URL when proxies affect the incoming request URL.
    signed_url = (
        f"{public_base_url.rstrip('/')}/webhooks/twilio"
        if public_base_url
        else str(request.url)
    )
    signature = request.headers.get("X-Twilio-Signature", "")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "")

    # Verify the request signature to confirm it's from Twilio.
    if not verify_twilio_signature(
        signed_url,
        params,
        signature,
        auth_token,
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid Twilio signature",
        )

    message_sid = params.get("MessageSid")
    raw_from = params.get("From")
    if not message_sid or not raw_from:
        raise HTTPException(
            status_code=400,
            detail="Missing MessageSid or From",
        )

    # Normalize the 'From' number by removing the 'whatsapp:' prefix.
    phone_e164 = raw_from.removeprefix("whatsapp:")
    body = (params.get("Body") or "").strip()
    profile_name = params.get("ProfileName") or None

    # Dispatch the message to be stored in the database.
    await run_in_threadpool(
        store_inbound_message, message_sid, phone_e164, body, profile_name
    )
    return Response(content="<Response></Response>", media_type="application/xml")


def store_inbound_message(
    message_sid: str, phone_e164: str, body: str, profile_name: str | None
) -> None:
    # Keep inbound persistence atomic so retries cannot leave partial records.
    with get_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # Resolve the tenant that owns inbound demo traffic.
        cur.execute(
            """
            SELECT id
            FROM clinics
            WHERE is_demo = TRUE
            LIMIT 1
            """
        )
        clinic_row = cur.fetchone()
        if clinic_row is None:
            raise RuntimeError("Demo clinic not seeded")
        clinic_id = clinic_row[0]

        # Upsert the sender's patient record and retain its database ID.
        cur.execute(
            """
            INSERT INTO patients (clinic_id, phone_e164, name)
            VALUES (%s, %s, %s)
            ON CONFLICT (clinic_id, phone_e164)
            DO UPDATE SET name = COALESCE(EXCLUDED.name, patients.name)
            RETURNING id
            """,
            (clinic_id, phone_e164, profile_name),
        )
        patient_id = cur.fetchone()[0]

        # Reuse the most recently active conversation for this patient and channel.
        cur.execute(
            """
            SELECT id
            FROM conversations
            WHERE clinic_id = %s
              AND patient_id = %s
              AND channel = 'twilio_whatsapp'
              AND state IN ('ACTIVE', 'HUMAN_HANDOFF')
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (clinic_id, patient_id),
        )
        conversation_row = cur.fetchone()
        if conversation_row is None:
            # Start an active WhatsApp conversation if none can be reused.
            cur.execute(
                """
                INSERT INTO conversations (clinic_id, patient_id, channel, state)
                VALUES (%s, %s, 'twilio_whatsapp', 'ACTIVE')
                RETURNING id
                """,
                (clinic_id, patient_id),
            )
            conversation_id = cur.fetchone()[0]
        else:
            conversation_id = conversation_row[0]

        # Deduplicate provider retries using the external message ID.
        cur.execute(
            """
            INSERT INTO messages
                (clinic_id, conversation_id, direction, external_message_id, body)
            VALUES (%s, %s, 'INBOUND', %s, %s)
            ON CONFLICT (clinic_id, external_message_id)
                WHERE external_message_id IS NOT NULL
            DO NOTHING
            RETURNING id
            """,
            (clinic_id, conversation_id, message_sid, body),
        )
        message_row = cur.fetchone()
        if message_row is None:
            return
        message_id = message_row[0]

        # Queue processing only after a new inbound message is stored.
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
