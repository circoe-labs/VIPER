"""Manual contact decisions independent of campaigns, tracking outcomes and eligibility.

An explicit reset hides older sends from the current status only. The history is immutable.
Taking the confirmation time (updated_at of the immutable sent row) also handles late
confirmation and historical sent_at values without having to touch every send path.
"""

import logging
import uuid
from typing import Literal, cast

from sqlalchemy import ColumnElement, and_, case, func, or_, select, union_all
from sqlalchemy.orm import Session

from app.core.actor import ActorContext, ActorType
from app.models import ContactMessage, ContactTracking, InfomaniakSend, Prospect, WarehouseDraft
from app.models.enums import ContactMessageStatus, ContactTrackingStatus, SendSource
from app.repositories.prospects import lock_prospect
from app.services import audit, eligibility
from app.services.contact_sequences import email_error_sql
from app.services.errors import ActorNotAllowedError, InvalidFieldError, NotFoundError

ContactStatus = Literal["to_contact", "contacted"]
logger = logging.getLogger(__name__)


# One row per person across all sequences. Whole-base counts reuse these dates instead
# of scanning a correlated subquery for every person and every segment (ADR-0019).
_CONFIRMED = ContactMessage.sent_source.in_((SendSource.WORKER, SendSource.MANUAL))
_SENDS = union_all(
    select(
        ContactMessage.prospect_id.label("prospect_id"),
        # Only a confirmed send may supersede a manual reset with a backdated send date.
        func.greatest(ContactMessage.sent_at, case((_CONFIRMED, ContactMessage.updated_at))).label(
            "confirmed_at"
        ),
        case((_CONFIRMED, ContactMessage.sent_at)).label("sent_at"),
    ).where(ContactMessage.status == ContactMessageStatus.SENT),
    select(WarehouseDraft.prospect_id, WarehouseDraft.sent_at, WarehouseDraft.sent_at).where(
        WarehouseDraft.send_state == "sent",
        WarehouseDraft.sent_at.is_not(None),
        WarehouseDraft.prospect_id.is_not(None),
    ),
    select(InfomaniakSend.prospect_id, InfomaniakSend.sent_at, InfomaniakSend.sent_at),
).subquery("contact_events")
CONTACT_DATES = (
    select(
        _SENDS.c.prospect_id,
        func.max(_SENDS.c.confirmed_at).label("confirmed_at"),
        func.max(_SENDS.c.sent_at).label("sent_at"),
    )
    .group_by(_SENDS.c.prospect_id)
    .subquery("contact_dates")
)


def contacted_sql() -> ColumnElement[bool]:
    """The common predicate on a Prospect outer-joined to CONTACT_DATES."""
    return or_(
        Prospect.contact_override.is_(True),
        and_(
            CONTACT_DATES.c.confirmed_at.is_not(None),
            or_(
                Prospect.contact_override_at.is_(None),
                CONTACT_DATES.c.confirmed_at > Prospect.contact_override_at,
            ),
        ),
    )


def to_contact_sql() -> ColumnElement[bool]:
    """Active prospect awaiting contact, without a campaign or date requirement."""
    return and_(
        eligibility.eligible_sql(),
        or_(
            ContactTracking.status.is_(None),
            ContactTracking.status == ContactTrackingStatus.NEUTRAL,
        ),
        ~email_error_sql(),
        ~contacted_sql(),
    )


def contact_status_sql() -> ColumnElement[str]:
    return case((contacted_sql(), "contacted"), else_="to_contact")


def get_contact_status(session: Session, prospect_id: uuid.UUID) -> ContactStatus:
    value = session.scalar(
        select(contact_status_sql())
        .select_from(Prospect)
        .outerjoin(CONTACT_DATES, CONTACT_DATES.c.prospect_id == Prospect.id)
        .where(Prospect.id == prospect_id)
    )
    if value is None:
        raise NotFoundError("Unknown prospect.")
    return cast(ContactStatus, value)


def set_contact_status(
    session: Session, actor: ActorContext, prospect_id: uuid.UUID, status: ContactStatus
) -> None:
    """The authenticated human or an explicitly authorised MCP tool, never a worker/import."""
    if actor.type not in (ActorType.HUMAN, ActorType.AGENT):
        raise ActorNotAllowedError("A contact decision requires a user.")
    if status not in ("to_contact", "contacted"):
        raise InvalidFieldError("status", "Unknown contact status.")
    person = lock_prospect(session, prospect_id)
    if person is None:
        raise NotFoundError("Unknown prospect.")
    if status == get_contact_status(session, prospect_id):
        return
    audit.annotate(session, actor, person, reason="contact_status:" + status)
    person.contact_override = status == "contacted"
    person.contact_override_at = session.scalar(select(func.clock_timestamp()))
    session.flush()
    logger.info(
        "contact_status.changed prospect=%s status=%s actor=%s", prospect_id, status, actor.type
    )
