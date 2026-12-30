"""ProspectQueryService (Task 14): the Prospection counters and people list, read-only.

Counters and list share one FROM (`segments.join_segment_sources`), the same filter conditions and
the canonical segment predicates, so a counter always equals the total of the list it opens. The
counters are one aggregate statement (`count(*) FILTER (WHERE …)` per segment); a list page is two
(rows with every joined label, then the total) whatever its size — no per-row query.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Select,
    SQLColumnExpression,
    and_,
    exists,
    false,
    func,
    or_,
    select,
)
from sqlalchemy.orm import Session, aliased

from app.core.business_time import BUSINESS_TIMEZONE
from app.core.contact_steps import level_key, level_label, step_code
from app.core.creation_period import created_between
from app.db.session import whole_base_plan
from app.models import (
    AuditLogEntry,
    Cohort,
    Company,
    ContactTracking,
    Email,
    Establishment,
    Phone,
    Prospect,
    ProspectSource,
    QualityAlert,
    Role,
    User,
    Warehouse,
)
from app.models.enums import (
    ActivityStatus,
    Civility,
    ContactabilityStatus,
    ContactTrackingStatus,
    ImportBatchStatus,
    PhoneType,
    QualityAlertType,
    VerificationStatus,
)
from app.models.imports import ImportBatch, ImportRowMetadata
from app.repositories.filter_conditions import (
    NONE,
    REGIONS,
    any_ref,
    company_conditions,
    department_of,
)
from app.repositories.taxonomies import label_key
from app.services import eligibility, email_identity
from app.services.contact_sequences import (
    email_error_sql,
    finished_sql,
    next_due_at_sql,
    next_rank_sql,
    sent_count_sql,
)
from app.services.contact_status import (
    ContactStatus,
    contact_status_sql,
    contacted_sql,
    to_contact_sql,
)
from app.services.prospection.segments import (
    EmailState,
    Review,
    Segment,
    SegmentContext,
    VerificationState,
    email_state,
    ignored,
    join_segment_sources,
    predicate,
    primary_email,
    reachable,
    review_counts,
    review_predicate,
    review_state,
    segment_counts,
    set_aside,
    verification_state,
    verification_validated,
)

LIST_MAX_LIMIT = 200
# Phone search needs this many digits, so a short number in a name query matches no phone.
PHONE_SEARCH_MIN_DIGITS = 4

primary_phone = aliased(Phone, name="primary_phone")


class ProspectSort(StrEnum):
    NAME = "name"  # last name, first name
    COMPANY = "company"  # company name, then person
    NEXT_DUE = "next_due"  # soonest next due date first, nothing due last
    # Former key of the same order (before the sequences rework), still accepted.
    PLANNED_CONTACT = "planned_contact"
    VERIFICATION = "verification"  # never verified first, then oldest verification
    UPDATED = "updated"  # most recently changed first
    CREATED = "created"  # date added, newest first
    # Row order of the last file the person came from (the verification space follows the Excel).
    FILE = "file"


VerificationBox = Literal["validated", "uncertain", "todo", "ignored"]
_SEND_RANKS = {"sent": 0, "r1": 1, "r2": 2}


@dataclass(frozen=True, slots=True)
class ProspectFilters:
    """Criteria applied to both the counters and the list (the segment only to the list)."""

    search: str | None = None
    # Every tuple is a selection: any of its values (OR); empty = not filtered.
    roles: tuple[uuid.UUID | Literal["none"], ...] = ()
    activities: tuple[ActivityStatus, ...] = ()
    referents: tuple[uuid.UUID | Literal["none"], ...] = ()
    tracking_statuses: tuple[ContactTrackingStatus | Literal["none"], ...] = ()
    # The current cohort; `none`: no cohort (not validated).
    cohorts: tuple[uuid.UUID | Literal["none"], ...] = ()
    company_ids: tuple[uuid.UUID, ...] = ()
    # People attached to no company at all.
    without_company: bool = False
    import_batch_ids: tuple[uuid.UUID, ...] = ()
    services: tuple[str, ...] = ()
    send_stages: tuple[str, ...] = ()
    email_states: tuple[EmailState, ...] = ()
    # Attributes of the person's company (`repositories.filter_conditions.company_conditions`).
    company_kinds: tuple[str, ...] = ()
    commercial_segments: tuple[uuid.UUID | Literal["none"], ...] = ()
    activity_categories: tuple[uuid.UUID | Literal["none"], ...] = ()
    departments: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    cities: tuple[str, ...] = ()
    job_titles: tuple[str, ...] = ()
    postal_codes: tuple[str, ...] = ()
    contact_statuses: tuple[ContactStatus, ...] = ()
    reachable: bool = False
    # Internal callers (Home, exports) count everyone; the API hides the ignored unless asked.
    include_ignored: bool = True
    # Archived people: left out of the lists and every counter unless asked.
    include_archived: bool = False
    validated_only: bool = False
    # Only these people (the e-mail identity review queue); None = not narrowed.
    only_ids: frozenset[uuid.UUID] | None = None
    verification_boxes: tuple[VerificationBox, ...] = ()
    created_from: date | None = None
    created_to: date | None = None


@dataclass(frozen=True, slots=True)
class ReviewCount:
    total: int
    # How many arrived since Monday (business time).
    week: int


@dataclass(frozen=True, slots=True)
class SegmentCounts:
    counts: dict[Segment, int]
    reviews: dict[Review, ReviewCount]
    today: date
    stale_threshold_days: int | None


@dataclass(frozen=True, slots=True)
class ProspectRow:
    """One person of the Prospection list (a view model: labels resolved, states derived)."""

    id: uuid.UUID
    civility: Civility | None
    first_name: str | None
    last_name: str | None
    role_label: str | None
    exact_job_title: str | None
    company_id: uuid.UUID | None
    company_name: str | None
    activity_status: ActivityStatus
    employment_verified_at: datetime | None
    verification_state: VerificationState
    review: Review
    primary_email: str | None
    primary_email_status: VerificationStatus | None
    email_state: EmailState
    primary_phone: str | None
    primary_phone_type: PhoneType | None
    contact_status: ContactStatus
    tracking_status: ContactTrackingStatus | None
    # The current cohort (`S39`, `S0`); None: not validated.
    cohort_code: str | None
    # Messages really sent in the current sequence, the step to send next (`contact`, `r2`…;
    # None when finished or without cohort) and « Relance terminée ».
    sent_count: int
    next_step: str | None
    finished: bool
    # The level key (`contact_pending`, `r2_sent`, `finished`…) and its label (« R2 envoyée »),
    # the Contact planning's own levels; None without cohort.
    level: str | None
    level_label: str | None
    # Derived next due date (business midnight) and its ISO calendar week, e.g. `2026-W41`.
    next_due_at: datetime | None
    next_due_week: str | None
    # In the `due` segment: the Contact or a follow-up to send, due no later than today.
    due: bool
    # An open « Erreur sur le mail » raised by a person or an import (D9): out of the automatic
    # actions until a new e-mail and a new cohort (the AI's proposals do not count).
    email_error: bool
    response_received_at: datetime | None
    appointment_at: datetime | None
    referent_id: uuid.UUID | None
    referent_name: str | None
    contactability_status: ContactabilityStatus
    do_not_contact_at: datetime | None
    updated_at: datetime
    # Why the person may not be prospected (`eligibility.Block`), None when they may.
    block: str | None = None


@dataclass(frozen=True, slots=True)
class ProspectPage:
    items: list[ProspectRow]
    total: int
    limit: int
    offset: int


# --- conditions --------------------------------------------------------------------------------


def phone_needle(search: str) -> str | None:
    """Digits of a number-like query (`06 12 34`, `+33 6…`), in the stored `+33…` form's terms:
    a national leading 0 is dropped so it matches inside `+336…`."""
    if not all(char.isdigit() or char in " +.-()" for char in search):
        return None
    digits = "".join(char for char in search if char.isdigit())
    if len(digits) < PHONE_SEARCH_MIN_DIGITS:
        return None
    return digits[1:] if digits.startswith("0") else digits


def search_condition(search: str) -> ColumnElement[bool]:
    """Every word in the person's names or company names (case/accents ignored) or in one of their
    e-mail addresses; a number-like query also matches one of their phone numbers."""
    names = func.concat_ws(
        " ", Prospect.first_name, Prospect.last_name, Company.display_name, Company.legal_name
    )
    words = [
        or_(
            func.strpos(label_key(names), label_key(word)) > 0,
            exists().where(
                Email.prospect_id == Prospect.id,
                Email.address.contains(word.lower(), autoescape=True),
            ),
        )
        for word in search.split()
    ]
    condition: ColumnElement[bool] = and_(*words)
    needle = phone_needle(search)
    if needle is not None:
        condition = or_(
            condition,
            exists().where(
                Phone.prospect_id == Prospect.id, Phone.number.contains(needle, autoescape=True)
            ),
        )
    return condition


def verification_box_predicate(
    box: VerificationBox,
) -> ColumnElement[bool]:
    is_ignored = func.coalesce(ignored(), false())
    has_uncertainty = exists().where(
        QualityAlert.prospect_id == Prospect.id,
        QualityAlert.type == QualityAlertType.FUNCTION_TO_CHECK,
        QualityAlert.resolved_at.is_(None),
    )
    if box == "ignored":
        return is_ignored
    if box == "validated":
        return verification_validated()
    unverified = and_(~is_ignored, Prospect.employment_verified_at.is_(None))
    return and_(unverified, has_uncertainty if box == "uncertain" else ~has_uncertainty)


def filter_conditions(filters: ProspectFilters) -> list[ColumnElement[bool]]:
    """WHERE conditions over `join_segment_sources` rows, shared by counters and list."""
    conditions: list[ColumnElement[bool]] = []
    conditions.extend(
        created_between(Prospect.created_at, filters.created_from, filters.created_to)
    )
    if filters.verification_boxes:
        conditions.append(
            or_(*(verification_box_predicate(box) for box in filters.verification_boxes))
        )
    if filters.validated_only:
        conditions.append(verification_validated())
    if filters.reachable:
        conditions.append(reachable())
    if filters.only_ids is not None:
        conditions.append(Prospect.id.in_(filters.only_ids))
    if filters.company_kinds:
        # A company-type view never lists the ignored.
        conditions.append(~func.coalesce(ignored(), false()))
    conditions += company_conditions(
        kinds=filters.company_kinds,
        segments=filters.commercial_segments,
        categories=filters.activity_categories,
        departments=filters.departments,
        regions=filters.regions,
        cities=filters.cities,
        postal_codes=filters.postal_codes,
        services=filters.services,
    )
    if filters.job_titles:
        conditions.append(
            label_key(Prospect.exact_job_title).in_(
                [func.label_key(job) for job in filters.job_titles]
            )
        )
    if filters.contact_statuses:
        conditions.append(
            or_(
                *(
                    to_contact_sql() if status == "to_contact" else contacted_sql()
                    for status in filters.contact_statuses
                )
            )
        )
    if filters.send_stages:
        from app.services.prospection.dashboard import sent_stage

        conditions.append(or_(*(sent_stage(_SEND_RANKS[stage]) for stage in filters.send_stages)))
    if filters.email_states:
        conditions.append(email_state().in_([state.value for state in filters.email_states]))
    search = (filters.search or "").strip()
    if search:
        conditions.append(search_condition(search))
    conditions += any_ref(Prospect.role_id, filters.roles)
    if not filters.include_archived:
        conditions.append(~eligibility.archived_sql())
    if filters.activities:
        conditions.append(Prospect.activity_status.in_(filters.activities))
    conditions += any_ref(ContactTracking.referent_id, filters.referents)
    conditions += any_ref(Cohort.id, filters.cohorts)
    if filters.tracking_statuses:
        conditions.append(or_(*(_tracking_condition(item) for item in filters.tracking_statuses)))
    if filters.company_ids:
        conditions.append(Prospect.company_id.in_(filters.company_ids))
    if filters.without_company:
        conditions.append(Prospect.company_id.is_(None))
    if filters.import_batch_ids:
        conditions.append(
            exists().where(
                ProspectSource.prospect_id == Prospect.id,
                ProspectSource.import_batch_id.in_(filters.import_batch_ids),
            )
        )
    return conditions


def _tracking_condition(status: ContactTrackingStatus | Literal["none"]) -> ColumnElement[bool]:
    if status == NONE:
        # Kept for old URLs: no tracking row at all.
        return ContactTracking.id.is_(None)
    if status == ContactTrackingStatus.NEUTRAL:
        # « Aucun état » for the user (Contact decision 4): neutral, or no tracking row yet.
        return or_(ContactTracking.id.is_(None), ContactTracking.status == status)
    return ContactTracking.status == status


@dataclass(frozen=True, slots=True)
class CompanyOption:
    id: uuid.UUID
    label: str


@dataclass(frozen=True, slots=True)
class FilterOptions:
    """The choices of the filter panels that only the data itself knows."""

    # Every company, by name (the picker searches among them all: no truncated list).
    companies: list[CompanyOption]
    company_departments: list[str]
    warehouse_departments: list[str]
    regions: list[str]
    job_titles: list[str]
    company_cities: list[str]
    warehouse_cities: list[str]
    company_postal_codes: list[str]
    warehouse_postal_codes: list[str]


def filter_options(session: Session) -> FilterOptions:
    companies = session.execute(
        select(Company.id, Company.display_name).order_by(
            label_key(Company.display_name), Company.id
        )
    ).all()

    def departments(column: SQLColumnExpression[str | None]) -> list[str]:
        code = department_of(column)
        found = session.scalars(select(code).where(code.is_not(None)).distinct()).all()
        return sorted(value for value in found if value is not None)

    def values(column: SQLColumnExpression[str | None]) -> list[str]:
        value = func.btrim(column)
        return list(session.scalars(select(value).where(value != "").distinct().order_by(value)))

    return FilterOptions(
        companies=[CompanyOption(id=id_, label=name) for id_, name in companies],
        company_departments=departments(Establishment.postal_code),
        warehouse_departments=departments(Warehouse.postal_code),
        regions=list(REGIONS),
        job_titles=values(Prospect.exact_job_title),
        company_cities=values(Establishment.city),
        warehouse_cities=values(Warehouse.city),
        company_postal_codes=values(Establishment.postal_code),
        warehouse_postal_codes=values(Warehouse.postal_code),
    )


def list_order(sort: ProspectSort) -> list[SQLColumnExpression[Any]]:
    keys: list[ColumnElement[Any]]
    person: list[ColumnElement[Any]] = [
        label_key(Prospect.last_name).nulls_last(),
        label_key(Prospect.first_name).nulls_last(),
    ]
    match sort:
        case ProspectSort.NAME:
            keys = person
        case ProspectSort.COMPANY:
            keys = [label_key(Company.display_name).nulls_last(), Company.id.nulls_last(), *person]
        case ProspectSort.NEXT_DUE | ProspectSort.PLANNED_CONTACT:
            keys = [next_due_at_sql().asc().nulls_last(), *person]
        case ProspectSort.VERIFICATION:
            keys = [Prospect.employment_verified_at.asc().nulls_first(), *person]
        case ProspectSort.UPDATED:
            keys = [Prospect.updated_at.desc()]
        case ProspectSort.CREATED:
            keys = [Prospect.created_at.desc(), *person]
        case ProspectSort.FILE:
            # Only the last committed file counts: people it did not carry come last.
            latest_batch = (
                select(ImportBatch.id)
                .where(ImportBatch.status == ImportBatchStatus.COMMITTED)
                .order_by(ImportBatch.committed_at.desc())
                .limit(1)
                .scalar_subquery()
            )
            latest_row = (
                select(func.min(ImportRowMetadata.source_row_number))
                .where(
                    ImportRowMetadata.prospect_id == Prospect.id,
                    ImportRowMetadata.import_batch_id == latest_batch,
                    ImportRowMetadata.excluded.is_(False),
                )
                .scalar_subquery()
            )
            keys = [latest_row.asc().nulls_last(), *person]
    # The id makes every order total, so pages never overlap or skip rows.
    return [*keys, Prospect.id]


# --- service -----------------------------------------------------------------------------------


def identity_aware(session: Session, context: SegmentContext) -> SegmentContext:
    """The context of a read that classifies files: a doubtful address is not a verified one."""
    return replace(context, doubtful=email_identity.whole_base(session).email_ids)


def count_segments(
    session: Session,
    filters: ProspectFilters,
    context: SegmentContext,
    *,
    include_reviews: bool = True,
) -> SegmentCounts:
    """Every segment's size under `filters`, in one aggregate query.

    Only the review queues use verified address identity. Home consumes the segment
    counts alone and need not assess every mailbox or compute the review aggregates.
    """
    if include_reviews:
        context = identity_aware(session, context)
    statement = join_segment_sources(
        select(
            *segment_counts(context, hide_ignored=not filters.include_ignored),
            *(review_counts(context) if include_reviews else ()),
        )
    ).where(*filter_conditions(filters))
    with whole_base_plan(session):
        row = session.execute(statement).one()._mapping
    return SegmentCounts(
        counts={segment: row[segment.value] for segment in Segment},
        reviews={
            review: ReviewCount(total=row[review.value], week=row[f"{review.value}_week"])
            for review in Review
            if include_reviews
        },
        today=context.today,
        stale_threshold_days=context.stale_days,
    )


@dataclass(frozen=True, slots=True)
class BaseOverview:
    """The whole base at a glance, whatever the search: how many people it holds, how many of them
    were contacted (the `contacted` segment), and how many were deleted since the start."""

    total: int
    contacted: int
    deleted: int
    employment_validated: int
    employment_pending: int
    uncertain: int
    todo: int
    ignored: int


def base_overview(session: Session, context: SegmentContext) -> BaseOverview:
    """Exact sizes of the whole base. `deleted` counts the `prospect.deleted` events of the audit
    log (append-only, so a deletion is never forgotten even though its rows are gone)."""
    statement = join_segment_sources(
        select(
            func.count().label("total"),
            func.count().filter(predicate(Segment.CONTACTED, context)).label("contacted"),
            func.count().filter(verification_validated()).label("validated"),
            func.count().filter(review_predicate(Review.IGNORED, context)).label("ignored"),
            func.count().filter(verification_box_predicate("uncertain")).label("uncertain"),
        )
    ).where(~eligibility.archived_sql())
    # One snapshot for the partition: email changes cannot move a validated employment out of it.
    with whole_base_plan(session):
        figures = session.execute(statement).one()._mapping
    deleted = session.scalar(
        select(func.count())
        .select_from(AuditLogEntry)
        .where(AuditLogEntry.entity_type == "prospect", AuditLogEntry.action == "prospect.deleted")
    )
    return BaseOverview(
        total=figures["total"],
        contacted=figures["contacted"],
        deleted=deleted or 0,
        employment_validated=figures["validated"],
        employment_pending=figures["total"] - figures["validated"] - figures["ignored"],
        uncertain=figures["uncertain"],
        todo=figures["total"] - figures["validated"] - figures["ignored"] - figures["uncertain"],
        ignored=figures["ignored"],
    )


def count_added_since(
    session: Session, since: datetime, context: SegmentContext
) -> dict[Segment, int]:
    """Every segment's size among the people added to the base since `since` (`created_at`).

    « Nouveaux prospects sur N jours »: the same segment predicates as `count_segments`, narrowed
    to recent additions, in one aggregate query. A deleted person is gone, so it is not counted.
    """
    statement = join_segment_sources(select(*segment_counts(context))).where(
        Prospect.created_at >= since, ~eligibility.archived_sql()
    )
    with whole_base_plan(session):
        row = session.execute(statement).one()._mapping
    return {segment: row[segment.value] for segment in Segment}


def _page_statement(context: SegmentContext) -> Select[Any]:
    referent_name = User.display_name
    return (
        join_segment_sources(
            select(
                Prospect,
                Role.label,
                Company.display_name,
                verification_state(context),
                review_state(context),
                primary_email.address,
                primary_email.verification_status,
                email_state(),
                primary_phone.number,
                primary_phone.type,
                ContactTracking,
                referent_name,
                func.coalesce(predicate(Segment.DUE, context), false()),
                Cohort.code,
                sent_count_sql(),
                next_rank_sql(),
                func.coalesce(finished_sql(), false()),
                next_due_at_sql(),
                email_error_sql(),
                eligibility.block_sql(),
                contact_status_sql(),
            )
        )
        .outerjoin(Role, Role.id == Prospect.role_id)
        .outerjoin(User, User.id == ContactTracking.referent_id)
        .outerjoin(
            primary_phone,
            and_(primary_phone.prospect_id == Prospect.id, primary_phone.is_primary),
        )
    )


def iso_week(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    year, week, _ = moment.astimezone(BUSINESS_TIMEZONE).isocalendar()
    return f"{year}-W{week:02d}"


def list_conditions(
    filters: ProspectFilters,
    context: SegmentContext,
    segment: Segment,
    review: Sequence[Review],
) -> list[ColumnElement[bool]]:
    where = [*filter_conditions(filters), predicate(segment, context)]
    if review:
        # Several statuses = any of them; the ignored show when asked for (status or switch).
        where.append(or_(*(review_predicate(item, context) for item in review)))
    elif not filters.include_ignored and segment is not Segment.DO_NOT_CONTACT:
        where.append(~set_aside())
    return where


def list_prospects(
    session: Session,
    filters: ProspectFilters,
    context: SegmentContext,
    *,
    segment: Segment = Segment.ALL,
    review: Sequence[Review] = (),
    sort: ProspectSort = ProspectSort.NAME,
    limit: int = 50,
    offset: int = 0,
) -> ProspectPage:
    """One page of the prospects in `segment` under `filters`, and their total."""
    context = identity_aware(session, context)
    limit = max(1, min(limit, LIST_MAX_LIMIT))
    offset = max(0, offset)
    where = list_conditions(filters, context, segment, review)
    page = _page_statement(context).where(*where).order_by(*list_order(sort))
    count = join_segment_sources(select(func.count())).where(*where)
    with whole_base_plan(session):
        rows = session.execute(page.limit(limit).offset(offset)).tuples().all()
        total = session.execute(count).scalar_one()
    items = []
    for (
        prospect,
        role_label,
        company_name,
        verification,
        review_value,
        email,
        email_status,
        email_kind,
        phone,
        phone_type,
        tracking,
        referent,
        due,
        cohort_code,
        sent_count,
        next_rank,
        finished,
        next_due,
        email_error,
        block,
        contact_status,
    ) in rows:
        items.append(
            ProspectRow(
                id=prospect.id,
                civility=prospect.civility,
                first_name=prospect.first_name,
                last_name=prospect.last_name,
                role_label=role_label,
                exact_job_title=prospect.exact_job_title,
                company_id=prospect.company_id,
                company_name=company_name,
                activity_status=prospect.activity_status,
                employment_verified_at=prospect.employment_verified_at,
                verification_state=VerificationState(verification),
                review=Review(review_value),
                primary_email=email,
                primary_email_status=email_status,
                email_state=EmailState(email_kind),
                primary_phone=phone,
                primary_phone_type=phone_type,
                contact_status=contact_status,
                tracking_status=tracking.status if tracking else None,
                cohort_code=cohort_code,
                sent_count=sent_count,
                next_step=step_code(next_rank) if next_rank is not None else None,
                finished=finished,
                level=level_key(sent_count, finished) if cohort_code is not None else None,
                level_label=(
                    level_label(level_key(sent_count, finished))
                    if cohort_code is not None
                    else None
                ),
                next_due_at=next_due,
                next_due_week=iso_week(next_due),
                due=due,
                email_error=email_error,
                response_received_at=tracking.response_received_at if tracking else None,
                appointment_at=tracking.appointment_at if tracking else None,
                referent_id=tracking.referent_id if tracking else None,
                referent_name=referent or None,
                contactability_status=prospect.contactability_status,
                do_not_contact_at=prospect.do_not_contact_at,
                updated_at=prospect.updated_at,
                block=block,
            )
        )
    return ProspectPage(items=items, total=total, limit=limit, offset=offset)


def prospect_verification_state(
    session: Session, prospect_id: uuid.UUID, context: SegmentContext
) -> VerificationState | None:
    """One prospect's employment verification state, from the list's own expression (the Prospect
    editor shows the same state as the Prospection card). None when the prospect does not exist."""
    state = session.execute(
        join_segment_sources(select(verification_state(context))).where(Prospect.id == prospect_id)
    ).scalar_one_or_none()
    return VerificationState(state) if state is not None else None
