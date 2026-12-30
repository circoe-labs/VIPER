"""Integration settings set from the browser (`/api/settings/integrations`, Contact port S8).

Session-protected like every feature route (CSRF on PUT/POST); a person only.

- `GET  /settings/integrations`              the effective value of each editable setting, where
                                             it comes from (`ui` | `env` | `default`), what a reset
                                             would give, the OpenAI key's metadata (never the key),
                                             `generation_available`, the Toolbox and dispatcher
                                             summaries, and the `version` to send back;
- `PUT  /settings/integrations`              a partial update: `{version, …fields}`; a field set
                                             to `null` goes back to the variable / the default;
                                             the key is `openai_api_key` (write-only). Applied at
                                             once (no restart): the routes read the new settings,
                                             the Toolbox and the workers are reconfigured;
- `GET  /settings/integrations/calendly/events` read-only list of the meetings Calendly itself holds
                                             (`days_back`, `days_ahead`, `include_canceled`):
                                             `{ok, code, events[]}`; also the MCP tool
                                             `viper_list_calendly_appointments`;
- `POST /settings/integrations/calendly/check` « Tester le jeton »: `GET /users/me`;
- `POST /settings/integrations/calendly/availability` check a draft link on seven Paris dates;
- `POST /settings/integrations/openai/check` « Tester la clé »: one `GET /models/{model}` with the
                                             saved key (no token generated); answers the outcome;
- `POST /settings/integrations/humanizer/check` « Tester la clé » HumanGPT: `GET /v1/usage` with
                                             the saved key (nothing consumed): `{ok, code,
                                             elapsed_ms}`. The key is `humanizer_api_key`
                                             (write-only, `humanizer_api_key` secret in the GET),
                                             next to `humanizer_enabled` and `humanizer_min_score`
                                             (0-100) in `fields`; `humanizer_available` = a key.

Refusals: 422 `invalid` with the `field` (the startup rules of `Settings`), 409 `conflict` (the
settings changed since `version` was read), 403 `human_actor_required`. A save is audited
(`settings.integrations_changed`, the changed values except the key: `replaced` / `removed`).
"""

import logging
import re
import time
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.dependencies import CurrentActor, SessionDep
from app.api.errors import business_errors
from app.core.actor import ActorContext, ActorType
from app.core.config import Settings
from app.services import audit, humanizer
from app.services.audit import AuditAction
from app.services.calendly import BookingReport, CalendlyClient, CalendlyError, list_appointments
from app.services.contact_dispatch_state import DispatchReason, dispatch_state, sending_reason
from app.services.contact_dispatch_worker import ContactDispatcher
from app.services.errors import ActorNotAllowedError, MailGenerationError
from app.services.integration_runtime import IntegrationRuntime
from app.services.mail_generation.openai_client import (
    check_model,
    config_from_settings,
    list_models,
)
from app.services.mail_generation.prompt import DEFAULT_INITIAL_PROMPT
from app.services.mission_creator_prompt import DEFAULT_MISSION_CREATOR_PROMPT
from app.services.prospect_scoring_prompt import (
    DEFAULT_CIRCOE_TARGET,
    DEFAULT_PROSPECT_SCORING_PROMPT,
)
from app.services.runtime_settings import (
    EDITABLE_FIELDS,
    SECRET_FIELDS,
    SECRET_REMOVED,
    SECRET_REPLACED,
    RuntimeSettings,
)
from app.services.taxonomy_cleanup_prompt import DEFAULT_TAXONOMY_CLEANUP_PROMPT
from app.services.toolbox.diagnostics import (
    DEFAULT_DELAY_SECONDS,
    MAX_DELAY_SECONDS,
    MIN_DELAY_SECONDS,
    ToolboxDiagnostics,
)
from app.services.toolbox.integration import ToolboxIntegration

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings/integrations", tags=["settings"])

INTEGRATIONS_ENTITY = "integration_settings"
Text = Annotated[str, Field(max_length=4000)]


class FieldOut(BaseModel):
    value: str | int | bool | None
    # `ui`: set on this page; `env`: the `VIPER_*` variable; `default`: the built-in default.
    source: Literal["ui", "env", "default"]
    # What « Rétablir la valeur par défaut » would give (the variable, else the default).
    fallback: str | int | bool | None
    updated_at: datetime | None
    updated_by: str | None


