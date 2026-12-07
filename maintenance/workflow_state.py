"""Durable journal helpers for idempotent replacement recovery."""
import json
from pathlib import Path


def save_state(path: str | Path, state: dict) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(destination)


def load_state(path: str | Path) -> dict | None:
    source = Path(path)
    return json.loads(source.read_text(encoding="utf-8")) if source.exists() else None


def resume_action(state: dict | None) -> str:
    """Return a safe next action without guessing about an uncertain create call."""
    if not state:
        return "start"
    stage = state.get("stage")
    if stage == "target_create_requested" and not state.get("target_id"):
        return "inspect_provider_by_run_id"
    if stage == "target_create_requested" and state.get("target_id"):
        return "poll_existing_target"
    if stage == "target_ready":
        return "restore_existing_target"
    if stage == "backup_verified":
        return "continue_from_verified_backup"
    if stage == "completed":
        return "already_completed"
    return "stop_and_review"
