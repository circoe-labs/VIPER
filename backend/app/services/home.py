"""HomeService (Task 16): the global dashboard, read-only.

Every prospect count is a canonical Prospection segment (`prospection.query.count_segments`), so
Home and Prospection always agree. Home adds what Prospection does not count — companies, monthly
progress read from the real sends and the status history, the week's Contact planning (what to
send this week, the Contact page's own `to_send` definition), next actions and the recent imports
and edits — in a fixed number of explicit statements whatever the base size. (The « Suivi commercial
léger » group of post-appointment stages was removed with the Contact model, decision P3.)
Definitions: doc/features/home-dashboard.md (decisions I-110 … I-117).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.core.actor import ActorType
from app.core.business_time import BusinessWeek, start_of_day
from app.db.session import whole_base_plan
from app.models import (
    Company,
    ContactMessage,
    ContactSequence,
    ContactTracking,
    ImportBatch,
    Phone,
    Prospect,
    User,
    Warehouse,
    WarehousePerson,
)
from app.models.contact_tracking import ContactTrackingStatusHistory
from app.models.enums import (
    ContactMessageStatus,
    ContactTrackingStatus,
    SendSource,
    SequenceEndReason,
    TrackingHistoryStatus,
)
from app.services import audit, eligibility, history, import_batches
from app.services.audit import AuditSource
from app.services.contact_dashboard import ContactClock, overdue, to_send
from app.services.contact_sequences import email_error_sql, next_due_at_sql
from app.services.contact_status import CONTACT_DATES, contacted_sql
from app.services.contact_workflow import (
    APPOINTMENT_CODES,
    CONTACT_ATTEMPT_CODES,
    RESTATEMENT_ACTOR_IDS,
)
from app.services.history import HistoryActor
from app.services.prospection.query import ProspectFilters, count_segments
from app.services.prospection.segments import (
    Segment,
    SegmentContext,
    actionable,
    has_appointment,
    join_segment_sources,
    predicate,
    primary_email,
)

S = ContactTrackingStatus
History = ContactTrackingStatusHistory

# Outcomes that leave nothing to do: never listed as next actions.
CLOSED_STAGES = (S.NOT_INTERESTED, S.IGNORED, S.DISQUALIFIED)
# Sends recorded when they happened (a person's « Marquer comme envoyé », the dispatcher); an
# import or a migration restates a send made at an earlier, uncertain moment.
RECORDED_SEND_SOURCES = (SendSource.MANUAL, SendSource.WORKER)
# The current month and the five before it.
TREND_MONTHS = 6
# Appointments from the start of today to the end of the 6th day after it.
APPOINTMENT_WINDOW_DAYS = 7
ACTION_LIMIT = 5
IMPORT_LIMIT = 5
EDIT_LIMIT = 8
# Events read to build EDIT_LIMIT lines (one save writes one event per changed row).
EDIT_EVENTS_READ = 40
# Home's feed is about the prospect base: edits of prospects (and their e-mails, phones,
# tracking, sources) and companies (and their establishments). Settings changes stay out.
EDIT_SUBJECT_TYPES = ("prospect", "company")
# Saves by people and by future agents; imports have their own list, CLI/seed writes none.
EDIT_ACTOR_TYPES = (ActorType.HUMAN, ActorType.AGENT)
# Summaries need no labels: Home shows no value.
NO_LOOKUPS = history.Lookups()


@dataclass(frozen=True, slots=True)
class HomeDashboard:
    prospects: int
    warehouse_contacts: int
    companies: int
    contacted: int
    appointments: int
    new_companies: int
    new_prospects: int
    week_start: date
    week_end: date
    prospect_trend: list[dict[str, Any]]
    weekly_activity: dict[str, int]


def dashboard_summary(session: Session, today: date) -> HomeDashboard:
    """Six cards, counting entity IDs once and creation timestamps in the Paris calendar week.

    Appointments follow the existing Prospection appointment predicate (one tracking per person).
    Contacted follows recorded sends across every sequence, as on the Contacts page.
    """
    week = BusinessWeek.of(today)
    monday, sunday = week.monday, week.sunday
    statement = (
        select(
            func.count(Prospect.id).filter(*listed(Prospect)),
            func.count(Prospect.id).filter(contacted_sql()),
            func.count(Prospect.id).filter(has_appointment()),
        )
        .select_from(Prospect)
        .outerjoin(CONTACT_DATES, CONTACT_DATES.c.prospect_id == Prospect.id)
        .outerjoin(ContactTracking, ContactTracking.prospect_id == Prospect.id)
    )
    with whole_base_plan(session):
        prospects, contacted, appointments = session.execute(statement).one()
    # An entry linked to a prospect is already counted with the prospects.
    warehouse_contacts = max(
        (
            session.scalar(
                select(func.coalesce(func.sum(func.jsonb_array_length(Warehouse.contacts)), 0))
            )
            or 0
        )
        - (session.scalar(select(func.count(WarehousePerson.id))) or 0),
        0,
    )
    companies = session.scalar(select(func.count(Company.id)).where(*listed(Company))) or 0
    added = weekly_additions(session, week)
    new_prospects, new_companies, new_warehouses = (
        added["prospects"],
        added["companies"],
        added["warehouses"],
    )
    # Contacts belong to warehouse records and have no individual creation timestamp.
    # Attribute their current number to the week their warehouse was created.
    weeks = [monday - timedelta(weeks=offset) for offset in range(1, -1, -1)]
    boundaries = [*weeks, monday + timedelta(days=7)]
    prospect_counts = session.execute(
        select(
            *(
                func.count(Prospect.id).filter(
                    Prospect.created_at >= start_of_day(start),
                    Prospect.created_at < start_of_day(end),
                    *listed(Prospect),
                )
                for start, end in pairwise(boundaries)
            )
        )
    ).one()
    warehouse_counts = session.execute(
        select(
            *(
                func.coalesce(
                    func.sum(func.jsonb_array_length(Warehouse.contacts)).filter(
                        Warehouse.created_at >= start_of_day(start),
                        Warehouse.created_at < start_of_day(end),
                    ),
                    0,
                )
                for start, end in pairwise(boundaries)
            )
        )
    ).one()
    linked_counts = session.execute(
        select(
            *(
                func.count(WarehousePerson.id).filter(
                    Warehouse.created_at >= start_of_day(start),
                    Warehouse.created_at < start_of_day(end),
                )
                for start, end in pairwise(boundaries)
            )
        ).join_from(WarehousePerson, Warehouse, Warehouse.id == WarehousePerson.warehouse_id)
    ).one()
    new_entries = [
        max(count - linked, 0)
        for count, linked in zip(warehouse_counts, linked_counts, strict=True)
    ]
    trend = [
        dict(week=first_day, prospects=prospect_counts[i], warehouses=new_entries[i])
        for i, first_day in enumerate(weeks)
    ]
    with whole_base_plan(session):
        weekly_contacts, weekly_appointments = weekly_recorded_firsts(session, week)
    return HomeDashboard(
        prospects + warehouse_contacts,
        warehouse_contacts,
        companies,
        contacted,
        appointments,
        new_companies,
        new_prospects,
        monday,
        sunday,
        trend,
        {
            "prospects": new_prospects,
            "companies": new_companies,
            "warehouses": new_warehouses,
            "contacts": weekly_contacts,
            "appointments": weekly_appointments,
        },
    )


def listed(model: type[Any]) -> list[ColumnElement[bool]]:
    """What the lists show, so a counter equals its list: the archived people and companies are
    left out (a warehouse cannot be archived)."""
    if model is Prospect:
        return [~eligibility.archived_sql()]
    if model is Company:
        return [~eligibility.company_archived_sql(Company.id)]
    return []


def weekly_additions(session: Session, week: BusinessWeek) -> dict[str, int]:
    """Records created in `week` (by `created_at`, never by modification): prospects, companies
    and warehouses (sites; their embedded contacts have no creation date of their own)."""
    return {
        key: session.scalar(
            select(func.count(model.id)).where(
                model.created_at >= week.start, model.created_at < week.end, *listed(model)
            )
        )
        or 0
        for key, model in (
            ("prospects", Prospect),
            ("companies", Company),
            ("warehouses", Warehouse),
        )
    }


def _real_sends() -> Any:
    """(prospect, moment, recorded) of every message really sent."""
    return select(
        ContactMessage.prospect_id.label("prospect_id"),
        ContactMessage.sent_at.label("at"),
        ContactMessage.sent_source.in_(RECORDED_SEND_SOURCES).label("recorded"),
    ).where(ContactMessage.status == ContactMessageStatus.SENT)


def weekly_recorded_firsts(session: Session, week: BusinessWeek) -> tuple[int, int]:
    """(prospects contacted for the first time, prospects who obtained an appointment for the
    first time) in `week`, recorded in VIPER (an import or migration restatement is not an
    event). Run it inside `whole_base_plan`."""
    sends = _real_sends()
    first_contacts = _firsts(union_all(sends, _history_events(CONTACT_ATTEMPT_CODES)))
    first_appointments = _firsts(_history_events(APPOINTMENT_CODES))

    def recorded(rows: Any) -> int:
        return (
            session.scalar(
                select(func.count())
                .select_from(rows)
                .where(
                    rows.c.first == rows.c.recorded,
                    rows.c.first >= week.start,
                    rows.c.first < week.end,
                )
            )
            or 0
        )

    return recorded(first_contacts), recorded(first_appointments)


def weekly_recorded_firsts_series(
    session: Session, weeks: list[BusinessWeek]
) -> list[tuple[int, int]]:
    """`weekly_recorded_firsts` for several weeks in two statements (same rules: restatements by
    import or migration are not events). Run it inside `whole_base_plan`."""
    sends = _real_sends()
    sources = (
        _firsts(union_all(sends, _history_events(CONTACT_ATTEMPT_CODES))),
        _firsts(_history_events(APPOINTMENT_CODES)),
    )
    per_source = [
        session.execute(
            select(
                *(
                    func.count().filter(
                        rows.c.first == rows.c.recorded,
                        rows.c.first >= week.start,
                        rows.c.first < week.end,
                    )
                    for week in weeks
                )
            ).select_from(rows)
        ).one()
        for rows in sources
    ]
    return [(per_source[0][index], per_source[1][index]) for index in range(len(weeks))]


@dataclass(frozen=True, slots=True)
class MonthProgress:
    month: date  # first day of the month, business time
    contacted: int  # prospects contacted for the first time that month
    appointments: int  # prospects who reached an appointment stage for the first time that month


@dataclass(frozen=True, slots=True)
class ActionItem:
    prospect_id: uuid.UUID
    first_name: str | None
    last_name: str | None
    company_name: str | None
    tracking_status: ContactTrackingStatus | None
    # The date the group is ordered by: appointment, next due date or response.
    at: datetime | None
    referent_name: str | None


@dataclass(frozen=True, slots=True)
class ActionGroup:
    total: int
    items: list[ActionItem]


@dataclass(frozen=True, slots=True)
class NextActions:
    appointments: ActionGroup  # actionable, appointment in the next 7 days, soonest first
    due: ActionGroup  # the `due` segment (Contact or follow-up to send), oldest due date first
    responses: ActionGroup  # actionable, answered, no appointment yet, oldest answer first


@dataclass(frozen=True, slots=True)
class EditItem:
    """One save on one prospect or company, as the history groups it (`app.services.history`)."""

    occurred_at: datetime
    actor: HistoryActor
    source: AuditSource | None
    subject_type: str
    subject_id: uuid.UUID | None
    # The person's name or the company's display name; None once the record is deleted.
    subject_label: str | None
    # What the save did, without any value (« E-mail principal modifié », « Suivi : A → B »).
    summary: list[str]


@dataclass(frozen=True, slots=True)
class ContactWeek:
    """The Contact planning of the current week (sequences rework S3): the Contacts and
    follow-ups to send this week, overdue ones included, and how many of them are overdue —
    the totals of the Contact page's « À envoyer »."""

    week: str
    monday: date
    to_send: int
    overdue: int


