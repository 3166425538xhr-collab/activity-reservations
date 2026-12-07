"""Scheduled status checks. Replacement is an explicit, separately authorized run."""
import argparse
import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from maintenance.render_api import RenderAPI
from maintenance.safety import decide_replacement

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("maintenance")


def load_local_env():
    """Load ignored local settings without overriding the caller's environment."""
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


load_local_env()
pg_bin_dir = os.getenv("PG_BIN_DIR", "").strip()
if pg_bin_dir:
    os.environ["PATH"] = pg_bin_dir + os.pathsep + os.environ.get("PATH", "")


async def check_once() -> dict:
    journal_path = Path(os.getenv("BACKUP_DIR", "./backups")) / "maintenance-run.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.exists() else {}
    database_id = journal.get("target_id") if journal.get("stage") == "completed" else os.getenv("RENDER_POSTGRES_ID", "")
    if not database_id:
        raise RuntimeError("Set RENDER_POSTGRES_ID to the explicitly selected source database")
    api = RenderAPI()
    try:
        status = await api.get_database(database_id)
    finally:
        await api.close()
    expires = datetime.fromisoformat(status["expiresAt"].replace("Z", "+00:00")) if status.get("expiresAt") else None
    action = decide_replacement(status.get("status", "unknown"), expires, datetime.now(timezone.utc),
                                int(os.getenv("MAINTENANCE_EXPIRY_WARNING_DAYS", "7")))
    result = {"checked_at": datetime.now(timezone.utc).isoformat(), "source_id": database_id,
              "status": status.get("status"), "expires_at": status.get("expiresAt"), "decision": action}
    logger.info("Database status check: %s", json.dumps(result))
    if action == "replace":
        logger.warning("Database is nearing expiry; schedule an explicitly approved replacement run.")
    return result


async def scheduler(interval_seconds: int):
    while True:
        try:
            journal_path = Path(os.getenv("BACKUP_DIR", "./backups")) / "maintenance-run.json"
            journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.exists() else {}
            if journal.get("stage") not in {None, "completed", "aborted"}:
                source_id = journal.get("source_id", "")
                approved_delete = os.getenv("REPLACEMENT_DELETE_APPROVED_SOURCE_ID", "") == source_id
                if (os.getenv("MAINTENANCE_ENABLED", "false").casefold() == "true"
                        and os.getenv("REPLACEMENT_APPROVED_SOURCE_ID", "") == source_id):
                    from maintenance.replacement import execute_replacement
                    await execute_replacement(source_id, delete_source=approved_delete, resume=True)
                else:
                    logger.warning("An unfinished maintenance journal needs review before another status check.")
                await asyncio.sleep(interval_seconds)
                continue
            result = await check_once()
            approved = os.getenv("REPLACEMENT_APPROVED_SOURCE_ID", "")
            if (result["decision"] == "replace" and approved == result["source_id"]
                    and os.getenv("MAINTENANCE_ENABLED", "false").casefold() == "true"):
                from maintenance.replacement import execute_replacement
                approved_delete = os.getenv("REPLACEMENT_DELETE_APPROVED_SOURCE_ID", "") == approved
                await execute_replacement(approved, delete_source=approved_delete)
            elif result["decision"] == "replace":
                logger.warning("Expiry requires attention; no matching source-specific approval is configured.")
        except Exception:
            logger.exception("Maintenance operation stopped; inspect the durable run journal before resuming")
        await asyncio.sleep(interval_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="perform one real asynchronous status API call")
    parser.add_argument("--interval", type=int, default=int(os.getenv("MAINTENANCE_INTERVAL_SECONDS", "3600")))
    parser.add_argument("--execute-replacement", action="store_true", help="run one replacement for the approved source database")
    parser.add_argument("--approve-source-id", help="exact RENDER_POSTGRES_ID approved for replacement")
    parser.add_argument("--delete-source", action="store_true", help="delete old source only after successful switch and verification")
    parser.add_argument("--resume", action="store_true", help="continue the unfinished journal for this same source ID")
    parser.add_argument("--prepare-only", action="store_true", help="back up and verify an isolated restore, then stop before source deletion")
    parser.add_argument("--abort-prepared", action="store_true", help="re-enable writes on the verified source without deleting it")
    args = parser.parse_args()
    if args.abort_prepared:
        if args.execute_replacement:
            raise SystemExit("Use --abort-prepared or --execute-replacement, not both.")
        if not args.approve_source_id:
            raise SystemExit("Pass --approve-source-id with the exact source ID recorded in the prepared journal.")
        from maintenance.replacement import abort_prepared_replacement
        asyncio.run(abort_prepared_replacement(args.approve_source_id))
        return
    if args.execute_replacement:
        if not args.approve_source_id:
            raise SystemExit("Pass --approve-source-id with the exact source ID after reviewing the replacement plan.")
        from maintenance.replacement import execute_replacement
        asyncio.run(execute_replacement(args.approve_source_id, delete_source=args.delete_source,
                                        resume=args.resume, prepare_only=args.prepare_only))
        return
    if args.once:
        asyncio.run(check_once())
    else:
        asyncio.run(scheduler(max(60, args.interval)))


if __name__ == "__main__":
    main()

