"""Prospection API (`/api/prospection`, Task 14): the workspace's counters and people list.

Both endpoints take the same criteria (`q`, `role`, `activity`, `referent`, `tracking_status`,
`cohort`, `company`, `import_batch`, `company_kind`…), so each counter equals the total of the
list opened with its segment. Every criterion but `q`, the creation dates and the switches may be
repeated: any of its values (OR), and the criteria combine with AND. `role`, `referent`,
`tracking_status`, `cohort`, `commercial_segment` and `activity_category` also accept `none` (no
value). Rows include the current manual/confirmed contact status. GET /selection reuses these
criteria for group mail. POST /schedule rechecks the reviewed recipients before scheduling.
Segment definitions: `app.services.prospection.segments`, doc/features/prospection-kpis.md.
"""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.api.dependencies import CurrentActor, SessionDep, SettingsDep
from app.api.errors import business_errors
from app.api.query_types import Department, LocationName, Many, OrNone
from app.api.routes.email_identity import IdentityDoubtOut
from app.api.routes.send_situation import SendSituationOut
from app.core.config import Settings
from app.db.session import unit_of_work
from app.models.enums import (
    ActivityStatus,
    Civility,
    ContactabilityStatus,
    ContactTrackingStatus,
    PhoneType,
    VerificationStatus,
)
from app.services import audit, email_identity, humanizer
from app.services.contact_dispatch_state import DispatchReason, sending_reason
from app.services.contact_send_state import send_situations
from app.services.contact_status import ContactStatus
from app.services.errors import InvalidFieldError
from app.services.prospection import batch, dashboard, query
from app.services.prospection.query import ProspectFilters, ProspectSort
from app.services.prospection.segments import (
    EmailState,
    Review,
    Segment,
    SegmentContext,
    VerificationState,
)

router = APIRouter(prefix="/prospection", tags=["prospection"])


class ReviewCountOut(BaseModel):
    total: int
    # Arrived since Monday (business time): verified, added, or set aside this week.
    week: int


class CountersOut(BaseModel):
    counts: dict[Segment, int]
    reviews: dict[Review, ReviewCountOut]
    # The business day "due" compares with (Europe/Paris).
    today: date
    # `VIPER_VERIFICATION_STALE_DAYS`; null = no age-based re-check configured.
    stale_threshold_days: int | None
    # People of the whole base with an address that looks like someone else's (to review).
    identity_doubts: int = 0


class OverviewOut(BaseModel):
    total: int
    contacted: int
    deleted: int
    employment_validated: int
    employment_pending: int
    uncertain: int
    todo: int
    ignored: int


class ProspectRowOut(BaseModel):
    company_kind: str | None = None
    proposed_services: list[str] = []
    quality_score: int | None = None
    quality_band: str | None = None
    send_stage: str | None = None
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
    cohort_code: str | None
    sent_count: int
    next_step: str | None
    finished: bool
    level: str | None
    level_label: str | None
    next_due_at: datetime | None
    next_due_week: str | None
    due: bool
    # An open « Erreur sur le mail » of a person or an import (D9).
    email_error: bool
    response_received_at: datetime | None
    appointment_at: datetime | None
    referent_id: uuid.UUID | None
    referent_name: str | None
    contactability_status: ContactabilityStatus
    do_not_contact_at: datetime | None
    updated_at: datetime
    # Why the person may not be prospected, null when they may.
    block: str | None
    # The effective schedule, or why a scheduled mail did not leave.
    send: SendSituationOut | None = None
    # An address of the person looks like someone else's (the primary one first).
    identity_doubt: IdentityDoubtOut | None = None


class ProspectPageOut(BaseModel):
    items: list[ProspectRowOut]
    total: int
    limit: int
    offset: int


