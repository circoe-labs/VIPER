"""Prospects API (`/api/prospects`, Task 15): the Prospect editor's view model and writes.

`GET` returns the editor's view model; `POST` creates a prospect entered by hand (with its `manual`
provenance); `PUT` replaces the editable state atomically — identity, company, role, employment
and its explicit verification action, the **full** e-mail and phone lists (an alias left out is
deleted; both lists are required), contact tracking. Contactability is not part of it (extra
fields are refused): `PUT …/contactability` is the dedicated, reasoned operation. `PATCH …/tracking`
changes only the commercial state (« Défaillant » included, a person only). The view carries
`contact`: the cohort, the sends, the level and the next due date, all derived (sequences rework
D1); the cohort changes through `PUT …/cohort` (`app.api.routes.sequences`). The next due date is
never written: `next_action_week` answers 422 `invalid` (reason `derived`) and the former
`tracking.planned_contact_on` is an unknown field (422, removed with the S4 UI). Every write
carries the `version` the client read; a stale one answers 409 `conflict`. Business refusals use
the stable codes of `app.api.errors` (422 `invalid` with a field path such as `emails.1.address`,
409 `duplicate` for a new role label, 409 `do_not_contact` when deleting an opposed prospect, 404;
Contact rules: 409 `ignored_is_terminal` / `ignored_has_no_next_action`, 403
`human_actor_required`).

Notes (`/{id}/notes`, prospect-contact-ux S1): `GET` lists, `POST` adds, `PATCH …/{note_id}`
changes the fields sent, `DELETE …/{note_id}` removes. They carry no `version` (separate from the
editor's aggregate). A note with a `score_delta` is a manual contribution to `score`, the backend
computed `ProspectScore` of the view (`app.services.prospect_score`).
"""

import uuid
from datetime import UTC, date, datetime, time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.dependencies import CurrentActor, SessionDep, SettingsDep
from app.api.errors import business_errors
from app.api.history import HistoryActorOut, HistoryCursor, HistoryLimit, HistoryPageOut
from app.api.routes.email_identity import IdentityDoubtOut
from app.api.routes.lifecycle import LifecycleOut
from app.models.enums import (
    ActivityStatus,
    Civility,
    ContactabilityStatus,
    ContactTrackingStatus,
    NoteSourceType,
    OriginType,
    PhoneType,
    ProspectSourceType,
    VerificationStatus,
)
from app.models.prospects import (
    NOTE_SCORE_DELTA_MAX,
    NOTE_SCORE_DELTA_MIN,
    ProspectNote,
)
from app.services import history, prospect_editor, prospect_notes
from app.services.contact_channels import ChannelItem
from app.services.contact_status import ContactStatus
from app.services.contact_workflow import PauseReason
from app.services.errors import InvalidFieldError
from app.services.prospect_data_quality import DataQualityConfig, DataQualityScore
from app.services.prospect_editor import (
    EditorClock,
    EditorResult,
    EmploymentVerification,
    ManualSource,
    ProspectForm,
    ProspectView,
    TrackingForm,
    TrackingUpdate,
    VerificationAction,
)
from app.services.prospect_notes import UNSET, NoteInput, NotePatch
from app.services.prospect_score import ProspectScore, ScoreConfig
from app.services.prospection.segments import VerificationState

router = APIRouter(prefix="/prospects", tags=["prospects"])

# Raw input bounds only; the services apply the precise limits with field-level codes.
Line = Annotated[str, StringConstraints(max_length=1000)]
Text = Annotated[str, StringConstraints(max_length=5000)]
Version = Annotated[str, StringConstraints(max_length=64)]
MAX_ALIASES = 50


class StrictModel(BaseModel):
    # A field the editor does not own (e.g. contactability) is a client error, never ignored.
    model_config = ConfigDict(extra="forbid")


