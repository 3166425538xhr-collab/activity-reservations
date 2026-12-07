"""Pure, deterministic business rules for activity bookings."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable


@dataclass(frozen=True)
class BookingWindow:
    room_name: str
    starts_at: datetime
    ends_at: datetime
    label: str


def windows_overlap(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    """Half-open intervals: a booking ending at 10:00 permits one starting at 10:00."""
    start_a, end_a, start_b, end_b = (as_utc(value) for value in (start_a, end_a, start_b, end_b))
    return start_a < end_b and start_b < end_a


def as_utc(value: datetime) -> datetime:
    """Treat naive database timestamps as UTC and normalize aware inputs."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def find_room_conflicts(candidate: BookingWindow, existing: Iterable[BookingWindow]) -> tuple[str, ...]:
    """Return labels of reservations overlapping the candidate in the same room."""
    return tuple(
        item.label for item in existing
        if item.room_name.casefold() == candidate.room_name.casefold()
        and windows_overlap(candidate.starts_at, candidate.ends_at, item.starts_at, item.ends_at)
    )


def summarize_reservations(rows: Iterable[tuple[str, int]]) -> dict:
    """Aggregate attendee counts by room without changing source records."""
    rooms: dict[str, int] = {}
    count = total = 0
    for room, attendees in rows:
        rooms[room] = rooms.get(room, 0) + attendees
        count += 1
        total += attendees
    return {"reservation_count": count, "total_attendees": total, "rooms": rooms}
