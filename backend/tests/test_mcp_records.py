"""Direct record edits: real authorization, audit, atomic batches and safe deletion."""

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AgentTask,
    AuditLogEntry,
    Company,
    ContactMessage,
    Establishment,
    WarehouseDraft,
)
from app.models.enums import AgentMode, ContactabilityStatus
from app.models.mcp import McpCall
from app.models.organizations import Organization, OrganizationRole
from app.services import mcp_tokens
from tests.builders import PILOT_EMAIL, add_company, add_prospect, add_send, start_sequence
from tests.test_agent_capabilities import pilot, whoami
from tests.test_explorer_writes import delete, only_error, save
from tests.test_mcp import call
from tests.test_mcp_tools import body
from tests.test_oauth import REDIRECT, authorize, pkce, register, token

WRITE = "viper_write_records"
PREVIEW = "viper_preview_deletion"
DELETE = "viper_delete_records"
RIGHTS = ["records.read", "records.write", "records.delete"]


def delegate(db: Session) -> str:
    return mcp_tokens.mint(
        db,
        label="Assistant",
        scopes=["*"],
        owner_email=PILOT_EMAIL,
        mode=AgentMode.INTERACTIVE,
        capabilities=RIGHTS,
    )[0]


def test_opt_in_oauth_and_recheck_grants(
    client: TestClient, anonymous_client: TestClient, db_session: Session
) -> None:
    registered = register(anonymous_client)
    verifier, challenge = pkce()
    pending = authorize(anonymous_client, registered["client_id"], challenge)
    path = f"/api/oauth/requests/{pending}"
    assert client.get(path).json()["may_delegate_records"] is True
    consent = client.post(path + "/approve", json={"write_records": True})
    code = parse_qs(urlsplit(consent.json()["redirect"]).query)["code"][0]
    access = token(
        anonymous_client,
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        code_verifier=verifier,
        client_id=registered["client_id"],
    ).json()["access_token"]
    assert "records.write" in whoami(anonymous_client, access)["capabilities"]
    assert "records.delete" not in whoami(anonymous_client, access)["capabilities"]
    assert (
        call(anonymous_client, access, DELETE, {})["structuredContent"]["code"]
        == "capability_denied"
    )
    user = pilot(db_session)
    user.role = OrganizationRole.MEMBER
    db_session.flush()
    assert "records.write" not in whoami(anonymous_client, access)["capabilities"]
    assert (
        call(anonymous_client, access, WRITE, {})["structuredContent"]["code"]
        == "capability_denied"
    )
    pending = authorize(anonymous_client, registered["client_id"], challenge)
    path = f"/api/oauth/requests/{pending}"
    assert client.get(path).json()["may_delegate_records"] is False
    assert client.post(path + "/approve", json={"delete_records": True}).status_code == 403


def test_no_direct_writes_without_an_interactive_delegate(
    client: TestClient, db_session: Session
) -> None:
    for mode, owner in (
        (AgentMode.WORKER, PILOT_EMAIL),
        (AgentMode.SCHEDULED, PILOT_EMAIL),
        (AgentMode.INTERACTIVE, None),
    ):
        key, _ = mcp_tokens.mint(
            db_session,
            label="Agent",
            scopes=["*"],
            owner_email=owner,
            mode=mode,
            capabilities=RIGHTS,
        )
        for name in (WRITE, PREVIEW, DELETE):
            assert call(client, key, name, {})["structuredContent"]["code"] == "capability_denied"


def test_direct_changes_recheck_the_delegate_and_existing_building_scope(
    client: TestClient, db_session: Session
) -> None:
    key = delegate(db_session)
    tenant = Organization(name="Autre organisation")
    db_session.add(tenant)
    company = add_company(db_session)
    site = Establishment(company_id=company.id, city="Rouen", is_primary=True)
    db_session.add(site)
    db_session.flush()
    create = {
        "kind": "warehouse",
        "action": "create",
        "name": "Nord",
        "establishment_id": str(site.id),
    }
    record = body(call(client, key, WRITE, {"items": [create]}))["items"][0]
    target = {key: record[key] for key in ("id", "kind", "version")}
    company.organization_id = tenant.id
    db_session.flush()
    detach = {**target, "action": "update", "establishment_id": None}
    for tool, change in ((WRITE, create), (WRITE, detach), (PREVIEW, target)):
        denied = call(client, key, tool, {"items": [change]})
        assert denied["structuredContent"]["code"] == "not_found"
    pilot(db_session).organization_id = tenant.id
    db_session.flush()
    assert not set(whoami(client, key)["capabilities"]).intersection(RIGHTS[1:])
    assert call(client, key, WRITE, {})["structuredContent"]["code"] == "capability_denied"


