"""The shape of an incoming lead, validated with Pydantic before we touch anything."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

CaseType = Literal[
    "auto_accident",
    "motorcycle_accident",
    "truck_accident",
    "pedestrian",
    "slip_and_fall",
    "premises_liability",
    "dog_bite",
    "medical_malpractice",
]


class Lead(BaseModel):
    # Senders add fields over time; ignoring unknown ones keeps us from breaking on them.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    lead_id: str = Field(min_length=1, max_length=100, description="Sender's unique id")
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=30)
    case_type: CaseType
    incident_date: date
    description: str | None = Field(default=None, max_length=5000)
    source: str | None = Field(default=None, max_length=50)

    @field_validator("incident_date")
    @classmethod
    def incident_not_in_future(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("incident_date cannot be in the future")
        return value

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"
