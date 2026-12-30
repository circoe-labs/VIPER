"""A contact decision is not a send. Suivi only includes confirmed outgoing mail."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ContactMessage, ContactSequence, ContactTracking, QualityAlert
from app.models.enums import ContactMessageStatus, QualityAlertType, SendSource
from app.services import quality_alerts
from app.services.contact_status import get_contact_status, set_contact_status
from tests.builders import OPERATOR, add_company, add_prospect, add_send, start_sequence


def test_manual_status_alone_never_creates_a_send(client: TestClient, db_session: Session) -> None:
    person = add_prospect(db_session, add_company(db_session), last_name="Sans campagne")
    path = f"/api/prospects/{person.id}"
    initial = client.get(path).json()
    assert initial["contact_status"] == "to_contact"
    body = {"version": initial["version"], "status": "contacted"}
    result = client.patch(path + "/contact-status", json=body)
    assert result.status_code == 200
    assert result.json()["contact_status"] == "contacted"
    assert client.patch(path + "/contact-status", json=body).status_code == 409
    assert client.get(path).json()["contact_status"] == "contacted"
    summary = client.get("/api/contact/overview").json()
    assert summary["total"] == len(summary["companies"]) == 1
    assert sum(bar["count"] for bar in summary["bars"]) == 0
    assert client.get("/api/contact/prospects?category=contacted").json()["total"] == 1
    assert client.get("/api/contact/prospects?category=to_contact").json()["total"] == 0
    assert client.get("/api/contact/sent").json()["total"] == 0
    assert db_session.scalar(select(func.count()).select_from(ContactSequence)) == 0
    assert db_session.scalar(select(func.count()).select_from(ContactMessage)) == 0
    body = {"version": result.json()["version"], "status": "to_contact"}
    assert (
        client.patch(path + "/contact-status", json=body).json()["contact_status"] == "to_contact"
    )
    assert client.get("/api/contact/prospects?category=to_contact").json()["total"] == 1
    assert client.get("/api/contact/prospects?category=contacted").json()["total"] == 0
    awaiting = client.get("/api/contact/overview?category=to_contact").json()
    assert awaiting["total"] == len(awaiting["companies"]) == 1


def test_reset_does_not_change_history_or_send_drafts(
    client: TestClient, db_session: Session
) -> None:
    person = add_prospect(db_session)
    seq = start_sequence(db_session, person)
    now = datetime.now(UTC)
    add_send(db_session, seq, 0, now - timedelta(days=1))
    assert get_contact_status(db_session, person.id) == "contacted"
    set_contact_status(db_session, OPERATOR, person.id, "to_contact")
    draft = ContactMessage(prospect_id=person.id, sequence_id=seq.id, rank=1)
    db_session.add(draft)
    db_session.flush()
    assert get_contact_status(db_session, person.id) == "to_contact"
    assert client.get("/api/contact/sent").json()["total"] == 1
    assert draft.status == ContactMessageStatus.DRAFT
    add_send(db_session, seq, 2, now + timedelta(minutes=1))
    assert get_contact_status(db_session, person.id) == "contacted"
    assert client.get("/api/contact/sent").json()["total"] == 2


def test_journal_filters_and_calendar_boundaries(client: TestClient, db_session: Session) -> None:
    person = add_prospect(
        db_session,
        add_company(db_session, display_name="Entrepôt Test"),
        exact_job_title="Direction",
    )
    seq = start_sequence(db_session, person)
    # Monday morning Paris, but Sunday in UTC; two sends in different months.
    at = datetime(2026, 8, 30, 22, 30, tzinfo=UTC)
    add_send(db_session, seq, 0, at)
    db_session.add(
        ContactMessage(
            prospect_id=person.id,
            sequence_id=seq.id,
            rank=1,
            status=ContactMessageStatus.SENT,
            sent_at=at + timedelta(days=1),
            sent_source=SendSource.MANUAL,
            subject="Rapport",
            to_recipients=["direction@example.com"],
            body_text="Texte conservé",
        )
    )
    db_session.add(
        ContactTracking(prospect_id=person.id, response_received_at=at + timedelta(hours=5))
    )
    alert = quality_alerts.raise_alert(
        db_session,
        OPERATOR,
        quality_alerts.AlertInput(QualityAlertType.EMAIL_ERROR, prospect_id=person.id),
    )
    assert db_session.get(QualityAlert, alert.id)
    data = client.get("/api/contact/sent?period=week&limit=1").json()
    assert data["total"] == 2
    assert data["periods"] == [{"start": "2026-08-31", "sent": 2, "replies": 1, "errors": 1}]
    row = data["items"][0]
    assert row["address"] == "direction@example.com"
    assert row["job"] == "Direction"
    assert row["body_text"] == "Texte conservé"
    assert row["reply_at"] is None and row["error_at"]
    assert client.get("/api/contact/sent?signal=reply").json()["total"] == 1
    assert client.get("/api/contact/sent?signal=error").json()["total"] == 1
    assert client.get("/api/contact/sent?start=2026-08-31&end=2026-08-31").json()["total"] == 1
    assert client.get("/api/contact/sent?q=entrepot%20rapport").json()["total"] == 1
    assert client.get("/api/contact/sent?start=2026-09-01&end=2026-08-31").status_code == 422
    for period in ("month", "day"):
        assert len(client.get(f"/api/contact/sent?period={period}").json()["periods"]) == 2


def test_inferred_imported_dates_do_not_inflate_statistics(
    client: TestClient, db_session: Session
) -> None:
    person = add_prospect(db_session)
    seq = start_sequence(db_session, person)
    for rank, source in enumerate((SendSource.IMPORT, SendSource.MIGRATION)):
        db_session.add(
            ContactMessage(
                prospect_id=person.id,
                sequence_id=seq.id,
                rank=rank,
                status=ContactMessageStatus.SENT,
                sent_at=datetime.now(UTC) - timedelta(days=7),
                sent_source=source,
            )
        )
    db_session.flush()
    assert get_contact_status(db_session, person.id) == "contacted"
    assert client.get("/api/contact/sent").json()["total"] == 0
    row = client.get("/api/contact/prospects?category=contacted").json()["items"][0]
    assert row["last_email_sent_at"] is None
    set_contact_status(db_session, OPERATOR, person.id, "to_contact")
    assert get_contact_status(db_session, person.id) == "to_contact"


def test_explicit_follow_up_prepares_only_one_container(
    client: TestClient, db_session: Session
) -> None:
    person = add_prospect(db_session)
    set_contact_status(db_session, OPERATOR, person.id, "contacted")
    path = f"/api/contact/{person.id}/prepare"
    assert client.post(path).status_code == 204
    assert client.post(path).status_code == 204
    assert db_session.scalar(select(func.count()).select_from(ContactSequence)) == 1
    assert db_session.scalar(select(func.count()).select_from(ContactMessage)) == 0
    assert get_contact_status(db_session, person.id) == "contacted"
    assert client.get("/api/contact/sent").json()["total"] == 0
