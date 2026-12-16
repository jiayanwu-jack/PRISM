"""Audience-specific invitation templates, with custom templates saved in SQLite."""

from sqlalchemy import Boolean, Column, DateTime, Integer, MetaData, String, Table, Text, UniqueConstraint, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from .config import CONTACT_TYPES
from .database import utcnow
from .templates import MESSAGE_TEMPLATES, render_template


saved_templates = Table(
    "saved_message_templates", MetaData(),
    Column("id", Integer, primary_key=True),
    Column("audience", String(16), nullable=False),
    Column("name", String(255), nullable=False),
    Column("name_key", String(255), nullable=False),
    Column("subject", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("audience", "name_key", name="uq_saved_template_name"),
)

starter_overrides = Table(
    "starter_message_template_overrides", MetaData(),
    Column("audience", String(16), primary_key=True),
    Column("template_id", String(255), primary_key=True),
    Column("label", String(255), nullable=False),
    Column("subject", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("deleted", Boolean, nullable=False, default=False),
)

STARTER_TEMPLATES = {
    "Founder": {"Founder invitation": "Invite founders"},
    "Judge": {
        "Judge invitation": "Invite new judges",
        "Returning judge invitation": "Invite past judges",
    },
}


def list_message_templates(engine, audience: str) -> dict[str, dict]:
    if audience not in CONTACT_TYPES:
        raise ValueError("Choose a founders or judges workspace.")
    from prism.schema import schema_lock
    from sqlalchemy import inspect
    if not all(inspect(engine).has_table(name) for name in
               ('saved_message_templates', 'starter_message_template_overrides', 'prism_mutexes')):
        with schema_lock(engine):
            from prism.collaboration import initialise
            initialise(engine)
            saved_templates.create(engine, checkfirst=True)
            starter_overrides.create(engine, checkfirst=True)
    templates = {
        key: {**MESSAGE_TEMPLATES[key], "label": label}
        for key, label in STARTER_TEMPLATES[audience].items()
    }
    with engine.connect() as connection:
        overrides = connection.execute(select(starter_overrides).where(
            starter_overrides.c.audience == audience,
        )).mappings()
        for row in overrides:
            if row["deleted"]:
                templates.pop(row["template_id"], None)
            else:
                templates[row["template_id"]] = {
                    "label": row["label"], "subject": row["subject"], "body": row["body"],
                }
        rows = connection.execute(select(saved_templates).where(
            saved_templates.c.audience == audience,
        ).order_by(saved_templates.c.name_key)).mappings()
        for row in rows:
            templates[f"custom:{row['id']}"] = {
                "label": row["name"], "subject": row["subject"], "body": row["body"],
            }
    return templates


def _validate_template(engine, audience: str, name: str, subject: str, body: str, template_id: str | None = None) -> tuple[str, str, str]:
    name, subject, body = name.strip(), subject.strip(), body.strip()
    if not name or not subject or not body:
        raise ValueError("Enter a template name, subject and message.")
    templates = list_message_templates(engine, audience)
    if name.casefold() in {template["label"].casefold() for key, template in templates.items() if key != template_id}:
        raise ValueError("A template with this name already exists. Choose a different name.")
    try:
        render_template(subject, {})
        render_template(body, {})
    except (ValueError, KeyError, IndexError, AttributeError) as exc:
        raise ValueError("Check the personalisation placeholders. Use {first_name}, {name}, {organization}, {country} or {contact_id}.") from exc
    return name, subject, body


def save_message_template(engine, audience: str, name: str, subject: str, body: str) -> str:
    from prism.access import require_admin, actor
    from prism.collaboration import lock, log
    require_admin()
    name, subject, body = _validate_template(engine, audience, name, subject, body)
    try:
        with engine.begin() as connection:
            lock(connection, 'templates')
            name, subject, body = _validate_template(engine, audience, name, subject, body)
            result = connection.execute(insert(saved_templates).values(
                audience=audience, name=name, name_key=name.casefold(), subject=subject, body=body,
                created_at=utcnow(),
            ))
            log(connection, actor(), 'Template created', {'audience': audience, 'name': name})
            return f"custom:{result.inserted_primary_key[0]}"
    except IntegrityError as exc:
        raise ValueError("A template with this name already exists. Choose a different name.") from exc


def update_message_template(engine, audience: str, template_id: str, name: str, subject: str, body: str, *, expected=None) -> None:
    from prism.access import require_admin, actor, cloud_mode
    from prism.collaboration import lock, log
    require_admin()
    templates = list_message_templates(engine, audience)
    if template_id not in templates:
        raise ValueError("This template is no longer available in this workspace.")
    name, subject, body = _validate_template(engine, audience, name, subject, body, template_id)
    try:
        with engine.begin() as connection:
            lock(connection, 'templates')
            current = list_message_templates(engine, audience).get(template_id)
            if (cloud_mode() and expected is None) or (expected is not None and current != expected):
                raise ValueError('This template changed in another session. Select it again before saving.')
            name, subject, body = _validate_template(engine, audience, name, subject, body, template_id)
            if template_id in STARTER_TEMPLATES[audience]:
                _save_starter_override(connection, audience, template_id, name, subject, body, deleted=False)
            else:
                connection.execute(update(saved_templates).where(
                    saved_templates.c.id == int(template_id.removeprefix("custom:")),
                    saved_templates.c.audience == audience,
                ).values(name=name, name_key=name.casefold(), subject=subject, body=body))
            log(connection, actor(), 'Template changed', {'audience': audience, 'template_id': template_id, 'name': name})
    except IntegrityError as exc:
        raise ValueError("A template with this name already exists. Choose a different name.") from exc


def delete_message_template(engine, audience: str, template_id: str, *, expected=None) -> None:
    from prism.access import require_admin, actor, cloud_mode
    from prism.collaboration import lock, log
    require_admin()
    templates = list_message_templates(engine, audience)
    if template_id not in templates:
        raise ValueError("This template is no longer available in this workspace.")
    with engine.begin() as connection:
        lock(connection, 'templates')
        current = list_message_templates(engine, audience).get(template_id)
        if (cloud_mode() and expected is None) or (expected is not None and current != expected):
            raise ValueError('This template changed in another session. Select it again before deleting.')
        if template_id in STARTER_TEMPLATES[audience]:
            template = templates[template_id]
            _save_starter_override(connection, audience, template_id, template["label"], template["subject"], template["body"], deleted=True)
        else:
            connection.execute(delete(saved_templates).where(
                saved_templates.c.id == int(template_id.removeprefix("custom:")),
                saved_templates.c.audience == audience,
            ))
        log(connection, actor(), 'Template deleted', {'audience': audience, 'template_id': template_id,
                                                      'name': templates[template_id]['label']})


def _save_starter_override(connection, audience: str, template_id: str, name: str, subject: str, body: str, *, deleted: bool) -> None:
    clauses = (starter_overrides.c.audience == audience, starter_overrides.c.template_id == template_id)
    values = dict(label=name, subject=subject, body=body, deleted=deleted)
    if connection.scalar(select(starter_overrides.c.template_id).where(*clauses)):
        connection.execute(update(starter_overrides).where(*clauses).values(**values))
    else:
        connection.execute(insert(starter_overrides).values(audience=audience, template_id=template_id, **values))
