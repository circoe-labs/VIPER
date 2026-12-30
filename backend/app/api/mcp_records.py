"""Direct edits by a delegated assistant. One MCP savepoint per batch, no mission.

The assistant only supplies fields it wants to change. Rebuild the editor payloads from
the locked rows so omissions never remove aliases, branches or private commercial data.
"""

import logging
import uuid
from dataclasses import asdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.mcp_missions import WRITE_ANNOTATIONS, inline_schema
from app.api.routes.companies import CompanyIn, company_input
from app.api.routes.prospects import ProspectIn, ProvenanceIn, prospect_form
from app.core.actor import ActorContext
from app.core.config import Settings
from app.models import Company, Establishment, Phone, Prospect
from app.models.enums import (
    ActivityStatus,
    Civility,
    CompanyKind,
    PhoneType,
    ProspectSourceType,
    VerificationStatus,
)
from app.models.organizations import CIRCOE_ORGANIZATION_ID
from app.models.warehouses import Warehouse, WarehousePerson
from app.services import companies, mcp_reads, prospect_editor, warehouses
from app.services.contact_status import ContactStatus
from app.services.errors import ConflictError, InvalidFieldError, NotFoundError

logger = logging.getLogger(__name__)
MAX_BATCH = 100


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Change(Strict):
    action: Literal["create", "update"]
    id: uuid.UUID | None = None
    version: str | None = Field(default=None, min_length=1, max_length=64)


class Alias(Strict):
    id: uuid.UUID | None = None
    is_primary: bool = False
    is_active: bool = True
    source_reference: str | None = None


class EmailChange(Alias):
    address: str


class PhoneChange(Alias):
    number: str
    type: PhoneType = PhoneType.OTHER


class ProspectChange(Change):
    kind: Literal["prospect"]
    first_name: str | None = None
    last_name: str | None = None
    civility: Civility | None = None
    company_id: uuid.UUID | None = None
    role_id: uuid.UUID | None = None
    exact_job_title: str | None = None
    activity_status: ActivityStatus = ActivityStatus.UNKNOWN
    emails: list[EmailChange] = Field(default_factory=list, max_length=50)
    phones: list[PhoneChange] = Field(default_factory=list, max_length=50)
    provenance: ProvenanceIn | None = None
    contact_status: ContactStatus | None = None


class CompanyChange(Change):
    kind: Literal["company"]
    display_name: str | None = None
    legal_name: str | None = None
    siren: str | None = None
    website_url: str | None = None
    email_domain: str | None = None
    naf_code: str | None = None
    size_label: str | None = None
    company_kind: CompanyKind | None = None
    commercial_segment_id: uuid.UUID | None = None
    activity_category_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class WarehouseChange(Change):
    kind: Literal["warehouse"]
    name: str | None = None
    prospecting_category: Literal["sme", "other"] | None = None
    owner_name: str | None = None
    owner_role: str | None = None
    owner_email: str | None = None
    owner_linkedin: str | None = None
    address: str | None = None
    postal_code: str | None = None
    city: str | None = None
    siret: str | None = None
    establishment_id: uuid.UUID | None = None
    notes: str | None = None


class Writes(Strict):
    items: list[ProspectChange | CompanyChange | WarehouseChange] = Field(
        min_length=1, max_length=MAX_BATCH
    )


TOOL = {
    "name": "viper_write_records",
    "description": (
        "Directly create or update 1-100 prospect, company or warehouse records atomically. "
        "Needs records.write. No mission, no message sent. Specify action and kind per item. "
        "For create omit id and version. Supply display_name for a company, name for a warehouse, "
        "company_id, first or last name and provenance.legal_basis_or_collection_context "
        "for a prospect. For update supply id and version from viper_get_* and only changed "
        "fields. For emails and phones pass the value with its id to edit or without id to add; "
        "omitted aliases stay. New phone type defaults to other. contact_status is to_contact "
        "or contacted; to reset choose to_contact. Never removes an opposition. "
        "To delete records or aliases use viper_preview_deletion first."
    ),
    "inputSchema": inline_schema(Writes.model_json_schema(), patch=True),
    "annotations": WRITE_ANNOTATIONS,
}


