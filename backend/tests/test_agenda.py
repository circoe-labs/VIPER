"""Agenda (Calendly sync, follow-up, reminders) through the API, with a fake Calendly."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.business_time import business_day
from app.models import Appointment, ContactMessage
from app.models.enums import ContactMessageStatus, SendSource
from app.services.calendly import CalendlyClient
from app.services.calendly_worker import CalendlyWorker
from tests.builders import add_email, add_prospect, referent_user
from tests.test_contact_messages_api import ok
from tests.test_runtime_settings import URL as INTEGRATIONS_URL
from tests.test_runtime_settings import put

API = "https://api.calendly.com"
TOKEN = "cal-token-0123456789"
BOOKING = f"{INTEGRATIONS_URL}/calendly/availability"


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


class FakeCalendly:
    """Just enough of Calendly's v2 API: the token owner, a list of events, their invitees."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.invitees: dict[str, list[dict[str, Any]]] = {}
        self.status = 200
        self.seen_tokens: list[str] = []
        self.calls: list[httpx2.Request] = []
        self.event_types: list[dict[str, Any]] = []
        self.slots: list[dict[str, Any]] = []
        self.member = False

    def add(
        self,
        key: str,
        start: datetime,
        *,
        email: str,
        name: str = "Jean Test",
        host_email: str = "hote@circoe.test",
        canceled: bool = False,
        rescheduled: bool = False,
        old_invitee: bool = False,
        answers: list[dict[str, str]] | None = None,
    ) -> None:
        uri = f"{API}/scheduled_events/{key}"
        self.events.append(
            {
                "uri": uri,
                "name": "Échange IA 30 min",
                "status": "canceled" if canceled else "active",
                "start_time": iso(start),
                "end_time": iso(start + timedelta(minutes=30)),
                "location": {"type": "google_conference", "join_url": "https://meet.test/abc"},
                "event_memberships": [
                    {
                        "user": f"{API}/users/U1",
                        "user_name": "Hôte Circoe",
                        "user_email": host_email,
                    }
                ],
            }
        )
        self.invitees[uri] = [
            {
                "uri": f"{uri}/invitees/I1",
                "name": name,
                "email": email,
                "status": "canceled" if canceled else "active",
                "rescheduled": rescheduled,
                "old_invitee": f"{uri}/invitees/OLD" if old_invitee else None,
                "created_at": iso(start - timedelta(days=2)),
                "questions_and_answers": answers or [],
            }
        ]

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.calendly.com"
        assert request.method == "GET"
        self.calls.append(request)
        self.seen_tokens.append(request.headers["authorization"])
        if self.status != 200:
            return httpx2.Response(self.status, json={"title": "Nope"})
        path = request.url.path
        if path == "/users/me":
            return httpx2.Response(
                200,
                json={
                    "resource": {
                        "uri": f"{API}/users/U1",
                        "name": "Hôte Circoe",
                        "email": "hote@circoe.test",
                        "current_organization": f"{API}/organizations/O1",
                    }
                },
            )
        if self.member and (
            "organization" in request.url.params or "include_unavailable" in request.url.params
        ):
            return httpx2.Response(403, json={})
        if path == "/event_types":
            return httpx2.Response(200, json={"collection": self.event_types})
        if path == "/event_type_available_times":
            return httpx2.Response(200, json={"collection": self.slots})
        if path == "/scheduled_events":
            return httpx2.Response(200, json={"collection": self.events, "pagination": {}})
        if path.endswith("/invitees"):
            event_uri = f"{API}{path.removesuffix('/invitees')}"
            return httpx2.Response(200, json={"collection": self.invitees[event_uri]})
        return httpx2.Response(404, json={})