@dataclass(frozen=True, slots=True)
class HomeFigures:
    """What the dashboard's cards add to the segment counts (reworked Accueil)."""

    disqualified: int  # « Défaillant »: the state a person confirmed after the last follow-up
    mail_inactive: int  # an open « Erreur sur le mail »: still in the role, mails come back
    incomplete: int  # no e-mail or no phone to reach the person
    responses_this_week: int  # answers recorded since this week's Monday
    responses_last_week: int  # answers recorded during the week before
    responses_this_month: int  # answers recorded since the 1st of the month


@dataclass(frozen=True, slots=True)
class HomeSummary:
    today: date
    stale_threshold_days: int | None
    counts: dict[Segment, int]
    figures: HomeFigures
    companies: int
    months: list[MonthProgress]  # oldest first; the last one is the current month
    contact_week: ContactWeek
    next_actions: NextActions
    recent_imports: list[ImportBatch]
    recent_edits: list[EditItem]


def home_summary(session: Session, context: SegmentContext) -> HomeSummary:
    counted = count_segments(session, ProspectFilters(), context, include_reviews=False)
    companies = session.execute(
        select(func.count()).select_from(Company).where(*listed(Company))
    ).scalar_one()
    return HomeSummary(
        today=context.today,
        stale_threshold_days=context.stale_days,
        counts=counted.counts,
        figures=home_figures(session, context.today),
        companies=companies,
        months=monthly_progress(session, context.today),
        contact_week=contact_week(session, context.today),
        next_actions=next_actions(session, context),
        recent_imports=import_batches.list_batches(session, limit=IMPORT_LIMIT),
        recent_edits=recent_edits(session),
    )


