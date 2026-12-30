"""Links which a database cascade would silently lose. Shared by editors, MCP and explorer."""

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ContactMessage, Establishment, InfomaniakSend, Warehouse
from app.models.enums import ContactMessageStatus
from app.services.errors import BusinessRuleError


def check_mail_history(
    session: Session, prospect_ids: Collection[uuid.UUID], *, lock: bool = False
) -> None:
    if not prospect_ids:
        return
    query = select(ContactMessage).where(ContactMessage.prospect_id.in_(prospect_ids))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    messages = session.scalars(query).all()
    if any(mail.status is ContactMessageStatus.SENT for mail in messages) or session.scalar(
        select(InfomaniakSend.id).where(InfomaniakSend.prospect_id.in_(prospect_ids)).limit(1)
    ):
        raise BusinessRuleError(
            "sent_history", 409, "Des envois sont conservés dans le suivi. Archivez la fiche."
        )
    if any(mail.dispatch_claim_id or mail.sent_doubt_reason for mail in messages):
        raise BusinessRuleError(
            "pending_dispatch", 409, "Un envoi est en cours ou incertain. Vérifiez-le dans Contact."
        )


def check_warehouses(
    session: Session, buildings: Collection[uuid.UUID], *, lock: bool = False
) -> None:
    if not buildings:
        return
    if lock:
        session.execute(
            select(Establishment.id)
            .where(Establishment.id.in_(buildings))
            .order_by(Establishment.id)
            .with_for_update()
        ).all()
    if session.scalar(
        select(Warehouse.id).where(Warehouse.establishment_id.in_(buildings)).limit(1)
    ):
        raise BusinessRuleError(
            "warehouse_attached",
            409,
            "Un entrepôt dépend de ce bâtiment. Détachez-le depuis sa fiche avant la suppression.",
        )