def invalid(error: ValidationError) -> InvalidFieldError:
    first = error.errors(include_input=False)[0]
    field = ".".join(str(part) for part in first["loc"])
    return InvalidFieldError(field, first["msg"], "invalid")


def check_version(version: str | None, expected: str) -> None:
    if version != expected:
        raise ConflictError("La fiche a changé. Relisez-la avant de réessayer.")


def lock[T: (Prospect, Company)](session: Session, model: type[T], row_id: uuid.UUID) -> T:
    row = session.get(model, row_id, with_for_update=True, populate_existing=True)
    # VIPER's current deployment admits only the owning organisation. Do not extend
    # access to a record of another organisation if one already exists.
    if row is None or row.organization_id != CIRCOE_ORGANIZATION_ID:
        raise NotFoundError("Fiche introuvable.")
    if isinstance(row, Prospect) and row.company_id:
        lock(session, Company, row.company_id)
    return row


def aliases(
    person: Prospect | None,
    changes: list[EmailChange] | list[PhoneChange],
    *,
    email: bool,
    employer_changed: bool,
    removed: set[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    """Patch the retained aliases by id. Leave verification to the editor's human action."""
    existing: dict[uuid.UUID, dict[str, Any]] = {}
    new: list[dict[str, Any]] = []
    field = "address" if email else "number"
    primary = any(change.is_primary for change in changes)
    if person:
        for alias in person.emails if email else person.phones:
            if removed and alias.id in removed:
                continue
            existing[alias.id] = {
                "id": alias.id,
                field: getattr(alias, field),
                "is_active": alias.is_active,
                "is_primary": alias.is_primary and not primary,
                "source_reference": alias.source_reference,
                "verification_status": (
                    VerificationStatus.UNVERIFIED
                    if employer_changed and alias.verification_status == VerificationStatus.VERIFIED
                    else alias.verification_status
                ),
            }
            if isinstance(alias, Phone):
                existing[alias.id]["type"] = alias.type
    seen: set[uuid.UUID] = set()
    for change in changes:
        if change.id is None:
            new.append(change.model_dump())
            continue
        if change.id not in existing or change.id in seen:
            raise InvalidFieldError(field, "Unknown or repeated alias id.")
        seen.add(change.id)
        item = existing[change.id]
        patch = change.model_dump(exclude_unset=True)
        if item[field] != patch[field]:
            item["verification_status"] = VerificationStatus.UNVERIFIED
        item.update(patch)
        if not item["is_active"]:
            item["is_primary"] = False
    return [*existing.values(), *new]


def _prospect(
    session: Session,
    actor: ActorContext,
    clock: prospect_editor.EditorClock,
    item: ProspectChange,
    values: dict[str, Any],
) -> dict[str, Any]:
    person = lock(session, Prospect, item.id) if item.id else None
    if person is not None:
        check_version(item.version, prospect_editor.aggregate_version(session, person.id))
        if item.provenance is not None:
            raise InvalidFieldError("provenance", "Provenance is set at creation only.")
    if item.company_id is not None:
        lock(session, Company, item.company_id)
    values.pop("contact_status", None)
    values.pop("provenance", None)
    if values or person is None:
        moved = (
            person is not None
            and item.company_id is not None
            and item.company_id != person.company_id
        )
        for field in (
            "first_name",
            "last_name",
            "civility",
            "company_id",
            "role_id",
            "exact_job_title",
            "activity_status",
        ):
            if person is not None:
                values.setdefault(field, getattr(person, field))
        values["emails"] = aliases(person, item.emails, email=True, employer_changed=moved)
        values["phones"] = aliases(person, item.phones, email=False, employer_changed=moved)
        form = prospect_form(ProspectIn.model_validate(values))
        if person is None:
            if item.provenance is None:
                raise InvalidFieldError("provenance", "Provide a collection context.")
            source = prospect_editor.ManualSource(
                **item.provenance.model_dump(), source_type=ProspectSourceType.FUTURE_AGENT
            )
            view = prospect_editor.create_prospect(session, actor, form, source, clock)
        else:
            assert item.version
            view = prospect_editor.update_prospect(
                session, actor, person.id, item.version, form, clock
            ).view
    else:
        if not item.contact_status:
            raise InvalidFieldError("contact_status", "Choose a contact status.")
        view = prospect_editor.get_view(session, person.id, clock)
    if item.contact_status is not None:
        view = prospect_editor.update_contact_status(
            session, actor, view.id, view.version, item.contact_status, clock
        )
    return {"id": str(view.id), "version": view.version, "contact_status": view.contact_status}


def _company(
    session: Session, actor: ActorContext, item: CompanyChange, changes: dict[str, Any]
) -> dict[str, Any]:
    if item.id is None:
        data = company_input(CompanyIn.model_validate(changes))
        saved = companies.create_company(session, actor, data)
    else:
        lock(session, Company, item.id)
        current = companies.get_company(session, item.id)
        check_version(item.version, mcp_reads.company_version(current))
        # Never accept private columns or a replacement of the building list from MCP.
        values = {
            key: getattr(current, key) for key in CompanyIn.model_fields if hasattr(current, key)
        }
        values["establishments"] = [asdict(site) for site in current.establishments]
        values["activity_category_ids"] = [c.id for c in current.activity_categories]
        values["commercial_segment_id"] = (
            current.commercial_segment.id if current.commercial_segment else None
        )
        data = company_input(CompanyIn.model_validate({**values, **changes}))
        saved = companies.update_company(session, actor, item.id, data)
    return {"id": str(saved.id), "version": mcp_reads.company_version(saved)}


def _check_building(session: Session, building_id: uuid.UUID) -> None:
    site = session.get(Establishment, building_id, with_for_update=True)
    if site is None:
        raise InvalidFieldError("establishment_id", "Unknown building.")
    lock(session, Company, site.company_id)


def lock_warehouse(session: Session, item_id: uuid.UUID, version: str | None) -> Warehouse:
    row = warehouses.get_warehouse(session, item_id, lock=True)
    check_version(version, warehouses.version(row))
    if row.establishment_id:
        _check_building(session, row.establishment_id)
    links = select(WarehousePerson.prospect_id).where(WarehousePerson.warehouse_id == item_id)
    for prospect_id in session.scalars(links):
        lock(session, Prospect, prospect_id)
    return row


def _warehouse(
    session: Session, actor: ActorContext, item: WarehouseChange, values: dict[str, Any]
) -> dict[str, Any]:
    if item.id:
        row = lock_warehouse(session, item.id, item.version)
        for field in warehouses.WarehouseInput.model_fields:
            values.setdefault(field, getattr(row, field))
    data = warehouses.WarehouseInput.model_validate(values)
    if item.establishment_id:
        _check_building(session, item.establishment_id)
    saved = warehouses.save_warehouse(session, actor, data, item.id, item.version)
    return {"id": str(saved.id), "version": saved.version}


def write(
    session: Session, actor: ActorContext, args: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    try:
        batch = Writes.model_validate(args)
        clock = mcp_reads.editor_clock(settings)
        results = []
        seen: set[uuid.UUID] = set()
        for item in batch.items:
            if item.action == "create":
                if item.id is not None or item.version is not None:
                    raise InvalidFieldError("id", "Omit id and version when creating.")
            elif item.id is None or item.version is None:
                raise InvalidFieldError("version", "Updates require id and version.")
            elif item.id in seen:
                raise InvalidFieldError("id", "Group changes to one record in one item.")
            else:
                seen.add(item.id)
            values = item.model_dump(
                exclude_unset=True, exclude={"kind", "action", "id", "version"}
            )
            if not values:
                raise InvalidFieldError("items", "No change requested.")
            if isinstance(item, ProspectChange):
                answer = _prospect(session, actor, clock, item, values)
            elif isinstance(item, CompanyChange):
                answer = _company(session, actor, item, values)
            else:
                answer = _warehouse(session, actor, item, values)
            results.append({"kind": item.kind, "action": item.action, **answer})
    except ValidationError as error:
        raise invalid(error) from error
    logger.info("mcp.records_written actor=%s count=%d", actor.id, len(results))
    return {"items": results, "count": len(results)}
