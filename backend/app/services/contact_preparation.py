"""Open VIPER's internal mail container only on explicit preparation of a message.

A manual status change never needs or creates one. Only explicit follow-up after the last
message may renew a sequence. An S0 exclusion is always respected. Opening a dated group keeps
the mail pipeline and its locks, validation, audit and dispatch intact.
"""

import uuid
from datetime import UTC, datetime
from http import HTTPStatus

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.actor import ActorContext, ActorType
from app.core.business_time import business_day
from app.models import Cohort, ContactMessage, ContactSequence
from app.models.enums import ContactMessageStatus, ContactTrackingStatus
from app.repositories.prospects import lock_prospect
from app.services import app_settings, cohorts, contact_sequences, eligibility
from app.services.errors import ActorNotAllowedError, BusinessRuleError, NotFoundError


def _today(session: Session, actor: ActorContext, avoid: uuid.UUID | None = None) -> Cohort:
    today = business_day(datetime.now(UTC))
    # Concurrent requests for different people must agree on one new code.
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("viper.cohorts", 0))))
    existing = session.scalar(
        select(Cohort)
        .where(Cohort.starts_on == today, ~Cohort.needs_review, Cohort.id != avoid)
        .order_by(Cohort.id)
    )
    if existing is not None:
        return existing
    codes = set(session.scalars(select(Cohort.code)))
    # Reserve the high end of the range for automatically dated groups, away from S1…S53.
    for number in range(999999, 0, -1):
        code = f"S{number}"
        if code not in codes:
            return cohorts.create_cohort(session, actor, code, today)
    raise BusinessRuleError("cohorts_full", HTTPStatus.CONFLICT, "Plus de code disponible.")


def ensure_sequence(
    session: Session, actor: ActorContext, prospect_id: uuid.UUID, *, renew_finished: bool = False
) -> ContactSequence:
    if actor.type is not ActorType.HUMAN:
        raise ActorNotAllowedError("A person must prepare the message.")
    person = lock_prospect(session, prospect_id)
    if person is None:
        raise NotFoundError("Unknown prospect.")
    current = contact_sequences.current_sequence(session, prospect_id, lock=True)
    if (
        eligibility.block_of(session, prospect_id)
        or (
            person.contact_tracking
            and person.contact_tracking.status != ContactTrackingStatus.NEUTRAL
        )
        or contact_sequences.has_email_error(session, prospect_id)
        or (
            current
            and (current.cohort.out_of_campaign or (not current.is_open and not renew_finished))
        )
    ):
        raise BusinessRuleError(
            "contact_unavailable", HTTPStatus.CONFLICT, "La fiche ne permet pas cet envoi."
        )
    if current is not None:
        if not renew_finished or (
            current.is_open
            and contact_sequences.sends_of(session, current.id)[0]
            <= app_settings.max_follow_ups(session)
        ):
            return current
        # A manual follow-up can start a fresh run, never discard another person's work.
        if session.scalar(
            select(ContactMessage.id)
            .where(
                ContactMessage.prospect_id == prospect_id,
                ContactMessage.status.not_in(
                    [ContactMessageStatus.SENT, ContactMessageStatus.CANCELLED]
                ),
            )
            .limit(1)
        ):
            raise BusinessRuleError(
                "pending_message", HTTPStatus.CONFLICT, "Un message attend déjà une décision."
            )
    target = _today(session, actor, current.cohort_id if current else None)
    result = contact_sequences.change_cohort(session, actor, prospect_id, target.id)
    assert result.sequence is not None
    return result.sequence