class EmailIn(StrictModel):
    # Omitted for a new e-mail.
    id: uuid.UUID | None = None
    address: Line
    is_primary: bool = False
    is_active: bool = True
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    # The one-click « Vérifié »: verified, dated now.
    verified_now: bool = False
    source_reference: Line | None = None
    # « C'est bien son adresse »: recorded with who and when; required to verify an address that
    # looks like someone else's (field error `identity_doubt`).
    identity_confirmed: bool = False


class PhoneIn(StrictModel):
    id: uuid.UUID | None = None
    number: Line
    type: PhoneType
    is_primary: bool = False
    is_active: bool = True
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verified_now: bool = False
    source_reference: Line | None = None


class EmploymentVerificationIn(StrictModel):
    action: VerificationAction = VerificationAction.KEEP
    # `verified_on` only: a business day, today at the latest.
    day: date | None = None


class TrackingIn(StrictModel):
    status: ContactTrackingStatus = ContactTrackingStatus.NEUTRAL
    response_received_on: date | None = None
    appointment_on: date | None = None
    appointment_time: time | None = None
    referent_id: uuid.UUID | None = None


class IsoWeekIn(StrictModel):
    """An ISO 8601 week (week-numbering year); week 53 only in the years that have one."""

    year: int = Field(ge=1970, le=9999)
    week: int = Field(ge=1, le=53)


class TrackingPatch(StrictModel):
    """The commercial state to choose. `next_action_week` is refused (422 `derived`): the next due
    date follows the cohort and the real sends."""

    version: Version
    status: ContactTrackingStatus | None = None
    next_action_week: IsoWeekIn | None = None


class ProspectIn(StrictModel):
    civility: Civility | None = None
    first_name: Line | None = None
    last_name: Line | None = None
    company_id: uuid.UUID | None = None
    role_id: uuid.UUID | None = None
    # A new role, created with the save (inline creation) instead of `role_id`.
    role_label: Line | None = None
    exact_job_title: Line | None = None
    activity_status: ActivityStatus = ActivityStatus.UNKNOWN
    employment_verification: EmploymentVerificationIn = Field(
        default_factory=EmploymentVerificationIn
    )
    emails: list[EmailIn] = Field(default_factory=list, max_length=MAX_ALIASES)
    phones: list[PhoneIn] = Field(default_factory=list, max_length=MAX_ALIASES)
    # Null leaves the current tracking as it is.
    tracking: TrackingIn | None = None


class ProvenanceIn(StrictModel):
    legal_basis_or_collection_context: Text
    source_reference: Line | None = None


class ProspectCreate(ProspectIn):
    provenance: ProvenanceIn


class ProspectReplace(ProspectIn):
    """The aliases are full lists and required: a partial body must not delete them."""

    version: Version
    emails: list[EmailIn] = Field(max_length=MAX_ALIASES)
    phones: list[PhoneIn] = Field(max_length=MAX_ALIASES)


class ContactabilityIn(StrictModel):
    do_not_contact: bool
    # Required both ways: why the person is opposed, or why the opposition is lifted.
    reason: Text
    version: Version


NoteText = Annotated[str, StringConstraints(max_length=5000)]
NoteLabel = Annotated[str, StringConstraints(max_length=1000)]
ScoreDelta = Annotated[int, Field(ge=NOTE_SCORE_DELTA_MIN, le=NOTE_SCORE_DELTA_MAX)]


class NoteCreate(StrictModel):
    # The service trims and applies the precise limit (`invalid`, field `fact_text`).
    fact_text: NoteText
    noted_on: date | None = None
    source_type: NoteSourceType | None = None
    source_label: NoteLabel | None = None
    score_delta: ScoreDelta | None = None


class NotePatchIn(StrictModel):
    """Omitted fields are kept; null clears an optional one (`fact_text` cannot be cleared)."""

    fact_text: NoteText | None = None
    noted_on: date | None = None
    source_type: NoteSourceType | None = None
    source_label: NoteLabel | None = None
    score_delta: ScoreDelta | None = None


