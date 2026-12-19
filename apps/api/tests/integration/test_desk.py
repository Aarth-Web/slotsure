from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from slotsure.ai.schemas import RouteDecision
from slotsure.booking.engine import book_slot
from slotsure.main import app
from slotsure.workers.runner import process_next_job


class FakeRouter:
    def route(self, message_text, clinic_ctx, conversation_context):
        return RouteDecision(intent="faq", confidence=1.0)


@pytest.fixture(autouse=True)
def enable_demo_clinic(test_db):
    test_db["conn"].execute(
        "UPDATE clinics SET is_demo = TRUE WHERE id = %s", (test_db["clinic_id"],)
    )


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setenv("DESK_API_KEY", "test-desk")
    with TestClient(app, headers={"X-Desk-Key": "test-desk"}) as client:
        yield client


def test_desk_api_key_guard(monkeypatch):
    monkeypatch.setenv("DESK_API_KEY", "secret")
    with TestClient(app) as client:
        assert client.get("/desk/overview").status_code == 401
        response = client.get("/desk/overview", headers={"X-Desk-Key": "secret"})
        assert response.status_code == 200


def test_desk_overview_returns_clinic_and_appointments(test_db, desk):
    start = datetime.fromisoformat("2026-12-21T16:00:00+05:30")
    appointment_id = book_slot(
        test_db["conn"],
        test_db["clinic_id"],
        test_db["provider_id"],
        test_db["patient_id"],
        test_db["service_id"],
        start,
    )
    response = desk.get("/desk/overview?target_date=2026-12-21")
    assert response.status_code == 200
    overview = response.json()
    assert overview["clinic"]["id"] == str(test_db["clinic_id"])
    assert overview["clinic"]["target_date"] == "2026-12-21"
    assert [p["id"] for p in overview["providers"]] == [str(test_db["provider_id"])]
    assert [s["id"] for s in overview["services"]] == [str(test_db["service_id"])]
    assert len(overview["appointments"]) == 1
    appointment = overview["appointments"][0]
    assert appointment["id"] == str(appointment_id)
    assert datetime.fromisoformat(appointment["start_at"]) == start
    assert overview["handoff_count"] == 0


def test_walkin_booking_conflict_and_cancel(test_db, desk):
    url = "/desk/appointments/walkin"
    visit = {
        "provider_id": str(test_db["provider_id"]),
        "service_id": str(test_db["service_id"]),
        "patient_name": "Walk-in",
        "patient_phone_e164": "+919876543210",
        "start_at": "2030-01-07T16:00:00+05:30",
    }
    assert desk.post(url, json={**visit, "patient_name": "   "}).status_code == 422
    result = desk.post(url, json=visit)
    assert result.status_code == 201
    appointment_id = result.json()["appointment_id"]
    assert desk.post(url, json=visit).status_code == 409
    conflict = {**visit, "patient_name": "Should roll back"}
    assert desk.post(url, json=conflict).status_code == 409
    assert (
        desk.post(url, json={**conflict, "provider_id": str(uuid4())}).status_code
        == 400
    )

    overview = desk.get("/desk/overview?target_date=2030-01-07").json()
    assert overview["clinic"]["timezone"] == "Asia/Kolkata"
    assert overview["appointments"][0]["patient_name"] == "Walk-in"
    assert overview["appointments"][0]["id"] == appointment_id
    cancel = f"/desk/appointments/{appointment_id}/cancel"
    cancelled = desk.post(cancel)
    assert cancelled.status_code == 200
    assert cancelled.json() == {
        "appointment_id": appointment_id,
        "status": "cancelled",
    }
    assert desk.post(cancel).status_code == 404
    assert desk.post(url, json=visit).status_code == 201