def home_figures(session: Session, today: date) -> HomeFigures:
    """The extra card figures, in one statement over the segment rows."""
    monday = ContactClock(today).window().monday
    week_start = start_of_day(monday)
    last_week_start = start_of_day(monday - timedelta(days=7))
    month = start_of_day(month_start(today))
    answered_at = ContactTracking.response_received_at
    no_phone = ~exists().where(Phone.prospect_id == Prospect.id, Phone.is_active)
    with whole_base_plan(session):
        row = session.execute(
            join_segment_sources(
                select(
                    func.count().filter(ContactTracking.status == S.DISQUALIFIED),
                    func.count().filter(email_error_sql()),
                    func.count().filter(or_(primary_email.id.is_(None), no_phone)),
                    func.count().filter(answered_at >= week_start),
                    func.count().filter(
                        and_(answered_at >= last_week_start, answered_at < week_start)
                    ),
                    func.count().filter(answered_at >= month),
                )
            ).where(*listed(Prospect))
        ).one()
    return HomeFigures(*row)


# --- monthly progress ---------------------------------------------------------------------------


def month_start(day: date, months_back: int = 0) -> date:
    """First day of the month `months_back` months before `day`'s (negative: after)."""
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


def restated() -> ColumnElement[bool]:
    """A history row that restates a state reached earlier: written by an import, or appended by
    migration 0008/0012 (a conversion)."""
    return or_(
        History.actor_type == ActorType.IMPORT,
        and_(History.actor_type == ActorType.SYSTEM, History.actor_id.in_(RESTATEMENT_ACTOR_IDS)),
    )


