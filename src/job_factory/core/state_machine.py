"""Job lifecycle state machine enforcing Human-in-the-Loop approval gates."""

from __future__ import annotations

from enum import StrEnum


class JobStatus(StrEnum):
    DISCOVERED = "discovered"
    FILTERED_OUT = "filtered_out"
    QUALIFIED = "qualified"
    DRAFTING = "drafting"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    READY_TO_SUBMIT = "ready_to_submit"  # draft / apply pack prepared; human must press send/submit
    SKIPPED = "skipped"
    APPLIED = "applied"
    REPLIED = "replied"
    INTERVIEWING = "interviewing"
    OFFER = "offer"
    REJECTED = "rejected"
    GHOSTED = "ghosted"


VALID_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.DISCOVERED: {JobStatus.FILTERED_OUT, JobStatus.QUALIFIED},
    JobStatus.FILTERED_OUT: {JobStatus.QUALIFIED},  # manual rescue
    JobStatus.QUALIFIED: {JobStatus.DRAFTING, JobStatus.SKIPPED, JobStatus.FILTERED_OUT},  # re-evaluated
    JobStatus.DRAFTING: {JobStatus.PENDING_APPROVAL, JobStatus.SKIPPED},
    JobStatus.PENDING_APPROVAL: {JobStatus.APPROVED, JobStatus.DRAFTING, JobStatus.SKIPPED},
    JobStatus.APPROVED: {JobStatus.READY_TO_SUBMIT, JobStatus.APPLIED, JobStatus.SKIPPED},
    JobStatus.READY_TO_SUBMIT: {JobStatus.APPLIED, JobStatus.APPROVED, JobStatus.SKIPPED},
    JobStatus.SKIPPED: {JobStatus.QUALIFIED},
    JobStatus.APPLIED: {
        JobStatus.REPLIED,
        JobStatus.INTERVIEWING,
        JobStatus.REJECTED,
        JobStatus.GHOSTED,
    },
    JobStatus.REPLIED: {
        JobStatus.INTERVIEWING,
        JobStatus.OFFER,
        JobStatus.REJECTED,
        JobStatus.GHOSTED,
    },
    JobStatus.INTERVIEWING: {
        JobStatus.OFFER,
        JobStatus.REJECTED,
        JobStatus.GHOSTED,
    },
    JobStatus.OFFER: set(),
    JobStatus.REJECTED: set(),
    JobStatus.GHOSTED: {JobStatus.REPLIED},
}


class InvalidStateTransitionError(ValueError):
    """Raised when attempting an illegal job status transition (e.g. bypassing approval)."""


def assert_valid_transition(current: JobStatus, target: JobStatus) -> None:
    if current == target:
        return
    allowed = VALID_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal transition from '{current.value}' to '{target.value}'. "
            f"Allowed next states: {[s.value for s in sorted(allowed, key=lambda x: x.value)]}"
        )