class NoteOut(BaseModel):
    id: uuid.UUID
    prospect_id: uuid.UUID
    fact_text: str
    noted_on: date | None
    source_type: NoteSourceType | None
    source_label: str | None
    score_delta: int | None
    created_at: datetime
    updated_at: datetime


class CompanySummaryOut(BaseModel):
    id: uuid.UUID
    display_name: str
    legal_name: str | None
    siren: str | None
    email_domain: str | None
    website_url: str | None
    commercial_segment_label: str | None
    city: str | None
    prospect_count: int


class ValueRefOut(BaseModel):
    id: uuid.UUID
    label: str
    active: bool


class EmailOut(BaseModel):
    id: uuid.UUID
    address: str
    is_primary: bool
    is_active: bool
    verification_status: VerificationStatus
    last_verified_at: datetime | None
    origin_type: OriginType
    source_reference: str | None
    imported_unverified: bool
    identity_doubt: IdentityDoubtOut | None
    identity_confirmed_by: str | None
    identity_confirmed_at: datetime | None


class PhoneOut(BaseModel):
    id: uuid.UUID
    number: str
    type: PhoneType
    is_primary: bool
    is_active: bool
    verification_status: VerificationStatus
    last_verified_at: datetime | None
    origin_type: OriginType
    source_reference: str | None
    imported_unverified: bool


class TrackingOut(BaseModel):
    status: ContactTrackingStatus
    response_received_on: date | None
    appointment_on: date | None
    appointment_time: time | None
    referent: ValueRefOut | None
    status_since: datetime | None


class CohortRefOut(BaseModel):
    id: uuid.UUID
    code: str
    starts_on: date | None
    out_of_campaign: bool
    needs_review: bool


class ContactProgressOut(BaseModel):
    """Derived (D1, D2, D9): never written by a client."""

    cohort: CohortRefOut | None
    sequence_open: bool
    sent_count: int
    level_label: str | None
    level: str | None
    next_step: str | None
    finished: bool
    next_due_on: date | None
    next_due_week: str | None
    pause_reason: PauseReason | None
    email_error: bool
    max_follow_ups: int


class SourceOut(BaseModel):
    id: uuid.UUID
    source_type: ProspectSourceType
    source_reference: str | None
    collected_at: datetime
    legal_basis_or_collection_context: str | None
    # Who recorded it, like a history entry's actor (an import by its file name).
    recorded_by: HistoryActorOut | None
    import_filename: str | None


class ProspectOut(BaseModel):
    contact_status: ContactStatus
    id: uuid.UUID
    version: str
    civility: Civility | None
    first_name: str | None
    last_name: str | None
    company: CompanySummaryOut | None
    role: ValueRefOut | None
    exact_job_title: str | None
    activity_status: ActivityStatus
    employment_verified_at: datetime | None
    verification_state: VerificationState
    employment_imported_unverified: bool
    contactability_status: ContactabilityStatus
    do_not_contact_at: datetime | None
    do_not_contact_reason: str | None
    lifecycle: LifecycleOut
    emails: list[EmailOut]
    phones: list[PhoneOut]
    tracking: TrackingOut | None
    contact: ContactProgressOut
    sources: list[SourceOut]
    import_row_count: int
    today: date
    stale_threshold_days: int | None
    # Computed by the backend from the notes' contributions: the UI only displays it.
    score: ProspectScore
    # « Qualité de la fiche » (automatic, separate from `score`); null under durable opposition.
    data_quality: DataQualityScore | None
    created_at: datetime
    updated_at: datetime


class ProspectSavedOut(ProspectOut):
    """The editor view plus the save's effect on the Contact messages (S3): unsent messages
    cancelled by a sequence-closing state or the opposition, and claimed ones left in flight to
    the dispatcher. Both 0 when nothing closed the sequence."""

    cancelled_messages: int
    in_flight_messages: int
    # Unsent messages whose recipients followed an e-mail change; of them, those to validate again.
    updated_recipients: int
    unvalidated_messages: int


