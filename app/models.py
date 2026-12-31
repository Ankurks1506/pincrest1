from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from app.db import Base


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class IngestRun(Base):
    __tablename__ = "ingest_runs"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String(64), nullable=False, index=True)
    source_hash = Column(String(64), nullable=False)
    snapshot_date = Column(String(32), nullable=False)
    records_seen = Column(Integer, nullable=False, default=0)
    merged_count = Column(Integer, nullable=False, default=0)
    quarantined_count = Column(Integer, nullable=False, default=0)
    status = Column(String(32), nullable=False, default="completed")
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "source_hash", name="uq_ingest_tenant_hash"),
    )


class GoldenMember(Base):
    __tablename__ = "golden_members"

    tenant_id = Column(String(64), primary_key=True)
    member_id = Column(String(32), primary_key=True)
    first_name = Column(String(80), nullable=False)
    last_name = Column(String(80), nullable=False)
    sex = Column(String(16), nullable=False)
    birth_year = Column(Integer, nullable=False)
    preferred_language = Column(String(16), nullable=False)
    phone_raw = Column(String(32), nullable=False, default="")
    phone_valid = Column(Boolean, nullable=False, default=False)
    care_manager = Column(String(80), nullable=False, index=True)
    risk_level = Column(String(32), nullable=False)
    open_gaps_json = Column(Text, nullable=False, default="[]")
    opt_out_status = Column(String(16), nullable=False, default="unknown")
    callable_eligible = Column(Boolean, nullable=False, default=False)
    enrollment_status = Column(String(24), nullable=False)
    last_contact_at = Column(String(40), nullable=True)
    last_contact_outcome = Column(String(32), nullable=True)
    snapshot_date = Column(String(32), nullable=False)
    recent_claims_json = Column(Text, nullable=False, default="[]")
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc, nullable=False)

    __table_args__ = (
        Index("ix_golden_tenant_cm", "tenant_id", "care_manager"),
    )


class DeadLetterMember(Base):
    __tablename__ = "dead_letter_members"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String(64), nullable=False, index=True)
    member_id = Column(String(32), nullable=True)
    reason = Column(String(128), nullable=False)
    payload_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)


class OutreachLog(Base):
    __tablename__ = "outreach_logs"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String(64), nullable=False, index=True)
    member_id = Column(String(32), nullable=False, index=True)
    idempotency_key = Column(String(128), nullable=False)
    outcome = Column(String(32), nullable=False)
    contacted_at = Column(String(40), nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_outreach_tenant_idem"),
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(String(64), nullable=False, index=True)
    event_type = Column(String(40), nullable=False)
    entity_id = Column(String(64), nullable=False)
    detail_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime(timezone=True), default=now_utc, nullable=False)