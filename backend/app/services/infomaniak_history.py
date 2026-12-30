"""Opt-in import of sent mail. Search, preview and confirm each recheck the mailbox.

The browser never supplies a folder, UID, subject, body, date of send or prospect id.
Keys identify a snapshot only among the matches of a fresh, server-scoped search.
"""

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.actor import ActorContext
from app.core.business_time import business_day
from app.models import Email, InfomaniakSend, Prospect, User
from app.models.enums import VerificationStatus
from app.models.organizations import OrganizationRole
from app.services import audit, email_identity
from app.services.contact_history import outbox
from app.services.errors import BusinessRuleError, ConflictError, ForbiddenError, InvalidFieldError
from app.services.toolbox.mcp_client import SentMailbox

# Canonical role and common folder names returned by mailbox.search for that role.
SENT_FOLDERS = {"sent", "sent items", "sent mail", "inbox.sent", "envoyés", "messages envoyés"}
UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["search", "preview", "import"]
    address: str = Field(min_length=3, max_length=320)
    start: date | None = None
    end: date | None = None
    key: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Summary(BaseModel):
    key: str
    subject: str
    sent_at: datetime


class Selection(BaseModel):
    items: list[Summary]
    capped: bool


class Preview(Summary):
    body_text: str
    revision: str


class Imported(BaseModel):
    prospect_id: uuid.UUID
    added: bool


@dataclass(frozen=True)
class Match:
    folder: str
    uid: int
    summary: Summary


def _recipient(session: Session, user: User, address: str, *, lock: bool = False) -> uuid.UUID:
    query = select(Email, Prospect).join(Prospect).where(Email.address == address).limit(2)
    if lock:
        query = query.with_for_update()
    rows = session.execute(query.execution_options(populate_existing=True)).tuples().all()
    if len(rows) == 1:
        email, person = rows[0]
        if (
            email.is_active
            and email.verification_status == VerificationStatus.VERIFIED
            and person.member_user_id is None
            and person.organization_id == user.organization_id
            and not email_identity.pair_doubts(session, {(person.id, address)})
        ):
            return person.id
    raise BusinessRuleError(
        "mail_recipient_unavailable",
        409,
        "Indiquez une adresse active et vérifiée rattachée à un seul prospect.",
    )


def _single_to(raw: Any) -> str | None:
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if isinstance(raw, dict):
        raw = raw.get("address") or raw.get("email")
    if not isinstance(raw, str) or "\n" in raw or "\r" in raw:
        return None
    return parseaddr(raw, strict=True)[1].strip().lower()


