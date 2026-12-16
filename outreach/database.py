"""SQLite-backed repository that can later be switched to PostgreSQL."""

from __future__ import annotations

import re
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Iterable

import pandas as pd
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    case,
    create_engine,
    func,
    inspect,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine

from .config import (
    CONTACT_STATUSES,
    CONTACT_TYPES,
    INVITED_STATUSES,
    outreach_status_label,
    stored_outreach_status,
    DATABASE_URL,
)
from .tiers import TIER_FIELDS


OUTLOOK_MODES = ('outlook', 'outlook_web', 'outlook_classic', 'outlook_draft')
OUTLOOK_SYNC_BATCH_PREFIX = 'PRISM-OUTLOOK-SYNC-'
metadata = MetaData()

sourcing_receipts = Table(
    'sourcing_sync_receipts', metadata,
    Column('workspace', String(16), primary_key=True),
    Column('source_instance', String(80), nullable=False, default=''),
    Column('version', Integer, nullable=False, default=0),
    Column('snapshot_id', String(80), nullable=False, default=''),
    Column('sha256', String(64), nullable=False, default=''),
    Column('synced_at', String(40), nullable=False, default=''),
)

PREPARATION_FIELDS = (
    "quality_policy", "quality_group", "quality_bucket", "import_eligible",
    "qualification_reason", "mailbox_type", "verification_status",
    "verification_method", "verified_at", "ownership_status",
    "suppression_status", "freshness_days",
) + tuple(TIER_FIELDS)

SOURCE_PRIORITY_FIELDS = ("source_queue", "source_email_list", "source_eligibility", "source_contact_quality", "source_metadata")

contacts = Table(
    "contacts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("contact_id", String(32), nullable=False, unique=True, index=True),
    Column("contact_type", String(16), nullable=False, index=True),
    Column("name", String(255), nullable=False),
    Column("organization", String(255), nullable=False, default=""),
    Column("country", String(128), nullable=False, default=""),
    Column("linkedin_url", String(2048), nullable=False, default=""),
    Column("source_url", String(2048), nullable=False, default=""),
    Column("organization_url", String(2048), nullable=False, default=""),
    Column("email", String(320), nullable=False, index=True),
    Column("status", String(32), nullable=False, default="Not contacted", index=True),
    Column("response_status", String(64), nullable=False, default="No reply"),
    Column("last_contacted_at", DateTime(timezone=True)),
    Column("active", Boolean, nullable=False, default=True),
    Column("source_file", String(255), nullable=False, default=""),
    Column("source_rank", Integer),
    *(Column(field, Text, nullable=False, default="") for field in SOURCE_PRIORITY_FIELDS),
    *(Column(field, Text, nullable=False, default="") for field in PREPARATION_FIELDS),
    Column("preparation_metadata", Text, nullable=False, default=""),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("contact_type IN ('Founder', 'Judge')", name="ck_contacts_contact_type"),
)

