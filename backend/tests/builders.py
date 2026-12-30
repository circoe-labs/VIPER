"""Synthetic entity builders and assertion helpers. Every value here is obviously fake."""

import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from functools import cache
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.actor import ActorContext, ActorType
from app.core.identifiers import luhn_valid
from app.core.security import hash_password
from app.models import (
    AuditLogEntry,
    Cohort,
    Company,
    ContactMessage,
    ContactSequence,
    Email,
    Phone,
    Prospect,
    Role,
    User,
)
from app.models.enums import ContactMessageStatus, OriginType, PhoneType, SendSource
from app.models.organizations import OrganizationRole
from app.services import audit
from app.services.audit import AuditContext, AuditSource

OPERATOR = ActorContext(type=ActorType.HUMAN, display="Opératrice Test", id="test-user")
# Attribution of test setup data written directly through the ORM (fixtures, builders).
FIXTURE_ACTOR = ActorContext(type=ActorType.SYSTEM, display="Données de test", id="tests.fixtures")
# Message of the `guard_do_not_contact` trigger when a generic write tries to reset the status.
DNC_GUARD_MESSAGE = "is do_not_contact; use the clear operation"
REQUEST_ID = "test-request"


def bind_operator(session: Session) -> None:
    """Bind `OPERATOR` as a signed-in request would (`require_session`)."""
    audit.bind(session, OPERATOR, AuditContext(source=AuditSource.UI, request_id=REQUEST_ID))


def audit_events(
    session: Session, *, action: str | None = None, entity_type: str | None = None
) -> list[AuditLogEntry]:
    """Audit entries of the code under test, oldest first: setup writes by `FIXTURE_ACTOR` are
    left out (`test_fixture_writes_are_attributed_to_the_fixture_actor` covers them)."""
    statement = (
        select(AuditLogEntry)
        .where(AuditLogEntry.actor_id.is_distinct_from(FIXTURE_ACTOR.id))
        .order_by(AuditLogEntry.occurred_at, AuditLogEntry.id)
    )
    if action is not None:
        statement = statement.where(AuditLogEntry.action == action)
    if entity_type is not None:
        statement = statement.where(AuditLogEntry.entity_type == entity_type)
    return list(session.scalars(statement))


@contextmanager
def rejected(session: Session, match: str) -> Iterator[None]:
    """Assert that the block's writes fail in the database with an error mentioning `match`.

    The block runs in a savepoint, so the session stays usable afterwards.
    """
    with pytest.raises(IntegrityError) as caught, session.begin_nested():
        yield
        session.flush()
    assert match in str(caught.value.orig)


@contextmanager
def statements(session: Session) -> Iterator[list[str]]:
    """SQL statements the block sends through `session`'s connection."""
    executed: list[str] = []
    connection = session.connection()

    def record(*args: object) -> None:
        executed.append(str(args[2]))

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield executed
    finally:
        event.remove(connection, "before_cursor_execute", record)


def with_key(prefix: str) -> str:
    """`prefix` completed with the digit that makes it pass the Luhn check (SIREN/SIRET)."""
    return next(f"{prefix}{digit}" for digit in "0123456789" if luhn_valid(f"{prefix}{digit}"))


# Invented identifiers passing their check digit.
SIREN = with_key("12345678")
OTHER_SIREN = with_key("98765432")
SIRET = with_key(f"{SIREN}0001")
SIRET_2 = with_key(f"{SIREN}0002")
# SIRET with a wrong last digit.
BAD_SIRET = SIRET[:-1] + str((int(SIRET[-1]) + 1) % 10)


def add_company(
    session: Session, display_name: str = "Transports Exemple SARL", **fields: Any
) -> Company:
    company = Company(display_name=display_name, **fields)
    session.add(company)
    session.flush()
    return company


def add_prospect(session: Session, company: Company | None = None, **fields: Any) -> Prospect:
    fields.setdefault("first_name", "Jean")
    fields.setdefault("last_name", "Test")
    prospect = Prospect(company_id=company.id if company else None, **fields)
    session.add(prospect)
    session.flush()
    return prospect


def add_email(session: Session, prospect: Prospect, address: str, **fields: Any) -> Email:
    fields.setdefault("origin_type", OriginType.MANUAL)
    email = Email(prospect_id=prospect.id, address=address, **fields)
    session.add(email)
    session.flush()
    return email


def add_phone(session: Session, prospect: Prospect, number: str, **fields: Any) -> Phone:
    fields.setdefault("origin_type", OriginType.MANUAL)
    fields.setdefault("type", PhoneType.LANDLINE)
    phone = Phone(prospect_id=prospect.id, number=number, **fields)
    session.add(phone)
    session.flush()
    return phone


def add_role(session: Session, slug: str = "role-test", label: str = "Rôle test") -> Role:
    role = Role(slug=slug, label=label)
    session.add(role)
    session.flush()
    return role


def add_cohort(session: Session, code: str = "S41", starts_on: date | None = None) -> Cohort:
    """A cohort with its real start date (default: Monday 5 October 2026); `S0` exists already
    (migration 0012) and is returned as is."""
    existing = session.scalar(select(Cohort).where(Cohort.code == code))
    if existing is not None:
        return existing
    cohort = Cohort(code=code, starts_on=starts_on or date(2026, 10, 5))
    session.add(cohort)
    session.flush()
    return cohort


def start_sequence(
    session: Session, prospect: Prospect, cohort: Cohort | None = None
) -> ContactSequence:
    """Put the prospect in `cohort` (default `S41`) as its current, open sequence."""
    sequence = ContactSequence(
        prospect_id=prospect.id, cohort_id=(cohort or add_cohort(session)).id
    )
    session.add(sequence)
    session.flush()
    return sequence


def add_send(
    session: Session,
    sequence: ContactSequence,
    rank: int,
    sent_at: datetime,
    source: SendSource = SendSource.MANUAL,
) -> ContactMessage:
    """A real send of `rank` in the sequence (a send record without text)."""
    message = ContactMessage(
        prospect_id=sequence.prospect_id,
        sequence_id=sequence.id,
        rank=rank,
        status=ContactMessageStatus.SENT,
        sent_at=sent_at,
        sent_source=source,
    )
    session.add(message)
    session.flush()
    return message


# Synthetic pilot account for tests only (never used outside the test database).
PILOT_EMAIL = "pilote.test@circoe.com"
PILOT_PASSWORD = "mot-de-passe-de-test-synthetique"


@cache
def password_hash(password: str) -> str:
    """argon2 is deliberately slow: hash each test password once per run."""
    return hash_password(password)


def add_user(
    session: Session,
    email: str = PILOT_EMAIL,
    password: str = PILOT_PASSWORD,
    display_name: str = "Pilote Test",
    role: OrganizationRole = OrganizationRole.ADMIN,
    **extra: Any,
) -> User:
    user = User(
        email=email,
        display_name=display_name,
        password_hash=password_hash(password),
        role=role,
        **extra,
    )
    session.add(user)
    session.flush()
    return user


def referent_user(
    first_name: str, last_name: str, email: str | None = None, *, active: bool = True
) -> User:
    """A member to name as the referent of a dossier or a meeting (not added to a session)."""
    ascii_name = unicodedata.normalize("NFKD", f"{first_name}.{last_name}").encode(
        "ascii", "ignore"
    )
    slug = re.sub(r"[^a-z0-9]+", ".", ascii_name.decode().lower()).strip(".")
    return User(
        email=email or f"{slug}@referents.test",
        display_name=f"{first_name} {last_name}",
        role=OrganizationRole.MEMBER,
        is_active=active,
    )
