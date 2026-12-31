## Quick Start

### 1. Run locally with Python (Windows PowerShell)

```powershell
cd pinecrest
pip install -r requirements.txt
python -m pytest -q
$env:PINECREST_DATABASE_URL = "sqlite:///./pinecrest.db"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for interactive Swagger documentation, or hit `/healthz` and `/readyz`.

### 2. Run with Docker

```powershell
docker build -t pinecrest-gravity .
docker run --rm -p 8000:8000 -e PINECREST_DATABASE_URL=sqlite:////tmp/pinecrest.db pinecrest-gravity
```

### 3. Smoke-test tenant-scoped endpoints

All tenant-scoped endpoints require `X-Tenant-Id`.

```powershell
curl.exe "http://127.0.0.1:8000/healthz"
curl.exe "http://127.0.0.1:8000/readyz"
curl.exe -H "X-Tenant-Id: pinecrest_health_alliance" "http://127.0.0.1:8000/admin/status"
curl.exe -H "X-Tenant-Id: pinecrest_health_alliance" "http://127.0.0.1:8000/v1/members/SYN-M-497560"
curl.exe -H "X-Tenant-Id: pinecrest_health_alliance" "http://127.0.0.1:8000/v1/worklist?care_manager=Farouk%20S."
```

Log an outreach outcome (idempotent via `Idempotency-Key`):

```powershell
curl.exe -X POST "http://127.0.0.1:8000/v1/outcomes" `
  -H "Content-Type: application/json" `
  -H "X-Tenant-Id: pinecrest_health_alliance" `
  -H "Idempotency-Key: call-001" `
  -d '{"member_id":"SYN-M-497560","outcome":"scheduled","contacted_at":"2026-12-20T10:00:00Z","notes":"Scheduled lab visit"}'
```

## Configuration

Environment variables use the `PINECREST_` prefix:

- `PINECREST_DATABASE_URL`: Database connection string (default `sqlite:///./pinecrest.db`; supports `postgresql+psycopg://...`).
- `PINECREST_DEFAULT_TENANT`: Tenant ingested at startup (default `pinecrest_health_alliance`).
- `PINECREST_DATA_DIR`: Directory containing Corvana JSON exports (default `./data`).
- `PINECREST_BEARER_TOKEN`: Optional Bearer token; when set, all tenant-scoped routes require `Authorization: Bearer <token>`.
- `PINECREST_LOG_LEVEL`: Logging level (default `INFO`).

## Stack & Design Choices

- **Framework:** FastAPI + Uvicorn for fast iteration, Pydantic validation, and automatic OpenAPI docs.
- **Persistence:** SQLAlchemy 2.0 with SQLite by default for zero-friction local/test runs and PostgreSQL support via `PINECREST_DATABASE_URL` for durable cloud deployment.
- **Tenant Isolation:** Every golden record, ingest batch, dead-letter record, outreach log, and audit event is keyed or indexed by `tenant_id` (`(tenant_id, member_id)` composite primary key on `member_golden`). Cross-tenant lookups return `404`.
- **Idempotency:**
  - **Ingest:** Computes a SHA-256 hash over sorted `members_page_*.json` files and `recent_claims.json`. Re-running identical files short-circuits via `batch_ingest_records (tenant_id, bundle_sha256)` without modifying counts or values.
  - **Outcomes:** `POST /v1/outcomes` enforces uniqueness on `(tenant_id, idempotency_key)` and only advances `last_contact_at` / `last_contact_outcome` when `contacted_at` is newer.
- **Structured Logging:** Single-line UTF-8 JSON logs with an explicit allowlist of operational fields (`tenant_id`, `run_id`, counts, `member_id`, `event`). No names, phones, or birth years are logged.

## Assumptions

- `pinecrest_health_alliance` is the default tenant for the attached synthetic export bundle (`snapshot_date: 2026-12-15`, 115 raw rows across 5 pages).
- `outreach_opt_out` ambiguity is handled conservatively: only explicitly opted-in rows (`"N"`, `"no"`, `"false"`, `"0"`) with `enrollment_status == "active"` are marked `is_callable = True`.
- `recent_claims.json` entries marked `"informational"` are surfaced as context on the member record and do **not** automatically close `open_gaps` without a formal HEDIS reconciliation rule.
- Priority scoring is deterministic: weights `risk_level` (`Very High` > `High` > `Moderate` > `Low`), number of open gaps plus small boosts for `GSD`/`EED`, recency adjustments relative to `snapshot_date`, and outcome penalties (`refused`, `scheduled`, `reached`, etc.), with `member_id` as a stable tie-breaker.
- Local/smoke deployments may leave `PINECREST_BEARER_TOKEN` empty; production deployments should set it and terminate TLS at the platform ingress.

## Data Issues Found & How They Were Handled

- **Unnormalized `outreach_opt_out`:** Values mix `"N"`, `"no"`, `"0"`, `""`, `"Y"`, `"yes"`, and `"TRUE"` (e.g., `SYN-M-213309`, `SYN-M-961601`, `SYN-M-897518`). Handled by normalizing into `"yes"`, `"no"`, or `"unknown"`, and suppressing both `"yes"` and `"unknown"` from active call worklists.
- **Malformed or missing phone numbers:** Includes `"000-000-0000"` (`SYN-M-458229`), `"(313) 555-01"` (`SYN-M-355923`), `"5550100"` (`SYN-M-053968`), `""` (`SYN-M-367872`), and `"N/A"` (`SYN-M-134378`). Handled by validating digits/placeholders, storing `phone_valid=false`, keeping `phone_raw` for audit, and preserving the golden member record.
- **Non-callable enrollment statuses:** Contains `"deceased"` (`SYN-M-459949`, `SYN-M-444415`, `SYN-M-620987`) and `"pending"` (`SYN-M-232777`, `SYN-M-115917`). Handled by setting `is_callable=false` so they are excluded from `/v1/worklist`.
- **Non-ASCII care-manager names:** `"Engström K."` uses UTF-8 diacritics. Handled by enforcing UTF-8 file reads and `ensure_ascii=False` in JSON logs.
- **Informational claims & missing remote write API:** `recent_claims.json` has 4 informational claims (`AWV`, `A1C-LAB`, `FLU`, `AWV`), and `metadata.json` notes `POST /v1/outcomes` is not implemented in the export. Claims are attached as context rather than closing gaps, and outcomes are persisted locally with idempotency keys.