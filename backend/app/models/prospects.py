"""Prospects (individual people), their contact channels and provenance records."""

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.actor import ActorType
from app.db.base import Base
from app.models.common import TimestampMixin, UUIDPrimaryKeyMixin, text_enum, trigram_index
from app.models.enums import (
    ActivityStatus,
    Civility,
    ContactabilityStatus,
    DepartureReason,
    NoteSourceType,
    OriginType,
    PhoneType,
    ProspectSourceType,
    SignalKind,
    SignalOrigin,
    VerificationStatus,
)
from app.models.organizations import OrganizationOwnedMixin

if TYPE_CHECKING:
    from app.models.contact_tracking import ContactTracking


class Prospect(UUIDPrimaryKeyMixin, OrganizationOwnedMixin, TimestampMixin, Base):
    __tablename__ = "prospects"
    __table_args__ = (
        CheckConstraint(
            "coalesce(btrim(first_name), '') <> '' OR coalesce(btrim(last_name), '') <> ''",
            name="has_name",
        ),
        CheckConstraint(
            "(contactability_status = 'contactable'"
            " AND do_not_contact_at IS NULL AND do_not_contact_reason IS NULL)"
            " OR (contactability_status = 'do_not_contact' AND do_not_contact_at IS NOT NULL)",
            name="do_not_contact_consistency",
        ),
        # Person lookups by name (import dedup candidates, Prospection search).
        Index(
            "ix_prospects_lower_last_name_first_name",
            text("lower(last_name)"),
            text("lower(first_name)"),
        ),
        trigram_index(
            "ix_prospects_person_search_key_trgm", "person_search_key(first_name, last_name)"
        ),
    )

    # Nullable only until import resolution; services require it for manual creation.
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT"), index=True
    )
    civility: Mapped[Civility | None] = mapped_column(text_enum(Civility, "civility"))
    first_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    role_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("roles.id", ondelete="RESTRICT"), index=True
    )
    exact_job_title: Mapped[str | None] = mapped_column(String(255))
    activity_status: Mapped[ActivityStatus] = mapped_column(
        text_enum(ActivityStatus, "activity_status"), server_default=ActivityStatus.UNKNOWN.value
    )
    # Set by « Changer de statut » (`app.services.lifecycle`); read only while `inactive`.
    departure_reason: Mapped[DepartureReason | None] = mapped_column(
        text_enum(DepartureReason, "departure_reason")
    )
    # NULL = current employment context (company/role/title/activity) not verified.
    employment_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A contact decision never fabricates a send. A later confirmed send takes precedence.
    contact_override: Mapped[bool | None] = mapped_column()
    contact_override_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Durable opposition, independent of the contact-tracking stage. Clearing it is only possible
    # through `services.prospects.clear_do_not_contact` (guarded by a database trigger).
    contactability_status: Mapped[ContactabilityStatus] = mapped_column(
        text_enum(ContactabilityStatus, "contactability_status"),
        server_default=ContactabilityStatus.CONTACTABLE.value,
    )
    do_not_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    do_not_contact_reason: Mapped[str | None] = mapped_column(Text)
    # Members are also do_not_contact prospects for the relations graph and proximity
    # calculations. See services/member_prospects.py.
    member_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), unique=True
    )

    emails: Mapped[list[Email]] = relationship(
        back_populates="prospect", cascade="all, delete-orphan", passive_deletes=True
    )
    phones: Mapped[list[Phone]] = relationship(
        back_populates="prospect", cascade="all, delete-orphan", passive_deletes=True
    )
    contact_tracking: Mapped[ContactTracking | None] = relationship(
        back_populates="prospect", cascade="all, delete-orphan", passive_deletes=True
    )


class ContactChannelMixin(UUIDPrimaryKeyMixin, TimestampMixin):
    prospect_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prospects.id", ondelete="CASCADE"))
    # A primary channel is always active (CHECK); at most one primary per prospect (partial index).
    is_primary: Mapped[bool] = mapped_column(server_default=false())
    is_active: Mapped[bool] = mapped_column(server_default=true())
    verification_status: Mapped[VerificationStatus] = mapped_column(
        text_enum(VerificationStatus, "verification_status"),
        server_default=VerificationStatus.UNVERIFIED.value,
    )
    origin_type: Mapped[OriginType] = mapped_column(text_enum(OriginType, "origin_type"))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_reference: Mapped[str | None] = mapped_column(Text)


