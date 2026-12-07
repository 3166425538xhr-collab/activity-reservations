"""Unit tests for deterministic domain and maintenance decisions."""
from datetime import datetime, timedelta, timezone

import pytest

from backend.rules import BookingWindow, find_room_conflicts, summarize_reservations
from backend.database import make_engine, normalize_database_url
from maintenance.safety import decide_replacement, validate_backup_manifest
from maintenance.workflow_state import resume_action, save_state, load_state

UTC = timezone.utc


@pytest.mark.parametrize(
    "candidate,existing,expected",
    [
        (BookingWindow("A", datetime(2030, 1, 1, 10), datetime(2030, 1, 1, 11), "new"),
         [BookingWindow("A", datetime(2030, 1, 1, 10, 30), datetime(2030, 1, 1, 12), "overlap")], ("overlap",)),
        (BookingWindow("A", datetime(2030, 1, 1, 11), datetime(2030, 1, 1, 12), "back-to-back"),
         [BookingWindow("A", datetime(2030, 1, 1, 10), datetime(2030, 1, 1, 11), "ends-at-start")], ()),
        (BookingWindow("A", datetime(2030, 1, 1, 10), datetime(2030, 1, 1, 11), "casefold"),
         [BookingWindow("a", datetime(2030, 1, 1, 10), datetime(2030, 1, 1, 11), "same-room")], ("same-room",)),
    ],
)
def test_domain_rule_overlap_boundaries_and_room_identity(candidate, existing, expected):
    assert find_room_conflicts(candidate, existing) == expected


def test_maintenance_decision_requires_healthy_expiring_instance():
    now = datetime(2030, 1, 1, tzinfo=UTC)
    soon = now + timedelta(days=2)
    later = now + timedelta(days=30)
    assert decide_replacement("available", soon, now, warning_days=7) == "replace"
    assert decide_replacement("available", later, now, warning_days=7) == "wait"
    assert decide_replacement("unavailable", soon, now, warning_days=7) == "stop"
    assert decide_replacement("available", None, now, warning_days=7) == "wait"


def test_backup_manifest_must_match_source_and_digest(tmp_path):
    backup = tmp_path / "snapshot.dump"
    backup.write_bytes(b"checked test backup")
    import hashlib
    manifest = {"source_id": "db-old", "backup_path": str(backup),
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()}
    assert validate_backup_manifest(manifest, "db-old")
    assert not validate_backup_manifest(manifest, "db-other")
    manifest["sha256"] = "0" * 64
    assert not validate_backup_manifest(manifest, "db-old")
    assert not validate_backup_manifest({"source_id": "db-old", "backup_path": str(tmp_path / "missing")}, "db-old")


def test_summary_returns_aggregates_without_mutating_input():
    rows = [("Room A", 12), ("Room B", 5), ("Room A", 8)]
    assert summarize_reservations(rows) == {
        "reservation_count": 3, "total_attendees": 25,
        "rooms": {"Room A": 20, "Room B": 5},
    }
    assert rows == [("Room A", 12), ("Room B", 5), ("Room A", 8)]


def test_postgres_urls_select_the_installed_psycopg3_driver():
    assert normalize_database_url("postgres://user:pass@db.example/reservations") == \
        "postgresql+psycopg://user:pass@db.example/reservations"
    assert normalize_database_url("postgresql://user:pass@db.example/reservations") == \
        "postgresql+psycopg://user:pass@db.example/reservations"
    engine = make_engine("postgres://user:pass@db.example/reservations")
    assert engine.dialect.driver == "psycopg"
    engine.dispose()


def test_interrupted_instance_creation_resumes_without_duplicate_create(tmp_path):
    journal = tmp_path / "maintenance" / "run.json"
    state = {"run_id": "run-123", "source_id": "db-old", "stage": "target_create_requested", "target_id": None}
    save_state(journal, state)
    loaded = load_state(journal)
    assert loaded["run_id"] == "run-123"
    assert resume_action(loaded) == "inspect_provider_by_run_id"
    loaded["target_id"] = "db-new"
    assert resume_action(loaded) == "poll_existing_target"
    assert resume_action({"stage": "completed"}) == "already_completed"