@pytest.fixture
def calendly(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FakeCalendly:
    fake = FakeCalendly()
    app.state.calendly_transport = httpx2.MockTransport(fake.handler)
    # No background thread in these tests: the sync is driven through the API.
    monkeypatch.setattr(app.state.integrations, "_sync_calendly", lambda: None)
    return fake


@pytest.fixture
def configured(client: TestClient, calendly: FakeCalendly) -> FakeCalendly:
    ok(put(client, calendly_api_token=TOKEN))
    return calendly


def tomorrow_at(hour: int) -> datetime:
    day = business_day(datetime.now(UTC)) + timedelta(days=1)
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


def window(client: TestClient) -> list[dict[str, Any]]:
    today = business_day(datetime.now(UTC))
    reply = client.get(
        "/api/agenda/appointments",
        params={"start": today.isoformat(), "end": (today + timedelta(days=7)).isoformat()},
    )
    items = ok(reply)["items"]
    assert isinstance(items, list)
    return items


def test_sync_without_a_token_says_so(client: TestClient, calendly: FakeCalendly) -> None:
    assert ok(client.post("/api/agenda/sync")) == {
        "ok": False,
        "code": "calendly_not_configured",
        "read": None,
        "created": 0,
        "updated": 0,
        "cancelled": 0,
    }


def test_booking_week_checks_only_authorized_event_types(
    client: TestClient,
    configured: FakeCalendly,
) -> None:
    page = "https://calendly.com/test/future"
    event_type = {
        "uri": f"{API}/event_types/new",
        "active": True,
        "name": "Test",
        "scheduling_url": page,
    }
    configured.event_types = [
        {**event_type, "scheduling_url": "https://calendly.com.example.com/test/future"},
        {**event_type, "scheduling_url": "https://calendly.com/test/old", "active": False},
        {**event_type, "uri": "https://external.test/type", "scheduling_url": page + "2"},
        event_type,
    ]
    day = business_day(datetime.now(UTC)) + timedelta(days=14)
    body = {"start": day.isoformat()}
    for link, status in (
        ("", "missing"),
        ("https://calendly.com@example.com/test/future", "invalid"),
        ("https://calendly.com/test/unknown", "unmatched"),
        ("https://calendly.com/test/old", "inactive"),
    ):
        reply = client.post(BOOKING, json={**body, "link": link})
        assert TOKEN not in reply.text
        report = ok(reply)["report"]
        assert report["status"] == status
        assert report["choices"] == [{"name": "Test", "url": page}]
    assert not any(c.url.path == "/event_type_available_times" for c in configured.calls)
    starts = datetime(day.year, day.month, day.day, 10, tzinfo=UTC)
    configured.slots = [
        {
            "status": "unavailable",
            "start_time": iso(starts),
            "unavailability_reasons": [
                {"code": "CALENDAR"},
                {"code": "DAYMAX"},
                {"code": "RANGE"},
                {"code": "UNKNOWN"},
            ],
        }
    ]
    body["link"] = page + "/?month=2026-11"
    empty = ok(client.post(BOOKING, json=body))["report"]
    assert empty["status"] == "empty" and empty["count"] == 0
    assert empty["unavailable"] == 1 and empty["reasons"] == ["CALENDAR", "DAYMAX", "RANGE"]
    assert configured.calls[-1].url.params["include_unavailable"] == "true"
    configured.member = True
    first = starts + timedelta(hours=1)
    configured.slots = [
        {"start_time": iso(first + timedelta(hours=1)), "status": "available"},
        {"start_time": iso(first), "status": "available"},
    ]
    available = ok(client.post(BOOKING, json=body))["report"]
    assert available["status"] == "available" and available["count"] == 2
    assert datetime.fromisoformat(available["first"]) == first
    assert configured.calls[-3].url.params["user"] == f"{API}/users/U1"
    params = configured.calls[-1].url.params
    assert params["event_type"] == event_type["uri"] and "include_unavailable" not in params
    assert business_day(datetime.fromisoformat(params["start_time"])) == day
    assert business_day(datetime.fromisoformat(params["end_time"])) == day + timedelta(days=7)
    assert (
        ok(put(client, contact_booking_url=page))["fields"]["contact_booking_url"]["value"] == page
    )
    assert not window(client)


def test_booking_check_failures_are_distinct_from_no_slots(
    client: TestClient,
    calendly: FakeCalendly,
    app: FastAPI,
) -> None:
    body = {"start": tomorrow_at(10).date().isoformat(), "link": "https://calendly.com/test/new"}
    assert ok(client.post(BOOKING, json=body))["code"] == "calendly_not_configured"
    ok(put(client, calendly_api_token=TOKEN))
    bad = ok(client.post(BOOKING, json={**body, "start": date.min.isoformat()}))
    assert bad["code"] == "calendly_invalid_date" and not calendly.calls
    calendly.status = 429
    assert ok(client.post(BOOKING, json=body)) == {"code": "calendly_rate_limited", "report": None}

    def timeout(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout(TOKEN)

    app.state.calendly_transport = httpx2.MockTransport(timeout)
    failure = client.post(BOOKING, json=body)
    assert TOKEN not in failure.text and ok(failure)["code"] == "calendly_unreachable"
    assert ok(client.post("/api/agenda/sync"))["code"] == "calendly_unreachable"


def test_booking_in_2027_syncs_once_and_is_visible_in_the_agenda(
    client: TestClient,
    configured: FakeCalendly,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ok(client.post("/api/agenda/sync"))["read"] == 0
    start = datetime(2027, 1, 15, 11, tzinfo=UTC)
    configured.add("JAN", start, email="client@test.test")
    configured.member = True
    # Freeze the sync window independently of when this regression test runs.
    from app.api.routes import agenda
    from app.services.calendly import sync_appointments

    def sync(session: Session, client: CalendlyClient) -> Any:
        return sync_appointments(session, client, now=lambda: start - timedelta(days=31))

    monkeypatch.setattr(agenda, "sync_appointments", sync)
    report = ok(client.post("/api/agenda/sync"))
    assert (report["read"], report["created"]) == (1, 1)
    again = ok(client.post("/api/agenda/sync"))
    assert (again["read"], again["created"], again["updated"]) == (1, 0, 0)
    page = ok(client.get("/api/agenda/appointments?start=2027-01-01&end=2027-01-31"))
    assert len(page["items"]) == 1
    assert datetime.fromisoformat(page["items"][0]["starts_at"]) == start
    assert page["automatic_sync"]["code"] == "calendly_worker_inactive"


def test_agenda_shows_the_latest_worker_pass(
    client: TestClient,
    configured: FakeCalendly,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = CalendlyWorker(
        TOKEN, app.state.session_factory, 60, transport=app.state.calendly_transport
    )
    monkeypatch.setattr(app.state, "calendly_worker", worker)
    query = "/api/agenda/appointments?start=2027-01-01&end=2027-01-31"
    assert ok(client.get(query))["automatic_sync"]["code"] == "calendly_pending"
    worker.run_once()
    result = ok(client.get(query))
    assert result["last_sync_at"] and result["automatic_sync"]["read"] == 0
    configured.status = 401
    worker.run_once()
    failure = ok(client.get(query))["automatic_sync"]
    assert failure["code"] == "calendly_unauthorized" and failure["read"] is None


def test_the_token_is_write_only_and_can_be_tested(
    client: TestClient, calendly: FakeCalendly
) -> None:
    assert (
        ok(client.post(f"{INTEGRATIONS_URL}/calendly/check"))["code"] == "calendly_not_configured"
    )
    saved = ok(put(client, calendly_api_token=TOKEN))
    assert TOKEN not in str(saved)
    assert saved["calendly_api_token"]["set"] is True
    assert saved["calendly_api_token"]["last4"] == TOKEN[-4:]

    checked = ok(client.post(f"{INTEGRATIONS_URL}/calendly/check"))
    assert checked["ok"] is True
    assert checked["account"] == "Hôte Circoe · hote@circoe.test"
    assert calendly.seen_tokens[-1] == f"Bearer {TOKEN}"

    calendly.status = 401
    assert ok(client.post(f"{INTEGRATIONS_URL}/calendly/check"))["code"] == "calendly_unauthorized"
    assert ok(client.post("/api/agenda/sync"))["code"] == "calendly_unauthorized"


def test_sync_brings_the_meeting_with_its_prospect_company_and_referent(
    client: TestClient, configured: FakeCalendly, db_session: Session
) -> None:
    from tests.builders import add_company

    company = add_company(db_session, display_name="Carrières du Havre")
    prospect = add_prospect(db_session, company, first_name="Jeanne", last_name="Marin")
    add_email(db_session, prospect, "jeanne@carrieres.test")
    referent = referent_user("Hugo", "Hôte", email="hote@circoe.test")
    db_session.add(referent)
    db_session.commit()
    configured.add("E1", tomorrow_at(9), email="Jeanne@Carrieres.test", name="Jeanne Marin")

    report = ok(client.post("/api/agenda/sync"))
    assert (report["ok"], report["created"], report["updated"]) == (True, 1, 0)

    [item] = window(client)
    assert item["invitee_name"] == "Jeanne Marin"
    assert item["company_name"] == "Carrières du Havre"
    assert item["prospect"] == {"id": str(prospect.id), "name": "Jeanne Marin"}
    assert item["referent"]["label"] == "Hugo Hôte"
    assert item["host_name"] == "Hôte Circoe"
    assert item["location"] == "https://meet.test/abc"
    assert item["status"] == "scheduled"

    # Idempotent.
    again = ok(client.post("/api/agenda/sync"))
    assert (again["created"], again["updated"], again["cancelled"]) == (0, 0, 0)
    assert len(window(client)) == 1


def test_an_unknown_invitee_keeps_what_calendly_gave(
    client: TestClient, configured: FakeCalendly
) -> None:
    configured.add(
        "E2",
        tomorrow_at(10),
        email="inconnu@ailleurs.test",
        answers=[{"question": "Votre entreprise", "answer": "Port de Rouen"}],
    )
    ok(client.post("/api/agenda/sync"))
    [item] = window(client)
    assert (item["prospect"], item["referent"]) == (None, None)
    assert item["company_name"] == "Port de Rouen"


def test_sync_keeps_when_and_why_the_meeting_was_booked(
    client: TestClient, configured: FakeCalendly
) -> None:
    start = tomorrow_at(10)
    configured.add(
        "E4",
        start,
        email="inconnu@ailleurs.test",
        answers=[{"question": "Quel est le sujet ?", "answer": "Audit de nos flux d'entrepôt"}],
    )
    ok(client.post("/api/agenda/sync"))

    [item] = window(client)

    assert datetime.fromisoformat(item["booked_at"]) == start - timedelta(days=2)
    assert item["answers"] == [
        {"question": "Quel est le sujet ?", "answer": "Audit de nos flux d'entrepôt"}
    ]


def test_follow_up_is_never_overwritten_by_the_next_sync(
    client: TestClient, configured: FakeCalendly
) -> None:
    configured.add("E3", tomorrow_at(11), email="x@y.test")
    ok(client.post("/api/agenda/sync"))
    [item] = window(client)
    url = f"/api/agenda/appointments/{item['id']}"

    done = ok(client.patch(url, json={"status": "no_show", "notes": "Pas venu"}))
    assert (done["status"], done["notes"]) == ("no_show", "Pas venu")

    moved = ok(client.patch(url, json={"starts_at": iso(tomorrow_at(15))}))
    assert moved["status"] == "scheduled"
    assert moved["reschedule_count"] == 1
    assert moved["starts_at"].startswith(iso(tomorrow_at(15))[:13])
    # The length is kept: 30 minutes.
    start = datetime.fromisoformat(moved["starts_at"])
    assert datetime.fromisoformat(moved["ends_at"]) - start == timedelta(minutes=30)

    ok(client.post("/api/agenda/sync"))
    [after] = window(client)
    assert after["notes"] == "Pas venu"
    assert after["reschedule_count"] == 1
    assert datetime.fromisoformat(after["starts_at"]) == start


def test_a_cancellation_is_followed_but_a_reschedule_is_not_a_cancellation(
    client: TestClient, configured: FakeCalendly
) -> None:
    configured.add("OLD", tomorrow_at(9), email="a@b.test")
    configured.add("CANCELLED", tomorrow_at(10), email="c@d.test")
    ok(client.post("/api/agenda/sync"))
    assert len(window(client)) == 2

    configured.events.clear()
    configured.invitees.clear()
    # The first meeting moved: Calendly cancels it (`rescheduled`) and creates a new event.
    configured.add("OLD", tomorrow_at(9), email="a@b.test", canceled=True, rescheduled=True)
    configured.add("NEW", tomorrow_at(14), email="a@b.test", old_invitee=True)
    configured.add("CANCELLED", tomorrow_at(10), email="c@d.test", canceled=True)
    report = ok(client.post("/api/agenda/sync"))
    assert (report["created"], report["cancelled"]) == (1, 1)

    by_time = {item["starts_at"][11:13]: item for item in window(client)}
    assert len(by_time) == 2
    moved = next(item for item in by_time.values() if item["status"] == "scheduled")
    assert moved["reschedule_count"] == 1
    assert [i["status"] for i in by_time.values() if i is not moved] == ["cancelled"]


def test_reminders_list_today_and_tomorrow_with_the_last_sent_mail(
    client: TestClient, db_session: Session
) -> None:
    from tests.builders import start_sequence

    prospect = add_prospect(db_session, first_name="Jeanne", last_name="Marin")
    sequence = start_sequence(db_session, prospect)
    sent_at = datetime.now(UTC) - timedelta(days=3)
    db_session.add(
        ContactMessage(
            prospect_id=prospect.id,
            sequence_id=sequence.id,
            rank=1,
            status=ContactMessageStatus.SENT,
            sent_at=sent_at,
            sent_source=SendSource.MANUAL,
            subject="Votre entité : un échange",
            body_text="Bonjour Jeanne, un échange de 30 minutes ?",
        )
    )
    db_session.commit()

    tomorrow = client.post(
        "/api/agenda/appointments",
        json={
            "invitee_name": "Jeanne Marin",
            "starts_at": iso(tomorrow_at(9)),
            "prospect_id": str(prospect.id),
        },
    )
    assert tomorrow.status_code == 201
    far = datetime.now(UTC) + timedelta(days=5)
    client.post(
        "/api/agenda/appointments", json={"invitee_name": "Plus tard", "starts_at": iso(far)}
    )

    reminders = ok(client.get("/api/agenda/reminders"))
    assert reminders["today"] == []
    [reminder] = reminders["tomorrow"]
    assert reminder["invitee_name"] == "Jeanne Marin"
    assert reminder["last_mail"]["step_label"] == "R1"
    assert reminder["last_mail"]["subject"] == "Votre entité : un échange"

    # A meeting that was cancelled is no reminder.
    client.patch(f"/api/agenda/appointments/{reminder['id']}", json={"status": "cancelled"})
    assert ok(client.get("/api/agenda/reminders"))["tomorrow"] == []


def test_manual_meetings_are_validated(client: TestClient, db_session: Session) -> None:
    start = iso(tomorrow_at(9))
    blank = client.post("/api/agenda/appointments", json={"invitee_name": " ", "starts_at": start})
    assert blank.status_code == 422
    backwards = client.post(
        "/api/agenda/appointments",
        json={"invitee_name": "A", "starts_at": start, "ends_at": iso(tomorrow_at(8))},
    )
    assert backwards.status_code == 422
    missing = client.patch(f"/api/agenda/appointments/{uuid.uuid4()}", json={"status": "completed"})
    assert missing.status_code == 404
    too_wide = client.get(
        "/api/agenda/appointments", params={"start": "2026-01-01", "end": "2026-12-31"}
    )
    assert too_wide.status_code == 422
    assert db_session.query(Appointment).count() == 0
