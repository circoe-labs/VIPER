"""ORM models. Import every model module here so Alembic autogenerate sees it."""

from app.models.agenda import Appointment
from app.models.agent_missions import AgentTask, AgentTaskResult, AgentThread
from app.models.app_settings import AppSetting
from app.models.audit import AuditLogEntry
from app.models.companies import Company, Establishment, company_activity_categories
from app.models.contact_messages import (
    ContactMessage,
    ContactMessageRemoteDraftCleanup,
    ContactMessageVersion,
)
from app.models.contact_sequences import Cohort, ContactSequence
from app.models.contact_tracking import ContactTracking, ContactTrackingStatusHistory
from app.models.email_identity import EmailIdentityConfirmation
from app.models.imports import ImportBatch, ImportRowMetadata
from app.models.infomaniak_sends import InfomaniakSend
from app.models.mcp import McpCall, McpToken
from app.models.mission_categories import (
    MissionCategory,
    MissionCategorySkill,
    MissionSkill,
    MissionSkillLink,
)
from app.models.mission_sources import (
    MissionCategorySource,
    MissionContextRef,
    MissionEvidenceCitation,
    MissionSourceContribution,
)
from app.models.mission_telemetry import MissionAgentLog, MissionAgentSession
from app.models.missions import (
    Mission,
    MissionRun,
    MissionSource,
    MissionSourceLink,
    MissionTarget,
)
from app.models.oauth import OAuthAuthorization, OAuthClient, OAuthToken
from app.models.organizations import Organization
from app.models.person_links import PersonLink
from app.models.prospecting_holds import ProspectingHold
from app.models.prospects import Email, Phone, Prospect, ProspectNote, ProspectSource
from app.models.quality_alerts import QualityAlert
from app.models.score_assessments import ProspectScoreAssessment
from app.models.taxonomies import ActivityCategory, CommercialSegment, Role
from app.models.users import User, UserSession
from app.models.warehouse_drafts import WarehouseDraft
from app.models.warehouses import Warehouse, WarehousePerson

__all__ = [
    "ActivityCategory",
    "AgentTask",
    "AgentTaskResult",
    "AgentThread",
    "AppSetting",
    "Appointment",
    "AuditLogEntry",
    "Cohort",
    "CommercialSegment",
    "Company",
    "ContactMessage",
    "ContactMessageRemoteDraftCleanup",
    "ContactMessageVersion",
    "ContactSequence",
    "ContactTracking",
    "ContactTrackingStatusHistory",
    "Email",
    "EmailIdentityConfirmation",
    "Establishment",
    "ImportBatch",
    "ImportRowMetadata",
    "InfomaniakSend",
    "McpCall",
    "McpToken",
    "Mission",
    "MissionAgentLog",
    "MissionAgentSession",
    "MissionCategory",
    "MissionCategorySkill",
    "MissionCategorySource",
    "MissionContextRef",
    "MissionEvidenceCitation",
    "MissionRun",
    "MissionSkill",
    "MissionSkillLink",
    "MissionSource",
    "MissionSourceContribution",
    "MissionSourceLink",
    "MissionTarget",
    "OAuthAuthorization",
    "OAuthClient",
    "OAuthToken",
    "Organization",
    "PersonLink",
    "Phone",
    "Prospect",
    "ProspectNote",
    "ProspectScoreAssessment",
    "ProspectSource",
    "ProspectingHold",
    "QualityAlert",
    "Role",
    "User",
    "UserSession",
    "Warehouse",
    "WarehouseDraft",
    "WarehousePerson",
    "company_activity_categories",
]