def test_bulk_edits_keep_links_and_aliases_and_are_audited(
    client: TestClient, db_session: Session
) -> None:
    key = delegate(db_session)
    company = add_company(db_session, client_approach="Interne")
    site = Establishment(company_id=company.id, city="Rouen", is_primary=True)
    db_session.add(site)
    db_session.flush()
    detail = body(call(client, key, "viper_get_company", {"company_id": str(company.id)}))
    creation = {
        "action": "create",
        "kind": "prospect",
        "company_id": str(company.id),
        "first_name": "Anne",
        "last_name": "Exemple",
        "contact_status": "contacted",
        "emails": [{"address": "anne@example.com"}, {"address": "secondary@example.com"}],
        "phones": [{"number": "0612345678", "type": "mobile"}],
        "provenance": {"legal_basis_or_collection_context": "Test synthétique"},
    }
    items = [
        {
            "action": "update",
            "kind": "company",
            "id": str(company.id),
            "version": detail["version"],
            "naf_code": "52.10B",
        },
        creation,
        {
            "action": "create",
            "kind": "warehouse",
            "name": "Dépôt",
            "establishment_id": str(site.id),
        },
    ]
    saved = body(call(client, key, WRITE, {"items": items}))
    assert saved["count"] == 3
    assert db_session.scalar(select(AgentTask)) is None
    assert db_session.scalar(select(ContactMessage)) is None
    db_session.refresh(company)
    assert company.naf_code == "52.10B" and company.client_approach == "Interne"
    assert company.establishments[0].id == site.id
    row, warehouse = saved["items"][1:]
    person = body(call(client, key, "viper_get_prospect", {"prospect_id": row["id"]}))
    assert person["contact_status"] == "contacted" and len(person["emails"]) == 2
    aliases = person["emails"]
    changes = [
        {
            **row,
            "action": "update",
            "contact_status": "to_contact",
            "emails": [{"id": aliases[0]["id"], "address": "change@example.com"}],
        },
        {**warehouse, "action": "update", "city": "Lyon"},
    ]
    body(call(client, key, WRITE, {"items": changes}))
    person = body(call(client, key, "viper_get_prospect", {"prospect_id": row["id"]}))
    assert [a["address"] for a in person["emails"]] == [
        "change@example.com",
        "secondary@example.com",
    ]
    assert person["phones"][0]["number"] == "+33612345678"
    assert person["contact_status"] == "to_contact"
    assert db_session.scalar(select(ContactMessage)) is None
    event = db_session.scalars(
        select(AuditLogEntry).where(AuditLogEntry.action == "prospect.created")
    ).one()
    assert event.actor_type == "agent" and event.context["on_behalf_of"]["display"] == "Pilote Test"
    deletion = {
        "kind": "channels",
        "id": row["id"],
        "version": person["version"],
        "email_ids": [person["emails"][0]["id"]],
        "phone_ids": [person["phones"][0]["id"]],
    }
    preview = body(call(client, key, PREVIEW, {"items": [deletion]}))
    assert preview["items"][0]["emails"] == ["change@example.com"]
    body(
        call(
            client,
            key,
            DELETE,
            {"items": [deletion], "confirmed": True, "confirmation": preview["confirmation"]},
        )
    )
    person = body(call(client, key, "viper_get_prospect", {"prospect_id": row["id"]}))
    assert not person["phones"]
    assert len(person["emails"]) == 1 and person["emails"][0]["is_primary"]
    assert person["emails"][0]["address"] == "secondary@example.com"
    logs = list(db_session.scalars(select(McpCall.arguments)))
    assert "change@example.com" not in str(logs) and preview["confirmation"] not in str(logs)


def test_refused_batch_rolls_back_no_mission_and_cannot_take_private_fields(
    client: TestClient, db_session: Session
) -> None:
    key = delegate(db_session)
    first = {"action": "create", "kind": "company", "display_name": "Ne pas conserver"}
    second = {"action": "create", "kind": "prospect", "first_name": "Échec"}
    assert call(client, key, WRITE, {"items": [first, second]})["isError"] is True
    assert (
        db_session.scalar(select(Company).where(Company.display_name == first["display_name"]))
        is None
    )
    assert call(client, key, WRITE, {"items": [{**first, "client_approach": "privé"}]})["isError"]
    assert db_session.scalar(select(AgentTask)) is None


