"""One operator journey across Prospection, the dispatch worker and Contact/Suivi."""

from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ContactMessage
from app.models.enums import VerificationStatus
from tests.builders import add_company, add_email, add_prospect, add_role
from tests.fake_toolbox import FakeToolbox
from tests.test_contact_dispatch import Clock, dispatcher, toolbox_of
from tests.test_prospection_batch import API, payload, selection


def test_scheduled_group_becomes_contacted_only_on_delivery(
    connected: TestClient, toolbox_app: FastAPI, fake: FakeToolbox, db_session: Session
) -> None:
    company = add_company(db_session, "Transport synthétique")
    role = add_role(db_session)
    for index in range(2):
        person = add_prospect(db_session, company, role_id=role.id)
        add_email(
            db_session,
            person,
            f"contact@exemple{index}.example",
            is_primary=True,
            verification_status=VerificationStatus.VERIFIED,
        )

    rows = selection(connected, contact_status="to_contact")
    assert len(rows) == 2
    body = payload(rows)
    response = connected.post(API + "/schedule", json=body)
    assert response.status_code == 200, response.text
    due = datetime.fromisoformat(body["scheduled_at"])
    clock = Clock(due - timedelta(seconds=1))
    worker = dispatcher(toolbox_app, clock)
    toolbox = toolbox_of(toolbox_app)

    def contacts(status: str) -> int:
        return int(connected.get(f"/api/contact/prospects?category={status}").json()["total"])

    assert worker.run_pass(toolbox).sent == 0
    assert contacts("to_contact") == 2
    assert contacts("contacted") == 0
    assert connected.get("/api/contact/sent").json()["total"] == 0
    assert fake.sent == []

    clock.at = due + timedelta(seconds=30)
    assert worker.run_pass(toolbox).sent == 2
    assert contacts("contacted") == 2
    assert contacts("to_contact") == 0
    history = connected.get("/api/contact/sent").json()
    assert history["total"] == 2
    assert {mail["address"] for mail in history["items"]} == {row["email"] for row in rows}
    for mail in history["items"]:
        assert mail["source"] == "worker"
        assert mail["subject"] == company.display_name
        assert mail["body_text"] == "Bonjour Jean"
        assert datetime.fromisoformat(mail["sent_at"]) == clock.at

    # Later passes neither resend the group nor schedule a follow-up.
    clock.at += timedelta(weeks=4)
    assert worker.run_pass(toolbox).sent == 0
    assert len(fake.sent) == 2
    assert len(db_session.scalars(select(ContactMessage)).all()) == 2
