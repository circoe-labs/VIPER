"""VIPER bulk mail: one selection across all pages, explicit validation, no implicit send."""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ContactMessage, ContactSequence, Establishment, Warehouse
from app.models.enums import (
    ContactabilityStatus,
    ContactMessageStatus,
    HoldKind,
    VerificationStatus,
)
from app.models.prospecting_holds import ProspectingHold
from tests.builders import (
    add_cohort,
    add_company,
    add_email,
    add_prospect,
    add_role,
    start_sequence,
)

API = "/api/prospection"
SENDER = "sender@example.com"


def selection(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get(API + "/selection", params={"quantity": 100, **params})
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["recipients"]
    return rows


def payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "drafts": [
            {
                "recipient": row,
                "subject": row["company"],
                "body_text": "Bonjour " + row["first_name"],
            }
            for row in rows
        ],
        "sender": SENDER,
        "scheduled_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "confirmed": True,
    }


def test_group_preview_and_schedule(client: TestClient, db_session: Session) -> None:
    company = add_company(db_session, "Groupe synthétique")
    db_session.add(Establishment(company_id=company.id, city="Rouen", postal_code="76000"))
    role = add_role(db_session)
    for index in range(105):
        p = add_prospect(db_session, company, role_id=role.id, last_name=f"Exemple{index:02}")
        add_email(
            db_session,
            p,
            f"contact@exemple{index % 103}.example",
            is_primary=True,
            verification_status=VerificationStatus.VERIFIED,
        )
        if index == 2:
            start_sequence(db_session, p, add_cohort(db_session, "S0"))
    assert not selection(client, region="Bretagne")
    rows = selection(client, region="Normandie", role=str(role.id), contact_status="to_contact")
    assert len(rows) == len({row["email"] for row in rows}) == 100
    assert rows == selection(client, quantity=100)
    assert rows[:50] == selection(client, quantity=50)
    assert rows[:2] == selection(client, quantity=2)
    assert db_session.scalar(select(ContactMessage)) is None
    body = payload(rows)
    url = API + "/schedule"
    assert client.post(url, json={**body, "confirmed": False}).status_code == 422
    invalid_sender = {**payload(rows[:1]), "sender": "broken"}
    assert client.post(url, json=invalid_sender).status_code == 422
    assert (
        db_session.scalar(
            select(ContactSequence).where(ContactSequence.prospect_id == rows[0]["id"])
        )
        is None
    )
    assert client.post(url, json=payload([rows[0], rows[0]])).status_code == 422
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    assert result.json() == {"scheduled": 100}
    assert client.post(url, json=body).status_code == 409
    # The same two addresses on *other* prospects cannot be scheduled a second time either.
    assert not {p["email"] for p in rows[:2]} & {p["email"] for p in selection(client)}
    mails = db_session.scalars(select(ContactMessage)).all()
    assert len(mails) == 100
    assert {m.to_recipients[0] for m in mails} == {row["email"] for row in rows}
    assert all(m.status == ContactMessageStatus.SCHEDULED and not m.sent_at for m in mails)
    assert all(m.validated_at and m.body_text == "Bonjour Jean" for m in mails)
    assert not selection(client, contact_status="contacted")


def test_stale_preview_never_replaces_any_recipient(
    client: TestClient, db_session: Session
) -> None:
    company = add_company(db_session, "Échantillon")
    role = add_role(db_session)
    for i in range(2):
        p = add_prospect(db_session, company, role_id=role.id)
        email = add_email(
            db_session,
            p,
            f"contact@exemple{i}.example",
            is_primary=True,
            verification_status=VerificationStatus.VERIFIED,
        )
    rows = selection(client)
    assert len(rows) == 2
    email.verification_status = VerificationStatus.INVALID
    db_session.flush()
    assert len(selection(client)) == 1
    response = client.post(API + "/schedule", json=payload(rows))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "selection_changed"
    assert db_session.scalar(select(ContactMessage)) is None
    assert db_session.scalar(select(ContactSequence)) is None


def test_archive_and_opposition_are_excluded_even_when_shown(
    client: TestClient, db_session: Session
) -> None:
    company = add_company(db_session, "Groupe synthétique")
    role = add_role(db_session)
    people = [add_prospect(db_session, company, role_id=role.id) for _ in range(3)]
    for i, person in enumerate(people):
        add_email(
            db_session,
            person,
            f"contact@exemple{i}.example",
            is_primary=True,
            verification_status=VerificationStatus.VERIFIED,
        )
    before = selection(client)
    assert len(before) == 3
    people[0].contactability_status = ContactabilityStatus.DO_NOT_CONTACT
    people[0].do_not_contact_at = datetime.now(UTC)
    db_session.add(
        ProspectingHold(prospect_id=people[1].id, kind=HoldKind.ARCHIVE, placed_by_display="Test")
    )
    db_session.flush()
    after = selection(client, include_ignored=True, include_archived=True)
    assert [row["id"] for row in after] == [str(people[2].id)]
    assert client.post(API + "/schedule", json=payload(before)).status_code == 409
    assert db_session.scalar(select(ContactMessage)) is None


def test_same_site_for_all_zones(client: TestClient, db_session: Session) -> None:
    company = add_company(db_session, "Groupe multisite")
    add_prospect(db_session, company, exact_job_title="Direction générale")
    assert (
        client.get(
            API + "/prospects", params={"job_title": ["Direction generale", "Achats"]}
        ).json()["total"]
        == 1
    )
    assert client.get(API + "/prospects", params={"job_title": "Achats"}).json()["total"] == 0
    db_session.add_all(
        [
            Establishment(company_id=company.id, city="Évreux", postal_code="27000"),
            Establishment(company_id=company.id, city="Lille", postal_code="59000"),
            Warehouse(name="Site", contacts=[], city="Évreux", postal_code="27000"),
        ]
    )
    db_session.flush()
    for path in [API + "/prospects", "/api/companies", "/api/warehouses"]:
        params = {"region": ["Normandie", "Bretagne"], "city": "evreux", "postal_code": "27000"}
        assert client.get(path, params=params).json()["total"] == 1
        assert client.get(path, params={**params, "city": "Lille"}).json()["total"] == 0
    options = client.get(API + "/filter-options").json()
    assert "Évreux" in options["company_cities"]
    assert options["warehouse_postal_codes"] == ["27000"]


def test_naf_is_editable_without_overwriting_categories(client: TestClient) -> None:
    created = client.post("/api/companies", json={"display_name": "Exemple", "naf_code": "5229b"})
    assert created.status_code == 201
    assert created.json()["naf_code"] == "52.29B"
    assert not created.json()["activity_categories"]
    bad = client.post("/api/companies", json={"display_name": "Exemple", "naf_code": "BAD"})
    assert bad.status_code == 422