class SecretOut(BaseModel):
    """A write-only secret: whether one applies, its last four characters, where it comes from."""

    set: bool
    last4: str | None
    source: Literal["ui", "env", "default"] | None
    updated_at: datetime | None
    updated_by: str | None


class ToolboxSummaryOut(BaseModel):
    enabled: bool
    state: str
    configured: bool


class DispatchSummaryOut(BaseModel):
    running: bool
    active: bool
    # Why a scheduled message will not leave, and how many wait (S9, `contact_dispatch_state`).
    reason: DispatchReason | None
    scheduled_count: int
    overdue_count: int


class IntegrationsOut(BaseModel):
    # The concurrency token to send back with a PUT.
    version: int
    updated_at: datetime | None
    updated_by: str | None
    # `unreadable` | `invalid`: the stored file was ignored at startup (the next save rewrites it).
    load_error: str | None
    # The stored settings dropped at startup because they broke a rule (names only).
    load_dropped: list[str]
    storage_path: str
    fields: dict[str, FieldOut]
    openai_api_key: SecretOut
    calendly_api_token: SecretOut
    # HumanGPT (« Humanizer »): the write-only key's metadata, and whether a key is saved.
    humanizer_api_key: SecretOut
    humanizer_available: bool
    generation_available: bool
    # The built-in prompt `contact_initial_prompt` falls back to (« Rétablir le texte par défaut »).
    initial_prompt_default: str
    # The built-in behaviour prompt `mission_creator_prompt` falls back to.
    mission_creator_prompt_default: str
    # The built-in prompt `taxonomy_cleanup_prompt` (the « Nettoyer » button) falls back to.
    taxonomy_cleanup_prompt_default: str
    # The built-in system prompt and Circoe target of « Évaluer le score » (Scoring prospect tab).
    prospect_scoring_prompt_default: str
    circoe_target_default: str
    toolbox: ToolboxSummaryOut
    dispatch: DispatchSummaryOut


class IntegrationsIn(BaseModel):
    """Only the fields present change; `null` = back to the variable / the default. Strings are
    trimmed; an empty optional text (`""`) means « none » even when a variable sets one."""

    model_config = ConfigDict(extra="forbid")

    version: int
    openai_api_key: Annotated[str, Field(max_length=500)] | None = None
    # A Calendly personal access token is a JWT of ~900+ characters: 500 refused real tokens (422).
    calendly_api_token: Annotated[str, Field(max_length=4000)] | None = None
    humanizer_api_key: Annotated[str, Field(max_length=500)] | None = None
    humanizer_enabled: bool | None = None
    humanizer_min_score: Annotated[int, Field(ge=0, le=100)] | None = None
    openai_model: Text | None = None
    openai_base_url: Text | None = None
    openai_timeout_ms: int | None = None
    openai_max_retries: int | None = None
    contact_booking_url: Text | None = None
    contact_initial_prompt: Annotated[str, Field(max_length=8000)] | None = None
    mission_creator_prompt: Annotated[str, Field(max_length=8000)] | None = None
    taxonomy_cleanup_prompt: Annotated[str, Field(max_length=8000)] | None = None
    prospect_scoring_prompt: Annotated[str, Field(max_length=8000)] | None = None
    circoe_target: Annotated[str, Field(max_length=8000)] | None = None
    default_outbound_email: Text | None = None
    toolbox_mail_enabled: bool | None = None
    toolbox_mcp_url: Text | None = None
    toolbox_oauth_redirect_uri: Text | None = None
    contact_dispatch_enabled: bool | None = None
    contact_dispatch_interval_ms: int | None = None
    infomaniak_send_allowlist: Text | None = None


class CheckOut(BaseModel):
    ok: bool
    # The `ai_*` code of a failed check (`ai_not_configured`, `ai_auth_failed`,
    # `ai_model_not_found`, `ai_rate_limited`, `ai_timeout`, `ai_upstream_error`…).
    code: str | None
    model: str | None
    elapsed_ms: int


def _runtime(request: Request) -> RuntimeSettings:
    runtime: RuntimeSettings = request.app.state.runtime_settings
    return runtime


