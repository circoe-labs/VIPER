"""Exposure and editability policy: the single place deciding what the explorer may show and change.

Default deny, for reads and for writes. A table is reachable only when listed in `EXPOSED_TABLES`;
every other ORM table must be listed in `UNEXPOSED_TABLES` with its reason (a test fails on
unclassified tables), so a new table — authentication users/sessions holding password or token
hashes in particular — never appears by accident. Objects outside the ORM metadata
(`alembic_version`, system catalogs, views) are unreachable by construction: the explorer only
queries `Table` objects resolved through here.

Column visibility: `HIDDEN` columns do not exist for the explorer (metadata, values, search,
filters, sort, export); `MASKED` columns are listed but their values are never returned, searched,
filtered, sorted, exported or written.

Writes (Task 12): an exposed table is read-only unless its `TableWrites` allow updates, inserts or
deletes; each refusal carries the French reason shown in the grid. Within a writable table a column
is editable unless its `ColumnPolicy` says otherwise or a structural rule applies (`metadata.py`:
generated keys, timestamps, JSON/array values, masked columns). Tables outside the audit registry
(`audit.NOT_AUDITED_TABLES`) stay read-only unless their writes go through an audited owner
(`writes.LINK_TABLES`); a test enforces it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class ColumnVisibility(StrEnum):
    VISIBLE = "visible"
    MASKED = "masked"
    HIDDEN = "hidden"


class ColumnEdit(StrEnum):
    EDITABLE = "editable"
    # Given when the row is created (e.g. the parent of a child row), fixed afterwards.
    INSERT_ONLY = "insert_only"
    READ_ONLY = "read_only"


@dataclass(frozen=True, slots=True)
class ColumnPolicy:
    visibility: ColumnVisibility = ColumnVisibility.VISIBLE
    edit: ColumnEdit = ColumnEdit.EDITABLE
    # Why the column cannot be edited (French, shown in the grid).
    reason: str | None = None


DEFAULT_COLUMN_POLICY = ColumnPolicy()
# The owning organisation of a root table (`OrganizationOwnedMixin`): set by the database, never
# edited in the explorer (the read-only SQL console keeps `SELECT *` working).
OWNER_COLUMN = "organization_id"
OWNER_POLICY = ColumnPolicy(
    edit=ColumnEdit.READ_ONLY, reason="Organisation propriétaire : fixée par VIPER."
)
READ_ONLY_TABLE = "Table en lecture seule dans l’explorateur."


@dataclass(frozen=True, slots=True)
class TableWrites:
    """Staged writes a table accepts: each field is `None` when allowed, else the French reason."""

    update: str | None = READ_ONLY_TABLE
    insert: str | None = READ_ONLY_TABLE
    delete: str | None = READ_ONLY_TABLE


READ_ONLY = TableWrites()
ALL_WRITES = TableWrites(update=None, insert=None, delete=None)


def read_only(reason: str) -> TableWrites:
    return TableWrites(update=reason, insert=reason, delete=reason)


@dataclass(frozen=True, slots=True)
class TablePolicy:
    columns: Mapping[str, ColumnPolicy] = field(default_factory=dict)
    writes: TableWrites = READ_ONLY
    # Columns that name a row for people, shown when picking it as a foreign-key target.
    label_columns: tuple[str, ...] = ()

    def column(self, name: str) -> ColumnPolicy:
        if name == OWNER_COLUMN:
            return OWNER_POLICY
        return self.columns.get(name, DEFAULT_COLUMN_POLICY)


@dataclass(frozen=True, slots=True)
class ExposurePolicy:
    tables: Mapping[str, TablePolicy]

    def table(self, name: str) -> TablePolicy | None:
        return self.tables.get(name)


def _fixed(reason: str) -> ColumnPolicy:
    return ColumnPolicy(edit=ColumnEdit.READ_ONLY, reason=reason)


def _set_at_creation(reason: str) -> ColumnPolicy:
    return ColumnPolicy(edit=ColumnEdit.INSERT_ONLY, reason=reason)


PARENT_FIXED = _set_at_creation(
    "Rattachement fixé à la création : supprimez la ligne puis recréez-la sous le bon parent."
)
TAXONOMY = TablePolicy(
    columns={
        "slug": _set_at_creation(
            "Clé technique stable, fixée à la création : les suggestions VIPER s’y réfèrent."
        )
    },
    writes=ALL_WRITES,
    label_columns=("label",),
)
# Durable opposition (ADR-0002): only the prospect form's audited operations may set or lift it.
OPPOSITION = _fixed(
    "Opposition (ne pas contacter) : utilisez la fiche prospect, qui conserve date et motif."
)
PROVENANCE = _fixed("Trace de provenance : non modifiable.")

# Domain tables of the shared prospecting database (doc/architecture/data-model.md).
EXPOSED_TABLES: Mapping[str, TablePolicy] = {
    "activity_categories": TAXONOMY,
    # Parameters, cohorts, sequences and alerts change only through their audited services and
    # their rules (Paramètres, the prospect sheet): read-only here (sequences rework).
    "app_settings": TablePolicy(writes=read_only("Paramètre : modifiable depuis Paramètres.")),
    "audit_log": TablePolicy(writes=read_only("Journal d’audit : en ajout seul, jamais modifié.")),
    "cohorts": TablePolicy(
        writes=read_only("Cohortes : modifiables depuis Paramètres (code et date réelle)."),
        label_columns=("code",),
    ),
    "commercial_segments": TAXONOMY,
    "companies": TablePolicy(writes=ALL_WRITES, label_columns=("display_name",)),
    # Not audited as rows: written through the company's collection (company.updated).
    "company_activity_categories": TablePolicy(
        writes=TableWrites(
            update="Lien entreprise ↔ catégorie : ajoutez ou supprimez le lien.",
            insert=None,
            delete=None,
        )
    ),
    # Read-only: a message changes only through its state machine (validation of a precise
    # revision, sent immutable, decisions 21-24); a grid edit could fake a validation.
    "contact_messages": TablePolicy(
        writes=read_only("Messages Contact : modifiables uniquement depuis la page Contact.")
    ),
    # The Toolbox worker's queue (S6): identifiers and codes only; written by the message service.
    "contact_message_remote_draft_cleanups": TablePolicy(
        writes=read_only("File technique de suppression des brouillons Infomaniak.")
    ),
    # Kept texts and saved mails: a history written by the message service, never edited by hand.
    "contact_message_versions": TablePolicy(
        writes=read_only("Versions et mails sauvegardés : écrits depuis la page Contact.")
    ),
    "contact_sequences": TablePolicy(
        writes=read_only("Séquences : changez la cohorte depuis la fiche prospect.")
    ),
    # Stage changes go through the contact-tracking service, which keeps the status history.
    "contact_tracking": TablePolicy(columns={"prospect_id": PARENT_FIXED}, writes=ALL_WRITES),
    "contact_tracking_status_history": TablePolicy(
        writes=read_only("Historique dérivé des changements d’étape du suivi de contact.")
    ),
    "appointments": TablePolicy(
        columns={"prospect_id": PARENT_FIXED},
        writes=read_only("Rendez-vous : synchronisés depuis Calendly et suivis depuis l’Agenda."),
        label_columns=("invitee_name", "title"),
    ),
    "emails": TablePolicy(
        columns={"prospect_id": PARENT_FIXED}, writes=ALL_WRITES, label_columns=("address",)
    ),
    "establishments": TablePolicy(
        columns={"company_id": PARENT_FIXED}, writes=ALL_WRITES, label_columns=("name", "city")
    ),
    "import_batches": TablePolicy(
        writes=read_only("Lot d’import : écrit uniquement par l’import Excel."),
        label_columns=("filename",),
    ),
    "import_row_metadata": TablePolicy(
        writes=read_only("Trace d’import en écriture unique, hors journal d’audit.")
    ),
    "phones": TablePolicy(
        columns={"prospect_id": PARENT_FIXED}, writes=ALL_WRITES, label_columns=("number",)
    ),
    # Only the context of a source can be completed; its origin stays as recorded.
    "prospect_sources": TablePolicy(
        columns={
            name: PROVENANCE
            for name in (
                "prospect_id",
                "source_type",
                "source_reference",
                "import_batch_id",
                "collected_at",
                "actor_type",
                "actor_id",
                "actor_display",
            )
        },
        writes=TableWrites(
            update=None,
            insert="Les provenances sont créées par l’import ou la fiche prospect.",
            delete="La provenance est conservée tant que le prospect existe.",
        ),
    ),
    # Notes are written through the prospect's notes API (audited, validated); the explorer grid
    # offers no write on them and keeps their parent fixed.
    "person_links": TablePolicy(
        writes=read_only("Liens relationnels : gérés depuis la fiche prospect et le graphe."),
    ),
    "warehouse_people": TablePolicy(
        writes=read_only("Personnes des entrepôts : rattachées depuis la fiche entrepôt."),
    ),
    "email_identity_confirmations": TablePolicy(
        writes=read_only("Confirmations d’adresse : données depuis la fiche prospect."),
    ),
    "prospecting_holds": TablePolicy(
        writes=read_only("Archives et exclusions : posées et levées depuis la fiche."),
    ),
    "prospect_notes": TablePolicy(
        columns={"prospect_id": PARENT_FIXED},
        writes=read_only("Notes : ajoutées et modifiées depuis la fiche prospect."),
    ),
    # A company change goes through the company-change rule (I-13); opposition stays read-only.
    "prospects": TablePolicy(
        columns={
            "contact_override": _fixed("Modifiez le statut depuis la fiche prospect."),
            "contact_override_at": _fixed("Date de la dernière décision manuelle."),
            "contactability_status": OPPOSITION,
            "do_not_contact_at": OPPOSITION,
            "do_not_contact_reason": OPPOSITION,
        },
        writes=TableWrites(
            update=None,
            insert="Créez les prospects depuis Prospection, qui enregistre leur provenance.",
            delete=None,
        ),
        label_columns=("first_name", "last_name"),
    ),
    "quality_alerts": TablePolicy(
        writes=read_only("Alertes qualité : posées et résolues depuis la fiche.")
    ),
    "roles": TAXONOMY,
}

# ORM tables deliberately kept out of the explorer, with the reason. Never exposed: they are not
# listed, readable, exported, nor disclosed as foreign-key targets.
UNEXPOSED_TABLES: Mapping[str, str] = {
    "infomaniak_sends": "Mail shared only through Contact > Suivi.",
    "warehouses": "Warehouse listings and building links are managed from Prospection.",
    "warehouse_drafts": "Legacy dispatch history is modified through the warehouse service.",
    "prospect_score_assessments": "Immutable assessments are read in the prospect editor.",
    "mission_sources": "Source library managed through mission administration.",
    "mission_source_links": "Source selection follows mission rules.",
    "mission_category_sources": "Source defaults are managed per mission category.",
    "mission_context_refs": "Mission context is managed by the mission service.",
    "mission_evidence_citations": "Write-once references to accepted results.",
    "mission_source_contributions": "Write-once counters of accepted source contributions.",
    "users": "Login accounts (ADR-0004): argon2 password hashes; managed only through app.cli.",
    "user_sessions": "Live sign-in sessions (ADR-0004): token hashes and account activity.",
    "agent_threads": "Fils d’analyse : ouverts et suivis depuis la page Agents, "
    "jamais édités à la main.",
    "agent_tasks": "File de travail des agents : état, bail et agent en cours "
    "sont pilotés par le service.",
    "missions": "Règles de mission : créées et suivies depuis la page Missions, "
    "jamais éditées à la main.",
    "mission_categories": "Catégories de mission : gérées depuis l’administration, "
    "jamais éditées à la main.",
    "mission_skills": "Skills d’instruction : gérés depuis l’administration.",
    "mission_category_skills": "Skills par défaut d’une catégorie : gérés par le service.",
    "mission_skill_links": "Skills propres à une mission : gérés par le service.",
    "mission_targets": "Données liées d’une mission : des références vers la base, "
    "gérées par le service.",
    "mission_runs": "Exécutions d’une mission : l’état est calculé depuis les tâches.",
    "agent_task_results": "Résultats soumis par les agents : relus et appliqués "
    "depuis la page Agents.",
    "mcp_tokens": "Jetons d’accès des agents : seuls des condensats (ligne de commande ou OAuth).",
    "oauth_clients": "Connecteurs MCP enregistrés (ChatGPT, Claude…) : identifiants et condensats.",
    "oauth_authorizations": "Demandes d’autorisation OAuth et codes à usage unique (condensats).",
    "oauth_tokens": "Jetons OAuth des connecteurs MCP : seuls des condensats.",
    "organizations": "Organisations : gérées depuis la page Organisation.",
    "mcp_calls": "Historique des appels MCP : consulté dans Paramètres > MCP.",
    "mission_agent_sessions": "Sessions des agents sur une mission : ouvertes, renouvelées et "
    "expirées (3 h) par le service, lues dans l’onglet Activité de la mission.",
    "mission_agent_logs": "Journal factuel des agents (append-only) : écrit par les outils MCP, "
    "lu dans l’onglet Activité de la mission, jamais édité à la main.",
}

DEFAULT_POLICY = ExposurePolicy(tables=EXPOSED_TABLES)