campaigns = Table(
    "campaigns",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("campaign_ref", String(64), nullable=False, unique=True, index=True),
    Column("name", String(255), nullable=False),
    Column("audience_type", String(16), nullable=False),
    Column("subject_template", Text, nullable=False),
    Column("body_template", Text, nullable=False),
    Column("mode", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("audience_type IN ('Founder', 'Judge')", name="ck_campaigns_audience_type"),
)

messages = Table(
    "messages",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("campaign_id", Integer, ForeignKey("campaigns.id"), nullable=False),
    Column("contact_id", String(32), nullable=False, index=True),
    Column("recipient_email", String(320), nullable=False),
    Column("sender_email", String(320), nullable=False, default=""),
    Column("recorded_by", String(320), nullable=False, default=""),
    Column("subject", Text, nullable=False),
    Column("status", String(32), nullable=False),
    Column("sent_at", DateTime(timezone=True), nullable=False),
    Column("error_message", Text, nullable=False, default=""),
    Column("conversation_id", String(255)),
    Column("invitation_id", String(36)),
)

replies = Table(
    "replies",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("mailbox_email", String(320), nullable=False, index=True),
    Column("graph_message_id", String(512), nullable=False),
    Column("sent_message_id", Integer, ForeignKey("messages.id"), nullable=False),
    Column("contact_id", String(32), nullable=False, index=True),
    Column("from_email", String(320), nullable=False),
    Column("subject", Text, nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("body", Text, nullable=False, default=""),
    Column("body_synced", Boolean, nullable=False, default=False),
    Column("web_link", Text, nullable=False, default=""),
    Column("is_read", Boolean, nullable=False, default=False),
    Column("match_method", String(32), nullable=False),
    UniqueConstraint("mailbox_email", "graph_message_id", name="uq_replies_mailbox_message"),
)

imports = Table(
    "imports",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("filename", String(255), nullable=False),
    Column("contact_type", String(16), nullable=False),
    Column("row_count", Integer, nullable=False),
    Column("valid_count", Integer, nullable=False),
    Column("imported_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("contact_type IN ('Founder', 'Judge')", name="ck_imports_contact_type"),
)



def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_engine(database_url: str | None = None) -> Engine:
    engine = create_engine(database_url or DATABASE_URL, future=True, pool_pre_ping=True)
    from prism.access import protect_browser_connection
    protect_browser_connection(engine)
    return engine


def _validate_contact_type(contact_type: str) -> str:
    if contact_type not in CONTACT_TYPES:
        raise ValueError("Contact type must be Founder or Judge.")
    return contact_type


def _ensure_compatibility_columns(engine: Engine) -> None:
    """Apply small additive migrations needed by existing local and Cloud SQL databases."""

    existing = {column["name"] for column in inspect(engine).get_columns("contacts")}
    additions = {
        "country": "VARCHAR(128)",
        "linkedin_url": "VARCHAR(2048)",
        "source_url": "VARCHAR(2048)",
        "organization_url": "VARCHAR(2048)",
        **{field:"TEXT" for field in PREPARATION_FIELDS},
        "preparation_metadata":"TEXT",
        **{field: "TEXT" for field in SOURCE_PRIORITY_FIELDS},
    }
    with engine.begin() as connection:
        if "source_rank" not in existing:
            connection.execute(text("ALTER TABLE contacts ADD COLUMN source_rank INTEGER"))
        for name, column_type in additions.items():
            if name not in existing:
                connection.execute(
                    text(f"ALTER TABLE contacts ADD COLUMN {name} {column_type} NOT NULL DEFAULT ''")
                )
        reply_columns = {column["name"] for column in inspect(connection).get_columns("replies")}
        if "body" not in reply_columns:
            connection.execute(text("ALTER TABLE replies ADD COLUMN body TEXT NOT NULL DEFAULT ''"))
        if "body_synced" not in reply_columns:
            connection.execute(text("ALTER TABLE replies ADD COLUMN body_synced BOOLEAN NOT NULL DEFAULT FALSE"))
        message_columns = {column['name'] for column in inspect(connection).get_columns('messages')}
        if 'recorded_by' not in message_columns:
            connection.execute(text("ALTER TABLE messages ADD COLUMN recorded_by VARCHAR(320) NOT NULL DEFAULT ''"))
        if 'invitation_id' not in message_columns:
            connection.execute(text("ALTER TABLE messages ADD COLUMN invitation_id VARCHAR(36)"))


def initialise_database(engine: Engine, seed_mode: str | None = None, *, schema_locked=False) -> None:
    from prism.schema import schema_lock
    from prism.collaboration import initialise
    with nullcontext() if schema_locked else schema_lock(engine):
        metadata.create_all(engine)
        _ensure_compatibility_columns(engine)
        if not schema_locked:
            # Store already initialises the shared coordination and response
            # schema under its own lock before calling this function.
            initialise(engine)
            from prism.responses import initialise as initialise_responses
            initialise_responses(engine)
    resolved_seed_mode = (seed_mode or 'none').strip().casefold()
    if resolved_seed_mode not in {"actual", "none"}:
        raise ValueError("CONTACT_SEED_MODE must be 'actual' or 'none'.")
    if resolved_seed_mode == "actual":
        raise ValueError('Legacy candidate loading is disabled. Import candidates in Candidates pool and apply the outreach-list changes.')
    return None








def _contact_dicts(engine: Engine, where_clauses: Iterable | None = None, fields=None) -> list[dict]:
    query = select(*(contacts.c[name] for name in fields)) if fields is not None else select(contacts)
    clauses = list(where_clauses or [])
    if clauses:
        query = query.where(and_(*clauses))
    query = query.order_by(
        contacts.c.contact_type,
        case((contacts.c.source_rank.is_not(None), 0), else_=1),
        contacts.c.source_rank, contacts.c.name, contacts.c.id,
    )
    with engine.begin() as connection:
        return [dict(row) for row in connection.execute(query).mappings().all()]


def get_contacts(
    engine: Engine,
    contact_type: str,
    status: str | None = None,
    search_text: str = "",
    active_only: bool = True,
    source_queue: str | None = None,
    fields=None,
) -> pd.DataFrame:
    _validate_contact_type(contact_type)
    clauses = []
    clauses.append(contacts.c.contact_type == contact_type)
    if status and status != "All":
        clauses.append(contacts.c.status == status)
    if active_only:
        clauses.append(contacts.c.active.is_(True))
    if source_queue is not None:
        clauses.append(contacts.c.source_queue == source_queue)
    rows = _contact_dicts(engine, clauses, fields=fields)
    frame = pd.DataFrame(rows)
    if frame.empty:
        return pd.DataFrame(columns=list(fields) if fields is not None else [column.name for column in contacts.columns])
    return filter_contact_frame(frame, search_text=search_text)


def filter_contact_frame(frame: pd.DataFrame, *, status: str | None = None, search_text: str = '') -> pd.DataFrame:
    """Filter an already loaded audience list without fetching its metadata twice."""
    if status and status != 'All':
        frame = frame[frame['status'].eq(status)]
    if search_text.strip():
        needle = search_text.strip().casefold()
        match = frame[["contact_id", "name", "organization", "country", "email"]].fillna("").astype(str).apply(
            lambda column: column.str.casefold().str.contains(needle, regex=False)
        )
        frame = frame[match.any(axis=1)]
    return frame.reset_index(drop=True)


def get_contacts_by_ids(engine: Engine, contact_ids: list[str], contact_type: str) -> pd.DataFrame:
    _validate_contact_type(contact_type)
    if not contact_ids:
        return pd.DataFrame(columns=[column.name for column in contacts.columns])
    rows = _contact_dicts(
        engine,
        [contacts.c.contact_id.in_(contact_ids), contacts.c.contact_type == contact_type],
    )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return pd.DataFrame(columns=[column.name for column in contacts.columns])
    order = {contact_id: index for index, contact_id in enumerate(contact_ids)}
    frame["_order"] = frame["contact_id"].map(order)
    return frame.sort_values("_order").drop(columns="_order").reset_index(drop=True)


EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
def blocked_delivery_addresses(engine: Engine) -> set[str]:
    """Cross-audience opt-outs and recorded hard bounces block every delivery mode."""
    with engine.connect() as connection:
        blocked = {str(value).strip().casefold() for value in connection.scalars(
            select(contacts.c.email).where((contacts.c.status == "Do not contact") | (contacts.c.suppression_status == "blocked"))
        ) if value}
        for row in connection.execute(select(messages.c.recipient_email, messages.c.error_message).where(messages.c.status == "Failed")):
            if re.search(r"550[ -]5\.1\.1|user unknown|mailbox (?:does not exist|not found)|invalid recipient", row.error_message or "", re.I):
                blocked.add(row.recipient_email.strip().casefold())
    return blocked


def import_contacts(*args, **kwargs):
    """Uploads and legacy import entry points are closed, including direct callers."""
    raise ValueError('Candidate imports are available only in Sourcing. Use Candidates pool; outreach updates immediately.')


def update_contact_status(
    engine: Engine,
    contact_ids: list[str],
    status: str,
    contact_type: str,
    response_status: str | None = None,
    *, expected_versions: dict | None = None,
    invitation_email: str | None = None,
    invitation_emails: dict[str, str] | None = None,
    _connection=None,
) -> None:
    _validate_contact_type(contact_type)
    status = stored_outreach_status(status)
    if status not in CONTACT_STATUSES:
        raise ValueError("Unsupported contact status.")
    values = {"status": status, "updated_at": utcnow()}
    if status == "Do not contact":
        values["suppression_status"] = "blocked"
    else:
        # Any selected status other than Do not contact restores this contact
        # to the recipient pool.
        # Delivery still rejects independently recorded hard-bounce addresses.
        values["suppression_status"] = ""
    if response_status is not None:
        values["response_status"] = response_status
    with (engine.begin() if _connection is None else nullcontext(_connection)) as connection:
        from prism.collaboration import lock, stamp
        from prism.access import cloud_mode, actor
        from prism.candidate_audit import CandidateAudit
        from sourcing.outreach_sync import decode_metadata
        if _connection is None:
            lock(connection, 'outreach')
        current = connection.execute(select(contacts.c.contact_id, contacts.c.updated_at, contacts.c.email,
            contacts.c.name, contacts.c.source_metadata,
            contacts.c.active, contacts.c.source_queue, contacts.c.status, contacts.c.suppression_status).where(
            contacts.c.contact_id.in_(contact_ids), contacts.c.contact_type == contact_type)).mappings().all()
        if cloud_mode() and expected_versions is None:
            raise ValueError('Review the selected candidates before changing their status.')
        if expected_versions is not None and (len(current) != len(set(contact_ids)) or any(
                row['contact_id'] not in expected_versions or stamp(row['updated_at']) != stamp(expected_versions[row['contact_id']])
                for row in current)):
            raise ValueError('A selected candidate changed in another session. Refresh the table before updating the status.')
        if invitation_email is not None:
            if len(current) != 1:
                raise ValueError('This invitation no longer matches a current Outreach contact.')
            invitation_emails = {current[0]['contact_id']: invitation_email}
        if invitation_emails is not None:
            from sourcing.outreach_sync import QUEUES
            queue = QUEUES['founders' if contact_type == 'Founder' else 'judges']
            if invitation_emails.keys() != {row['contact_id'] for row in current} or any(
                    not row['active'] or row['source_queue'] != queue or row['email'].strip().casefold() !=
                    invitation_emails[row['contact_id']].strip().casefold() for row in current):
                raise ValueError('A selected invitation no longer matches a current Outreach contact.')
            if any(row['status'] == 'Do not contact' or row['suppression_status'] == 'blocked' for row in current):
                raise ValueError('A selected contact is blocked. Review the restriction in Outreach contacts.')
        connection.execute(
            update(contacts)
            .where(
                contacts.c.contact_id.in_(contact_ids),
                contacts.c.contact_type == contact_type,
            )
            .values(**values)
        )
        workspace = 'founders' if contact_type == 'Founder' else 'judges'
        audit_change = CandidateAudit(workspace, actor(), 'Outreach status control')
        after = outreach_status_label(status, values['suppression_status']) or 'Not invited'
        resolved = []
        for row in current:
            evidence = decode_metadata(row['source_metadata'])
            identifier = evidence.get('prism_candidate_id') or evidence.get('candidate_id') or row['contact_id']
            before = outreach_status_label(row['status'], row['suppression_status']) or 'Not invited'
            audit_change.outreach_status(identifier, row['name'], before, after)
            if status != 'Needs follow-up' and row['active'] and (
                    row['status'], row['suppression_status']) != (status, values['suppression_status']):
                resolved.append((row['contact_id'], row['email'].strip().lower()))
        if resolved:
            from prism.responses import resolve_follow_ups
            resolve_follow_ups(connection, contact_type, resolved)
        audit_change.write(connection)


def create_campaign(
    engine: Engine,
    campaign_ref: str,
    name: str,
    audience_type: str,
    subject_template: str,
    body_template: str,
    mode: str,
    *, prepared_at: datetime | None = None,
) -> int:
    _validate_contact_type(audience_type)
    if mode not in OUTLOOK_MODES:
        raise ValueError("Only user-confirmed Outlook outreach batches are supported.")
    with engine.begin() as connection:
        result = connection.execute(
            insert(campaigns).values(
                campaign_ref=campaign_ref,
                name=name,
                audience_type=audience_type,
                subject_template=subject_template,
                body_template=body_template,
                mode=mode,
                created_at=prepared_at or utcnow(),
            )
        )
        campaign_id = int(result.inserted_primary_key[0])
        from prism.access import actor
        from prism.collaboration import log
        log(connection, actor(), 'Outreach batch prepared', {'campaign_id': campaign_id, 'audience': audience_type})
        return campaign_id


def record_message(
    engine: Engine,
    campaign_id: int,
    contact_id: str,
    recipient_email: str,
    sender_email: str,
    subject: str,
    status: str,
    error_message: str = "",
    *, actor: str = 'local', expected_updated_at=None, invitation_id=None,
) -> None:
    if status not in {"Sent", "Failed"}:
        raise ValueError("Only real send results can be recorded.")
    from prism.access import auth_required, actor as current_actor
    if auth_required():
        actor = current_actor()
    now = utcnow()
    with engine.begin() as connection:
        from prism.collaboration import lock, log, stamp
        from prism.access import cloud_mode
        lock(connection, 'outreach')
        if status == 'Sent' and invitation_id and connection.scalar(select(messages.c.id).where(
                messages.c.invitation_id == invitation_id, messages.c.contact_id == contact_id,
                func.lower(messages.c.recipient_email) == recipient_email.strip().casefold(),
                messages.c.status == 'Sent').limit(1)):
            return  # The same invitation may already have been detected in Outlook.
        if connection.execute(select(messages.c.id).where(messages.c.campaign_id == campaign_id,
                messages.c.contact_id == contact_id, messages.c.status == status)).first():
            return  # A retried click must not add a second send record.
        campaign = connection.execute(
            select(campaigns.c.audience_type, campaigns.c.mode).where(campaigns.c.id == campaign_id)
        ).mappings().first()
        contact = connection.execute(
            select(contacts).where(
                contacts.c.contact_id == contact_id
            )
        ).mappings().first()
        if campaign is None or campaign["audience_type"] not in CONTACT_TYPES or contact is None:
            raise ValueError("Outreach batch or contact could not be validated.")
        if campaign["mode"] not in OUTLOOK_MODES:
            raise ValueError("A simulated outreach batch cannot record real send results.")
        if status != "Sent":
            raise ValueError("Outlook sends must be confirmed by the user.")
        unknown_classic_sender = campaign['mode'] == 'outlook_classic' and not sender_email.strip()
        if not unknown_classic_sender and not EMAIL_PATTERN.fullmatch(sender_email.strip()):
            raise ValueError("A confirmed Outlook send requires the actual From email address.")
        audience = str(campaign["audience_type"])
        if contact["contact_type"] != audience:
            raise ValueError(
                f"A {audience.lower()} outreach batch cannot include a {str(contact['contact_type']).lower()} contact."
            )
        if str(contact["email"]).strip().casefold() != str(recipient_email).strip().casefold():
            raise ValueError("Recipient email does not match the selected contact.")
        if contact['status'] == 'Do not contact' or contact['suppression_status'] == 'blocked':
            raise ValueError('This candidate is blocked from outreach.')
        if cloud_mode():
            if not contact['active']:
                raise ValueError('This candidate is no longer available for outreach.')
            if stamp(contact['updated_at']) != stamp(expected_updated_at):
                raise ValueError('This candidate changed or was contacted in another session. Review recipients again.')
        connection.execute(
            insert(messages).values(
                campaign_id=campaign_id,
                contact_id=contact_id,
                recipient_email=recipient_email,
                sender_email=sender_email,
                recorded_by=actor,
                subject=subject,
                status=status,
                sent_at=now,
                error_message=error_message,
                invitation_id=invitation_id if status == "Sent" else None,
            )
        )
        if status == "Sent":
            current_stage = outreach_status_label(contact['status'])
            next_stage = "Invited" if current_stage in {'', 'Invited', 'Needs follow-up'} else contact['status']
            connection.execute(
                update(contacts)
                .where(contacts.c.contact_id == contact_id)
                .values(status=next_stage, last_contacted_at=now, updated_at=now)
            )
        elif status == "Failed" and not outreach_status_label(contact['status']):
            connection.execute(
                update(contacts)
                .where(contacts.c.contact_id == contact_id)
                .values(status="Send failed", updated_at=now)
            )
        if invitation_id is not None and status == "Sent":
            from prism.responses import mark_sent
            mark_sent(connection, invitation_id, contact_id, audience, recipient_email, now, actor)
        log(connection, actor, 'Email marked sent' if status == 'Sent' else 'Email failed',
            {'campaign_id': campaign_id, 'contact_id': contact_id, 'sender': sender_email})


def dashboard_metrics(engine: Engine, contact_type: str, source_queue: str | None = None) -> dict[str, int]:
    frame = get_contacts(engine, contact_type, source_queue=source_queue)
    if frame.empty:
        return {"active": 0, "invited": 0, "follow_up": 0}
    return {
        "active": len(frame),
        "invited": int(frame["status"].isin(INVITED_STATUSES).sum()),
        "follow_up": int((frame["status"] == "Needs follow-up").sum()),
    }


def recent_activity(engine: Engine, contact_type: str, limit: int | None = 12) -> pd.DataFrame:
    _validate_contact_type(contact_type)
    query = (
        select(
            messages.c.sent_at,
            messages.c.status,
            messages.c.recipient_email,
            messages.c.sender_email,
            messages.c.recorded_by,
            messages.c.subject,
            messages.c.error_message,
            campaigns.c.mode,
            campaigns.c.campaign_ref,
            contacts.c.name,
            contacts.c.contact_type,
        )
        .select_from(
            messages.join(contacts, messages.c.contact_id == contacts.c.contact_id)
            .join(campaigns, messages.c.campaign_id == campaigns.c.id)
        )
        .where(
            contacts.c.contact_type == contact_type,
            campaigns.c.mode.in_(("graph", *OUTLOOK_MODES)),
            messages.c.status.in_(("Sent", "Failed")),
        )
        .order_by(messages.c.sent_at.desc())
        .limit(limit)
    )
    with engine.begin() as connection:
        rows = [dict(row) for row in connection.execute(query).mappings().all()]
    return pd.DataFrame(rows)