def integrations_out(request: Request, session: Session) -> IntegrationsOut:
    runtime = _runtime(request)
    file = runtime.file
    # The same source as every other route (S8 QA m6).
    effective: Settings = request.app.state.settings
    fields: dict[str, FieldOut] = {}
    for name in EDITABLE_FIELDS:
        if name in SECRET_FIELDS:
            continue
        stored = runtime.stored(name)
        fields[name] = FieldOut(
            value=getattr(effective, name),
            source=runtime.source(name),
            fallback=runtime.fallback(name),
            updated_at=stored.updated_at if stored else None,
            updated_by=stored.updated_by if stored else None,
        )
    key = runtime.secret_meta("openai_api_key")
    calendly = runtime.secret_meta("calendly_api_token")
    humanizer_key = runtime.secret_meta("humanizer_api_key")
    integration: ToolboxIntegration = request.app.state.toolbox
    status = integration.status()
    dispatcher: ContactDispatcher | None = request.app.state.contact_dispatcher
    worker = dispatcher.status() if dispatcher else None
    sending = dispatch_state(request.app.state, session)
    return IntegrationsOut(
        version=file.revision,
        updated_at=file.updated_at,
        updated_by=file.updated_by,
        load_error=runtime.load_error,
        load_dropped=runtime.dropped,
        storage_path=str(runtime.store.path),
        fields=fields,
        openai_api_key=SecretOut(
            set=key.set,
            last4=key.last4,
            source=key.source,
            updated_at=key.updated_at,
            updated_by=key.updated_by,
        ),
        calendly_api_token=SecretOut(
            set=calendly.set,
            last4=calendly.last4,
            source=calendly.source,
            updated_at=calendly.updated_at,
            updated_by=calendly.updated_by,
        ),
        humanizer_api_key=SecretOut(
            set=humanizer_key.set,
            last4=humanizer_key.last4,
            source=humanizer_key.source,
            updated_at=humanizer_key.updated_at,
            updated_by=humanizer_key.updated_by,
        ),
        humanizer_available=humanizer.configured(effective),
        generation_available=effective.generation_available,
        initial_prompt_default=DEFAULT_INITIAL_PROMPT,
        mission_creator_prompt_default=DEFAULT_MISSION_CREATOR_PROMPT,
        taxonomy_cleanup_prompt_default=DEFAULT_TAXONOMY_CLEANUP_PROMPT,
        prospect_scoring_prompt_default=DEFAULT_PROSPECT_SCORING_PROMPT,
        circoe_target_default=DEFAULT_CIRCOE_TARGET,
        toolbox=ToolboxSummaryOut(
            enabled=status.enabled, state=status.state, configured=integration.configured
        ),
        dispatch=DispatchSummaryOut(
            running=worker.running if worker else False,
            active=worker.active if worker else False,
            reason=sending.reason,
            scheduled_count=sending.scheduled_count,
            overdue_count=sending.overdue_count,
        ),
    )


@router.get("")
def read_integrations(request: Request, session: SessionDep) -> IntegrationsOut:
    return integrations_out(request, session)


@router.put("")
def update_integrations(
    body: IntegrationsIn, request: Request, session: SessionDep, actor: CurrentActor
) -> IntegrationsOut:
    changes: dict[str, Any] = {
        name: getattr(body, name) for name in body.model_fields_set if name != "version"
    }
    save_and_apply(request, session, actor, changes, expected_revision=body.version)
    return integrations_out(request, session)


def save_and_apply(
    request: Request,
    session: Session,
    actor: ActorContext,
    changes: dict[str, Any],
    *,
    expected_revision: int | None = None,
    auto: frozenset[str] = frozenset(),
) -> None:
    """Validate and save `changes`, switch the process to them (no restart), audit them.
    `expected_revision` None: a server-side change on the current revision (the Toolbox
    connection enabling the integration and recording the page's address)."""
    runtime = _runtime(request)
    integrations: IntegrationRuntime = request.app.state.integrations
    with business_errors(), integrations.lock:
        if actor.type != ActorType.HUMAN:
            raise ActorNotAllowedError("The integration settings are changed by a person.")
        revision = runtime.file.revision if expected_revision is None else expected_revision
        change = runtime.update(changes, expected_revision=revision, actor=actor, auto=auto)
        forgot = integrations.apply(change.before, change.after)
    if forgot:
        # A changed server address: the token of the previous one is deleted (S8 QA B1).
        audit.record_event(
            session,
            actor,
            AuditAction.TOOLBOX_FORGOTTEN,
            entity_type="toolbox_connection",
            entity_id=None,
            reason="toolbox_mcp_url changed",
        )
    if not change.changed:
        return
    secrets = [
        f"{name}: {SECRET_REPLACED if changes.get(name) is not None else SECRET_REMOVED}"
        for name in change.changed
        if name in SECRET_FIELDS
    ]
    audit.record_event(
        session,
        actor,
        AuditAction.SETTINGS_INTEGRATIONS_CHANGED,
        entity_type=INTEGRATIONS_ENTITY,
        entity_id=None,
        changes={
            name: {
                "before": _audited(getattr(change.before, name)),
                "after": _audited(getattr(change.after, name)),
            }
            for name in change.changed
            if name not in SECRET_FIELDS
        },
        reason="; ".join(secrets) or None,
    )