def _date(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        try:
            sent = datetime.fromisoformat(value)
        except ValueError:
            sent = parsedate_to_datetime(value)
        if sent.tzinfo and sent.year >= 1900 and sent <= datetime.now(UTC):
            return sent.astimezone(UTC)
    except ValueError, TypeError, OverflowError:
        return None
    return None


def _key(*values: object) -> str:
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _match(
    raw: dict[str, Any], address: str, prospect_id: uuid.UUID, query: SyncRequest
) -> Match | None:
    folder, uid = raw.get("folder"), raw.get("uid")
    sent = _date(raw.get("date"))
    subject = raw.get("subject") or ""
    if (
        not isinstance(folder, str)
        or folder.casefold() not in SENT_FOLDERS
        or type(uid) is not int
        or not 1 <= uid <= 9_007_199_254_740_991
        or not sent
        or not isinstance(subject, str)
        or len(subject) > 500
        or _single_to(raw.get("to")) != address
        or raw.get("cc")
        or raw.get("bcc")
        or (query.start and business_day(sent) < query.start)
        or (query.end and business_day(sent) > query.end)
    ):
        return None
    subject = " ".join(UNSAFE.sub("", subject).split())
    key = _key(str(prospect_id), address, folder, uid, sent.isoformat(), subject)
    return Match(folder, uid, Summary(key=key, subject=subject, sent_at=sent))


def _known(session: Session, person: uuid.UUID, address: str) -> list[tuple[datetime, str]]:
    rows = outbox().c
    statement = select(rows.sent_at, rows.subject).where(
        or_(rows.prospect_id == person, func.lower(func.btrim(rows.address)) == address)
    )
    return [(at, (subject or "").strip().casefold()) for at, subject in session.execute(statement)]


def _duplicate(known: list[tuple[datetime, str]], row: Summary) -> bool:
    # Dispatch confirmation can be later than the provider timestamp. Prefer skipping
    # a possible duplicate to attributing two replies or sends to the same conversation.
    for when, subject in known:
        delta = abs(row.sent_at - when)
        if delta < timedelta(minutes=1) or (
            row.subject.casefold() == subject and delta < timedelta(minutes=15)
        ):
            return True
    return False


def synchronize(
    session: Session,
    user: User,
    actor: ActorContext,
    query: SyncRequest,
    mailbox: Callable[[], SentMailbox],
) -> Selection | Preview | Imported:
    if not (user.is_superadmin or user.role is OrganizationRole.ADMIN):
        raise ForbiddenError("La synchronisation est réservée aux administrateurs.")
    address = query.address.strip().lower()
    if not re.fullmatch(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+", address):
        raise InvalidFieldError("address", "Adresse invalide.")
    if (
        (query.start and query.end and query.end < query.start)
        or (query.start and query.start.year < 1900)
        or (query.end and query.end.year > 9998)
    ):
        raise InvalidFieldError("end", "Vérifiez les dates de recherche.")
    if (query.action != "search" and not query.key) or (
        query.action == "import" and not query.revision
    ):
        raise InvalidFieldError("key", "Prévisualisez le message avant de l’ajouter.")
    person = _recipient(session, user, address)
    connected = mailbox()
    results = connected.search_sent(
        address,
        query.start.isoformat() if query.start else None,
        (query.end + timedelta(days=1)).isoformat() if query.end else None,
    )
    matches = {
        candidate.summary.key: candidate
        for raw in results
        if (candidate := _match(raw, address, person, query))
    }
    changed = ConflictError("Le message ou la fiche a changé. Relancez la recherche.")
    if query.action == "search":
        if _recipient(session, user, address) != person:
            raise changed
        known = _known(session, person, address)
        return Selection(
            items=[row.summary for row in matches.values() if not _duplicate(known, row.summary)],
            capped=len(results) >= 100,
        )
    selected = matches.get(query.key or "")
    if not selected:
        raise changed
    message = connected.read_sent(selected.uid, selected.folder)
    if _match(message, address, person, query) != selected:
        raise changed
    plain = message.get("text") or message.get("bodyText")
    if not isinstance(plain, str) or not plain.strip() or len(plain) > 200_000:
        raise BusinessRuleError("mail_text_missing", 422, "Texte indisponible ou trop long.")
    body = UNSAFE.sub("", plain.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not body:
        raise BusinessRuleError("mail_text_missing", 422, "Texte indisponible.")
    row = selected.summary
    revision = _key(row.key, body)
    if _recipient(session, user, address, lock=query.action == "import") != person:
        raise changed
    if query.action == "preview":
        return Preview(**row.model_dump(), body_text=body, revision=revision)
    if revision != query.revision:
        raise changed
    if _duplicate(_known(session, person, address), row):
        return Imported(prospect_id=person, added=False)
    record = InfomaniakSend(
        prospect_id=person,
        address=address,
        fingerprint=row.key,
        subject=row.subject,
        sent_at=row.sent_at,
        body_text=body,
    )
    session.add(record)
    session.flush()
    audit.record_event(
        session,
        actor,
        audit.AuditAction.INFOMANIAK_IMPORTED,
        entity_type="infomaniak_send",
        entity_id=record.id,
        subject=("prospect", person),
    )
    return Imported(prospect_id=person, added=True)
