"""Guarded Render Postgres replacement workflow with a durable recovery journal."""
import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from backend.rules import BookingWindow, find_room_conflicts, summarize_reservations
from maintenance.render_api import RenderAPI
from maintenance.safety import validate_backup_manifest
from maintenance.workflow_state import load_state, resume_action, save_state

import httpx
import psycopg

logger = logging.getLogger("maintenance.replacement")


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Set {name} in the local environment before starting replacement")
    return value


def pg_env(database_url: str) -> dict[str, str]:
    parsed = urlparse(database_url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise RuntimeError("The source and target must be PostgreSQL URLs")
    return {
        **os.environ,
        "PGHOST": parsed.hostname or "",
        "PGPORT": str(parsed.port or 5432),
        "PGUSER": unquote(parsed.username or ""),
        "PGPASSWORD": unquote(parsed.password or ""),
        "PGDATABASE": unquote(parsed.path.lstrip("/")),
        "PGSSLMODE": "disable" if parsed.hostname in {"localhost", "127.0.0.1"} else "require",
    }


def run_pg_tool(program: str, args: list[str], database_url: str):
    if not shutil.which(program):
        raise RuntimeError(f"{program} is required; install the PostgreSQL client tools")
    subprocess.run([program, *args], env=pg_env(database_url), check=True, timeout=600,
                   capture_output=True, text=True)


def backup_database(database_url: str, source_id: str, run_id: str, backup_dir: str) -> dict:
    directory = Path(backup_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_id}-{source_id}.dump"
    run_pg_tool("pg_dump", ["--format=custom", "--no-owner", "--file", str(path)], database_url)
    run_pg_tool("pg_restore", ["--list", str(path)], database_url)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {"run_id": run_id, "source_id": source_id, "created_at": datetime.now(timezone.utc).isoformat(),
                "backup_path": str(path), "sha256": digest}
    manifest_path = path.with_suffix(".json")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


async def wait_for_database(api: RenderAPI, database_id: str, timeout_seconds: int = 900) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        current = await api.get_database(database_id)
        if current.get("status") == "available":
            return current
        if current.get("status") in {"recovery_failed", "unavailable"}:
            raise RuntimeError(f"New database entered unsafe status: {current.get('status')}")
        await asyncio.sleep(10)
    raise TimeoutError("Database did not become available within 15 minutes")


async def wait_for_database_deleted(api: RenderAPI, database_id: str, timeout_seconds: int = 900,
                                    poll_interval: float = 10.0) -> None:
    """Confirm provider deletion completed before requesting a quota-limited replacement."""
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        try:
            await api.get_database(database_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return
            raise
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError("Database deletion did not finish within 15 minutes")
        await asyncio.sleep(poll_interval)


async def wait_for_deploy(api: RenderAPI, service_id: str, deploy_id: str, timeout_seconds: int = 900):
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        state = await api.get_deploy(service_id, deploy_id)
        if state.get("status") == "live":
            return
        if state.get("status") in {"build_failed", "update_failed", "canceled", "pre_deploy_failed"}:
            raise RuntimeError(f"Backend deployment failed: {state.get('status')}")
        await asyncio.sleep(10)
    raise TimeoutError("Backend deployment did not finish within 15 minutes")


async def set_and_deploy(api: RenderAPI, service_id: str, key: str, value: str):
    await api.set_service_env(service_id, key, value)
    deploy = await api.deploy_service(service_id)
    await wait_for_deploy(api, service_id, deploy["id"])


def verify_http(url: str, expected_rows: list[dict] | None = None):
    health = httpx.get(url.rstrip("/") + "/health", timeout=15)
    health.raise_for_status()
    if health.json().get("database") != "reachable":
        raise RuntimeError("Backend health check did not confirm database connectivity")
    rows = httpx.get(url.rstrip("/") + "/reservations", timeout=15)
    rows.raise_for_status()
    data = rows.json()
    if expected_rows is not None:
        identity = lambda row: (row["id"], row["event_name"], row["room_name"], row["organizer"],
                                row["starts_at"], row["ends_at"], row["attendees"], row["created_at"])
        if [identity(row) for row in data] != [identity(row) for row in expected_rows]:
            raise RuntimeError("Restored reservation rows differ from the source snapshot")
    return data


def rollback_test_write(database_url: str):
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO reservations (event_name, room_name, organizer, starts_at, ends_at, attendees, created_at) "
            "VALUES (%s, %s, %s, now(), now() + interval '1 hour', 1, now())",
            ("maintenance verification", "__verification__", "controller"),
        )
        connection.rollback()


def verify_identifier_generation(database_url: str):
    """Check that a restored sequence can allocate a fresh, non-colliding ID."""
    with psycopg.connect(database_url) as connection:
        previous_max = connection.execute(
            "SELECT COALESCE(MAX(id), 0) FROM reservations"
        ).fetchone()[0]
        generated_id = connection.execute(
            "INSERT INTO reservations (event_name, room_name, organizer, starts_at, ends_at, attendees, created_at) "
            "VALUES (%s, %s, %s, now(), now() + interval '1 hour', 1, now()) RETURNING id",
            ("maintenance sequence check", "__verification__", "controller"),
        ).fetchone()[0]
        if generated_id <= previous_max:
            raise RuntimeError("Restored reservation ID generation would collide with existing records")
        connection.rollback()
    return generated_id


def db_row_signature(database_url: str) -> list[tuple]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT id, event_name, room_name, organizer, starts_at, ends_at, attendees, created_at "
            "FROM reservations ORDER BY id"
        ).fetchall()
    def time_key(value):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return [(row[0], row[1], row[2], row[3], time_key(row[4]), time_key(row[5]), row[6], time_key(row[7])) for row in rows]


