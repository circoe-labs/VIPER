"""Calendly client and appointment sync (Agenda).

VIPER reads Calendly with a personal access token (Paramètres > Connexions), by polling: nothing
needs a public address. `GET /users/me` tells who the token belongs to and the organization;
`GET /scheduled_events` lists the events of the whole organization when the token may see it (an
owner or admin), else only the token owner's; `GET {event}/invitees` gives who booked.

A sync only ever *reads* Calendly. Per event it creates the appointment, or refreshes what Calendly
owns (title, invitee, host, location) and a cancellation; what people decided in VIPER (status,
referent, notes, a date moved by hand) is never overwritten. A Calendly reschedule is a new event
and a cancelled one carrying `rescheduled`: the old row is dropped and the new one counts the move.
The token never reaches a log line or an error message.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx2
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.business_time import business_day, start_of_day
from app.models import Appointment, Company, ContactTracking, Email, Prospect, User
from app.models.enums import AppointmentSource, AppointmentStatus

logger = logging.getLogger(__name__)

API_BASE = "https://api.calendly.com"
TIMEOUT_SECONDS = 20.0
PAGE_SIZE = 100
# The sync window around now: recent meetings (to follow up) and the next months.
LOOKBACK = timedelta(days=30)
LOOKAHEAD = timedelta(days=180)
COMPANY_QUESTION = re.compile(r"entreprise|soci[ée]t[ée]|company|organi[sz]ation", re.IGNORECASE)


class CalendlyError(Exception):
    """A Calendly call failed; `code` is a stable key the UI words (never the token)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class SyncReport:
    read: int = 0
    created: int = 0
    updated: int = 0
    cancelled: int = 0


@dataclass(frozen=True, slots=True)
class BookingChoice:
    name: str
    url: str


@dataclass(frozen=True, slots=True)
class BookingReport:
    status: Literal["missing", "invalid", "inactive", "unmatched", "empty", "available"]
    choices: list[BookingChoice]
    count: int = 0
    first: datetime | None = None
    unavailable: int = 0
    reasons: tuple[str, ...] = ()


def _booking_url(value: Any) -> str | None:
    """Compare public scheduling pages only. Neither this input nor its query is fetched."""
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value.strip())
    except ValueError:
        return None
    path = url.path.rstrip("/")
    if (
        url.scheme != "https"
        or url.netloc.lower() not in {"calendly.com", "www.calendly.com"}
        or not re.fullmatch(r"/[\w-]+(?:/[\w-]+)+", path)
    ):
        return None
    return f"https://calendly.com{path}"


def _bad_reply() -> CalendlyError:
    return CalendlyError("calendly_invalid_response", "Unreadable Calendly response.")