def saved_out(result: EditorResult) -> ProspectSavedOut:
    return ProspectSavedOut(
        **prospect_out(result.view).model_dump(),
        cancelled_messages=result.messages.cancelled,
        in_flight_messages=result.messages.in_flight + result.recipients.in_flight,
        updated_recipients=result.recipients.updated,
        unvalidated_messages=result.recipients.unvalidated,
    )


def editor_clock(settings: SettingsDep) -> EditorClock:
    return EditorClock(
        now=datetime.now(UTC),
        stale_days=settings.verification_stale_days,
        score=ScoreConfig.from_settings(settings),
        data_quality=DataQualityConfig.from_settings(settings),
    )


ClockDep = Annotated[EditorClock, Depends(editor_clock)]


def prospect_out(view: ProspectView) -> ProspectOut:
    return ProspectOut.model_validate(view, from_attributes=True)


def prospect_form(body: ProspectIn) -> ProspectForm:
    tracking = body.tracking
    return ProspectForm(
        civility=body.civility,
        first_name=body.first_name,
        last_name=body.last_name,
        company_id=body.company_id,
        role_id=body.role_id,
        role_label=body.role_label,
        exact_job_title=body.exact_job_title,
        activity_status=body.activity_status,
        employment_verification=EmploymentVerification(**body.employment_verification.model_dump()),
        emails=[
            ChannelItem(value=item.address, **item.model_dump(exclude={"address"}))
            for item in body.emails
        ],
        phones=[
            ChannelItem(
                value=item.number,
                phone_type=item.type,
                **item.model_dump(exclude={"number", "type"}),
            )
            for item in body.phones
        ],
        tracking=TrackingForm(**tracking.model_dump()) if tracking else None,
    )


MAX_NOTE_BATCH = 200


@router.get("/notes")
def list_notes_of_many(
    session: SessionDep,
    ids: Annotated[list[uuid.UUID], Query(max_length=MAX_NOTE_BATCH)],
) -> list[NoteOut]:
    """The notes of several prospects (`?ids=a&ids=b`), newest observed first: a list page reads
    them in one request instead of one per row. Declared before `/{prospect_id}`."""
    return [note_out(note) for note in prospect_notes.notes_of_many(session, ids)]


@router.get("/{prospect_id}")
def get_prospect(prospect_id: uuid.UUID, session: SessionDep, clock: ClockDep) -> ProspectOut:
    with business_errors():
        return prospect_out(prospect_editor.get_view(session, prospect_id, clock))


@router.get("/{prospect_id}/history")
def prospect_history(
    prospect_id: uuid.UUID,
    session: SessionDep,
    limit: HistoryLimit = 10,
    before: HistoryCursor = None,
) -> HistoryPageOut:
    """Readable history, newest first: the person and their e-mails, phones, contact tracking
    and sources — deleted ones included (the audit outlives the rows)."""
    page = history.history_page(session, "prospect", prospect_id, limit=limit, before=before)
    return HistoryPageOut.model_validate(page, from_attributes=True)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_prospect(
    body: ProspectCreate, session: SessionDep, actor: CurrentActor, clock: ClockDep
) -> ProspectOut:
    source = ManualSource(**body.provenance.model_dump())
    with business_errors():
        view = prospect_editor.create_prospect(session, actor, prospect_form(body), source, clock)
    return prospect_out(view)


@router.put("/{prospect_id}")
def update_prospect(
    prospect_id: uuid.UUID,
    body: ProspectReplace,
    session: SessionDep,
    actor: CurrentActor,
    clock: ClockDep,
) -> ProspectSavedOut:
    with business_errors():
        result = prospect_editor.update_prospect(
            session, actor, prospect_id, body.version, prospect_form(body), clock
        )
    return saved_out(result)