def api_row_signature(rows: list[dict]) -> list[tuple]:
    def time_key(value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).isoformat()
    ordered = sorted(rows, key=lambda row: row["id"])
    return [(row["id"], row["event_name"], row["room_name"], row["organizer"],
             time_key(row["starts_at"]), time_key(row["ends_at"]), row["attendees"], time_key(row["created_at"])) for row in ordered]


def verify_domain_rule(rows: list[dict]):
    windows = [BookingWindow(row["room_name"], datetime.fromisoformat(row["starts_at"].replace("Z", "+00:00")),
                             datetime.fromisoformat(row["ends_at"].replace("Z", "+00:00")), row["event_name"])
               for row in rows]
    candidate = BookingWindow("Room A", datetime(2031, 1, 1, 10, tzinfo=timezone.utc),
                              datetime(2031, 1, 1, 11, tzinfo=timezone.utc), "rule verification")
    conflicts = tuple(sorted(find_room_conflicts(candidate, windows)))
    return conflicts, summarize_reservations((row["room_name"], row["attendees"]) for row in rows)


def verify_domain_rule_from_db(signature: list[tuple]):
    windows = [BookingWindow(row[2], row[4], row[5], row[1]) for row in signature]
    candidate = BookingWindow("Room A", datetime(2031, 1, 1, 10, tzinfo=timezone.utc),
                              datetime(2031, 1, 1, 11, tzinfo=timezone.utc), "rule verification")
    conflicts = tuple(sorted(find_room_conflicts(candidate, windows)))
    return conflicts, summarize_reservations((row[2], row[6]) for row in signature)


async def abort_prepared_replacement(source_id: str):
    """Resume writes on the verified source while retaining its backup and database."""
    if os.getenv("MAINTENANCE_ENABLED", "false").casefold() != "true":
        raise RuntimeError("Set MAINTENANCE_ENABLED=true to manage the prepared maintenance run")
    service_id = required("RENDER_BACKEND_SERVICE_ID")
    backend_url = required("RENDER_BACKEND_URL")
    configured_source = required("RENDER_POSTGRES_ID")
    if source_id != configured_source:
        raise RuntimeError("Abort source ID does not match the currently configured active database")
    journal_path = Path(os.getenv("BACKUP_DIR", "./backups")) / "maintenance-run.json"
    state = load_state(journal_path)
    if not state or state.get("stage") != "local_restore_verified" or state.get("source_id") != source_id:
        raise RuntimeError("Abort is allowed only for a locally verified run before source deletion")
    if not validate_backup_manifest(state.get("backup", {}), source_id):
        raise RuntimeError("The prepared run's backup no longer verifies; inspect the journal before proceeding")
    api = RenderAPI()
    try:
        source = await api.get_database(source_id)
        if source.get("status") != "available":
            raise RuntimeError("The source database is not available; refusing to leave maintenance mode")
        await set_and_deploy(api, service_id, "MAINTENANCE_MODE", "false")
        verify_http(backend_url, state["source_rows"])
        state["stage"] = "aborted"
        state["source_retained"] = True
        state["aborted_at"] = datetime.now(timezone.utc).isoformat()
        save_state(journal_path, state)
        logger.info("Replacement %s aborted before source deletion; source %s is retained and writes are enabled",
                    state["run_id"], source_id)
        return state
    except Exception:
        state["last_error"] = "See controller logs; sensitive provider responses are not written to the journal."
        save_state(journal_path, state)
        raise
    finally:
        await api.close()


