"""Preview and explicitly confirm one immutable set of permanent removals."""

import hmac
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field, StrictBool, ValidationError
from sqlalchemy.orm import Session

from app.api import mcp_records
from app.api.mcp_conversational import READ_ONLY_ANNOTATIONS
from app.api.mcp_missions import DESTRUCTIVE_ANNOTATIONS, inline_schema
from app.api.routes.prospects import ProspectIn, prospect_form
from app.core.actor import ActorContext
from app.models import Company, Prospect
from app.models.enums import ContactabilityStatus
from app.models.mcp import McpToken
from app.services import (
    companies,
    contact_channels,
    deletion,
    mcp_reads,
    prospect_editor,
    warehouses,
)
from app.services.errors import (
    BusinessRuleError,
    DoNotContactError,
    InvalidFieldError,
)

logger = logging.getLogger(__name__)
PREVIEW_SECONDS = 600


class Target(mcp_records.Strict):
    kind: Literal["prospect", "company", "warehouse", "channels"]
    id: uuid.UUID
    version: str = Field(min_length=1, max_length=64)
    email_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    phone_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)


class Preview(mcp_records.Strict):
    items: list[Target] = Field(min_length=1, max_length=mcp_records.MAX_BATCH)


class Removal(Preview):
    confirmed: StrictBool
    confirmation: str = Field(pattern=r"^[0-9]{10}\.[0-9a-f]{64}$")


PREVIEW = "viper_preview_deletion"
DELETE = "viper_delete_records"
TOOLS = [
    {
        "name": PREVIEW,
        "description": (
            "Before deletion, preview 1-100 records (kind, id, version from viper_get_*). "
            "For individual coordinates use kind=channels, prospect id and version plus "
            "email_ids and/or phone_ids from viper_get_prospect. One item per record. "
            "Needs records.delete. Show the names, values and consequences to the user and wait "
            "for explicit confirmation before calling viper_delete_records."
        ),
        "inputSchema": inline_schema(Preview.model_json_schema()),
        "annotations": READ_ONLY_ANNOTATIONS,
    },
    {
        "name": DELETE,
        "description": (
            "Permanently remove exactly the items previewed by viper_preview_deletion, atomically. "
            "Only after the user explicitly confirms that preview. Repeat the same items with "
            "confirmed=true and its confirmation token (valid ten minutes). Needs records.delete."
        ),
        "inputSchema": inline_schema(Removal.model_json_schema()),
        "annotations": DESTRUCTIVE_ANNOTATIONS,
    },
]


def _signature(record: McpToken, batch: Preview, expires: int) -> str:
    """Bind the preview to the authenticated connector, target versions and exact aliases."""
    payload = Preview(items=batch.items).model_dump_json()
    data = f"viper.deletion:{record.id}:{expires}:{payload}".encode()
    return hmac.digest(record.token_hash.encode(), data, "sha256").hex()


def _describe(session: Session, item: Target) -> dict[str, Any]:
    if item.kind != "channels" and (item.email_ids or item.phone_ids):
        raise InvalidFieldError("kind", "Use channels to delete just the listed aliases.")
    if item.kind == "warehouse":
        row = mcp_records.lock_warehouse(session, item.id, item.version)
        warehouses.check_delete(session, item.id)
        return {"name": row.name, "effect": "Retire les liens. Bâtiment et prospects conservés."}
    if item.kind == "company":
        mcp_records.lock(session, Company, item.id)
        company = companies.get_company(session, item.id)
        mcp_records.check_version(item.version, mcp_reads.company_version(company))
        if (error := companies.deletion_blocker(session, item.id)) is not None:
            raise error
        deletion.check_warehouses(session, [site.id for site in company.establishments], lock=True)
        return {
            "name": company.display_name,
            "effect": "Supprime aussi les établissements.",
            "establishments": len(company.establishments),
        }
    person = mcp_records.lock(session, Prospect, item.id)
    mcp_records.check_version(item.version, prospect_editor.aggregate_version(session, item.id))
    name = " ".join(part for part in (person.first_name, person.last_name) if part)
    if person.contactability_status is ContactabilityStatus.DO_NOT_CONTACT:
        raise DoNotContactError("Fiche protégée par une opposition.")
    if item.kind == "prospect":
        deletion.check_mail_history(session, [item.id], lock=True)
        return {
            "name": name,
            "effect": (
                "Retire les liens, notes, coordonnées, messages non envoyés et historique de suivi."
                " Conserve les rendez-vous et les autres fiches."
            ),
        }
    emails = [e.address for e in person.emails if e.id in item.email_ids]
    phones = [p.number for p in person.phones if p.id in item.phone_ids]
    if (
        not (emails or phones)
        or len(emails) != len(item.email_ids)
        or len(phones) != len(item.phone_ids)
    ):
        raise InvalidFieldError("channels", "Provide distinct alias ids of this prospect.")
    return {
        "name": name,
        "emails": emails,
        "phones": phones,
        "effect": ("Supprime ces coordonnées. Un nouveau destinataire doit être validé à nouveau."),
    }


def _remove(session: Session, actor: ActorContext, item: Target) -> None:
    if item.kind == "company":
        companies.delete_company(session, actor, item.id)
    elif item.kind == "warehouse":
        warehouses.delete_warehouse(session, actor, item.id, item.version)
    elif item.kind == "prospect":
        prospect_editor.delete_prospect(session, actor, item.id, item.version)
    else:
        # A channel may be removed even from a legacy person who has no employer.
        person = mcp_records.lock(session, Prospect, item.id)
        values = {
            "emails": mcp_records.aliases(
                person, [], email=True, employer_changed=False, removed=set(item.email_ids)
            ),
            "phones": mcp_records.aliases(
                person, [], email=False, employer_changed=False, removed=set(item.phone_ids)
            ),
        }
        form = prospect_form(ProspectIn.model_validate(values))
        now = datetime.now(UTC)
        if item.email_ids:
            contact_channels.save_channels(
                session, actor, person, contact_channels.EMAILS, form.emails, now=now
            )
        if item.phone_ids:
            contact_channels.save_channels(
                session, actor, person, contact_channels.PHONES, form.phones, now=now
            )


def handle(
    name: str, session: Session, actor: ActorContext, record: McpToken, args: dict[str, Any]
) -> dict[str, Any]:
    try:
        batch = Removal.model_validate(args) if name == DELETE else Preview.model_validate(args)
        if len({item.id for item in batch.items}) != len(batch.items):
            raise InvalidFieldError("items", "Group changes to one record in one item.")
        now = int(time.time())
        if isinstance(batch, Removal):
            expiry, signature = batch.confirmation.split(".")
            if (
                not batch.confirmed
                or int(expiry) <= now
                or not hmac.compare_digest(signature, _signature(record, batch, int(expiry)))
            ):
                raise BusinessRuleError(
                    "confirmation_required", 409, "Demandez un nouvel aperçu et confirmez-le."
                )
        preview = [{"kind": t.kind, "id": str(t.id), **_describe(session, t)} for t in batch.items]
        if not isinstance(batch, Removal):
            expires = now + PREVIEW_SECONDS
            return {
                "items": preview,
                "count": len(preview),
                "confirmation": f"{expires}.{_signature(record, batch, expires)}",
                "expires_at": datetime.fromtimestamp(expires, UTC).isoformat(),
            }
        for item in batch.items:
            _remove(session, actor, item)
    except ValidationError as error:
        raise mcp_records.invalid(error) from error
    logger.info("mcp.records_deleted actor=%s count=%d", actor.id, len(batch.items))
    return {"deleted": len(batch.items), "ids": [str(item.id) for item in batch.items]}
