"""Prefer an existing individual address, keeping evidence tied to each mailbox."""
from .contact_actions import MAILBOX_FIELDS, individual_mailbox


def prefer_individual(row, *others):
    if individual_mailbox(row):
        return row
    choices = [record for record in others if record]
    choices += [record for record in row.get('email_alternatives', []) if isinstance(record, dict)]
    address = str(row.get('email') or '').strip().casefold()
    selected = next((record for record in choices if individual_mailbox(record)
        and str(record.get('email') or '').strip().casefold() != address), None)
    if not selected:
        return row
    result = dict(row)
    defaults = {'verification_status': 'not_checked', 'ownership_status': 'unknown'}
    for field in MAILBOX_FIELDS:
        result[field] = selected.get(field, defaults.get(field, ''))
    alternatives, seen = [], {str(result['email']).strip().casefold()}
    for record in [row, *row.get('email_alternatives', []), *selected.get('email_alternatives', [])]:
        if not isinstance(record, dict):
            continue
        key = str(record.get('email') or '').strip().casefold()
        if key and key not in seen:
            seen.add(key)
            alternatives.append({field: record[field] for field in MAILBOX_FIELDS if field in record})
    result['email_alternatives'] = alternatives
    result['email_selection_reason'] = 'Individual mailbox preferred over generic mailbox'
    # An address preference never cancels a person-level opt-out.
    if any(record.get('suppressed') or record.get('status') == 'Do not contact' for record in [row, *choices]):
        result.update(suppressed=True, status='Do not contact')
    return result


def apply_preferences(store, actor='local'):
    """Apply the user's policy to existing records after a caller saves a backup."""
    import uuid
    from sqlalchemy import select, update
    from .domain import now
    from .store import activity, candidates, jobs, locks, outreach
    counts = {}
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        if conn.execute(select(jobs.c.id).where(jobs.c.status.in_(['queued', 'running'])).limit(1)).first():
            raise ValueError('Wait for active searches to finish before updating mailbox preferences.')
        for workspace in ('founders', 'judges'):
            loaded = {table.name: {r['id']: store.decode(r) for r in conn.execute(select(table).where(table.c.workspace == workspace)).mappings()}
                      for table in (candidates, outreach)}
            changed = {'pool_addresses_changed': 0, 'outreach_addresses_changed': 0}
            for table, other, counter in ((candidates, outreach, 'pool_addresses_changed'), (outreach, candidates, 'outreach_addresses_changed')):
                for identifier, row in loaded[table.name].items():
                    if row.get('deleted_at'):
                        continue
                    preferred = prefer_individual(row, loaded[other.name].get(identifier))
                    preferred = {**preferred, 'ownership_check_required': False,
                        'sourcing_contact_policy': 'individual-preferred-no-ownership-v1'}
                    if preferred.get('email') != row.get('email'):
                        changed[counter] += 1
                        preferred['email_preference_history'] = [*row.get('email_preference_history', []), {
                            'at': now(), 'actor': actor, 'before': {k: row[k] for k in MAILBOX_FIELDS if k in row},
                            'selected': preferred.get('email'), 'reason': 'Individual mailbox preferred over generic mailbox'}]
                    store._put(conn, table, workspace, preferred, expected=row['_revision'])
            store._put(conn, activity, workspace, {'id': str(uuid.uuid4()), 'at': now(), 'actor': actor,
                'title': 'Individual mailbox preference applied', 'detail':
                f"{changed['pool_addresses_changed']} pool and {changed['outreach_addresses_changed']} outreach addresses changed. "
                'Alternative addresses retained; manual ownership confirmation is no longer required.'})
            counts[workspace] = changed
    return counts
