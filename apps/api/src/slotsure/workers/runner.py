import logging
import time

import psycopg
from psycopg.types.json import Jsonb

from slotsure.channels.base import ChannelAdapter
from slotsure.channels.twilio_sandbox import TwilioSandboxAdapter
from slotsure.db.pool import get_connection

logger = logging.getLogger(__name__)


def process_next_job(conn: psycopg.Connection) -> bool:
    """Claim and process at most one due job."""
    # Claim one due job and commit the claim before doing its work.
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            WITH next_job AS (
                SELECT id
                FROM jobs
                WHERE status = 'PENDING' AND run_at <= now()
                ORDER BY run_at, created_at, id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE jobs
            SET status = 'RUNNING',
                locked_at = now(),
                attempts = attempts + 1
            FROM next_job
            WHERE jobs.id = next_job.id
            RETURNING
                jobs.id,
                jobs.clinic_id,
                jobs.job_type,
                jobs.payload,
                jobs.attempts,
                jobs.max_attempts
            """
        )
        claimed_job = cur.fetchone()

    if claimed_job is None:
        return False

    job_id, clinic_id, job_type, payload, attempts, max_attempts = claimed_job

    try:
        # Execute the claimed job and commit all resulting records together.
        with conn.transaction(), conn.cursor() as cur:
            if job_type != "PROCESS_INBOUND_MESSAGE":
                raise ValueError(f"Unknown job type: {job_type}")

            conversation_id = payload["conversation_id"]
            phone_e164 = payload["phone_e164"]
            body = payload["body"]

            # Read the conversation state before deciding whether an auto-reply is safe.
            cur.execute(
                """
                SELECT state
                FROM conversations
                WHERE clinic_id = %s AND id = %s
                """,
                (clinic_id, conversation_id),
            )
            conversation_row = cur.fetchone()
            if conversation_row is None:
                raise ValueError("Conversation not found for inbound message job")

            state = conversation_row[0]
            if state == "HUMAN_HANDOFF":
                # A human owns this chat, so finish the job without sending a reply.
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'DONE', last_error = NULL
                    WHERE id = %s
                    """,
                    (job_id,),
                )
                return True

            if state != "ACTIVE":
                raise ValueError(f"Cannot process conversation in state: {state}")

            # Use a placeholder response until the booking flow is connected.
            reply_text = (
                f"Demo Physio Clinic received: '{body}'. "
                "Slot booking is being wired up next!"
            )

            # Store the outbound response message and capture its database ID.
            cur.execute(
                """
                INSERT INTO messages (clinic_id, conversation_id, direction, body)
                VALUES (%s, %s, 'OUTBOUND', %s)
                RETURNING id
                """,
                (clinic_id, conversation_id, reply_text),
            )
            outbound_msg_id = cur.fetchone()[0]

            # Queue delivery through the outbox in the same transaction.
            cur.execute(
                """
                INSERT INTO outbox
                    (clinic_id, conversation_id, channel, recipient, payload)
                VALUES (%s, %s, 'twilio_whatsapp', %s, %s)
                """,
                (
                    clinic_id,
                    conversation_id,
                    phone_e164,
                    Jsonb(
                        {
                            "body": reply_text,
                            "message_id": str(outbound_msg_id),
                        }
                    ),
                ),
            )

            # Refresh conversation activity and mark the job as complete.
            cur.execute(
                """
                UPDATE conversations
                SET updated_at = now()
                WHERE clinic_id = %s AND id = %s
                """,
                (clinic_id, conversation_id),
            )
            cur.execute(
                """
                UPDATE jobs
                SET status = 'DONE', last_error = NULL
                WHERE id = %s
                """,
                (job_id,),
            )

        return True
    except Exception as exc:  # noqa: BLE001 - record failure and schedule retry.
        # Retry after a short delay unless the configured attempt limit is reached.
        with conn.transaction(), conn.cursor() as cur:
            if attempts >= max_attempts:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'FAILED', last_error = %s
                    WHERE id = %s AND status = 'RUNNING'
                    """,
                    (str(exc), job_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'PENDING',
                        run_at = now() + interval '15 seconds',
                        last_error = %s
                    WHERE id = %s AND status = 'RUNNING'
                    """,
                    (str(exc), job_id),
                )
        return True


def dispatch_next_outbox(
    conn: psycopg.Connection, adapter: ChannelAdapter
) -> bool:
    """Claim at most one due outbox row with a 60-second visibility lease."""
    # Claim one due row and move its next-attempt time to the lease expiry.
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            WITH next_outbox AS (
                SELECT id
                FROM outbox
                WHERE status = 'PENDING' AND next_attempt_at <= now()
                ORDER BY next_attempt_at, created_at, id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE outbox
            SET next_attempt_at = now() + interval '60 seconds',
                attempts = attempts + 1
            FROM next_outbox
            WHERE outbox.id = next_outbox.id
            RETURNING
                outbox.id,
                outbox.clinic_id,
                outbox.recipient,
                outbox.payload,
                outbox.attempts
            """
        )
        claimed_outbox = cur.fetchone()

    if claimed_outbox is None:
        return False

    outbox_id, clinic_id, recipient, payload, attempts = claimed_outbox

    # Perform network I/O after the claim transaction has committed.
    try:
        external_sid = adapter.send_text(recipient, payload["body"])
        if not external_sid:
            raise RuntimeError("Channel adapter returned an empty message ID")
    except Exception as exc:  # noqa: BLE001 - record delivery failure and retry state.
        # Persist the retry schedule or terminal failure after the send attempt.
        with conn.transaction(), conn.cursor() as cur:
            if attempts >= 5:
                cur.execute(
                    """
                    UPDATE outbox
                    SET status = 'FAILED', last_error = %s
                    WHERE id = %s
                    """,
                    (str(exc), outbox_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE outbox
                    SET next_attempt_at = now() + interval '15 seconds',
                        last_error = %s
                    WHERE id = %s
                    """,
                    (str(exc), outbox_id),
                )
        return True

    # Mark delivery successful and store the provider SID on the message log.
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            UPDATE outbox
            SET status = 'SENT', last_error = NULL
            WHERE id = %s
            """,
            (outbox_id,),
        )

        message_id = payload.get("message_id")
        if message_id:
            cur.execute(
                """
                UPDATE messages
                SET external_message_id = %s
                WHERE clinic_id = %s AND id = %s
                """,
                (external_sid, clinic_id, message_id),
            )

    return True

def run_forever() -> None:
    """Continuously process due jobs and dispatch pending outbox messages."""
    adapter = TwilioSandboxAdapter()

    while True:
        try:
            with get_connection() as conn:
                while True:
                    did_job = process_next_job(conn)
                    did_outbox = dispatch_next_outbox(conn, adapter)
                    if not did_job and not did_outbox:
                        time.sleep(0.5)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            logger.exception("Database connection failed; reconnecting shortly")
            time.sleep(2.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_forever()
