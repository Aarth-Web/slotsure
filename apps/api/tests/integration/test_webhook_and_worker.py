import base64
import hashlib
import hmac

from fastapi.testclient import TestClient

from slotsure.ai.schemas import RouteDecision
from slotsure.main import app
from slotsure.workers.runner import dispatch_next_outbox, process_next_job


class FakeChannelAdapter:
    """Capture outbound sends without making a real provider request."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_text(self, to_e164: str, body: str) -> str:
        # Record the delivery and return a predictable provider message ID.
        self.sent.append((to_e164, body))
        return f"SM_FAKE_{len(self.sent)}"


class FakeRouter:
    """Deterministic router implementation for worker integration tests."""

    def route(self, message_text, clinic_ctx, conversation_context):
        return RouteDecision(intent="faq", confidence=0.95)


def sign_twilio(url: str, params: dict[str, str], auth_token: str) -> str:
    """Build the HMAC-SHA1 signature used by Twilio webhook requests."""
    # Concatenate the URL with form fields sorted by parameter name.
    signed_text = url + "".join(
        f"{key}{params[key]}" for key in sorted(params)
    )
    # HMAC the Twilio signing string, then Base64-encode its digest.
    digest = hmac.new(
        auth_token.encode("utf-8"),
        signed_text.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def test_worker_and_outbox_round_trip(test_db, monkeypatch):
    auth_token = "test-token"
    public_base_url = "https://slotsure.duckdns.org"
    webhook_url = f"{public_base_url}/webhooks/twilio"
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", auth_token)
    monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)

    # Sign a representative WhatsApp form payload with the configured proxy URL.
    params = {
        "MessageSid": "SM_TEST_INBOUND_001",
        "From": "whatsapp:+919765482996",
        "Body": "  Hello, I need an appointment.  ",
        "ProfileName": "Test Sender",
    }
    signature = sign_twilio(webhook_url, params, auth_token)

    # Submit the signed webhook through FastAPI's test client.
    client = TestClient(app)
    response = client.post(
        "/webhooks/twilio",
        data=params,
        headers={"X-Twilio-Signature": signature},
    )
    assert response.status_code == 200

    conn = test_db["conn"]
    with conn.cursor() as cur:
        # Confirm the webhook normalized and stored the inbound message.
        cur.execute(
            """
            SELECT id, conversation_id, body
            FROM messages
            WHERE clinic_id = %s AND external_message_id = %s
            """,
            (test_db["clinic_id"], params["MessageSid"]),
        )
        inbound_message = cur.fetchone()
        assert inbound_message is not None
        _, conversation_id, inbound_body = inbound_message
        assert inbound_body == "Hello, I need an appointment."

        # Confirm one processing job was queued for the new inbound message.
        cur.execute(
            """
            SELECT COUNT(*)
            FROM jobs
            WHERE clinic_id = %s
              AND job_type = 'PROCESS_INBOUND_MESSAGE'
            """,
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == 1

    # Process one job, which writes the reply and queues its outbox delivery.
    assert process_next_job(conn, router=FakeRouter()) is True
    adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, adapter) is True

    # Confirm the next tick finds both queues drained.
    assert process_next_job(conn) is False
    assert dispatch_next_outbox(conn, adapter) is False

    # Verify the recipient/body sent and the successful delivery is recorded.
    assert len(adapter.sent) == 1
    sent_recipient, sent_body = adapter.sent[0]
    assert sent_recipient == "+919765482996"
    assert "Test Clinic" in sent_body
    assert "Mon–Sat, 9:00 AM–1:00 PM & 4:00 PM–8:00 PM" in sent_body
    assert "₹0" in sent_body

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.status, m.direction, m.external_message_id
            FROM outbox AS o
            JOIN messages AS m
              ON m.clinic_id = o.clinic_id
             AND m.id = (o.payload ->> 'message_id')::uuid
            WHERE o.clinic_id = %s AND o.conversation_id = %s
            """,
            (test_db["clinic_id"], conversation_id),
        )
        delivery = cur.fetchone()

    assert delivery == ("SENT", "OUTBOUND", "SM_FAKE_1")
    assert len(adapter.sent) == 1
    assert adapter.sent[0][0] == "+919765482996"

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT status
            FROM jobs
            WHERE clinic_id = %s AND job_type = 'PROCESS_INBOUND_MESSAGE'
            """,
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == "DONE"

    # Verify the deterministic FAQ reply includes clinic, timings, and fees.
    assert len(adapter.sent) == 1
    sent_recipient, sent_body = adapter.sent[0]
    assert sent_recipient == "+919765482996"
    assert "Test Clinic" in sent_body
    assert "Mon–Sat, 9:00 AM–1:00 PM & 4:00 PM–8:00 PM" in sent_body
    assert "₹0" in sent_body


def test_webhook_rejects_invalid_signature(test_db, monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://slotsure.duckdns.org")
    params = {
        "MessageSid": "SM_TEST_INVALID_SIGNATURE",
        "From": "whatsapp:+919765482996",
        "Body": "This request must not be stored.",
    }

    # Submit valid form fields with an invalid Twilio signature.
    response = TestClient(app).post(
        "/webhooks/twilio",
        data=params,
        headers={"X-Twilio-Signature": "bad-sig"},
    )
    assert response.status_code == 403

    # Verify signature rejection happened before any message or job was written.
    with test_db["conn"].cursor() as cur:
        cur.execute("SELECT count(*) FROM messages")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM jobs")
        assert cur.fetchone()[0] == 0


def test_webhook_ingests_and_deduplicates_message_sid(test_db, monkeypatch):
    auth_token = "test-token"
    public_base_url = "https://slotsure.duckdns.org"
    webhook_url = f"{public_base_url}/webhooks/twilio"
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", auth_token)
    monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)

    params = {
        "MessageSid": "SM123",
        "From": "whatsapp:+919765482996",
        "Body": "Hi slots?",
        "ProfileName": "Aditya",
    }
    signature = sign_twilio(webhook_url, params, auth_token)
    client = TestClient(app)

    # Replay the exact same signed payload to simulate a Twilio retry.
    responses = [
        client.post(
            "/webhooks/twilio",
            data=params,
            headers={"X-Twilio-Signature": signature},
        )
        for _ in range(2)
    ]
    assert [response.status_code for response in responses] == [200, 200]
    assert [response.text for response in responses] == [
        "<Response></Response>",
        "<Response></Response>",
    ]

    # Verify normalized patient data and idempotent conversation/message/job rows.
    with test_db["conn"].cursor() as cur:
        cur.execute(
            """
            SELECT count(*)
            FROM patients
            WHERE clinic_id = %s AND phone_e164 = %s
            """,
            (test_db["clinic_id"], "+919765482996"),
        )
        assert cur.fetchone()[0] == 1

        cur.execute(
            """
            SELECT count(*)
            FROM conversations
            WHERE clinic_id = %s
              AND channel = 'twilio_whatsapp'
              AND state = 'ACTIVE'
            """,
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == 1

        cur.execute(
            """
            SELECT count(*)
            FROM messages
            WHERE clinic_id = %s
              AND direction = 'INBOUND'
              AND external_message_id = %s
            """,
            (test_db["clinic_id"], params["MessageSid"]),
        )
        assert cur.fetchone()[0] == 1

        cur.execute(
            """
            SELECT count(*)
            FROM jobs
            WHERE clinic_id = %s
              AND job_type = 'PROCESS_INBOUND_MESSAGE'
              AND status = 'PENDING'
            """,
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == 1


def test_worker_skips_auto_reply_during_human_handoff(test_db, monkeypatch):
    auth_token = "test-token"
    public_base_url = "https://slotsure.duckdns.org"
    webhook_url = f"{public_base_url}/webhooks/twilio"
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", auth_token)
    monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)
    client = TestClient(app)

    def ingest(message_sid: str, body: str):
        params = {
            "MessageSid": message_sid,
            "From": "whatsapp:+919765482996",
            "Body": body,
            "ProfileName": "Aditya",
        }
        return client.post(
            "/webhooks/twilio",
            data=params,
            headers={
                "X-Twilio-Signature": sign_twilio(
                    webhook_url, params, auth_token
                )
            },
        )

    # Create an active conversation and queue its first inbound message.
    first_response = ingest("SM123", "Please help me book a slot.")
    assert first_response.status_code == 200

    conn = test_db["conn"]
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id
            FROM conversations
            WHERE clinic_id = %s AND channel = 'twilio_whatsapp'
            """,
            (test_db["clinic_id"],),
        )
        conversation_id = cur.fetchone()[0]

        # Transfer control to a human before queuing the next inbound message.
        cur.execute(
            """
            UPDATE conversations
            SET state = 'HUMAN_HANDOFF'
            WHERE clinic_id = %s AND id = %s
            """,
            (test_db["clinic_id"], conversation_id),
        )

    # Queue another signed message on the conversation now owned by a human.
    second_response = ingest("SM456", "I have an urgent question.")
    assert second_response.status_code == 200

    # Process both pending inbound jobs; neither may create an auto-reply.
    while process_next_job(conn):
        pass

    fake_adapter = FakeChannelAdapter()
    assert dispatch_next_outbox(conn, fake_adapter) is False
    assert fake_adapter.sent == []

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*)
            FROM jobs
            WHERE clinic_id = %s
              AND job_type = 'PROCESS_INBOUND_MESSAGE'
              AND status = 'DONE'
            """,
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == 2

        cur.execute(
            "SELECT count(*) FROM outbox WHERE clinic_id = %s",
            (test_db["clinic_id"],),
        )
        assert cur.fetchone()[0] == 0