class Email(ContactChannelMixin, Base):
    __tablename__ = "emails"
    __table_args__ = (
        # Stored normalized (trimmed, lowercase) so equality lookups and uniqueness are exact.
        CheckConstraint(
            "address = lower(address) AND address ~ '^[^@\\s]+@[^@\\s]+$'", name="address_format"
        ),
        CheckConstraint("is_active OR NOT is_primary", name="primary_is_active"),
        # Per prospect only: the same address on two prospects is a dedup concern, not an error.
        Index("uq_emails_prospect_id_address", "prospect_id", "address", unique=True),
        Index(
            "uq_emails_prospect_id_primary",
            "prospect_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
        trigram_index("ix_emails_address_trgm", "address"),
    )

    address: Mapped[str] = mapped_column(String(320), index=True)

    prospect: Mapped[Prospect] = relationship(back_populates="emails")


class Phone(ContactChannelMixin, Base):
    __tablename__ = "phones"
    __table_args__ = (
        # Digits with an optional leading `+`: formatting is stripped before storage.
        CheckConstraint("number ~ '^\\+?[0-9]{4,20}$'", name="number_format"),
        CheckConstraint("is_active OR NOT is_primary", name="primary_is_active"),
        Index("uq_phones_prospect_id_number", "prospect_id", "number", unique=True),
        Index(
            "uq_phones_prospect_id_primary",
            "prospect_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
        trigram_index("ix_phones_number_trgm", "number"),
    )

    number: Mapped[str] = mapped_column(String(21), index=True)
    type: Mapped[PhoneType] = mapped_column(text_enum(PhoneType, "type"))

    prospect: Mapped[Prospect] = relationship(back_populates="phones")


class ProspectSource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Provenance: where a prospect's data came from (audit_log records who changed what)."""

    __tablename__ = "prospect_sources"

    prospect_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("prospects.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[ProspectSourceType] = mapped_column(
        text_enum(ProspectSourceType, "source_type")
    )
    # File/sheet/row or URL/reference; never shown publicly.
    source_reference: Mapped[str | None] = mapped_column(Text)
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="RESTRICT"), index=True
    )
    # When VIPER obtained the data (the import date for legacy rows).
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    legal_basis_or_collection_context: Mapped[str | None] = mapped_column(Text)
    actor_type: Mapped[ActorType | None] = mapped_column(text_enum(ActorType, "actor_type"))
    actor_id: Mapped[str | None] = mapped_column(String(128))
    actor_display: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)


# Bounds shared by the model CHECKs, the API and the scoring service (migration 0012 freezes them).
NOTE_TEXT_MAX_LENGTH = 1000
NOTE_SCORE_DELTA_MIN = -50
NOTE_SCORE_DELTA_MAX = 50


class ProspectNote(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A short dated fact about a prospect — or, for a signal, about its company.

    A note is a person's own remark; a **signal** adds a `kind`, a `source_url`, a `valid_until`
    and an `origin` (`agent` for a proposal that a person accepted). Both live in the same table so
    the score has one source: a person signal is a scored note, a company signal is shown on the
    thread and will join the company score in the next slice.
    """

    __tablename__ = "prospect_notes"
    __table_args__ = (
        CheckConstraint(
            f"btrim(fact_text) <> '' AND char_length(fact_text) <= {NOTE_TEXT_MAX_LENGTH}",
            name="fact_text_valid",
        ),
        CheckConstraint(
            f"score_delta IS NULL OR score_delta BETWEEN {NOTE_SCORE_DELTA_MIN}"
            f" AND {NOTE_SCORE_DELTA_MAX}",
            name="score_delta_range",
        ),
        CheckConstraint("num_nonnulls(prospect_id, company_id) = 1", name="exactly_one_subject"),
        CheckConstraint("origin <> 'agent' OR source_url IS NOT NULL", name="agent_needs_source"),
        CheckConstraint("relevance IS NULL OR relevance BETWEEN 0 AND 100", name="relevance"),
        Index(
            "uq_prospect_notes_company_source",
            "company_id",
            "source_url",
            unique=True,
            postgresql_where=text("source_url IS NOT NULL AND company_id IS NOT NULL"),
        ),
        Index(
            "uq_prospect_notes_prospect_source",
            "prospect_id",
            "source_url",
            unique=True,
            postgresql_where=text("source_url IS NOT NULL AND prospect_id IS NOT NULL"),
        ),
    )

    prospect_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prospects.id", ondelete="CASCADE"), index=True
    )
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    fact_text: Mapped[str] = mapped_column(Text)
    # Business day the fact was observed; free of the creation moment.
    noted_on: Mapped[date | None] = mapped_column(Date)
    source_type: Mapped[NoteSourceType | None] = mapped_column(
        text_enum(NoteSourceType, "source_type")
    )
    source_label: Mapped[str | None] = mapped_column(String(200))
    # Signals only: the public URL, when it was observed, and how long it counts.
    source_url: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[SignalKind | None] = mapped_column(text_enum(SignalKind, "kind"))
    origin: Mapped[SignalOrigin] = mapped_column(
        text_enum(SignalOrigin, "origin"), server_default=SignalOrigin.MANUAL.value
    )
    observed_on: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    relevance: Mapped[int | None] = mapped_column(SmallInteger)
    sentiment: Mapped[str | None] = mapped_column(String(16))
    task_result_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_task_results.id", ondelete="SET NULL"), index=True
    )
    score_delta: Mapped[int | None] = mapped_column(SmallInteger)