def _audited(value: object) -> object:
    return value if value is None or isinstance(value, str | int | bool) else str(value)


@router.post("/openai/check")
def check_openai(request: Request, actor: CurrentActor) -> CheckOut:
    """« Tester la clé »: the saved configuration, not what the form holds."""
    settings: Settings = request.app.state.settings
    config = config_from_settings(settings)
    if config is None:
        return CheckOut(ok=False, code="ai_not_configured", model=None, elapsed_ms=0)
    started = time.monotonic()
    try:
        model = check_model(config, transport=request.app.state.openai_transport)
    except MailGenerationError as error:
        elapsed = round((time.monotonic() - started) * 1000)
        logger.warning(
            "integrations.openai_check_failed code=%s upstream_status=%s upstream_code=%s",
            error.code,
            error.upstream_status,
            error.upstream_code,
        )
        return CheckOut(ok=False, code=error.code, model=None, elapsed_ms=elapsed)
    elapsed = round((time.monotonic() - started) * 1000)
    logger.info("integrations.openai_check_ok elapsed_ms=%s by=%s", elapsed, actor.id)
    return CheckOut(ok=True, code=None, model=model, elapsed_ms=elapsed)


class HumanizerCheckOut(BaseModel):
    ok: bool
    # The `humanizer_*` code of a failed check (`humanizer_not_configured`, `humanizer_auth_failed`,
    # `humanizer_quota_exceeded`, `humanizer_rate_limited`, `humanizer_timeout`,
    # `humanizer_upstream_error`…).
    code: str | None
    elapsed_ms: int


@router.post("/humanizer/check")
def check_humanizer(request: Request, actor: CurrentActor) -> HumanizerCheckOut:
    """« Tester la clé » of HumanGPT: the saved key, not what the form holds."""
    settings: Settings = request.app.state.settings
    started = time.monotonic()
    try:
        humanizer.HumanizerClient.from_settings(
            settings, request.app.state.humanizer_transport
        ).check_key()
    except humanizer.HumanizerError as error:
        elapsed = round((time.monotonic() - started) * 1000)
        logger.warning(
            "integrations.humanizer_check_failed code=%s upstream_status=%s upstream_code=%s",
            error.code,
            error.upstream_status,
            error.upstream_code,
        )
        return HumanizerCheckOut(ok=False, code=error.code, elapsed_ms=elapsed)
    elapsed = round((time.monotonic() - started) * 1000)
    logger.info("integrations.humanizer_check_ok elapsed_ms=%s by=%s", elapsed, actor.id)
    return HumanizerCheckOut(ok=True, code=None, elapsed_ms=elapsed)


class ModelsOut(BaseModel):
    # Newest first, text models only; empty with a `code` when the list could not be read.
    models: list[str]
    code: str | None


@router.get("/openai/models")
def openai_models(request: Request) -> ModelsOut:
    """The models the saved key can use, for the « Modèle » list: read live at each call, so a
    model OpenAI publishes appears without a VIPER release. The saved key and API address, not
    what the form holds; never the key in an answer or a log line."""
    settings: Settings = request.app.state.settings
    if settings.openai_api_key is None:
        return ModelsOut(models=[], code="ai_not_configured")
    try:
        models = list_models(
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=settings.openai_base_url,
            trust_env=settings.openai_trust_env,
            transport=request.app.state.openai_transport,
        )
    except MailGenerationError as error:
        logger.warning(
            "integrations.openai_models_failed code=%s upstream_status=%s upstream_code=%s",
            error.code,
            error.upstream_status,
            error.upstream_code,
        )
        return ModelsOut(models=[], code=error.code)
    logger.info("integrations.openai_models_ok count=%s", len(models))
    return ModelsOut(models=models, code=None)