@router.put("/{prospect_id}/contactability")
def set_contactability(
    prospect_id: uuid.UUID,
    body: ContactabilityIn,
    session: SessionDep,
    actor: CurrentActor,
    clock: ClockDep,
) -> ProspectSavedOut:
    with business_errors():
        result = prospect_editor.set_contactability(
            session,
            actor,
            prospect_id,
            body.version,
            do_not_contact=body.do_not_contact,
            reason=body.reason,
            clock=clock,
        )
    return saved_out(result)


def tracking_update(body: TrackingPatch) -> TrackingUpdate:
    if "next_action_week" in body.model_fields_set:
        raise InvalidFieldError(
            "next_action_week",
            "The next due date is derived from the cohort and the real sends.",
            "derived",
        )
    if body.status is None:
        raise InvalidFieldError("status", "Nothing to change.", "empty")
    return TrackingUpdate(status=body.status)


class ContactStatusPatch(StrictModel):
    version: Version
    status: ContactStatus


@router.patch("/{prospect_id}/contact-status")
def update_contact_status(
    prospect_id: uuid.UUID,
    body: ContactStatusPatch,
    session: SessionDep,
    actor: CurrentActor,
    clock: ClockDep,
) -> ProspectOut:
    with business_errors():
        return prospect_out(
            prospect_editor.update_contact_status(
                session, actor, prospect_id, body.version, body.status, clock
            )
        )


@router.patch("/{prospect_id}/tracking")
def update_tracking(
    prospect_id: uuid.UUID,
    body: TrackingPatch,
    session: SessionDep,
    actor: CurrentActor,
    clock: ClockDep,
) -> ProspectSavedOut:
    """Human choice of the commercial state; answers the editor view and `cancelled_messages` /
    `in_flight_messages` (effect on the Contact messages)."""
    with business_errors():
        result = prospect_editor.update_tracking(
            session, actor, prospect_id, body.version, tracking_update(body), clock
        )
    return saved_out(result)


@router.delete("/{prospect_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_prospect(
    prospect_id: uuid.UUID,
    version: Annotated[str, Query(max_length=64)],
    session: SessionDep,
    actor: CurrentActor,
) -> None:
    with business_errors():
        prospect_editor.delete_prospect(session, actor, prospect_id, version)


def note_out(note: ProspectNote) -> NoteOut:
    return NoteOut.model_validate(note, from_attributes=True)


@router.get("/{prospect_id}/notes")
def list_notes(prospect_id: uuid.UUID, session: SessionDep) -> list[NoteOut]:
    """The prospect's notes, most recently observed first (undated ones last)."""
    with business_errors():
        return [note_out(note) for note in prospect_notes.list_notes(session, prospect_id)]


@router.post("/{prospect_id}/notes", status_code=status.HTTP_201_CREATED)
def create_note(
    prospect_id: uuid.UUID, body: NoteCreate, session: SessionDep, actor: CurrentActor
) -> NoteOut:
    with business_errors():
        note = prospect_notes.create_note(
            session, actor, prospect_id, NoteInput(**body.model_dump())
        )
        return note_out(note)


@router.patch("/{prospect_id}/notes/{note_id}")
def update_note(
    prospect_id: uuid.UUID,
    note_id: uuid.UUID,
    body: NotePatchIn,
    session: SessionDep,
    actor: CurrentActor,
) -> NoteOut:
    """Only the fields sent change. A note write does not touch the prospect's `version`; the
    refreshed score comes with the next `GET /prospects/{id}`."""
    sent = body.model_dump(exclude_unset=True)
    patch = NotePatch(**{name: sent.get(name, UNSET) for name in NotePatch.__slots__})
    with business_errors():
        if sent.get("fact_text", "") is None:
            raise InvalidFieldError("fact_text", "fact_text must not be blank.", "blank")
        return note_out(prospect_notes.update_note(session, actor, prospect_id, note_id, patch))


@router.delete("/{prospect_id}/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    prospect_id: uuid.UUID, note_id: uuid.UUID, session: SessionDep, actor: CurrentActor
) -> None:
    with business_errors():
        prospect_notes.delete_note(session, actor, prospect_id, note_id)
