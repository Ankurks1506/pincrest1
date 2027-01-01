import csv
import io
import json
import logging
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.config import config
from app.db import Base, SessionFactory, check_db_connection, engine
from app.ingest import run_idempotent_ingest
from app.logging_cfg import setup_logging
from app.models import AuditEvent, DeadLetterMember, GoldenMember, IngestRun, OutreachLog
from app.priority import compute_priority_score

setup_logging(config.log_level)
logger = logging.getLogger("pinecrest.api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionFactory() as session:
        summary = run_idempotent_ingest(session, config.default_tenant, config.data_dir)
        logger.info(
            "startup_ingest_complete",
            extra={
                "tenant_id": config.default_tenant,
                "run_id": summary["run_id"],
                "records_seen": summary["records_seen"],
                "merged_count": summary["merged_count"],
                "quarantined_count": summary["quarantined_count"],
                "event": "startup_ingest",
            },
        )
    yield


app = FastAPI(title="Pinecrest Gravity Service", version="2.1.0", lifespan=lifespan)


def get_session():
    with SessionFactory() as session:
        yield session


def scoped_tenant(
    x_tenant_id: str = Header(..., alias="X-Tenant-Id"),
    authorization: str | None = Header(default=None),
) -> str:
    if config.bearer_token and authorization != f"Bearer {config.bearer_token}":
        raise HTTPException(status_code=401, detail="Unauthorized")
    tenant = x_tenant_id.strip().lower()
    if not tenant:
        raise HTTPException(status_code=400, detail="Missing tenant")
    return tenant


class OutreachCreate(BaseModel):
    member_id: str = Field(..., min_length=1)
    outcome: str = Field(..., pattern="^(reached|voicemail|no_answer|wrong_number|scheduled|refused)$")
    contacted_at: str = Field(..., min_length=10)
    notes: str | None = None


def to_member_payload(member: GoldenMember) -> dict:
    gaps = json.loads(member.open_gaps_json)
    return {
        "tenant_id": member.tenant_id,
        "member_id": member.member_id,
        "first_name": member.first_name,
        "last_name": member.last_name,
        "sex": member.sex,
        "birth_year": member.birth_year,
        "preferred_language": member.preferred_language,
        "phone": member.phone_raw,
        "phone_valid": member.phone_valid,
        "care_manager": member.care_manager,
        "risk_level": member.risk_level,
        "open_gaps": gaps,
        "opt_out_status": member.opt_out_status,
        "callable_eligible": member.callable_eligible,
        "enrollment_status": member.enrollment_status,
        "last_contact_at": member.last_contact_at,
        "last_contact_outcome": member.last_contact_outcome,
        "recent_claims": json.loads(member.recent_claims_json),
        "priority_score": compute_priority_score(
            member.risk_level,
            gaps,
            member.last_contact_at,
            member.last_contact_outcome,
            member.snapshot_date,
        ),
    }


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    if not check_db_connection():
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"status": "ready"}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics(tenant_id: str = Depends(scoped_tenant), session: Session = Depends(get_session)):
    members_total = session.scalar(
        select(func.count()).select_from(GoldenMember).where(GoldenMember.tenant_id == tenant_id)
    )
    outcomes_total = session.scalar(
        select(func.count()).select_from(OutreachLog).where(OutreachLog.tenant_id == tenant_id)
    )
    dlq_total = session.scalar(
        select(func.count()).select_from(DeadLetterMember).where(DeadLetterMember.tenant_id == tenant_id)
    )
    return (
        f'pinecrest_golden_members_total{{tenant="{tenant_id}"}} {members_total or 0}\n'
        f'pinecrest_outreach_logs_total{{tenant="{tenant_id}"}} {outcomes_total or 0}\n'
        f'pinecrest_dead_letter_total{{tenant="{tenant_id}"}} {dlq_total or 0}\n'
    )


@app.get("/admin/status")
def admin_status(tenant_id: str = Depends(scoped_tenant), session: Session = Depends(get_session)):
    runs = session.scalars(
        select(IngestRun)
        .where(IngestRun.tenant_id == tenant_id)
        .order_by(IngestRun.id.desc())
        .limit(20)
    ).all()
    golden_count = session.scalar(
        select(func.count()).select_from(GoldenMember).where(GoldenMember.tenant_id == tenant_id)
    )
    callable_count = session.scalar(
        select(func.count())
        .select_from(GoldenMember)
        .where(GoldenMember.tenant_id == tenant_id, GoldenMember.callable_eligible.is_(True))
    )
    outcomes_count = session.scalar(
        select(func.count()).select_from(OutreachLog).where(OutreachLog.tenant_id == tenant_id)
    )
    return {
        "tenant_id": tenant_id,
        "golden_members": golden_count,
        "callable_members": callable_count,
        "outcomes_logged": outcomes_count,
        "ingest_runs": [
            {
                "id": r.id,
                "snapshot_date": r.snapshot_date,
                "records_seen": r.records_seen,
                "merged_count": r.merged_count,
                "quarantined_count": r.quarantined_count,
                "status": r.status,
            }
            for r in runs
        ],
    }


