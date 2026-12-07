"""Unit tests for deterministic domain and maintenance decisions."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.rules import BookingWindow, find_room_conflicts, summarize_reservations
from backend.database import make_engine, normalize_database_url
from maintenance.safety import decide_replacement, validate_backup_manifest
from maintenance.workflow_state import resume_action, save_state, load_state
from maintenance import controller, replacement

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


def test_temporary_provider_failure_stops_status_check_without_replacement(monkeypatch, tmp_path):
    class TemporaryProviderFailure(RuntimeError):
        pass

    class FailingAPI:
        async def get_database(self, database_id):
            raise TemporaryProviderFailure("temporary provider timeout")

        async def close(self):
            return None

    monkeypatch.setenv("RENDER_POSTGRES_ID", "db-source")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    monkeypatch.setattr(controller, "RenderAPI", FailingAPI)
    with pytest.raises(TemporaryProviderFailure):
        asyncio.run(controller.check_once())


def test_resuming_uncertain_create_finds_existing_target_without_creating_another(monkeypatch, tmp_path):
    backup = tmp_path / "run.dump"
    backup.write_bytes(b"verified backup contents")
    import hashlib
    manifest = {"source_id": "db-source", "backup_path": str(backup),
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()}
    journal = tmp_path / "maintenance-run.json"
    save_state(journal, {
        "run_id": "run-123", "source_id": "db-source", "stage": "target_create_requested",
        "target_name": "activity-reservations-run-123", "target_id": None,
        "backup": manifest, "source_rows": [],
    })

    class StopBeforeRestore(RuntimeError):
        pass

    class RecoveryAPI:
        create_calls = 0
        find_calls = 0

        async def find_databases_by_name(self, name, owner_id):
            self.find_calls += 1
            assert name == "activity-reservations-run-123"
            return [{"id": "db-target"}]

        async def create_database(self, **kwargs):
            self.create_calls += 1
            raise AssertionError("Recovery must not issue a second create request")

        async def close(self):
            return None

    api = RecoveryAPI()
    monkeypatch.setenv("MAINTENANCE_ENABLED", "true")
    monkeypatch.setenv("RENDER_BACKEND_SERVICE_ID", "service-api")
    monkeypatch.setenv("RENDER_OWNER_ID", "owner-account")
    monkeypatch.setenv("RENDER_BACKEND_URL", "https://api.example.test")
    monkeypatch.setenv("RENDER_POSTGRES_ID", "db-source")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("RENDER_SINGLE_ACTIVE_INSTANCE", "false")
    monkeypatch.setattr(replacement, "RenderAPI", lambda: api)

    async def stop_before_restore(_api, _database_id):
        raise StopBeforeRestore("test stop after target recovery")

    monkeypatch.setattr(replacement, "wait_for_database", stop_before_restore)
    with pytest.raises(StopBeforeRestore):
        asyncio.run(replacement.execute_replacement("db-source", resume=True))

    recovered = load_state(journal)
    assert api.find_calls == 1
    assert api.create_calls == 0
    assert recovered["target_id"] == "db-target"
    assert recovered["stage"] == "target_create_requested"


def test_database_delete_waits_until_provider_reports_resource_missing():
    class DeletingAPI:
        def __init__(self):
            self.checks = 0

        async def get_database(self, database_id):
            self.checks += 1
            assert database_id == "db-source"
            if self.checks < 3:
                return {"status": "deleting"}
            request = replacement.httpx.Request("GET", "https://api.render.com/v1/postgres/db-source")
            response = replacement.httpx.Response(404, request=request)
            raise replacement.httpx.HTTPStatusError("not found", request=request, response=response)

    api = DeletingAPI()
    asyncio.run(replacement.wait_for_database_deleted(api, "db-source", poll_interval=0))
    assert api.checks == 3


def test_prepare_only_verifies_local_restore_and_retains_source(monkeypatch, tmp_path):
    import hashlib

    backup = tmp_path / "run.dump"
    backup.write_bytes(b"verified snapshot")
    manifest = {"source_id": "db-source", "backup_path": str(backup),
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()}

    class PreparationAPI:
        delete_calls = 0

        async def get_database(self, database_id):
            assert database_id == "db-source"
            return {"status": "available"}

        async def get_connection_info(self, database_id):
            assert database_id == "db-source"
            return {"externalConnectionString": "postgresql://source"}

        async def delete_database(self, database_id):
            self.delete_calls += 1
            raise AssertionError("Preparation must retain the source database")

        async def close(self):
            return None

    api = PreparationAPI()
    verified_ids = []

    class PausedResponse:
        status_code = 503

    async def no_deploy(_api, _service_id, _key, _value):
        return None

    monkeypatch.setenv("MAINTENANCE_ENABLED", "true")
    monkeypatch.setenv("RENDER_BACKEND_SERVICE_ID", "service-api")
    monkeypatch.setenv("RENDER_OWNER_ID", "owner-account")
    monkeypatch.setenv("RENDER_BACKEND_URL", "https://api.example.test")
    monkeypatch.setenv("RENDER_POSTGRES_ID", "db-source")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("RENDER_SINGLE_ACTIVE_INSTANCE", "true")
    monkeypatch.setenv("RESTORE_TARGET_URL", "postgresql://local/restore")
    monkeypatch.setattr(replacement, "RenderAPI", lambda: api)
    monkeypatch.setattr(replacement, "set_and_deploy", no_deploy)
    monkeypatch.setattr(replacement, "verify_http", lambda _url, _expected=None: [])
    monkeypatch.setattr(replacement.httpx, "post", lambda *_args, **_kwargs: PausedResponse())
    monkeypatch.setattr(replacement, "backup_database", lambda *_args: manifest)
    monkeypatch.setattr(replacement, "run_pg_tool", lambda *_args: None)
    monkeypatch.setattr(replacement, "db_row_signature", lambda _url: [])
    monkeypatch.setattr(replacement, "verify_identifier_generation", lambda _url: verified_ids.append(True))

    state = asyncio.run(replacement.execute_replacement("db-source", prepare_only=True))

    assert state["stage"] == "local_restore_verified"
    assert load_state(tmp_path / "maintenance-run.json")["stage"] == "local_restore_verified"
    assert verified_ids == [True]
    assert api.delete_calls == 0


def test_abort_prepared_run_reenables_source_writes_without_deletion(monkeypatch, tmp_path):
    import hashlib

    backup = tmp_path / "run.dump"
    backup.write_bytes(b"verified snapshot")
    manifest = {"source_id": "db-source", "backup_path": str(backup),
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()}
    journal = tmp_path / "maintenance-run.json"
    save_state(journal, {"run_id": "run-123", "source_id": "db-source",
                         "stage": "local_restore_verified", "backup": manifest, "source_rows": []})

    class AbortAPI:
        async def get_database(self, database_id):
            assert database_id == "db-source"
            return {"status": "available"}

        async def close(self):
            return None

    deployments = []
    verified = []

    async def record_deploy(_api, service_id, key, value):
        deployments.append((service_id, key, value))

    monkeypatch.setenv("MAINTENANCE_ENABLED", "true")
    monkeypatch.setenv("RENDER_BACKEND_SERVICE_ID", "service-api")
    monkeypatch.setenv("RENDER_BACKEND_URL", "https://api.example.test")
    monkeypatch.setenv("RENDER_POSTGRES_ID", "db-source")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    monkeypatch.setattr(replacement, "RenderAPI", AbortAPI)
    monkeypatch.setattr(replacement, "set_and_deploy", record_deploy)
    monkeypatch.setattr(replacement, "verify_http", lambda url, expected: verified.append((url, expected)))

    state = asyncio.run(replacement.abort_prepared_replacement("db-source"))

    assert state["stage"] == "aborted"
    assert state["source_retained"] is True
    assert load_state(journal)["stage"] == "aborted"
    assert deployments == [("service-api", "MAINTENANCE_MODE", "false")]
    assert verified == [("https://api.example.test", [])]