def test_simulator_round_trip_skips_twilio_outbox(test_db, desk):
    response = desk.post("/desk/simulator/send", json={"body": "Hello"})
    assert response.status_code == 202
    conn = test_db["conn"]
    assert process_next_job(conn, router=FakeRouter())

    overview = desk.get("/desk/overview")
    assert overview.status_code == 200
    (conversation,) = overview.json()["conversations"]
    assert conversation["id"] == response.json()["conversation_id"]
    assert conversation["channel"] == "web_simulator"
    inbound, outbound = conversation["messages"]
    assert inbound["direction"] == "INBOUND"
    assert inbound["body"] == "Hello"
    assert outbound["direction"] == "OUTBOUND"
    assert "Test Clinic" in outbound["body"]
    assert conn.execute("SELECT count(*) FROM outbox").fetchone() == (0,)


def test_handoff_and_simulator_replies(test_db, desk):
    def send():
        response = desk.post("/desk/simulator/send", json={"body": "Hello"})
        assert response.status_code == 202
        return response.json()["conversation_id"]

    cid = send()
    url = f"/desk/conversations/{cid}"
    state_url = url + "/state"
    assert desk.post(state_url, json={"state": "HUMAN_HANDOFF"}).status_code == 200
    assert send() == cid
    db = test_db["conn"]
    db.execute(
        """UPDATE conversations SET context_json = '{"handoff_reason":"requested","keep":1}'
           WHERE id = %s""",
        (cid,),
    )
    assert desk.post(url + "/reply", json={"body": "   "}).status_code == 422
    reply = desk.post(url + "/reply", json={"body": "  Welcome  "}).json()
    assert reply["queued_for_delivery"] is False
    assert db.execute("SELECT count(*) FROM outbox").fetchone() == (0,)
    overview = desk.get("/desk/overview").json()
    assert overview["handoff_count"] == 1
    conversation = overview["conversations"][0]
    assert conversation["handoff_reason"] == "requested"
    assert conversation["messages"][-1]["body"] == "Welcome"
    assert desk.post(state_url, json={"state": "ACTIVE"}).status_code == 200
    assert db.execute(
        "SELECT context_json FROM conversations WHERE id=%s", (cid,)
    ).fetchone() == ({"keep": 1},)
    assert desk.post(state_url, json={"state": "CLOSED"}).status_code == 200
    assert send() != cid


def test_manual_reply_and_state_toggle(test_db, desk):
    db = test_db["conn"]
    cid = db.execute(
        """INSERT INTO conversations (clinic_id, patient_id, channel, state, context_json)
           VALUES (%s, %s, 'twilio_whatsapp', 'HUMAN_HANDOFF',
                   '{"handoff_reason":"requested_human"}') RETURNING id""",
        (test_db["clinic_id"], test_db["patient_id"]),
    ).fetchone()[0]
    before = desk.get("/desk/overview").json()
    assert before["handoff_count"] == 1
    assert before["conversations"][0]["handoff_reason"] == "requested_human"
    url = f"/desk/conversations/{cid}"
    response = desk.post(url + "/reply", json={"body": "Hi"})
    assert response.status_code == 200
    reply = response.json()
    assert reply["queued_for_delivery"] is True
    rows = db.execute(
        "SELECT conversation_id, recipient, payload, status FROM outbox"
    ).fetchall()
    assert rows == [
        (
            cid,
            "+919999999999",
            {"body": "Hi", "message_id": reply["message_id"]},
            "PENDING",
        )
    ]
    assert desk.post(url + "/state", json={"state": "ACTIVE"}).status_code == 200
    after = desk.get("/desk/overview").json()
    assert after["handoff_count"] == 0
    assert after["conversations"][0]["state"] == "ACTIVE"
    assert after["conversations"][0]["handoff_reason"] is None


def test_missing_desk_resources(test_db, desk):
    db = test_db["conn"]
    missing = f"/desk/conversations/{uuid4()}"
    assert desk.post(missing + "/reply", json={"body": "Hi"}).status_code == 404
    assert desk.post(missing + "/state", json={"state": "ACTIVE"}).status_code == 404
    db.execute("UPDATE clinics SET is_demo = FALSE")
    assert desk.get("/desk/overview").status_code == 404