@app.post("/admin/ingest")
def admin_ingest(tenant_id: str = Depends(scoped_tenant), session: Session = Depends(get_session)):
    summary = run_idempotent_ingest(session, tenant_id, config.data_dir)
    logger.info(
        "manual_ingest",
        extra={"tenant_id": tenant_id, "run_id": summary["run_id"], "event": "manual_ingest"},
    )
    return summary


@app.get("/v1/members/{member_id}")
def lookup_member(
    member_id: str,
    tenant_id: str = Depends(scoped_tenant),
    session: Session = Depends(get_session),
):
    member = session.get(GoldenMember, (tenant_id, member_id))
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    return to_member_payload(member)


@app.get("/v1/members")
def search_members(
    care_manager: str | None = Query(default=None),
    tenant_id: str = Depends(scoped_tenant),
    session: Session = Depends(get_session),
):
    stmt = select(GoldenMember).where(GoldenMember.tenant_id == tenant_id)
    if care_manager:
        stmt = stmt.where(GoldenMember.care_manager == care_manager)
    rows = session.scalars(stmt.order_by(GoldenMember.member_id)).all()
    return {"tenant_id": tenant_id, "count": len(rows), "data": [to_member_payload(r) for r in rows]}


@app.get("/v1/worklist")
def worklist(
    care_manager: str = Query(..., min_length=1),
    limit: int = Query(default=25, ge=1, le=200),
    tenant_id: str = Depends(scoped_tenant),
    session: Session = Depends(get_session),
):
    rows = session.scalars(
        select(GoldenMember).where(
            GoldenMember.tenant_id == tenant_id,
            GoldenMember.care_manager == care_manager,
            GoldenMember.callable_eligible.is_(True),
        )
    ).all()
    ranked = sorted(
        (to_member_payload(r) for r in rows),
        key=lambda item: (-item["priority_score"], item["member_id"]),
    )
    return {
        "tenant_id": tenant_id,
        "care_manager": care_manager,
        "count": len(ranked[:limit]),
        "data": ranked[:limit],
    }


@app.get("/v1/exports/sms")
def export_sms_csv(
    tenant_id: str = Depends(scoped_tenant),
    session: Session = Depends(get_session),
):
    if not config.enable_sms_export:
        raise HTTPException(status_code=503, detail="SMS export is disabled")

    rows = session.scalars(
        select(GoldenMember)
        .where(
            GoldenMember.tenant_id == tenant_id,
            GoldenMember.enrollment_status == "active",
            GoldenMember.opt_out_status == "no",
            GoldenMember.phone_valid.is_(True),
        )
        .order_by(GoldenMember.member_id)
    ).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["member_id", "phone", "preferred_language", "open_gaps"])

    exported_count = 0
    for member in rows:
        gaps = json.loads(member.open_gaps_json)
        if not gaps:
            continue
        writer.writerow(
            [
                member.member_id,
                member.phone_raw,
                member.preferred_language,
                ";".join(gaps),
            ]
        )
        exported_count += 1

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            event_type="sms_export",
            entity_id=f"sms_export:{exported_count}",
            detail_json=json.dumps({"exported_count": exported_count, "format": "csv"}),
        )
    )
    session.commit()

    logger.info(
        "sms_export_generated",
        extra={
            "tenant_id": tenant_id,
            "merged_count": exported_count,
            "event": "sms_export",
        },
    )

    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="corvana_sms_export.csv"'},
    )


@app.post("/v1/outcomes", status_code=201)
def record_outcome(
    body: OutreachCreate,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1),
    tenant_id: str = Depends(scoped_tenant),
    session: Session = Depends(get_session),
):
    member = session.get(GoldenMember, (tenant_id, body.member_id))
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")

    existing = session.scalar(
        select(OutreachLog).where(
            OutreachLog.tenant_id == tenant_id,
            OutreachLog.idempotency_key == idempotency_key,
        )
    )
    if existing:
        return {"replayed": True, "outcome_id": existing.id, "member_id": existing.member_id}

    entry = OutreachLog(
        tenant_id=tenant_id,
        member_id=body.member_id,
        idempotency_key=idempotency_key,
        outcome=body.outcome,
        contacted_at=body.contacted_at,
        notes=body.notes,
    )
    session.add(entry)

    if member.last_contact_at is None or body.contacted_at >= member.last_contact_at:
        member.last_contact_at = body.contacted_at
        member.last_contact_outcome = body.outcome

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            event_type="outcome_logged",
            entity_id=body.member_id,
            detail_json=json.dumps({"outcome": body.outcome, "contacted_at": body.contacted_at}),
        )
    )
    session.commit()
    session.refresh(entry)
    logger.info(
        "outcome_logged",
        extra={"tenant_id": tenant_id, "member_id": body.member_id, "event": "outcome_logged"},
    )
    return {"replayed": False, "outcome_id": entry.id, "member_id": entry.member_id}
