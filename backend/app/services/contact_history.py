"""Confirmed mail journal, across all campaigns and the pre-unification warehouse outbox.

Responses and delivery alerts belong to people, not to an RFC Message-ID. Show a recorded
signal only against the last preceding send, never once for each follow-up. Preserve this
association when filtering or paginating. A carried warehouse send has a single journal entry.
"""

import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import (
    Date,
    Select,
    String,
    Uuid,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session

from app.core.business_time import BUSINESS_TIMEZONE, start_of_day
from app.models import (
    Company,
    ContactMessage,
    ContactTracking,
    Establishment,
    InfomaniakSend,
    Prospect,
    QualityAlert,
    Role,
    Warehouse,
    WarehouseDraft,
)
from app.models.enums import ContactMessageStatus, QualityAlertType, SendSource
from app.repositories.taxonomies import label_key
from app.services.contact_sequences import EFFECTIVE_ALERT_SOURCES
from app.services.errors import InvalidFieldError

Period = Literal["day", "week", "month"]
Signal = Literal["reply", "error", "none"]
logger = logging.getLogger(__name__)


class SentMail(BaseModel):
    id: uuid.UUID
    prospect_id: uuid.UUID | None
    warehouse_id: uuid.UUID | None
    recipient: str
    company: str | None
    job: str | None
    address: str | None
    subject: str
    body_text: str
    sent_at: datetime
    source: str
    reply_at: datetime | None
    error_at: datetime | None


class SendPeriod(BaseModel):
    start: date
    sent: int
    replies: int
    errors: int


class Journal(BaseModel):
    items: list[SentMail]
    total: int
    periods: list[SendPeriod]


def outbox() -> Any:
    m, w = ContactMessage, WarehouseDraft
    # Past dates inferred from an import or a legacy state are not confirmed sends.
    # This also omits copies carried from warehouse_drafts (source "migration"):
    # the original warehouse mail is counted exactly once, with its own address and date.
    contact = (
        select(
            m.id,
            m.prospect_id,
            func.concat_ws(" ", Prospect.first_name, Prospect.last_name).label("recipient"),
            Company.display_name.label("company"),
            func.coalesce(Prospect.exact_job_title, Role.label).label("job"),
            func.nullif(func.array_to_string(m.to_recipients, ", "), "").label("address"),
            m.subject,
            m.body_text,
            m.sent_at,
            m.sent_source.cast(String).label("source"),
            literal(None, type_=Uuid).label("warehouse_id"),
        )
        .join(Prospect, Prospect.id == m.prospect_id)
        .outerjoin(Company, Company.id == Prospect.company_id)
        .outerjoin(Role, Role.id == Prospect.role_id)
        .where(
            m.status == ContactMessageStatus.SENT,
            m.sent_source.in_((SendSource.WORKER, SendSource.MANUAL)),
        )
    )
    warehouse = (
        select(
            w.id,
            w.prospect_id,
            w.contact_name,
            func.coalesce(Company.display_name, w.warehouse_name),
            w.contact_role,
            w.recipient,
            w.subject,
            w.body,
            w.sent_at,
            literal("warehouse"),
            w.warehouse_id,
        )
        .join(Warehouse, Warehouse.id == w.warehouse_id)
        .outerjoin(Establishment, Establishment.id == Warehouse.establishment_id)
        .outerjoin(Company, Company.id == Establishment.company_id)
        .where(w.send_state == "sent", w.sent_at.is_not(None))
    )
    external = (
        select(
            InfomaniakSend.id,
            InfomaniakSend.prospect_id,
            func.concat_ws(" ", Prospect.first_name, Prospect.last_name),
            Company.display_name,
            func.coalesce(Prospect.exact_job_title, Role.label),
            InfomaniakSend.address,
            InfomaniakSend.subject,
            InfomaniakSend.body_text,
            InfomaniakSend.sent_at,
            literal("infomaniak"),
            literal(None, type_=Uuid),
        )
        .join(Prospect, Prospect.id == InfomaniakSend.prospect_id)
        .outerjoin(Company, Company.id == Prospect.company_id)
        .outerjoin(Role, Role.id == Prospect.role_id)
    )
    return union_all(contact, warehouse, external).subquery("sent_mail")


def _signals() -> Select[Any]:
    mail = outbox()
    ordered = select(
        mail,
        func.lead(mail.c.sent_at)
        .over(partition_by=mail.c.prospect_id, order_by=(mail.c.sent_at, mail.c.id))
        .label("next_send"),
    ).subquery("sent_order")
    row = ordered.c

    def follows(moment: Any) -> Any:
        return and_(moment >= row.sent_at, or_(row.next_send.is_(None), moment < row.next_send))

    reply = ContactTracking.response_received_at
    error = (
        select(func.max(QualityAlert.created_at))
        .where(
            QualityAlert.prospect_id == row.prospect_id,
            QualityAlert.type == QualityAlertType.EMAIL_ERROR,
            QualityAlert.source.in_(EFFECTIVE_ALERT_SOURCES),
            follows(QualityAlert.created_at),
        )
        .correlate(ordered)
        .scalar_subquery()
    )
    return select(
        ordered, case((follows(reply), reply)).label("reply_at"), error.label("error_at")
    ).outerjoin(ContactTracking, ContactTracking.prospect_id == row.prospect_id)


def journal(
    session: Session,
    *,
    period: Period,
    q: str | None,
    start: date | None,
    end: date | None,
    signal: Signal | None,
    limit: int,
    offset: int,
) -> Journal:
    if start and end and end < start:
        raise InvalidFieldError("end", "La fin doit suivre le début de la période.")
    if (start and start.year < 1900) or (end and end.year > 9998):
        raise InvalidFieldError("start", "Date hors limites.")
    rows = _signals().subquery("journal")
    c = rows.c
    conditions = []
    if start:
        conditions.append(c.sent_at >= start_of_day(start))
    if end:
        conditions.append(c.sent_at < start_of_day(end + timedelta(days=1)))
    if signal == "reply":
        conditions.append(c.reply_at.is_not(None))
    elif signal == "error":
        conditions.append(c.error_at.is_not(None))
    elif signal == "none":
        conditions.append(and_(c.reply_at.is_(None), c.error_at.is_(None)))
    if q and q.strip():
        fields = func.concat_ws(" ", c.recipient, c.company, c.job, c.address, c.subject)
        conditions.extend(func.strpos(label_key(fields), label_key(word)) > 0 for word in q.split())
    bucket = func.date_trunc(period, func.timezone(str(BUSINESS_TIMEZONE), c.sent_at)).cast(Date)
    stats = (
        select(
            bucket.label("start"),
            func.count().label("sent"),
            func.count(c.reply_at).label("replies"),
            func.count(c.error_at).label("errors"),
        )
        .where(*conditions)
        .group_by(bucket)
        .order_by(bucket.desc())
    )
    periods = [SendPeriod.model_validate(row) for row in session.execute(stats).mappings()]
    page = (
        select(rows)
        .where(*conditions)
        .order_by(c.sent_at.desc(), c.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [SentMail.model_validate(row) for row in session.execute(page).mappings()]
    total = sum(group.sent for group in periods)
    logger.info("contact.journal period=%s total=%s returned=%s", period, total, len(items))
    return Journal(items=items, total=total, periods=periods)
