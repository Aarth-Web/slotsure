from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ConversationStateUpdate(BaseModel):
    state: Literal["ACTIVE", "HUMAN_HANDOFF", "CLOSED"]


class ManualReplyRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    body: str = Field(min_length=1, max_length=2000)


class WalkInRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    provider_id: UUID
    service_id: UUID
    patient_name: str = Field(min_length=1, max_length=120)
    patient_phone_e164: str = Field(min_length=8, max_length=20)
    start_at: datetime

    @field_validator("start_at")
    @classmethod
    def validate_start_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("start_at must be timezone-aware")

        return value


class SimulatorSendRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    body: str = Field(min_length=1, max_length=2000)
    patient_name: str = "Demo Patient"
    phone_e164: str = "+919000000001"


class CancelAppointmentResponse(BaseModel):
    status: Literal["cancelled"] = "cancelled"
    appointment_id: UUID
