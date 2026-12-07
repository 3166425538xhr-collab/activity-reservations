"""Application service combining procedural steps and ORM persistence."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Reservation
from backend.rules import BookingWindow, find_room_conflicts, summarize_reservations
from backend.schemas import ReservationInput


class ReservationService:
    """Coordinates reservation rules and database operations."""

    def __init__(self, session: Session):
        self.session = session

    def list_reservations(self, room: str | None = None) -> list[Reservation]:
        query = select(Reservation).order_by(Reservation.starts_at, Reservation.id)
        if room:
            query = query.where(Reservation.room_name.ilike(room))
        return list(self.session.scalars(query))

    def create_reservation(self, data: ReservationInput) -> Reservation:
        existing = self.list_reservations()
        candidate = BookingWindow(data.room_name, data.starts_at, data.ends_at, data.event_name)
        windows = [BookingWindow(row.room_name, row.starts_at, row.ends_at, row.event_name) for row in existing]
        conflicts = find_room_conflicts(candidate, windows)
        if conflicts:
            raise ValueError("Room is already reserved during this time: " + ", ".join(conflicts))
        row = Reservation(**data.model_dump())
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return row

    def update_reservation(self, reservation_id: int, data: ReservationInput) -> Reservation | None:
        row = self.session.get(Reservation, reservation_id)
        if row is None:
            return None
        existing = [item for item in self.list_reservations() if item.id != reservation_id]
        candidate = BookingWindow(data.room_name, data.starts_at, data.ends_at, data.event_name)
        windows = [BookingWindow(item.room_name, item.starts_at, item.ends_at, item.event_name) for item in existing]
        conflicts = find_room_conflicts(candidate, windows)
        if conflicts:
            raise ValueError("Room is already reserved during this time: " + ", ".join(conflicts))
        for key, value in data.model_dump().items():
            setattr(row, key, value)
        self.session.commit()
        self.session.refresh(row)
        return row

    def summary(self) -> dict:
        rows = self.session.execute(select(Reservation.room_name, Reservation.attendees)).all()
        return summarize_reservations(rows)
