"""Explicit group mail preparation, sharing the list criteria and Contact state machine.

Only the preview query chooses people. A write accepts the exact people and messages reviewed,
then rechecks the address and the step under lock. Never substitute another recipient, overwrite
a draft, mark anything sent, or access the mailbox here. The dispatcher creates missing remote
drafts when due and owns confirmation.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from http import HTTPStatus

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import any_, exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.actor import ActorContext
from app.core.cohort_codes import OUT_OF_CAMPAIGN_CODE
from app.db.session import whole_base_plan
from app.models import (
    Cohort,
    Company,
    ContactMessage,
    ContactSequence,
    ContactTracking,
    Prospect,
    Role,
)
from app.models.contact_messages import EMAIL_MAX_LENGTH, SUBJECT_MAX_LENGTH
from app.models.enums import ContactMessageStatus, ContactTrackingStatus
from app.services import contact_messages, contact_sequences, eligibility
from app.services.contact_preparation import ensure_sequence
from app.services.contact_status import ContactStatus, contact_status_sql
from app.services.errors import BusinessRuleError, InvalidFieldError
from app.services.prospection import query
from app.services.prospection.segments import (
    Review,
    Segment,
    SegmentContext,
    join_segment_sources,
    minimum_to_email,
    primary_email,
)

logger = logging.getLogger(__name__)


class Recipient(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    email: str = Field(max_length=EMAIL_MAX_LENGTH)
    first_name: str
    last_name: str
    company: str
    role: str
    contact_status: ContactStatus
    sequence_id: uuid.UUID | None
    rank: int


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: Recipient
    subject: str = Field(min_length=1, max_length=SUBJECT_MAX_LENGTH)
    body_text: str = Field(min_length=1, max_length=100_000)


def candidates(
    session: Session,
    filters: query.ProspectFilters,
    context: SegmentContext,
    *,
    segment: Segment,
    review: Sequence[Review],
    sort: query.ProspectSort,
    quantity: int,
) -> list[Recipient]:
    """Take up to quantity distinct addresses in the same stable order as the filtered list."""
    context = query.identity_aware(session, context)
    order = query.list_order(sort)
    rank = contact_sequences.sent_count_sql()
    occupied = (
        exists()
        .where(ContactMessage.sequence_id == ContactSequence.id, ContactMessage.rank == rank)
        .correlate(ContactSequence, contact_sequences.SENDS)
    )
    already_scheduled = exists().where(
        ContactMessage.status == ContactMessageStatus.SCHEDULED,
        primary_email.address == any_(ContactMessage.to_recipients),
    )
    ranked = (
        join_segment_sources(
            select(
                Prospect.id,
                primary_email.address.label("email"),
                Prospect.first_name,
                Prospect.last_name,
                Company.display_name.label("company"),
                func.coalesce(func.nullif(Prospect.exact_job_title, ""), Role.label).label("role"),
                contact_status_sql().label("contact_status"),
                ContactSequence.id.label("sequence_id"),
                rank.label("rank"),
                func.row_number().over(order_by=order).label("position"),
                func.row_number()
                .over(partition_by=primary_email.address, order_by=order)
                .label("occurrence"),
            )
        )
        .join(Role, Role.id == Prospect.role_id)
        .where(
            *query.list_conditions(filters, context, segment, review),
            eligibility.eligible_sql(),
            minimum_to_email(context),
            ~contact_sequences.email_error_sql(),
            or_(
                ContactTracking.id.is_(None),
                ContactTracking.status == ContactTrackingStatus.NEUTRAL,
            ),
            or_(Cohort.id.is_(None), Cohort.code != OUT_OF_CAMPAIGN_CODE),
            ~contact_sequences.finished_sql(),
            ~occupied,
            ~already_scheduled,
        )
        .subquery()
    )
    columns = [ranked.c[key] for key in Recipient.model_fields]
    statement = select(*columns).where(ranked.c.occurrence == 1).order_by(ranked.c.position)
    with whole_base_plan(session):
        rows = session.execute(statement.limit(quantity)).mappings().all()
    result = [Recipient.model_validate(dict(row)) for row in rows]
    logger.info("prospection.selected requested=%d selected=%d", quantity, len(result))
    return result


def schedule(
    session: Session,
    actor: ActorContext,
    drafts: list[Draft],
    scheduled_at: datetime,
    sender: str,
) -> None:
    """One transaction. A stale selection or refusal aborts every local change in the request."""
    contact_messages.require_author(actor)
    now = datetime.now(UTC)
    contact_messages.require_send_moment(scheduled_at, now)
    expected = {draft.recipient.id: draft.recipient for draft in drafts}
    if len(expected) != len(drafts) or len({p.email for p in expected.values()}) != len(drafts):
        raise InvalidFieldError("drafts", "Destinataire en double.", "duplicate")
    # Two prospect records can share one mailbox. Lock addresses as well as people, always
    # in the same order, before checking outstanding schedules in a fresh READ COMMITTED query.
    for address in sorted(person.email.strip().lower() for person in expected.values()):
        key = "viper.group_mail:" + address
        session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    session.execute(
        select(Prospect.id).where(Prospect.id.in_(expected)).order_by(Prospect.id).with_for_update()
    ).all()
    actual = candidates(
        session,
        query.ProspectFilters(only_ids=frozenset(expected)),
        SegmentContext.at(now),
        segment=Segment.ALL,
        review=(),
        sort=query.ProspectSort.NAME,
        quantity=len(expected),
    )
    if expected != {row.id: row for row in actual}:
        raise BusinessRuleError(
            "selection_changed",
            HTTPStatus.CONFLICT,
            "Une fiche, une adresse ou un brouillon a changé. Refaites la sélection.",
        )
    for draft in drafts:
        person = draft.recipient
        sequence = ensure_sequence(session, actor, person.id)
        # Attaching a previously sent warehouse mail can itself advance the next rank.
        if (person.sequence_id is not None and sequence.id != person.sequence_id) or (
            contact_sequences.sends_of(session, sequence.id)[0] != person.rank
        ):
            raise BusinessRuleError(
                "selection_changed", HTTPStatus.CONFLICT, "L’historique des envois a changé."
            )
        result = contact_messages.save_message(
            session,
            actor,
            person.id,
            person.rank,
            contact_messages.MessageEdit(
                from_email=sender,
                provided=frozenset({"from_email"}),
                subject=draft.subject,
                body_text=draft.body_text,
                to=[person.email],
            ),
        )
        revision = result.message.revision
        contact_messages.validate(session, actor, person.id, person.rank, revision)
        contact_messages.schedule(session, actor, person.id, person.rank, revision, scheduled_at)
    logger.info("prospection.scheduled count=%d", len(drafts))
