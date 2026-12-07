"""Validated API request and response models."""
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator


class ReservationInput(BaseModel):
    event_name: str = Field(min_length=2, max_length=120)
    room_name: str = Field(min_length=1, max_length=80)
    organizer: str = Field(min_length=2, max_length=100)
    starts_at: datetime
    ends_at: datetime
    attendees: int = Field(ge=1, le=500)

    @model_validator(mode="after")
    def end_after_start(self):
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("starts_at and ends_at must include a timezone")
        self.starts_at = self.starts_at.astimezone(timezone.utc)
        self.ends_at = self.ends_at.astimezone(timezone.utc)
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be later than starts_at")
        return self


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event_name: str
    room_name: str
    organizer: str
    starts_at: datetime
    ends_at: datetime
    attendees: int
    created_at: datetime

    @field_validator("starts_at", "ends_at", "created_at", mode="before")
    @classmethod
    def restore_utc_timezone(cls, value: datetime) -> datetime:
        # SQLite does not retain timezone metadata; values are normalized to UTC on write.
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @field_serializer("starts_at", "ends_at", "created_at")
    def serialize_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class SummaryOut(BaseModel):
    reservation_count: int
    total_attendees: int
    rooms: dict[str, int]