class CalendlyCheckOut(BaseModel):
    ok: bool
    code: str | None
    # Who the token belongs to (Calendly's own name and e-mail), to confirm it is the right account.
    account: str | None
    elapsed_ms: int


@router.post("/calendly/check")
def check_calendly(request: Request, actor: CurrentActor) -> CalendlyCheckOut:
    """« Tester le jeton »: the saved token, not what the form holds."""
    settings: Settings = request.app.state.settings
    token = settings.calendly_api_token
    if token is None:
        return CalendlyCheckOut(
            ok=False, code="calendly_not_configured", account=None, elapsed_ms=0
        )
    started = time.monotonic()
    client = CalendlyClient(
        token.get_secret_value(), transport=getattr(request.app.state, "calendly_transport", None)
    )
    try:
        me = client.me()
    except CalendlyError as error:
        elapsed = round((time.monotonic() - started) * 1000)
        logger.warning("integrations.calendly_check_failed code=%s", error.code)
        return CalendlyCheckOut(ok=False, code=error.code, account=None, elapsed_ms=elapsed)
    elapsed = round((time.monotonic() - started) * 1000)
    account = " · ".join(str(me[key]) for key in ("name", "email") if me.get(key)) or None
    logger.info("integrations.calendly_check_ok elapsed_ms=%s by=%s", elapsed, actor.id)
    return CalendlyCheckOut(ok=True, code=None, account=account, elapsed_ms=elapsed)


class BookingIn(BaseModel):
    link: str = Field(max_length=2048)
    start: date


class BookingOut(BaseModel):
    code: str | None = None
    report: BookingReport | None = None


@router.post("/calendly/availability")
def calendly_availability(body: BookingIn, request: Request, actor: CurrentActor) -> BookingOut:
    settings: Settings = request.app.state.settings
    token = settings.calendly_api_token
    if token is None:
        return BookingOut(code="calendly_not_configured")
    client = CalendlyClient(
        token.get_secret_value(), transport=getattr(request.app.state, "calendly_transport", None)
    )
    try:
        report = client.booking_week(body.link, body.start)
    except CalendlyError as error:
        logger.warning("integrations.calendly_availability_failed code=%s", error.code)
        return BookingOut(code=error.code)
    logger.info(
        "integrations.calendly_availability status=%s count=%d by=%s",
        report.status,
        report.count,
        actor.id,
    )
    return BookingOut(report=report)


class CalendlyInviteeOut(BaseModel):
    name: str | None
    email: str | None
    status: str | None


class CalendlyEventOut(BaseModel):
    uri: str | None
    title: str
    status: str
    starts_at: str | None
    ends_at: str | None
    location: str | None
    host_name: str | None
    host_email: str | None
    invitees: list[CalendlyInviteeOut]


class CalendlyEventsOut(BaseModel):
    ok: bool
    # A stable `calendly_*` code when Calendly could not be read (never the token).
    code: str | None
    events: list[CalendlyEventOut]


@router.get("/calendly/events")
def calendly_events(
    request: Request,
    actor: CurrentActor,
    days_back: Annotated[int, Query(ge=0, le=366)] = 0,
    days_ahead: Annotated[int, Query(ge=0, le=366)] = 30,
    include_canceled: bool = False,
) -> CalendlyEventsOut:
    """Read-only: the meetings Calendly itself lists for the saved token (`GET /scheduled_events`),
    the same read the MCP tool `viper_list_calendly_appointments` makes."""
    settings: Settings = request.app.state.settings
    token = settings.calendly_api_token
    if token is None:
        return CalendlyEventsOut(ok=False, code="calendly_not_configured", events=[])
    client = CalendlyClient(
        token.get_secret_value(), transport=getattr(request.app.state, "calendly_transport", None)
    )
    try:
        items = list_appointments(
            client, days_back=days_back, days_ahead=days_ahead, include_canceled=include_canceled
        )
    except CalendlyError as error:
        logger.warning("integrations.calendly_events_failed code=%s", error.code)
        return CalendlyEventsOut(ok=False, code=error.code, events=[])
    logger.info("integrations.calendly_events_ok count=%s by=%s", len(items), actor.id)
    return CalendlyEventsOut(
        ok=True, code=None, events=[CalendlyEventOut.model_validate(item) for item in items]
    )