def test_delete_confirmation_bound_to_version_connector_and_batch(
    client: TestClient, db_session: Session
) -> None:
    key = delegate(db_session)
    items = [
        {"kind": "company", "action": "create", "display_name": "Exemple"},
        {"kind": "warehouse", "action": "create", "name": "Quai 1"},
    ]
    saved = body(call(client, key, WRITE, {"items": items}))["items"]
    targets = [{k: v for k, v in item.items() if k != "action"} for item in saved]
    preview = body(call(client, key, PREVIEW, {"items": targets}))
    confirm = {"items": targets, "confirmed": True, "confirmation": preview["confirmation"]}
    for bad in ({"confirmed": False}, {"confirmed": "true"}, {"items": targets[:1]}):
        assert call(client, key, DELETE, {**confirm, **bad})["isError"]
    assert call(client, delegate(db_session), DELETE, confirm)["isError"]
    warehouse = targets[1]
    body(call(client, key, WRITE, {"items": [{**warehouse, "action": "update", "city": "Lyon"}]}))
    assert call(client, key, DELETE, confirm)["structuredContent"]["code"] == "conflict"
    assert client.get(f"/api/companies/{targets[0]['id']}").status_code == 200
    warehouse["version"] = client.get(f"/api/warehouses/{warehouse['id']}").json()["version"]
    confirm["confirmation"] = body(call(client, key, PREVIEW, {"items": targets}))["confirmation"]
    assert body(call(client, key, DELETE, confirm))["deleted"] == 2
    assert client.get(f"/api/companies/{targets[0]['id']}").status_code == 404
    assert client.get(f"/api/warehouses/{warehouse['id']}").status_code == 404


def test_delete_guards_apply_to_editor_mcp_and_explorer(
    client: TestClient, db_session: Session
) -> None:
    key = delegate(db_session)
    person = add_prospect(db_session)
    add_send(db_session, start_sequence(db_session, person), 0, datetime.now(UTC))
    path = f"/api/prospects/{person.id}"
    version = client.get(path).json()["version"]
    assert (
        client.delete(path, params={"version": version}).json()["detail"]["code"] == "sent_history"
    )
    item = {"kind": "prospect", "id": str(person.id), "version": version}
    assert (
        call(client, key, PREVIEW, {"items": [item]})["structuredContent"]["code"] == "sent_history"
    )
    assert only_error(save(client, "prospects", deletes=[delete(person)]))["code"] == "rejected"
    blocked = add_prospect(
        db_session,
        contactability_status=ContactabilityStatus.DO_NOT_CONTACT,
        do_not_contact_at=datetime.now(UTC),
    )
    item.update(
        id=str(blocked.id), version=client.get(f"/api/prospects/{blocked.id}").json()["version"]
    )
    assert (
        call(client, key, PREVIEW, {"items": [item]})["structuredContent"]["code"]
        == "do_not_contact"
    )


def test_warehouse_linked_buildings_history_and_stale_delete(
    client: TestClient, db_session: Session
) -> None:
    company = add_company(db_session)
    site = Establishment(company_id=company.id, name="Dépôt", is_primary=True)
    db_session.add(site)
    db_session.flush()
    saved = client.post(
        "/api/warehouses", json={"name": "Site", "establishment_id": str(site.id)}
    ).json()
    path = f"/api/warehouses/{saved['id']}"
    assert (
        client.delete(f"/api/companies/{company.id}").json()["detail"]["code"]
        == "warehouse_attached"
    )
    assert client.delete(path, params={"version": "old"}).status_code == 409
    draft = WarehouseDraft(
        warehouse_id=uuid.UUID(saved["id"]),
        warehouse_name=saved["name"],
        contact_name="Test",
        subject="Test",
        body="Test",
        review_note="Test",
    )
    db_session.add(draft)
    db_session.flush()
    query = {"version": saved["version"]}
    assert client.delete(path, params=query).json()["detail"]["usage"] == {"warehouse_drafts": 1}
    db_session.delete(draft)
    db_session.flush()
    assert client.delete(path, params=query).status_code == 204
    assert client.get(path).status_code == 404
    assert client.get(f"/api/companies/{company.id}").json()["establishments"][0]["id"] == str(
        site.id
    )
    assert db_session.scalar(
        select(AuditLogEntry).where(AuditLogEntry.action == "warehouse.deleted")
    )
