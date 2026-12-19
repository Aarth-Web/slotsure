from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from slotsure.booking.engine import AppointmentNotFoundError, SlotUnavailableError
from slotsure.db.pool import get_connection
from slotsure.desk import service
from slotsure.desk.deps import require_desk_key
from slotsure.desk.schemas import (
    CancelAppointmentResponse,
    ConversationStateUpdate,
    ManualReplyRequest,
    SimulatorSendRequest,
    WalkInRequest,
)

router = APIRouter(
    prefix="/desk", tags=["desk"], dependencies=[Depends(require_desk_key)]
)


@router.get("/overview")
def get_overview(target_date: date | None = None):
    try:
        with get_connection() as conn:
            return service.get_overview(conn, target_date)
    except service.DemoClinicNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/conversations/{conversation_id}/state")
def update_conversation_state(conversation_id: UUID, request: ConversationStateUpdate):
    try:
        with get_connection() as conn:
            return service.set_conversation_state(conn, conversation_id, request.state)
    except (service.DemoClinicNotFoundError, service.ConversationNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/conversations/{conversation_id}/reply")
def manual_reply(conversation_id: UUID, req: ManualReplyRequest):
    try:
        with get_connection() as conn:
            return service.send_manual_reply(conn, conversation_id, req.body)
    except (service.DemoClinicNotFoundError, service.ConversationNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/appointments/walkin", status_code=201)
def book_walkin(req: WalkInRequest):
    try:
        with get_connection() as conn:
            return service.create_walkin_appointment(conn, req)
    except service.DemoClinicNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SlotUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/appointments/{appointment_id}/cancel", response_model=CancelAppointmentResponse
)
def cancel_desk_appointment(appointment_id: UUID):
    try:
        with get_connection() as conn:
            return service.cancel_desk_appointment(conn, appointment_id)
    except (service.DemoClinicNotFoundError, AppointmentNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/simulator/send", status_code=202)
def simulator_send(req: SimulatorSendRequest):
    try:
        with get_connection() as conn:
            return service.send_simulator_message(conn, req)
    except service.DemoClinicNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
