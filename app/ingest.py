import hashlib
import json
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.models import AuditEvent, DeadLetterMember, GoldenMember, IngestRun
from app.priority import is_phone_valid, normalize_opt_out


def read_corvana_bundle(data_dir: str) -> tuple[list[dict], dict[str, list[dict]], str, str]:
    root = Path(data_dir)
    member_files = sorted(root.glob("members_page_*.json"))
    hasher = hashlib.sha256()
    rows: list[dict] = []
    snapshot_date = "2026-12-15"

    for path in member_files:
        raw = path.read_bytes()
        hasher.update(raw)
        doc = json.loads(raw.decode("utf-8"))
        snapshot_date = doc.get("snapshot_date", snapshot_date)
        rows.extend(doc.get("data", []))

    claims_path = root / "recent_claims.json"
    claims_map: dict[str, list[dict]] = {}
    if claims_path.exists():
        raw_claims = claims_path.read_bytes()
        hasher.update(raw_claims)
        claims_doc = json.loads(raw_claims.decode("utf-8"))
        for claim in claims_doc.get("data", []):
            mid = claim.get("member_id")
            if mid:
                claims_map.setdefault(mid, []).append(claim)

    return rows, claims_map, snapshot_date, hasher.hexdigest()


def run_idempotent_ingest(session: Session, tenant_id: str, data_dir: str) -> dict:
    rows, claims_map, snapshot_date, bundle_sha = read_corvana_bundle(data_dir)

    prior = session.scalar(
        select(IngestRun).where(
            IngestRun.tenant_id == tenant_id,
            IngestRun.source_hash == bundle_sha,
        )
    )
    if prior:
        return {
            "run_id": prior.id,
            "replayed": True,
            "records_seen": prior.records_seen,
            "merged_count": prior.merged_count,
            "quarantined_count": prior.quarantined_count,
        }

    records_seen = len(rows)
    merged_count = 0
    quarantined_count = 0

    for row in rows:
        member_id = (row.get("member_id") or "").strip()
        enrollment = (row.get("enrollment_status") or "").strip().lower()
        if not member_id or enrollment not in {"active", "pending", "deceased"}:
            quarantined_count += 1
            session.add(
                DeadLetterMember(
                    tenant_id=tenant_id,
                    member_id=member_id or None,
                    reason="invalid_member_id_or_enrollment_status",
                    payload_sha256=hashlib.sha256(
                        json.dumps(row, sort_keys=True).encode("utf-8")
                    ).hexdigest(),
                )
            )
            continue

        opt_out_status = normalize_opt_out(row.get("outreach_opt_out"))
        phone_raw = str(row.get("phone") or "").strip()
        phone_valid = is_phone_valid(phone_raw)
        open_gaps = sorted(set(row.get("open_gaps") or []))
        claims = claims_map.get(member_id, [])
        callable_eligible = (enrollment == "active") and (opt_out_status == "no")

        golden = session.get(GoldenMember, (tenant_id, member_id))
        if golden is None:
            session.add(
                GoldenMember(
                    tenant_id=tenant_id,
                    member_id=member_id,
                    first_name=row.get("first_name", ""),
                    last_name=row.get("last_name", ""),
                    sex=row.get("sex", ""),
                    birth_year=int(row.get("birth_year", 0)),
                    preferred_language=row.get("preferred_language", "en"),
                    phone_raw=phone_raw,
                    phone_valid=phone_valid,
                    care_manager=row.get("care_manager", ""),
                    risk_level=row.get("risk_level", "Low"),
                    open_gaps_json=json.dumps(open_gaps),
                    opt_out_status=opt_out_status,
                    callable_eligible=callable_eligible,
                    enrollment_status=enrollment,
                    last_contact_at=row.get("last_contact_at"),
                    last_contact_outcome=row.get("last_contact_outcome"),
                    snapshot_date=snapshot_date,
                    recent_claims_json=json.dumps(claims),
                )
            )
        elif snapshot_date >= golden.snapshot_date:
            golden.first_name = row.get("first_name", golden.first_name)
            golden.last_name = row.get("last_name", golden.last_name)
            golden.sex = row.get("sex", golden.sex)
            golden.birth_year = int(row.get("birth_year", golden.birth_year))
            golden.preferred_language = row.get("preferred_language", golden.preferred_language)
            golden.phone_raw = phone_raw
            golden.phone_valid = phone_valid
            golden.care_manager = row.get("care_manager", golden.care_manager)
            golden.risk_level = row.get("risk_level", golden.risk_level)
            golden.open_gaps_json = json.dumps(open_gaps)
            golden.opt_out_status = opt_out_status
            golden.callable_eligible = callable_eligible
            golden.enrollment_status = enrollment
            golden.snapshot_date = snapshot_date
            golden.recent_claims_json = json.dumps(claims)

            incoming_contact_at = row.get("last_contact_at")
            if incoming_contact_at and (
                golden.last_contact_at is None or incoming_contact_at > golden.last_contact_at
            ):
                golden.last_contact_at = incoming_contact_at
                golden.last_contact_outcome = row.get("last_contact_outcome")

        merged_count += 1

    batch = IngestRun(
        tenant_id=tenant_id,
        source_hash=bundle_sha,
        snapshot_date=snapshot_date,
        records_seen=records_seen,
        merged_count=merged_count,
        quarantined_count=quarantined_count,
        status="completed",
    )
    session.add(batch)
    session.flush()

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            event_type="ingest_merge",
            entity_id=str(batch.id),
            detail_json=json.dumps(
                {
                    "records_seen": records_seen,
                    "merged_count": merged_count,
                    "quarantined_count": quarantined_count,
                }
            ),
        )
    )
    session.commit()

    return {
        "run_id": batch.id,
        "replayed": False,
        "records_seen": records_seen,
        "merged_count": merged_count,
        "quarantined_count": quarantined_count,
    }