def prospect_filters(
    session: SessionDep,
    identity_doubt: bool = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    role: Many[uuid.UUID | OrNone] = None,
    activity: Many[ActivityStatus] = None,
    referent: Many[uuid.UUID | OrNone] = None,
    contact_status: Many[ContactStatus] = None,
    tracking_status: Many[ContactTrackingStatus | OrNone] = None,
    cohort: Many[uuid.UUID | OrNone] = None,
    company: Many[uuid.UUID] = None,
    import_batch: Many[uuid.UUID] = None,
    services: Many[dashboard.ServiceCode] = None,
    send_stage: Many[Literal["sent", "r1", "r2"]] = None,
    email_state: Many[EmailState] = None,
    company_kind: Many[Literal["sme", "large", "institutional", "unclassified"]] = None,
    commercial_segment: Many[uuid.UUID | OrNone] = None,
    activity_category: Many[uuid.UUID | OrNone] = None,
    department: Many[Department] = None,
    region: Many[LocationName] = None,
    city: Many[LocationName] = None,
    job_title: Many[LocationName] = None,
    postal_code: Many[LocationName] = None,
    reachable: bool = False,
    include_ignored: bool = False,
    include_archived: bool = False,
    validated_only: bool = False,
    verification_box: Many[query.VerificationBox] = None,
    created_from: date | None = None,
    created_to: date | None = None,
) -> ProspectFilters:
    with business_errors():
        if created_from is not None and created_to is not None and created_to < created_from:
            raise InvalidFieldError(
                "created_to", "The end must not precede the start.", "before_start"
            )
    return ProspectFilters(
        only_ids=frozenset(email_identity.doubtful_ids(session)) if identity_doubt else None,
        search=q,
        roles=tuple(role or ()),
        activities=tuple(activity or ()),
        referents=tuple(referent or ()),
        contact_statuses=tuple(contact_status or ()),
        tracking_statuses=tuple(tracking_status or ()),
        cohorts=tuple(cohort or ()),
        company_ids=tuple(company or ()),
        import_batch_ids=tuple(import_batch or ()),
        services=tuple(services or ()),
        send_stages=tuple(send_stage or ()),
        email_states=tuple(email_state or ()),
        company_kinds=tuple(company_kind or ()),
        commercial_segments=tuple(commercial_segment or ()),
        activity_categories=tuple(activity_category or ()),
        departments=tuple(department or ()),
        regions=tuple(region or ()),
        cities=tuple(city or ()),
        job_titles=tuple(job_title or ()),
        postal_codes=tuple(postal_code or ()),
        reachable=reachable,
        include_ignored=include_ignored,
        include_archived=include_archived,
        validated_only=validated_only,
        verification_boxes=tuple(verification_box or ()),
        created_from=created_from,
        created_to=created_to,
    )


Filters = Annotated[ProspectFilters, Depends(prospect_filters)]


def segment_context(settings: Settings) -> SegmentContext:
    return SegmentContext.at(datetime.now(UTC), settings.verification_stale_days)


@router.get("/counters")
def counters(session: SessionDep, settings: SettingsDep, filters: Filters) -> CountersOut:
    """Size of every segment under the criteria (the segment itself is not a criterion here)."""
    result = query.count_segments(session, filters, segment_context(settings))
    counted = CountersOut.model_validate(result, from_attributes=True)
    counted.identity_doubts = len(email_identity.doubtful_ids(session))
    return counted


@router.get("/overview")
def overview(session: SessionDep, settings: SettingsDep) -> OverviewOut:
    """The whole base, not narrowed by any criterion: people held, contacted, and deleted."""
    result = query.base_overview(session, segment_context(settings))
    return OverviewOut.model_validate(result, from_attributes=True)


class CompanyOptionOut(BaseModel):
    id: uuid.UUID
    label: str


class FilterOptionsOut(BaseModel):
    companies: list[CompanyOptionOut]
    company_departments: list[str]
    warehouse_departments: list[str]
    regions: list[str]
    job_titles: list[str]
    company_cities: list[str]
    warehouse_cities: list[str]
    company_postal_codes: list[str]
    warehouse_postal_codes: list[str]