def _history_events(codes: tuple[TrackingHistoryStatus, ...]) -> Any:
    """(prospect, moment, recorded) of every history row entering one of `codes`."""
    return (
        select(
            ContactTracking.prospect_id.label("prospect_id"),
            History.changed_at.label("at"),
            (~restated()).label("recorded"),
        )
        .join(ContactTracking, ContactTracking.id == History.contact_tracking_id)
        .where(History.to_status.in_(codes))
    )


def _firsts(events: Any) -> Any:
    """Per prospect: the first event, and the first one recorded when it happened. The two are
    equal only when the first one was recorded in VIPER — an import or a migration restates a
    contact made at an unknown earlier date."""
    rows = events.subquery()
    return (
        select(
            func.min(rows.c.at).label("first"),
            func.min(rows.c.at).filter(rows.c.recorded).label("recorded"),
        )
        .group_by(rows.c.prospect_id)
        .subquery()
    )


def monthly_progress(session: Session, today: date) -> list[MonthProgress]:
    """Prospects contacted for the first time and appointments obtained per month (business
    time), for the current month and the ones before it. A first contact is the first message
    really sent (any sequence) or, for contacts made before the sends existed, the first history
    row of a contact-attempt state; an appointment is read from the status history."""
    sends = _real_sends()
    contacts = _firsts(union_all(sends, _history_events(CONTACT_ATTEMPT_CODES)))
    appointments = _firsts(_history_events(APPOINTMENT_CODES))
    months = [month_start(today, back) for back in range(TREND_MONTHS - 1, -1, -1)]

    def per_month(firsts: Any) -> list[int]:
        row = session.execute(
            select(
                *(
                    func.count().filter(
                        firsts.c.first == firsts.c.recorded,
                        firsts.c.first >= start_of_day(month),
                        firsts.c.first < start_of_day(month_start(month, -1)),
                    )
                    for month in months
                )
            ).select_from(firsts)
        ).one()
        return list(row)

    # Whole-base reads over the history and the sends (joins included): no nested loops.
    with whole_base_plan(session):
        contacted = per_month(contacts)
        obtained = per_month(appointments)
    return [
        MonthProgress(month=month, contacted=contacted[index], appointments=obtained[index])
        for index, month in enumerate(months)
    ]