class CalendlyClient:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = API_BASE,
        transport: httpx2.BaseTransport | None = None,
        trust_env: bool = False,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._trust_env = trust_env

    def _get(
        self, client: httpx2.Client, url: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            response = client.get(
                url, params=params, headers={"Authorization": f"Bearer {self._token}"}
            )
        except httpx2.TimeoutException:
            raise CalendlyError(
                "calendly_unreachable", "Calendly did not answer in time."
            ) from None
        except httpx2.TransportError:
            raise CalendlyError("calendly_unreachable", "Calendly cannot be reached.") from None
        if response.status_code in (401, 403):
            raise CalendlyError("calendly_unauthorized", "Calendly refused the access token.")
        if response.status_code == 429:
            raise CalendlyError("calendly_rate_limited", "Calendly is rate limiting this token.")
        if response.status_code >= 400:
            raise CalendlyError(
                "calendly_unreachable", f"Calendly answered {response.status_code}."
            )
        try:
            payload = response.json()
        except ValueError:
            raise _bad_reply() from None
        if not isinstance(payload, dict):
            raise _bad_reply()
        return payload

    def _http(self) -> httpx2.Client:
        return httpx2.Client(
            timeout=httpx2.Timeout(TIMEOUT_SECONDS),
            transport=self._transport,
            trust_env=self._trust_env,
        )

    def me(self) -> dict[str, Any]:
        """The token owner (`name`, `email`, `uri`, `current_organization`): « Tester »."""
        with self._http() as client:
            payload = self._get(client, f"{self._base_url}/users/me")
        resource = payload.get("resource") if isinstance(payload, dict) else None
        if not isinstance(resource, dict):
            raise _bad_reply()
        return resource

    def _collection(
        self, client: httpx2.Client, path: str, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        while True:
            payload = self._get(client, f"{self._base_url}/{path}", params)
            page = payload.get("collection")
            pagination = payload.get("pagination") or {}
            if (
                not isinstance(page, list)
                or not all(isinstance(item, dict) for item in page)
                or not isinstance(pagination, dict)
            ):
                raise _bad_reply()
            items.extend(page)
            token = pagination.get("next_page_token")
            if not token:
                return items
            if not isinstance(token, str) or token in seen:
                raise _bad_reply()
            seen.add(token)
            params = {**params, "page_token": token}

    def _scoped(
        self, client: httpx2.Client, me: dict[str, Any], path: str, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        # Organization owners can see team events. Members can always try their own.
        if org := me.get("current_organization"):
            try:
                return self._collection(client, path, {**params, "organization": org})
            except CalendlyError as error:
                if error.code != "calendly_unauthorized" or not me.get("uri"):
                    raise
        if not me.get("uri"):
            raise _bad_reply()
        return self._collection(client, path, {**params, "user": me["uri"]})

    def booking_week(self, link: str, day: date) -> BookingReport:
        """Check seven Paris dates through the authenticated API, without making a booking."""
        now = datetime.now(UTC)
        if day < business_day(now) or day > date.max - timedelta(days=7):
            raise CalendlyError("calendly_invalid_date", "Choose today or a future date.")
        start = max(start_of_day(day).astimezone(UTC), now + timedelta(minutes=1))
        end = start_of_day(day + timedelta(days=7)).astimezone(UTC)
        target = _booking_url(link)
        me = self.me()
        with self._http() as client:
            types = self._scoped(client, me, "event_types", {"count": PAGE_SIZE})
            choices: list[BookingChoice] = []
            inactive = False
            matched = None
            for item in types:
                url = _booking_url(item.get("scheduling_url"))
                uri = str(item.get("uri"))
                if not url or not re.fullmatch(
                    re.escape(self._base_url) + r"/event_types/[\w-]+", uri
                ):
                    continue
                if item.get("active") is not True:
                    if url == target:
                        inactive = True
                    continue
                choices.append(BookingChoice(name=_clip(item.get("name"), 300) or url, url=url))
                if url == target:
                    matched = uri
            if not target:
                return BookingReport("invalid" if link.strip() else "missing", choices)
            if not matched:
                return BookingReport("inactive" if inactive else "unmatched", choices)
            params = {
                "event_type": matched,
                "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            path = "event_type_available_times"
            try:
                times = self._collection(client, path, {**params, "include_unavailable": "true"})
            except CalendlyError as error:
                if error.code != "calendly_unauthorized":
                    raise
                # Calendly limits availability diagnostics to the owner.
                times = self._collection(client, path, params)
        available: set[datetime] = set()
        unavailable = 0
        reasons: set[str] = set()
        for slot in times:
            moment = _moment(slot.get("start_time"))
            if not moment or slot.get("status") not in {"available", "unavailable"}:
                raise _bad_reply()
            if not start <= moment < end:
                continue
            if slot["status"] == "available" and slot.get("invitees_remaining") != 0:
                available.add(moment)
            else:
                unavailable += 1
                for reason in slot.get("unavailability_reasons") or []:
                    if isinstance(reason, dict) and reason.get("code") in (
                        "CALENDAR",
                        "DAYMAX",
                        "HOLIDAY",
                        "RANGE",
                    ):
                        reasons.add(reason["code"])
        return BookingReport(
            "available" if available else "empty",
            choices,
            len(available),
            min(available, default=None),
            unavailable,
            tuple(sorted(reasons)),
        )

    def events_with_invitees(
        self, start: datetime, end: datetime
    ) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        """Every event starting in the window, each with its invitees (active and cancelled)."""
        me = self.me()
        params: dict[str, Any] = {
            "min_start_time": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "max_start_time": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "count": PAGE_SIZE,
            "sort": "start_time:asc",
        }
        with self._http() as client:
            events = self._scoped(client, me, "scheduled_events", params)
            return [(event, self._invitees(client, event)) for event in events]

    def _invitees(self, client: httpx2.Client, event: dict[str, Any]) -> list[dict[str, Any]]:
        uri = str(event.get("uri", ""))
        if not re.fullmatch(re.escape(self._base_url) + r"/scheduled_events/[\w-]+", uri):
            raise _bad_reply()
        path = uri.removeprefix(self._base_url + "/")
        return self._collection(client, f"{path}/invitees", {"count": PAGE_SIZE})


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _location(event: dict[str, Any]) -> str | None:
    place = event.get("location")
    if not isinstance(place, dict):
        return None
    value = place.get("join_url") or place.get("location")
    return str(value)[:1000] if value else None


def _company_answer(invitee: dict[str, Any]) -> str | None:
    for item in invitee.get("questions_and_answers") or []:
        if isinstance(item, dict) and COMPANY_QUESTION.search(str(item.get("question", ""))):
            answer = str(item.get("answer", "")).strip()
            if answer:
                return answer[:300]
    return None


def _answers(invitee: dict[str, Any]) -> list[dict[str, str]]:
    """The booking form answers, `[{question, answer}]`: what the meeting is about."""
    answers: list[dict[str, str]] = []
    for item in invitee.get("questions_and_answers") or []:
        if not isinstance(item, dict):
            continue
        question, answer = _clip(item.get("question"), 300), _clip(item.get("answer"), 2000)
        if question and answer:
            answers.append({"question": question, "answer": answer})
    return answers


def _clip(value: Any, limit: int) -> str | None:
    return str(value).strip()[:limit] or None if value else None


def sync_appointments(
    session: Session,
    client: CalendlyClient,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SyncReport:
    """Reads Calendly and brings the `appointments` table up to date. Idempotent."""
    moment = now()
    fetched = client.events_with_invitees(moment - LOOKBACK, moment + LOOKAHEAD)
    created = updated = cancelled = 0
    for event, invitees in fetched:
        invitee = next((item for item in invitees if item.get("status") == "active"), None)
        event_uri = _clip(event.get("uri"), 300)
        starts, ends = _moment(event.get("start_time")), _moment(event.get("end_time"))
        if event_uri is None or starts is None or ends is None:
            continue
        row = session.scalar(select(Appointment).where(Appointment.calendly_event_uri == event_uri))
        canceled = event.get("status") == "canceled"
        if canceled:
            old = invitee or (invitees[0] if invitees else {})
            if old.get("rescheduled"):
                # The meeting moved: its new event carries it on. The old row is not a cancellation.
                if row is not None:
                    session.delete(row)
                continue
            if row is not None and row.status is AppointmentStatus.SCHEDULED:
                row.status = AppointmentStatus.CANCELLED
                cancelled += 1
            continue
        if invitee is None:
            continue
        memberships = event.get("event_memberships") or [{}]
        host = memberships[0] if isinstance(memberships[0], dict) else {}
        fields = {
            "calendly_invitee_uri": _clip(invitee.get("uri"), 300),
            "title": _clip(event.get("name"), 300) or "Rendez-vous",
            "invitee_name": _clip(invitee.get("name"), 300) or "Invité",
            "invitee_email": _clip(invitee.get("email"), 320),
            "host_name": _clip(host.get("user_name"), 300),
            "host_email": _clip(host.get("user_email"), 320),
            "location": _location(event),
            "booked_at": _moment(invitee.get("created_at")),
            "invitee_answers": _answers(invitee),
        }
        if row is None:
            row = Appointment(
                source=AppointmentSource.CALENDLY,
                calendly_event_uri=event_uri,
                starts_at=starts,
                ends_at=ends,
                status=AppointmentStatus.SCHEDULED,
                reschedule_count=1 if invitee.get("old_invitee") else 0,
                **fields,
            )
            link_prospect(session, row, company_hint=_company_answer(invitee))
            session.add(row)
            created += 1
        elif any(getattr(row, name) != value for name, value in fields.items()):
            for name, value in fields.items():
                setattr(row, name, value)
            updated += 1
    session.flush()
    report = SyncReport(read=len(fetched), created=created, updated=updated, cancelled=cancelled)
    logger.info("calendly.sync %s", report)
    return report


def list_appointments(
    client: CalendlyClient,
    *,
    days_back: int = 0,
    days_ahead: int = 30,
    include_canceled: bool = False,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[dict[str, Any]]:
    """Read-only view of the Calendly meetings starting in `[now - days_back, now + days_ahead]`,
    straight from Calendly (nothing is written, the Agenda is not touched). For the agent / MCP
    and the « Calendly » page: title, start/end, status, host, location and who booked."""
    moment = now()
    fetched = client.events_with_invitees(
        moment - timedelta(days=days_back), moment + timedelta(days=days_ahead)
    )
    items: list[dict[str, Any]] = []
    for event, invitees in fetched:
        canceled = event.get("status") == "canceled"
        if canceled and not include_canceled:
            continue
        memberships = event.get("event_memberships") or [{}]
        host = memberships[0] if isinstance(memberships[0], dict) else {}
        items.append(
            {
                "uri": _clip(event.get("uri"), 300),
                "title": _clip(event.get("name"), 300) or "Rendez-vous",
                "status": "canceled" if canceled else "active",
                "starts_at": _clip(event.get("start_time"), 40),
                "ends_at": _clip(event.get("end_time"), 40),
                "location": _location(event),
                "host_name": _clip(host.get("user_name"), 300),
                "host_email": _clip(host.get("user_email"), 320),
                "invitees": [
                    {
                        "name": _clip(item.get("name"), 300),
                        "email": _clip(item.get("email"), 320),
                        "status": _clip(item.get("status"), 20),
                    }
                    for item in invitees
                    if isinstance(item, dict)
                ],
            }
        )
    return items


def link_prospect(session: Session, row: Appointment, *, company_hint: str | None = None) -> None:
    """Ties a new appointment to the prospect who owns the invitee's address, to the company that
    prospect works for, and to the internal referent (the Calendly host first, else the prospect's
    own referent). Anything not found stays empty: the Agenda shows what Calendly gave."""
    if row.invitee_email:
        prospect = session.scalar(
            select(Prospect)
            .join(Email, Email.prospect_id == Prospect.id)
            .where(Email.address == row.invitee_email.lower(), Email.is_active)
            .limit(1)
        )
        if prospect is not None:
            row.prospect_id = prospect.id
            company = session.get(Company, prospect.company_id) if prospect.company_id else None
            if company is not None:
                row.company_name = company.display_name[:300]
            if row.referent_id is None:
                tracking = session.scalar(
                    select(ContactTracking).where(ContactTracking.prospect_id == prospect.id)
                )
                row.referent_id = tracking.referent_id if tracking is not None else None
    if row.company_name is None:
        row.company_name = company_hint
    assign_host_member(session, row)


def assign_host_member(session: Session, row: Appointment) -> None:
    """The Calendly host is a member of the organisation (same e-mail): the meeting is theirs."""
    if not row.host_email:
        return
    host = session.scalar(select(User).where(User.email == row.host_email.lower(), User.is_active))
    if host is not None:
        row.referent_id = host.id
