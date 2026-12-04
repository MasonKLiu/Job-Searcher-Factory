"""SQLite database schema and session helpers (SQLAlchemy 2.0)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)

from job_factory.core.state_machine import JobStatus, assert_valid_transition


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class JobRecord(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedup_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(64), index=True)
    market: Mapped[str] = mapped_column(String(16), index=True)  # jp | tw | uk
    company: Mapped[str] = mapped_column(String(255), index=True)
    title: Mapped[str] = mapped_column(String(255))
    location: Mapped[str] = mapped_column(String(255), default="")
    work_mode: Mapped[str] = mapped_column(String(32), default="unknown")
    url: Mapped[str] = mapped_column(Text)
    apply_channel: Mapped[str] = mapped_column(String(32), default="unknown")  # email | ats | assisted
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    salary_raw: Mapped[str] = mapped_column(String(255), default="")
    visa_sponsorship: Mapped[str] = mapped_column(String(32), default="unknown")
    language_requirement: Mapped[str] = mapped_column(String(64), default="unknown")
    description: Mapped[str] = mapped_column(Text, default="")

    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_rationale: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default=JobStatus.DISCOVERED.value, index=True)
    stealth_blocked_reason: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    applications: Mapped[list[ApplicationRecord]] = relationship(back_populates="job")
    documents: Mapped[list[DocumentRecord]] = relationship(back_populates="job")
    emails: Mapped[list[EmailRecord]] = relationship(back_populates="job")
    approval_logs: Mapped[list[ApprovalLogRecord]] = relationship(back_populates="job")


class ApplicationRecord(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    channel: Mapped[str] = mapped_column(String(32))  # email | ats_playwright | assisted_pack
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_reference: Mapped[str] = mapped_column(String(255), default="")
    notes: Mapped[str] = mapped_column(Text, default="")

    job: Mapped[JobRecord] = relationship(back_populates="applications")


class DocumentRecord(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    doc_type: Mapped[str] = mapped_column(String(64))  # rirekisho | shokumu_keirekisho | ats_cv | cover_letter
    language: Mapped[str] = mapped_column(String(16))  # ja | en | zh_tw
    file_path: Mapped[str] = mapped_column(Text)
    audit_passed: Mapped[bool] = mapped_column(default=False)
    audit_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[JobRecord] = relationship(back_populates="documents")


class EmailRecord(Base):
    __tablename__ = "emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    gmail_message_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    gmail_thread_id: Mapped[str] = mapped_column(String(128), index=True)
    direction: Mapped[str] = mapped_column(String(16))  # inbound | outbound
    sender: Mapped[str] = mapped_column(String(255))
    recipient: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(500))
    body_snippet: Mapped[str] = mapped_column(Text, default="")
    classification: Mapped[str] = mapped_column(String(64), default="unclassified")
    draft_reply: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[JobRecord | None] = relationship(back_populates="emails")


class ApprovalLogRecord(Base):
    __tablename__ = "approval_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    action: Mapped[str] = mapped_column(String(64))  # approve_apply | skip | approve_reply
    from_status: Mapped[str] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64), default="human")
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[JobRecord] = relationship(back_populates="approval_logs")


class CouncilSessionRecord(Base):
    """One agent-team meeting (evaluate / write / reply) about a job."""

    __tablename__ = "council_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True, index=True)
    meeting: Mapped[str] = mapped_column(String(32))  # evaluate | write | reply
    status: Mapped[str] = mapped_column(String(32), default="running")  # running | done | degraded
    verdict: Mapped[str] = mapped_column(String(32), default="")  # pursue | maybe | skip | approve | needs_human
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    messages: Mapped[list[AgentMessageRecord]] = relationship(
        back_populates="council", order_by="AgentMessageRecord.id"
    )


class AgentMessageRecord(Base):
    """Shared blackboard: every utterance an agent makes inside a council meeting."""

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("council_sessions.id"), index=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    round: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(32))  # captain | researcher | matcher | critic | writer | fact_checker
    kind: Mapped[str] = mapped_column(String(32))  # brief | opinion | rebuttal | draft | review | verdict | error
    provider: Mapped[str] = mapped_column(String(64), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    payload_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    council: Mapped[CouncilSessionRecord] = relationship(back_populates="messages")


class Database:
    """Thin SQLite wrapper for Job-Searcher-Factory."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        if str(db_path) != ":memory:":
            db_path.parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite:///{db_path.as_posix()}"
        else:
            url = "sqlite:///:memory:"
        self.engine = create_engine(url, future=True)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def init_db(self) -> None:
        Base.metadata.create_all(self.engine)

    def session(self) -> Session:
        return self._session_factory()

    def transition_job(
        self,
        session: Session,
        job: JobRecord,
        target: JobStatus,
        *,
        actor: str = "system",
        action: str = "transition",
        comment: str = "",
    ) -> JobRecord:
        current = JobStatus(job.status)
        assert_valid_transition(current, target)
        job.status = target.value
        log = ApprovalLogRecord(
            job_id=job.id,
            action=action,
            from_status=current.value,
            to_status=target.value,
            actor=actor,
            comment=comment,
        )
        session.add(log)
        session.flush()
        return job