async def execute_replacement(source_id: str, delete_source: bool = False, resume: bool = False,
                             prepare_only: bool = False):
    """Run only after the caller has explicitly approved this exact source ID."""
    if prepare_only and delete_source:
        raise RuntimeError("--prepare-only cannot be combined with --delete-source")
    if os.getenv("MAINTENANCE_ENABLED", "false").casefold() != "true":
        raise RuntimeError("Set MAINTENANCE_ENABLED=true only after reviewing the runbook")
    service_id = required("RENDER_BACKEND_SERVICE_ID")
    owner_id = required("RENDER_OWNER_ID")
    backend_url = required("RENDER_BACKEND_URL")
    journal_path = Path(os.getenv("BACKUP_DIR", "./backups")) / "maintenance-run.json"
    previous = load_state(journal_path)
    configured_source = (previous.get("target_id") if previous and previous.get("stage") == "completed"
                         else required("RENDER_POSTGRES_ID"))
    if source_id != configured_source:
        raise RuntimeError("Approval source ID does not match the currently configured active database")
    if previous and previous.get("stage") not in {"completed", "aborted"}:
        if not resume:
            raise RuntimeError(f"An unfinished run exists ({resume_action(previous)}); pass --resume after inspecting the journal")
        if previous.get("source_id") != source_id:
            raise RuntimeError("The unfinished journal belongs to a different source database")
        state = previous
    elif resume:
        raise RuntimeError("No unfinished maintenance run is available to resume")
    else:
        state = {"run_id": str(uuid.uuid4()), "source_id": source_id, "stage": "started", "target_id": None,
                 "created_at": datetime.now(timezone.utc).isoformat()}
    run_id = state["run_id"]
    single_instance = os.getenv("RENDER_SINGLE_ACTIVE_INSTANCE", "false").casefold() == "true"
    if prepare_only and not single_instance:
        raise RuntimeError("--prepare-only is only for the single-active-instance replacement path")
    if prepare_only and state["stage"] not in {"started", "writes_paused", "backup_verified", "local_restore_verified"}:
        raise RuntimeError("--prepare-only cannot resume after source deletion or target creation")
    api = RenderAPI()
    try:
        current_stage = state["stage"]
        if current_stage == "started":
            source = await api.get_database(source_id)
            if source.get("status") != "available":
                raise RuntimeError("Source database is not available; outages do not authorize replacement")
            logger.info("Replacement %s: source is available; pausing backend writes", run_id)
            await set_and_deploy(api, service_id, "MAINTENANCE_MODE", "true")
            state["stage"] = "writes_paused"
            save_state(journal_path, state)

        if state["stage"] == "writes_paused":
            pause = httpx.post(backend_url.rstrip("/") + "/reservations", json={
                "event_name": "maintenance pause check", "room_name": "__pause_check__", "organizer": "controller",
                "starts_at": "2031-01-01T10:00:00Z", "ends_at": "2031-01-01T11:00:00Z", "attendees": 1,
            }, timeout=15)
            if pause.status_code != 503:
                raise RuntimeError("Writes were not confirmed paused; stopping before backup")
            source_rows = verify_http(backend_url)
            source_info = await api.get_connection_info(source_id)
            manifest = backup_database(source_info["externalConnectionString"], source_id, run_id,
                                       os.getenv("BACKUP_DIR", "./backups"))
            if not validate_backup_manifest(manifest, source_id):
                raise RuntimeError("Backup verification failed")
            if db_row_signature(source_info["externalConnectionString"]) != api_row_signature(source_rows):
                raise RuntimeError("The API source snapshot does not match the database snapshot")
            state.update(stage="backup_verified", backup=manifest, source_rows=source_rows)
            save_state(journal_path, state)
            logger.info("Replacement %s: verified backup created at %s with %s reservation(s)",
                        run_id, manifest["backup_path"], len(source_rows))

        manifest = state["backup"]
        if not validate_backup_manifest(manifest, source_id):
            raise RuntimeError("The saved backup is missing or its checksum no longer matches")
        source_rows = state["source_rows"]
        backup_path = manifest["backup_path"]

        if single_instance and state["stage"] == "backup_verified":
            restore_url = required("RESTORE_TARGET_URL")
            run_pg_tool("pg_restore", ["--clean", "--if-exists", "--no-owner", "--exit-on-error", backup_path], restore_url)
            restored_signature = db_row_signature(restore_url)
            if (restored_signature != api_row_signature(source_rows)
                    or verify_domain_rule_from_db(restored_signature) != verify_domain_rule(source_rows)):
                raise RuntimeError("Isolated local restore did not match the source snapshot; source was retained")
            verify_identifier_generation(restore_url)
            state["stage"] = "local_restore_verified"
            state["local_restore_verified_at"] = datetime.now(timezone.utc).isoformat()
            save_state(journal_path, state)
            logger.info("Replacement %s: isolated local restore matches source; source deletion is approved", run_id)

        if single_instance and state["stage"] == "local_restore_verified":
            if prepare_only or not delete_source:
                logger.info("Replacement %s: isolated restore is verified; source database is retained pending explicit deletion approval",
                            run_id)
                return state
            await api.delete_database(source_id)
            await wait_for_database_deleted(api, source_id)
            state["stage"] = "source_deleted_after_local_verification"
            state["source_deleted"] = True
            save_state(journal_path, state)
            logger.info("Replacement %s: deleted source resource after verified local restore", run_id)

        target_name = state.get("target_name") or f"activity-reservations-{run_id[:8]}"
        if state["stage"] in {"backup_verified", "source_deleted_after_local_verification"}:
            state.update(stage="target_create_requested", target_name=target_name)
            save_state(journal_path, state)
            target = await api.create_database(
                name=target_name, owner_id=owner_id, plan=os.getenv("RENDER_POSTGRES_PLAN", "free"),
                region=os.getenv("RENDER_REGION", "singapore"), version=os.getenv("RENDER_POSTGRES_VERSION", "16"),
                database_name=os.getenv("RENDER_DATABASE_NAME", "reservations"),
                database_user=os.getenv("RENDER_DATABASE_USER", "reservations_owner"),
            )
            target_id = target.get("id")
            if not target_id:
                raise RuntimeError("Provider did not return a target ID; inspect resources by the journal run name")
            state["target_id"] = target_id
            save_state(journal_path, state)
            logger.info("Replacement %s: provider created target resource %s", run_id, target_id)
        elif state["stage"] == "target_create_requested" and not state.get("target_id"):
            matches = await api.find_databases_by_name(target_name, owner_id)
            if len(matches) != 1:
                raise RuntimeError(f"Found {len(matches)} resources named {target_name}; inspect provider state before retrying")
            state["target_id"] = matches[0]["id"]
            save_state(journal_path, state)

        target_id = state.get("target_id")
        if not target_id and state["stage"] not in {"target_ready", "restored", "switched_and_verified"}:
            raise RuntimeError("No verified target database ID is present in the journal")
        if state["stage"] == "target_create_requested":
            await wait_for_database(api, target_id)
            state["stage"] = "target_ready"
            save_state(journal_path, state)
            logger.info("Replacement %s: target %s is available", run_id, target_id)
        target_url = None
        if state["stage"] == "target_ready":
            target_info = await api.get_connection_info(target_id)
            target_url = target_info["externalConnectionString"]
            run_pg_tool("pg_restore", ["--clean", "--if-exists", "--no-owner", "--exit-on-error", backup_path], target_url)
            state["stage"] = "restored"
            save_state(journal_path, state)
            logger.info("Replacement %s: restored application schema and records to target %s", run_id, target_id)

        if state["stage"] == "restored":
            target_info = await api.get_connection_info(target_id)
            target_url = target_info["externalConnectionString"]
            restored_signature = db_row_signature(target_url)
            if (restored_signature != api_row_signature(source_rows)
                    or verify_domain_rule_from_db(restored_signature) != verify_domain_rule(source_rows)):
                raise RuntimeError("New database contents differ from the source snapshot")
            await set_and_deploy(api, service_id, "DATABASE_URL", target_info["internalConnectionString"])
            rows = verify_http(backend_url, source_rows)
            if verify_domain_rule(rows) != verify_domain_rule(source_rows):
                raise RuntimeError("The domain rule produced a different result after restoration")
            rollback_test_write(target_url)
            state["stage"] = "switched_and_verified"
            state["verified_rows"] = len(rows)
            save_state(journal_path, state)
            logger.info("Replacement %s: switched backend and verified %s row(s) and a rolled-back test write",
                        run_id, len(rows))

        if state["stage"] == "switched_and_verified":
            await set_and_deploy(api, service_id, "MAINTENANCE_MODE", "false")
            verify_http(backend_url, source_rows)
            state["stage"] = "completed"
            state["completed_at"] = datetime.now(timezone.utc).isoformat()
            save_state(journal_path, state)
            logger.info("Replacement %s: maintenance ended; active database is %s", run_id, target_id)

        if delete_source and not single_instance and state.get("stage") == "completed" and not state.get("source_deleted"):
            await api.delete_database(source_id)
            await wait_for_database_deleted(api, source_id)
            state["source_deleted"] = True
            save_state(journal_path, state)
            logger.info("Replacement %s: deleted retained source resource %s after successful switch", run_id, source_id)
        logger.info("Completed database replacement run %s; source=%s target=%s rows=%s",
                    run_id, source_id, target_id, state.get("verified_rows", 0))
        return state
    except Exception:
        # Keep maintenance mode on and preserve all artifacts for safe manual recovery.
        state["last_error"] = "See controller logs; sensitive provider responses are not written to the journal."
        save_state(journal_path, state)
        raise
    finally:
        await api.close()



