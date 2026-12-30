"""Synthetic mailbox only. No OAuth or mail traffic leaves the mock transport."""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLogEntry, ContactSequence, InfomaniakSend, User
from app.models.enums import VerificationStatus
from app.models.organizations import OrganizationRole
from app.services.contact_status import get_contact_status, set_contact_status
from app.services.deletion import check_mail_history
from app.services.errors import BusinessRuleError
from app.services.toolbox.mcp_client import McpMailToolbox
from app.services.toolbox.oauth import ToolboxAuth
from app.services.toolbox.token_store import MemoryTokenStore
from tests.builders import OPERATOR, add_email, add_prospect, add_send, start_sequence
from tests.fake_toolbox import MCP_URL, FakeToolbox

PATH = "/api/contact/sent/infomaniak"
ADDRESS = "jean.test@example.test"
SEARCH = {"action": "search", "address": ADDRESS, "start": "2025-11-01", "end": "2025-11-30"}
AT = datetime(2025, 11, 12, 9, 30, tzinfo=UTC)
HEADER: dict[str, Any] = {
    "uid": 82,
    "folder": "Sent",
    "date": AT.isoformat(),
    "subject": "Rapport fictif",
    "to": [{"email": ADDRESS}],
    "preview": "secret preview",
}


class SyntheticSent(FakeToolbox):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0
        self.message = {**HEADER, "text": "Bonjour\r\nMessage\u0000 de test.\u202e"}
        self.messages = [
            HEADER,
            HEADER,
            {**HEADER, "uid": 83, "folder": "INBOX", "subject": "privé"},
            {**HEADER, "uid": 85, "cc": ["other@example.test"], "subject": "privé"},
            {**HEADER, "uid": 86, "to": ["other@example.test", ADDRESS], "subject": "privé"},
            {**HEADER, "uid": 87, "to": ["other@example.test"], "subject": "privé"},
            {**HEADER, "uid": 88, "date": "invalid", "subject": "privé"},
        ]

    def _tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "infomaniak.mail.search":
            assert args == {
                "folders": ["sent"],
                "groupByThread": False,
                "to": ADDRESS,
                "since": "2025-11-01",
                "before": "2025-12-01",
                "limit": 100,
            }
            return self._ok({"messages": self.messages})
        assert name == "infomaniak.mail.read"
        assert args == {"uid": 82, "folder": "Sent"}
        self.reads += 1
        return self._ok({"message": self.message})


@pytest.fixture
def mailbox(app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> SyntheticSent:
    fake = SyntheticSent()
    auth = ToolboxAuth(
        mcp_url=MCP_URL,
        redirect_uri="http://localhost:5173/settings/connections",
        store=MemoryTokenStore(),
        timeout_seconds=5,
        transport=fake.transport,
    )
    auth.complete(fake.authorize(auth.start(OPERATOR)), OPERATOR)
    toolbox = McpMailToolbox(
        mcp_url=MCP_URL, tokens=auth, timeout_seconds=5, transport=fake.transport
    )
    monkeypatch.setattr(app.state.toolbox, "required_sent_mailbox", lambda: toolbox)
    return fake


def test_search_preview_confirm_idempotent(
    client: TestClient,
    db_session: Session,
    mailbox: SyntheticSent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    person = add_prospect(db_session)
    add_email(db_session, person, ADDRESS, verification_status=VerificationStatus.VERIFIED)
    response = client.post(PATH, json=SEARCH)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert all(value not in response.text for value in ("privé", "secret", "uid", "folder"))
    [summary] = response.json()["items"]
    assert summary["subject"] == "Rapport fictif"
    assert mailbox.reads == 0
    selected = {**SEARCH, "action": "preview", "key": summary["key"]}
    details = client.post(PATH, json=selected).json()
    assert details["body_text"] == "Bonjour\nMessage de test."
    assert get_contact_status(db_session, person.id) == "to_contact"
    confirm = {**selected, "action": "import", "revision": details["revision"]}
    assert client.post(PATH, json=confirm).json()["added"] is True
    assert client.post(PATH, json=confirm).json()["added"] is False
    assert client.post(PATH, json=SEARCH).json()["items"] == []
    journal = client.get("/api/contact/sent?period=month&q=Rapport").json()
    assert journal["periods"] == [{"start": "2025-11-01", "sent": 1, "replies": 0, "errors": 0}]
    [row] = journal["items"]
    assert row["source"] == "infomaniak" and row["body_text"] == details["body_text"]
    assert row["address"] == ADDRESS
    assert get_contact_status(db_session, person.id) == "contacted"
    [listed] = client.get("/api/contact/prospects?category=contacted").json()["items"]
    assert datetime.fromisoformat(listed["last_email_sent_at"]) == AT
    assert not db_session.scalar(select(ContactSequence.id))
    event = db_session.scalars(
        select(AuditLogEntry).where(AuditLogEntry.action == "infomaniak_send.imported")
    ).one()
    assert event.subject_id == person.id and event.changes == {}
    assert "Message de test" not in caplog.text and ADDRESS not in caplog.text
    with pytest.raises(BusinessRuleError, match="Archivez"):
        check_mail_history(db_session, [person.id])
    reset = client.post(
        "/api/database/reset-prospecting", json={"confirmation": "RESET_PROSPECTING_DATA"}
    )
    assert reset.status_code == 409 and reset.json()["detail"]["code"] == "infomaniak_history"
    assert client.get("/api/contact/sent").json()["total"] == 1
    set_contact_status(db_session, OPERATOR, person.id, "to_contact")
    assert get_contact_status(db_session, person.id) == "to_contact"


def test_unique_verified_admin_only(
    client: TestClient, db_session: Session, pilot_user: User, mailbox: SyntheticSent
) -> None:
    person = add_prospect(db_session)
    email = add_email(db_session, person, ADDRESS)
    assert client.post(PATH, json=SEARCH).status_code == 409
    email.verification_status = VerificationStatus.VERIFIED
    admin = db_session.get_one(User, pilot_user.id)
    admin.role = OrganizationRole.MEMBER
    db_session.flush()
    assert client.post(PATH, json=SEARCH).status_code == 403
    admin.role = OrganizationRole.ADMIN
    add_email(db_session, add_prospect(db_session), ADDRESS)
    assert client.post(PATH, json=SEARCH).status_code == 409
    assert not mailbox.calls


def test_recheck_envelope_and_content(
    client: TestClient, db_session: Session, mailbox: SyntheticSent
) -> None:
    person = add_prospect(db_session)
    add_email(db_session, person, ADDRESS, verification_status=VerificationStatus.VERIFIED)
    assert client.post(PATH, json={**SEARCH, "uid": 1}).status_code == 422
    preview = {**SEARCH, "action": "preview", "key": "0" * 64}
    assert client.post(PATH, json=preview).status_code == 409
    assert not mailbox.reads
    preview["key"] = client.post(PATH, json=SEARCH).json()["items"][0]["key"]
    mailbox.message["to"] = ["other@example.test"]
    assert client.post(PATH, json=preview).status_code == 409
    mailbox.message["to"] = [f"Jean Test <{ADDRESS}>"]
    confirm = {
        **preview,
        "action": "import",
        "revision": client.post(PATH, json=preview).json()["revision"],
    }
    mailbox.message["text"] = "Message modifié"
    assert client.post(PATH, json=confirm).status_code == 409
    assert not db_session.scalar(select(InfomaniakSend.id))
    add_send(db_session, start_sequence(db_session, person), 0, AT)
    assert client.post(PATH, json=SEARCH).json()["items"] == []
