"""Pure gates and backup validation shared by the maintenance controller and tests."""
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path


def decide_replacement(status: str, expires_at: datetime | None, now: datetime, warning_days: int) -> str:
    """Never infer deletion/replacement from outages or empty data."""
    if status != "available":
        return "stop"
    if expires_at is None:
        return "wait"
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return "replace" if expires_at <= now + timedelta(days=warning_days) else "wait"


def validate_backup_manifest(manifest: dict, expected_source_id: str) -> bool:
    path = Path(manifest.get("backup_path", ""))
    if manifest.get("source_id") != expected_source_id or not path.is_file():
        return False
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest == manifest.get("sha256")
