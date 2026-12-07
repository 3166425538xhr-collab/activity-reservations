# Campus Activity Reservations

A small multi-component Python application for reserving campus event rooms. It rejects overlapping bookings for the same room, persists reservations with SQLAlchemy, exposes a FastAPI REST API, and displays records and room statistics in Streamlit.

## Architecture and data flow

```text
Streamlit UI -> FastAPI endpoint -> ReservationService -> SQLAlchemy -> PostgreSQL/SQLite
                                       |
                                       +-> pure overlap and aggregation rules
```

The Streamlit process calls the project's own API; it never connects to the database. `backend/rules.py` contains pure deterministic functions. `backend/service.py` uses procedural steps and a `ReservationService` class to coordinate rules and persistence. The ORM model is not used as a substitute for the custom service class.

## Features

- List reservations, filter by room, create bookings, and update bookings.
- Reject a booking when its room has an overlapping time interval. Time windows are half-open, so a booking ending at 11:00 does not conflict with one starting at 11:00.
- Show reservation and attendee totals, with a chart grouped by room.
- Validate request bodies and return clear HTTP errors for invalid data, missing records, and room conflicts.
- Log important writes and failures; the database health check confirms connectivity.
- Pause writes during an explicitly approved maintenance workflow.

## Local setup

Python 3.12 is the reference runtime. Create a virtual environment and install the pinned dependencies:

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env`. The default database is a local SQLite file. Local storage uses Python's built-in `sqlite3` driver; cloud storage uses Render PostgreSQL through the pinned `psycopg` 3.2.6 driver and SQLAlchemy 2.0.39. The database module normalizes Render's PostgreSQL URL schemes to SQLAlchemy's `postgresql+psycopg` dialect. Start the API and UI in separate terminals from the project root:

```bash
uvicorn backend.main:app --reload
streamlit run frontend/app.py
```

Or run both with `python start.py`; Ctrl+C stops the child processes. If `MAINTENANCE_ENABLED=true`, the same launcher also starts the maintenance status-check loop. Local development does not require cloud credentials unless that loop is enabled.

The first API startup creates the SQLAlchemy tables. The `tests/test_api.py` fixture creates and drops a separate in-memory SQLite database. Test data is synthetic and is defined in `tests/conftest.py`; no live service or cloud account is used by tests.

## API

Interactive API documentation is available at `/docs` while the backend is running.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Check API and database connectivity |
| GET | `/reservations?room=Room%20A` | List reservations, optionally filtered by room |
| POST | `/reservations` | Create a reservation and apply the conflict rule |
| PATCH | `/reservations/{id}` | Update an existing reservation and recheck conflicts |
| GET | `/summary/stats` | Return reservation count, attendee total, and room totals |

## Tests and CI

Run the single test suite with:

```bash
python -m pytest -q
```

It includes parameterized unit tests for normal, boundary, and same-room cases; tests for maintenance decisions, temporary provider failures, invalid or missing backups, and recovery after an uncertain database-create request; and API integration tests that execute actual HTTP requests through the service layer into an isolated SQLAlchemy test database. At least one unit-test function uses `pytest.mark.parametrize`. GitHub Actions runs this same command on pushes and pull requests using Python 3.12 and the pinned `requirements.txt` dependencies.

The repository owner must preserve one failed CI run followed by a passing run after a real bug fix. The workflow does not skip failing tests. No cloud actions occur in CI.

### Publish the project and record the CI bug fix

Create an empty GitHub repository (a private repository is suitable; grant the instructor access by the assignment deadline), then run these commands from this project directory:

```bash
git init -b main
git add .
git commit -m "Build campus activity reservation app"
git remote add origin https://github.com/YOUR_ACCOUNT/YOUR_REPOSITORY.git
git push -u origin main
```

To capture the required failed-then-passing CI evidence without deploying faulty code, use a short-lived branch that is not configured for cloud deployment:

```bash
git switch -c ci-debug-example
```

In `backend/rules.py`, temporarily change the second comparison in `windows_overlap` from `start_b < end_a` to `start_b > end_a`. Commit and push that branch; the overlap unit test should fail in GitHub Actions. Restore `start_b < end_a`, commit the fix, and push again. Keep both workflow run links and add them below with the observed symptom, cause, fix, and verification result. Do not merge the faulty commit into the Render deployment branch.

**CI evidence:**

| Run | Result | Observation |
| --- | --- | --- |
| [Main branch baseline](https://github.com/3166425538xhr-collab/activity-reservations/actions/runs/47860079142) | Passed | All tests passed on the uploaded project. |
| [Temporary bug on `ci-failure-demo`](https://github.com/3166425538xhr-collab/activity-reservations/actions/runs/47860580906) | Failed as expected | Changing the second overlap comparison from `<` to `>` caused the booking overlap tests to fail. The faulty commit was isolated to this branch and was not deployed. |
| [Fix on `ci-failure-demo`](https://github.com/3166425538xhr-collab/activity-reservations/actions/runs/47860757278) | Passed | Restoring `<` made the full test suite pass. |

## Database maintenance controller

`maintenance/controller.py` uses `httpx.AsyncClient` to call Render's actual Postgres status API and checks `status` and `expiresAt`; it does not infer a replacement from a connection failure or an empty table. It supports scheduled checks and one-shot status checks:

```bash
python -m maintenance.controller --once
python -m maintenance.controller --interval 3600
```

The replacement implementation is in `maintenance/replacement.py`. It uses a durable journal, a custom-format `pg_dump`, checksum and archive checks, Render's API to create a new PostgreSQL instance and update backend environment variables, `pg_restore`, backend redeploy polling, row and business-rule comparison, identifier-generation checks on the isolated restore, a rolled-back verification write, and a final health check. Required PostgreSQL client tools (`pg_dump`, `pg_restore`) must be installed on the controller machine. On Windows, set `PG_BIN_DIR` in `.env` to the directory containing those executables if they are not already on `PATH`.

### Cloud configuration

Create a Render API key in the account dashboard. Connect the GitHub repository to Render and deploy the Blueprint in `render.yaml`; it creates the FastAPI web service and its initial free PostgreSQL instance in Singapore, and supplies the same-region internal database URL through `fromDatabase`. The Streamlit Community Cloud app uses repository `3166425538xhr-collab/activity-reservations`, branch `main`, entrypoint `frontend/app.py`, Python 3.12, and secret `API_URL` pointing to the Render backend. The app entrypoint is `frontend/app.py`; dependencies are in the root `requirements.txt`.

**Free-tier limits:** Render's current free Postgres plan expires 30 days after creation. An expired database is inaccessible, and Render deletes it after a further 14-day grace period unless it is upgraded. Free Postgres has no backups, so export and verify a backup before the expiry date; the maintenance controller's replacement procedure does not extend the provider's retention window. Free web services also spin down after 15 minutes without inbound traffic and can take about a minute to start again. These free resources are suitable for a short classroom demonstration, not long-term storage or production. See [Render's current free-instance limits](https://render.com/docs/free#free-postgres).

**Current deployment status:** The FastAPI service is live at [activity-reservations-api-ypsk.onrender.com](https://activity-reservations-api-ypsk.onrender.com). Render's health checks received HTTP 200 from `/health`, and the PostgreSQL instance contains the `reservations` table. The Streamlit frontend is live at [3166425538xhr-collab-activity-reservations-frontendapp-mkpfqc.streamlit.app](https://3166425538xhr-collab-activity-reservations-frontendapp-mkpfqc.streamlit.app); its dashboard loaded the reservation and attendee metrics from the API. The free database is scheduled to expire on 2027-01-07 at 00:40 China Standard Time; export the records and upgrade or replace the database before that time.

The read-only [cloud smoke workflow](.github/workflows/cloud-smoke.yml) checks `/health`, `/summary/stats`, and `/reservations`. Its first main-branch run passed with HTTP 200 on all three endpoints and confirmed that the database is reachable: [GitHub Actions run](https://github.com/3166425538xhr-collab/activity-reservations/actions/runs/47874029286). Run it manually from the **Actions** tab when needed.

### Streamlit Community Cloud deployment

1. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) and choose **Create app**.
2. Select repository `3166425538xhr-collab/activity-reservations`, branch `main`, and main file path `frontend/app.py`.
3. In **Advanced settings**, choose Python 3.12 and add this value in **Secrets**:

   ```toml
   API_URL = "https://activity-reservations-api-ypsk.onrender.com"
   ```

4. Deploy the app, then verify that the reservation list loads and a synthetic reservation can be created. The first request after Render's free API service has spun down can take about a minute.

Set these variables only in the controller's local `.env` or the corresponding provider secret stores:

| Variable | Use |
| --- | --- |
| `RENDER_API_KEY` | Render API bearer token with the required resource permissions |
| `RENDER_POSTGRES_ID` | Exact source PostgreSQL resource ID |
| `RENDER_BACKEND_SERVICE_ID` | Render backend service ID whose `DATABASE_URL` is switched |
| `RENDER_OWNER_ID` | Render workspace/owner ID used to create the target database |
| `RENDER_BACKEND_URL` | Deployed API base URL used for pause and post-switch verification |
| `RENDER_POSTGRES_PLAN`, `RENDER_REGION`, `RENDER_POSTGRES_VERSION` | Target instance plan and placement |
| `RENDER_SINGLE_ACTIVE_INSTANCE` | Use `true` when the selected account plan allows only one active PostgreSQL instance |
| `RESTORE_TARGET_URL` | Isolated local PostgreSQL database for pre-deletion restore validation in single-instance mode |
| `RENDER_DATABASE_NAME`, `RENDER_DATABASE_USER` | Target database and user names |
| `BACKUP_DIR` | Durable local backup and maintenance-journal directory |
| `PG_BIN_DIR` | Optional directory containing `pg_dump` and `pg_restore` on Windows |
| `MAINTENANCE_EXPIRY_WARNING_DAYS` | How early before expiry a replacement is proposed |
| `MAINTENANCE_ENABLED` | Must be `true` before an explicitly approved replacement run |

`.env` is ignored by Git. Never put API keys, passwords, or real `.env` files in the repository, application responses, or logs. The backup contains application records; use synthetic data for the documented trial and protect the local backup directory.

### Replacement runbook

1. Confirm the exact source database and backend service IDs, permissions, plan quotas, region, database version, and backup storage. Check current provider pricing and active-instance limits in the account.
2. Ensure the source is available. The controller stops on an unavailable source. It then enables `MAINTENANCE_MODE`, deploys the write lock, verifies that a valid create request receives HTTP 503, and reads the source records.
3. Create and verify a timestamped custom-format backup outside the source database and backend. Keep the backup and JSON journal until the trial is accepted.
4. Create a uniquely named target PostgreSQL resource, wait for it to become available, restore the dump, and verify all reservation records. For the one-active-instance path, first restore to `RESTORE_TARGET_URL` and compare every record and rule result; only then delete the old cloud instance.
5. Update the backend's `DATABASE_URL`, redeploy, compare API records with the source snapshot, check database connectivity, and run a test insert inside a transaction that is rolled back.
6. Disable maintenance mode, redeploy, and verify records again. The old database is retained by default. Only pass `--delete-source` after successful verification and explicit authorization to delete that exact source.

For the Blueprint's one-active-instance free-plan quota, set `RENDER_SINGLE_ACTIVE_INSTANCE=true` and configure `RESTORE_TARGET_URL` for an isolated local PostgreSQL database. First run the controller with `--prepare-only`; it pauses writes, creates the final backup, restores it locally, verifies every record, the business-rule result, and fresh ID generation, then stops at journal stage `local_restore_verified` without deleting the source. The backend remains in maintenance mode while the prepared journal is reviewed. After explicit approval of the exact source deletion, resume with `--delete-source --resume`; the controller polls until the old resource is confirmed absent before creating the replacement. It then restores the verified backup. Keep the local copy until the cloud switch is complete. If deletion is not approved, `--abort-prepared` re-enables and verifies the source while retaining its backup. If the provider call times out during target creation, rerun with `--resume`; the controller searches for the exact run-specific resource name and will not issue a second create request if the result is uncertain.

An explicitly approved run is started with the exact source ID:

```bash
python -m maintenance.controller --execute-replacement --approve-source-id YOUR_SOURCE_ID
```

For a single-instance plan, first prepare and verify without deletion:

```bash
python -m maintenance.controller --execute-replacement --approve-source-id YOUR_SOURCE_ID --prepare-only
```

After reviewing the journal at `local_restore_verified` and explicitly approving deletion of that exact source, continue the same run:

```bash
python -m maintenance.controller --execute-replacement --approve-source-id YOUR_SOURCE_ID --delete-source --resume
```

If the deletion is not approved, restore service on the retained source:

```bash
python -m maintenance.controller --abort-prepared --approve-source-id YOUR_SOURCE_ID
```

For other interrupted stages, inspect the matching durable journal before resuming with `--resume`. Scheduled replacement requires `REPLACEMENT_APPROVED_SOURCE_ID` to equal the selected source ID. Scheduled deletion additionally requires `REPLACEMENT_DELETE_APPROVED_SOURCE_ID` to match that same ID.

The continuous status checker only starts a replacement when `MAINTENANCE_ENABLED=true` and `REPLACEMENT_APPROVED_SOURCE_ID` exactly matches the current source ID. After a successful replacement, update that approval to the new active database ID before authorizing a future run. These settings grant no account access by themselves; valid provider credentials and permissions are required. No cloud replacement trial has been run until its provider logs and resulting resources are available. Record the trial run ID, timestamps, source/target IDs, verification results, and redacted logs here after the real run.

### Local restore rehearsal

On 2026-12-08, a local PostgreSQL 16.16 rehearsal used one synthetic reservation in an isolated source database. A custom-format `pg_dump` archive passed `pg_restore --list` and restored into a separate local database. The source and restored row signatures and booking-rule results matched; sequence verification generated an ID above the existing maximum; both verification writes rolled back without changing stored rows. This confirms the local backup and restore checks only. The Render database remains active, and no cloud replacement is claimed.

## Design decisions

1. **Use half-open intervals for room bookings.** The problem is preventing two events from using the same room at once while still allowing back-to-back bookings. Closed intervals would incorrectly treat an event ending at 11:00 and another starting at 11:00 as a conflict, so the rule uses `[start, end)` and has an explicit boundary test. Room names are compared without case, while bookings in differently named rooms remain independent.
2. **Keep database access behind the API.** The frontend could connect to PostgreSQL directly, but that would duplicate validation and expose connection settings to the UI deployment. Streamlit calls FastAPI, and the service class applies the booking rule and commits through SQLAlchemy; this keeps the rule and transaction handling in one place. The accepted limitation is that the UI needs the API to be available before it can load or submit reservations.
3. **Pause writes and verify a restore before switching databases.** Creating a target while retaining the source would shorten downtime, but the selected Render free quota allows only one active free database in this workspace. The controller therefore pauses writes and verifies a local isolated restore, including row contents, the domain rule, and ID generation, before the explicitly authorized source deletion. This protects the last usable copy but requires a maintenance window, and a failed step leaves maintenance enabled for deliberate recovery.

## Sources, reused code, and AI use

All application, test, and maintenance code in this project was written for this assignment; no third-party source files or datasets are copied into the repository. Test and demo records are synthetic. OpenAI Codex was used to draft and review the project structure, implementation, tests, and documentation; generated code should be reviewed and verified by the student before submission. No credentials or private data should be provided to AI tools.

Provider setup references: [Render API](https://render.com/docs/api), [Render Blueprint YAML reference](https://render.com/docs/blueprint-spec), [Render Postgres API](https://api-docs.render.com/reference/create-postgres), [Render environment variable API](https://api-docs.render.com/reference/update-env-var), [Streamlit Community Cloud deployment](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy).

## Presentation checklist

- Demonstrate creating a reservation, the conflict response, the room statistics, and the API-to-database flow.
- Explain the half-open booking rule, functional/procedural/object-oriented code examples, and one design decision.
- Show the complete test suite, the failed-then-passing CI bug-fix pair, and evidence from one actual cloud replacement trial.
- Email the GitHub repository, Streamlit application, and Render backend links to `kovacs.adam.eke@gmail.com` at least three days before the presentation. Presentations are in Week 13; usual slot length is 15 minutes.