# --- the week's Contact planning ---------------------------------------------------------------


def contact_week(session: Session, today: date) -> ContactWeek:
    """What to send this week (overdue included) and how much of it is overdue, in one statement
    with the Contact planning's own predicates."""
    window = ContactClock(today).window()
    sending = to_send(window)
    with whole_base_plan(session):
        total, late = session.execute(
            join_segment_sources(
                select(
                    func.count().filter(sending),
                    func.count().filter(and_(sending, overdue(window))),
                )
            )
        ).one()
    return ContactWeek(week=window.week.label, monday=window.monday, to_send=total, overdue=late)


# --- next actions -------------------------------------------------------------------------------


def _action_group(
    session: Session, condition: ColumnElement[bool], at: Any, *, nulls_last: bool = False
) -> ActionGroup:
    referent = User.display_name
    order = at.asc().nulls_last() if nulls_last else at.asc()
    rows = session.execute(
        join_segment_sources(
            select(
                Prospect.id,
                Prospect.first_name,
                Prospect.last_name,
                Company.display_name,
                ContactTracking.status,
                at,
                referent,
                func.count().over(),
            )
        )
        .outerjoin(User, User.id == ContactTracking.referent_id)
        .where(condition)
        .order_by(order, Prospect.id)
        .limit(ACTION_LIMIT)
    ).all()
    return ActionGroup(
        total=rows[0][-1] if rows else 0,
        items=[
            ActionItem(
                prospect_id=row[0],
                first_name=row[1],
                last_name=row[2],
                company_name=row[3],
                tracking_status=row[4],
                at=row[5],
                referent_name=row[6] or None,
            )
            for row in rows
        ],
    )