@router.get("/filter-options")
def filter_options(session: SessionDep) -> FilterOptionsOut:
    """The filter panels' choices that come from the data: every company, the departments."""
    return FilterOptionsOut.model_validate(query.filter_options(session), from_attributes=True)


@router.get("/prospects")
def prospects(
    session: SessionDep,
    settings: SettingsDep,
    filters: Filters,
    segment: Segment = Segment.ALL,
    review: Annotated[list[Review] | None, Query()] = None,
    sort: ProspectSort = ProspectSort.NAME,
    limit: Annotated[int, Query(ge=1, le=query.LIST_MAX_LIMIT)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProspectPageOut:
    """One page of the segment's people under the criteria, in a stable order (ties by id)."""
    page = query.list_prospects(
        session,
        filters,
        segment_context(settings),
        segment=segment,
        review=tuple(review or ()),
        sort=sort,
        limit=limit,
        offset=offset,
    )
    result = ProspectPageOut.model_validate(page, from_attributes=True)
    details = dashboard.page_details(session, [item.id for item in page.items], settings)
    situations = send_situations(session, [item.id for item in page.items])
    doubts = email_identity.primary_doubts(session, [item.id for item in page.items])
    result.items = [
        item.model_copy(
            update={
                **details[item.id],
                "identity_doubt": IdentityDoubtOut.model_validate(doubts[item.id])
                if item.id in doubts
                else None,
                "send": SendSituationOut.model_validate(situations[item.id])
                if item.id in situations
                else None,
            }
        )
        for item in result.items
    ]
    return result


class SelectionOut(BaseModel):
    recipients: list[batch.Recipient]
    sender: str | None
    booking_url: str | None
    dispatch_reason: DispatchReason | None
    humanizer: bool


@router.get("/selection")
def select_recipients(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    filters: Filters,
    quantity: Annotated[int, Query(ge=1, le=query.LIST_MAX_LIMIT)],
    segment: Segment = Segment.ALL,
    review: Annotated[list[Review] | None, Query()] = None,
    sort: ProspectSort = ProspectSort.NAME,
) -> SelectionOut:
    return SelectionOut(
        recipients=batch.candidates(
            session,
            filters,
            segment_context(settings),
            quantity=quantity,
            segment=segment,
            review=review or (),
            sort=sort,
        ),
        sender=settings.default_outbound_email,
        booking_url=settings.contact_booking_url,
        dispatch_reason=sending_reason(request.app.state),
        humanizer=humanizer.active(settings),
    )


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    drafts: list[batch.Draft] = Field(min_length=1, max_length=query.LIST_MAX_LIMIT)
    scheduled_at: AwareDatetime
    confirmed: Literal[True]
    sender: str = Field(min_length=1, max_length=320)


@router.post("/schedule")
def schedule_selection(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    actor: CurrentActor,
    body: ScheduleIn,
) -> dict[str, int]:
    with business_errors():
        if humanizer.active(settings):
            # One bounded external check at a time, outside the write transaction, as in Contact.
            # The UI reports progress and each committed result separately in this mode.
            if len(body.drafts) != 1:
                raise InvalidFieldError(
                    "drafts", "Contrôle HumanGPT actif. Actualisez la sélection.", "humanizer"
                )
            binding = audit.binding(session)
            session.commit()
            humanizer.ensure_human_enough(
                settings, body.drafts[0].body_text, request.app.state.humanizer_transport
            )
            with unit_of_work(request.app.state.session_factory) as write:
                audit.bind(write, actor, binding[1] if binding else None)
                batch.schedule(write, actor, body.drafts, body.scheduled_at, body.sender)
        else:
            batch.schedule(session, actor, body.drafts, body.scheduled_at, body.sender)
    return {"scheduled": len(body.drafts)}


@router.get("/dashboard")
def dashboard_overview(
    session: SessionDep, settings: SettingsDep, validated_only: bool = False
) -> dashboard.DashboardOut:
    return dashboard.overview(session, settings, validated_only=validated_only)