# --- « Tester la Toolbox » ------------------------------------------------------------------------

_RECIPIENT = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class DiagnosticIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The one address every draft and the real send go to: a test mailbox, never a prospect.
    recipient: Annotated[str, Field(min_length=3, max_length=254)]
    # False: drafts only, nothing leaves. True: a scheduled send really goes to `recipient`.
    send_real: bool = False
    delay_seconds: Annotated[int, Field(ge=MIN_DELAY_SECONDS, le=MAX_DELAY_SECONDS)] = (
        DEFAULT_DELAY_SECONDS
    )


class DiagnosticStepOut(BaseModel):
    key: str
    title: str
    expectation: str
    # pending | running | ok | failed | expected_error | unexpected | skipped
    status: str
    started_at: datetime | None
    duration_ms: int | None
    context: dict[str, Any]
    observed: dict[str, Any]
    error: dict[str, Any] | None
    note: str | None
    trace: list[dict[str, Any]]


class DiagnosticOut(BaseModel):
    id: str
    recipient: str
    send_real: bool
    delay_seconds: int
    started_at: datetime
    finished_at: datetime | None
    # running | done | crashed
    status: str
    steps: list[DiagnosticStepOut]
    verdict: dict[str, Any] | None
    crash: str | None


def _diagnostics(request: Request) -> ToolboxDiagnostics:
    diagnostics: ToolboxDiagnostics = request.app.state.toolbox_diagnostics
    return diagnostics


@router.post("/toolbox/diagnostics", status_code=202)
def start_toolbox_diagnostic(
    body: DiagnosticIn, request: Request, actor: CurrentActor
) -> DiagnosticOut:
    """« Tester la Toolbox »: starts a run in the background (poll `/toolbox/diagnostics/latest`).
    A person only (a run can really send a mail); one run at a time (409)."""
    with business_errors():
        if actor.type != ActorType.HUMAN:
            raise ActorNotAllowedError("The Toolbox test is started by a person.")
    recipient = body.recipient.strip().lower()
    if not _RECIPIENT.match(recipient):
        raise HTTPException(status_code=422, detail="recipient must be one e-mail address")
    state = request.app.state
    diagnostics = _diagnostics(request)

    def dispatch() -> dict[str, Any]:
        worker: ContactDispatcher | None = state.contact_dispatcher
        status = worker.status() if worker else None
        return {
            "dispatch_setting_on": state.settings.contact_dispatch_on,
            "dispatch_worker_running": status.running if status else False,
            "dispatch_active": status.active if status else False,
            "dispatch_reason": sending_reason(state),
        }

    run = diagnostics.start(
        recipient=recipient,
        send_real=body.send_real,
        delay_seconds=body.delay_seconds,
        integration=state.toolbox,
        settings=state.settings,
        session_factory=state.session_factory,
        dispatch_reason=dispatch,
    )
    if run is None:
        raise HTTPException(status_code=409, detail="a Toolbox test is already running")
    logger.info(
        "integrations.toolbox_diagnostic_started run=%s by=%s send_real=%s",
        run.id,
        actor.id,
        body.send_real,
    )
    return DiagnosticOut(**diagnostics.snapshot(run))


@router.get("/toolbox/diagnostics/latest")
def latest_toolbox_diagnostic(request: Request) -> DiagnosticOut | None:
    diagnostics = _diagnostics(request)
    run = diagnostics.latest()
    return DiagnosticOut(**diagnostics.snapshot(run)) if run else None


@router.delete("/toolbox/diagnostics/latest", status_code=204)
def clear_toolbox_diagnostic(request: Request, actor: CurrentActor) -> None:
    """Removes the result shown by « Tester la Toolbox » (person only; 409 during a run)."""
    with business_errors():
        if actor.type != ActorType.HUMAN:
            raise ActorNotAllowedError("The Toolbox test result is cleared by a person.")
    if not _diagnostics(request).clear():
        raise HTTPException(status_code=409, detail="a Toolbox test is running")