def answered_in_current_sequence() -> ColumnElement[bool]:
    """An answer of the current sequence (R-28): the state says so (`response_received`), or a
    response date that no later sequence change superseded — no sequence of the prospect was
    closed (a change of cohort, or its removal) at or after that date. A prospect resumed by a
    change of cohort (R-11) is back to `neutral` in a new sequence: its former answer stays in its
    history but no longer waits for an appointment, so it is never both a contact to send and an
    answer to convert. Reads the rows of `join_segment_sources`."""
    # Aliased: the current sequence of the outer rows is `ContactSequence` itself.
    former = aliased(ContactSequence, name="former_sequence")
    superseded = exists().where(
        former.prospect_id == Prospect.id,
        former.end_reason.in_((SequenceEndReason.COHORT_CHANGED, SequenceEndReason.COHORT_REMOVED)),
        former.closed_at >= ContactTracking.response_received_at,
    )
    return or_(
        ContactTracking.status == S.RESPONSE_RECEIVED,
        and_(ContactTracking.response_received_at.is_not(None), ~superseded),
    )


def next_actions(session: Session, context: SegmentContext) -> NextActions:
    """Three short lists, in this priority: appointments of the coming week (time-bound), due
    contacts (overdue work), answers still waiting for an appointment (conversion)."""
    window_end = start_of_day(context.today + timedelta(days=APPOINTMENT_WINDOW_DAYS))
    upcoming = and_(
        actionable(),
        ContactTracking.appointment_at >= start_of_day(context.today),
        ContactTracking.appointment_at < window_end,
    )
    awaiting = and_(
        actionable(),
        answered_in_current_sequence(),
        ~has_appointment(),
        ContactTracking.status.not_in(CLOSED_STAGES),
    )
    # Each group counts its whole segment (`count(*) OVER ()`) before keeping the first five.
    with whole_base_plan(session):
        return NextActions(
            appointments=_action_group(session, upcoming, ContactTracking.appointment_at),
            due=_action_group(session, predicate(Segment.DUE, context), next_due_at_sql()),
            responses=_action_group(
                session, awaiting, ContactTracking.response_received_at, nulls_last=True
            ),
        )


# --- recent edits -------------------------------------------------------------------------------


def _subject_labels(
    session: Session, subjects: set[tuple[str | None, uuid.UUID | None]]
) -> dict[tuple[str, uuid.UUID], str]:
    """Current names of the feed's subjects: one query per subject type present."""
    sources = {
        "prospect": (Prospect.id, func.concat_ws(" ", Prospect.first_name, Prospect.last_name)),
        "company": (Company.id, Company.display_name),
    }
    labels: dict[tuple[str, uuid.UUID], str] = {}
    for subject_type, (key, label) in sources.items():
        ids = {subject_id for kind, subject_id in subjects if kind == subject_type and subject_id}
        if ids:
            for subject_id, name in session.execute(select(key, label).where(key.in_(ids))):
                if name:
                    labels[(subject_type, subject_id)] = name
    return labels


def recent_edits(session: Session) -> list[EditItem]:
    """The latest saves by people (and, later, agents) on prospects and companies, newest first,
    grouped and summarized by the history formatter — value-free phrases only: Home shows what
    changed, the editors' history shows the values."""
    events = audit.recent_activity(
        session,
        limit=EDIT_EVENTS_READ,
        subject_types=EDIT_SUBJECT_TYPES,
        actor_types=EDIT_ACTOR_TYPES,
    )
    groups = history.group_events(events, across_records=True)[:EDIT_LIMIT]
    entries = [history.describe(group, NO_LOOKUPS) for group in groups]
    labels = _subject_labels(session, {(entry.subject_type, entry.subject_id) for entry in entries})
    return [
        EditItem(
            occurred_at=entry.occurred_at,
            actor=entry.actor,
            source=entry.source,
            subject_type=entry.subject_type,
            subject_id=entry.subject_id,
            subject_label=(
                labels.get((entry.subject_type, entry.subject_id)) if entry.subject_id else None
            ),
            summary=entry.summary,
        )
        for entry in entries
    ]
