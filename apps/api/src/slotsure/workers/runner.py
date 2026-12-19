import logging
import time
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from slotsure.ai.orchestrator import (
    execute_decision,
    load_clinic_context,
    route_message,
)
from slotsure.ai.router import GeminiRouter, MessageRouter
from slotsure.channels.base import ChannelAdapter
from slotsure.channels.twilio_sandbox import TwilioSandboxAdapter
from slotsure.db.pool import get_connection

logger = logging.getLogger(__name__)


def process_next_job(
    conn: psycopg.Connection,
    router: MessageRouter | None = None,
) -> bool:
    """Claim and process at most one due inbound job."""

    # Transaction 1: claim one due job atomically.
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
        # Transaction 2: read conversation state/context and clinic metadata.
        with conn.transaction(), conn.cursor() as cur:
            if job_type != "PROCESS_INBOUND_MESSAGE":
                raise ValueError(f"Unknown job type: {job_type}")

            active_router = router if router is not None else GeminiRouter()

            conversation_id = payload["conversation_id"]
            patient_id = payload["patient_id"]
            phone_e164 = payload["phone_e164"]
            body = payload["body"]
            channel = payload.get("channel", "twilio_whatsapp")

            cur.execute(
                """
                SELECT state, context_json
                FROM conversations
                WHERE clinic_id = %s AND id = %s
                """,
                (clinic_id, conversation_id),
            )
            conversation_row = cur.fetchone()
            if conversation_row is None:
                raise ValueError("Conversation not found for inbound message job")

            state, context_json = conversation_row
            if state == "HUMAN_HANDOFF":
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

            conv_context = dict(context_json or {})
            clinic_ctx = load_clinic_context(conn, clinic_id)

        # LLM routing runs outside a database transaction.
        decision, early_result = route_message(
            body,
            clinic_ctx,
            conv_context,
            active_router,
        )

        # Transaction 3: execute the decision and atomically persist the turn.
        with conn.transaction(), conn.cursor() as cur:
            turn_result = early_result
            if turn_result is None:
                if decision is None:
                    raise ValueError("Router returned no decision or early turn result")
                turn_result = execute_decision(
                    conn,
                    clinic_id,
                    UUID(patient_id),
                    clinic_ctx,
                    conv_context,
                    decision,
                )

            cur.execute(
                """
                INSERT INTO messages
                    (clinic_id, conversation_id, direction, body)
                VALUES (%s, %s, 'OUTBOUND', %s)
                RETURNING id
                """,
                (clinic_id, conversation_id, turn_result.reply_text),
            )
            outbound_msg_id = cur.fetchone()[0]

            if channel == "twilio_whatsapp":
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
                                "body": turn_result.reply_text,
                                "message_id": str(outbound_msg_id),
                            }
                        ),
                    ),
                )

            cur.execute(
                """
                UPDATE conversations
                SET state = %s,
                    context_json = %s,
                    updated_at = now()
                WHERE clinic_id = %s AND id = %s
                """,
                (
                    turn_result.next_state,
                    Jsonb(turn_result.context_json),
                    clinic_id,
                    conversation_id,
                ),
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
    router = GeminiRouter()

    while True:
        try:
            with get_connection() as conn:
                while True:
                    did_job = process_next_job(conn, router=router)
                    did_outbox = dispatch_next_outbox(conn, adapter)
                    if not did_job and not did_outbox:
                        time.sleep(0.5)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            logger.exception("Database connection failed; reconnecting shortly")
            time.sleep(2.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_forever()
