"""Preview and record correspondence from a Copilot worksheet."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import re
import uuid
from zipfile import BadZipFile, ZipFile

import pandas as pd
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import delete, insert, select

from outreach.database import update_contact_status
from prism import outlook_messages, outlook_tracking, reply_tracker, responses
from prism.access import actor
from prism.collaboration import lock, log, stamp

MAX_ROWS = 1000
MAX_UPLOAD_MB = 5
REQUIRED = ('candidate email', 'original invitation subject', 'message date and time with time zone',
            'message type', 'suggested outreach status')
TYPE_DETAILS = {
    'sent invitation': ('Sent', responses.SENT_ACTION),
    'sent follow-up': ('Sent', responses.SENT_ACTION),
    'candidate reply': ('Replied', 'reply'),
    'automatic reply': ('Automatic reply', 'reply'),
    'delivery failed': ('Delivery failed', 'reply'),
}
OUTCOMES = {'Accepted': 'Accepted', 'Declined': 'Declined', 'Needs follow-up': 'Follow-up needed'}
VISIBLE_STATUSES = {status.casefold(): status for status in ('Invited', *OUTCOMES)}


def read_file(upload):
    if upload.getbuffer().nbytes > MAX_UPLOAD_MB * 1024**2:
        raise ValueError(f'Upload a file up to {MAX_UPLOAD_MB} MB.')
    upload.seek(0)
    try:
        if upload.name.casefold().endswith('.csv'):
            frame = pd.read_csv(upload, header=None, dtype=str, keep_default_na=False, nrows=MAX_ROWS + 2,
                                encoding='utf-8-sig')
        elif upload.name.casefold().endswith('.xlsx'):
            with ZipFile(upload) as archive:
                if sum(item.file_size for item in archive.infolist()) > 25 * 1024**2:
                    raise ValueError('The workbook is too large once opened. Save the correspondence as CSV.')
            upload.seek(0)
            frame = pd.read_excel(upload, header=None, dtype=str, keep_default_na=False, nrows=MAX_ROWS + 2,
                                  engine='openpyxl')
        else:
            raise ValueError('Choose a CSV or Excel (.xlsx) file.')
    except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError, UnicodeError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise ValueError('PRISM could not read the file. Save the table as UTF-8 CSV or as an Excel workbook.') from exc
    if frame.empty:
        raise ValueError('The file has no correspondence rows.')
    if len(frame) > MAX_ROWS + 1:
        raise ValueError(f'Import up to {MAX_ROWS:,} rows at a time.')
    headers = [' '.join(str(value).split()).casefold() for value in frame.iloc[0]]
    named = [header for header in headers if header]
    if len(set(named)) != len(named):
        raise ValueError('Column names must be unique.')
    missing = [header.capitalize() for header in REQUIRED if header not in headers]
    if missing:
        raise ValueError('Missing columns. ' + ', '.join(missing) + '.')
    records = [_parse(row_number, dict(zip(headers, map(str, values))))
               for row_number, values in enumerate(frame.iloc[1:].itertuples(index=False, name=None), start=2)
               if any(str(value).strip() for value in values)]
    if not records:
        raise ValueError('The file has no correspondence rows.')
    return records


def _parse(row_number, values):
    address = values['candidate email'].strip().casefold()
    subject = values['original invitation subject'].strip()
    kind = values['message type'].strip().casefold()
    proposed = values['suggested outreach status'].strip()
    status = VISIBLE_STATUSES.get(proposed.casefold(), '')
    notes = values.get('brief evidence', '').strip()
    date = values['message date and time with time zone'].strip()
    record = dict(row=row_number, name=values.get('candidate name', '').strip()[:200], email=address[:320],
                  subject=subject[:998], kind=kind[:60], status=status, notes=notes[:4000], date='',
                  location=outlook_messages.outlook_web_link(values.get('outlook message link', '').strip()),
                  mid=outlook_tracking._message_id(values.get('internet message-id', '')))
    error = ''
    if len(address) > 320 or not re.fullmatch(r'[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+', address):
        error = 'Enter one valid candidate email address.'
    elif not subject or len(subject) > 998:
        error = 'Enter the original invitation subject (up to 998 characters).'
    elif kind not in TYPE_DETAILS:
        error = 'Use a message type listed in the Copilot prompt.'
    elif proposed and not (kind == 'candidate reply' and status in OUTCOMES or kind == 'sent invitation' and status == 'Invited'):
        error = 'Use an outreach status allowed for this message type, or leave it blank.'
    else:
        try:
            date = re.sub(r'\s+(SGT|UTC)$', lambda match: '+08:00' if match[1].upper() == 'SGT' else '+00:00', date,
                          flags=re.I)
            record['date'] = responses._correspondence_date(datetime.fromisoformat(date), responses._now()) or ''
        except (ValueError, OverflowError):
            error = 'Enter a valid past message date and time with a UTC offset, such as +08:00.'
    return {**record, 'error': error}


def _eligible(engine, workspace, audience, conn=None):
    return [row for row in reply_tracker.list_rows(engine, workspace, audience, _connection=conn)
            if row['sent_at'] and row['current_contact']]


def _fits(record, invitation):
    if record['email'] != invitation['recipient_email'].strip().casefold():
        return False
    sent = stamp(invitation['sent_at'])
    if record['kind'] == 'sent invitation':
        # Manual send confirmation can be recorded after the original Outlook send.
        return abs(datetime.fromisoformat(record['date']) - datetime.fromisoformat(sent)) <= timedelta(days=1)
    return record['date'] >= sent


def _identifier(record, scope):
    identity = record['mid'] or record['location'] or record['date'] + ':' + record['kind']
    values = (scope, record['email'], outlook_tracking._subject(record['subject']), identity)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-copilot:' + json.dumps(values)))


def _existing_events(conn, invitation_ids):
    events = responses.events
    by_invitation = defaultdict(list)
    for event in conn.execute(select(events.c.invitation_id, events.c.received_at, events.c.source,
                           events.c.reply_status, events.c.outcome).where(events.c.invitation_id.in_(invitation_ids))).mappings():
        by_invitation[event['invitation_id']].append(event)
    return by_invitation


def _plan(conn, records, invitations, audience, *, forced=None):
    by_email = defaultdict(list)
    for invitation in invitations:
        by_email[invitation['recipient_email'].strip().casefold()].append(invitation)
    ids = {_identifier(record, audience) for record in records if not record['error']}
    recorded = set(conn.scalars(select(responses.events.c.id).where(responses.events.c.id.in_(ids))))
    matches = []
    for record in records:
        if record['error']:
            matches.append(dict(record=record, state='Invalid', reason=record['error']))
            continue
        identifier = _identifier(record, audience)
        if identifier in recorded:
            matches.append(dict(record=record, state='Duplicate', reason='This correspondence was already imported.'))
            continue
        candidates = [row for row in by_email[record['email']] if _fits(record, row) and
                      (row['id'] == forced if forced else outlook_tracking._subject(row['subject']) == outlook_tracking._subject(record['subject']))]
        if len(candidates) == 1:
            matches.append(dict(record=record, state='Ready', reason='', invitation=candidates[0], identifier=identifier))
        else:
            reason = 'Several invitations match this address and subject.' if candidates else 'No matching sent invitation was found.'
            matches.append(dict(record=record, state='Needs attention', reason=reason))
    existing = _existing_events(conn, {item['invitation']['id'] for item in matches if item['state'] == 'Ready'})
    seen = set()
    for item in matches:
        if item['state'] != 'Ready':
            continue
        record, invitation = item['record'], item['invitation']
        identifier = item['identifier']
        reply_status, action = TYPE_DETAILS[record['kind']]
        history = existing[invitation['id']]
        same = [event for event in history if event['received_at'] == record['date'] and event['reply_status'] == reply_status]
        classified = bool(record['status'] in OUTCOMES and same and
                          not any(event['outcome'] or event['source'] == 'copilot_import' for event in same))
        time_key = (invitation['id'], record['date'], reply_status)
        if identifier in seen or time_key in seen or (same and not classified):
            item.update(state='Duplicate', reason='The correspondence is already recorded or repeated in this file.')
            continue
        seen.update((identifier, time_key))
        if classified:
            action = responses.COPILOT_DECISION_ACTION
            item['reason'] = 'Adds a classification to the existing reply.'
        latest_reply = max((event['received_at'] for event in history if event['reply_status'] == 'Replied'), default='')
        if record['status'] in OUTCOMES and (record['date'] < latest_reply or invitation['contact_status'] not in ('Invited', 'Needs follow-up')):
            item['reason'] = ' '.join(filter(None, [item['reason'], 'The current outreach status is kept.']))
        item.update(reply_status=reply_status, action=action, latest_reply=latest_reply)
    return matches


def preview(engine, workspace, audience, records):
    with engine.connect() as conn:
        return _plan(conn, records, _eligible(engine, workspace, audience, conn), audience)


def _record_ready(engine, conn, audience, items, owner):
    changes = {}
    for item in sorted(items, key=lambda item: item['record']['date']):
        record, target = item['record'], item['invitation']
        if target['revision'] is None and conn.scalar(select(responses.invitations.c.id).where(responses.invitations.c.id == target['id'])) is None:
            reply_tracker.open_historical_send(engine, audience, target['message_id'], target['id'], _connection=conn)
        invitation = conn.execute(select(responses.invitations).where(responses.invitations.c.id == target['id'])).mappings().one()
        status = record['status']
        follow_up = (item['reply_status'] == 'Replied' and status in ('', 'Needs follow-up')) or item['reply_status'] == 'Delivery failed'
        responses.record(engine, invitation['id'], reply_status=item['reply_status'],
            outcome=OUTCOMES.get(status, ''), notes=record['notes'],
            follow_up=follow_up, received_at=datetime.fromisoformat(record['date']), request_id=item['identifier'],
            expected_revision=invitation['revision'], action=item['action'], imported=True, _connection=conn)
        if record['location']:
            conn.execute(insert(outlook_tracking.message_links).values(event_id=item['identifier'], owner=owner,
                                                                        location=record['location'], device_id=''))
        if status in OUTCOMES and record['date'] >= item['latest_reply']:
            latest = responses._latest(conn, invitation['contact_id'], audience)
            if latest['id'] == invitation['id']:
                changes[invitation['contact_id']] = (invitation['recipient_email'], status)
    updated = 0
    for contact_id, (email, status) in changes.items():
        contact = responses._contact(conn, contact_id, audience)
        if contact['status'] in ('Invited', 'Needs follow-up') and contact['status'] != status and contact['suppression_status'] != 'blocked':
            update_contact_status(engine, [contact_id], status, audience, expected_versions={contact_id: contact['updated_at']},
                                  invitation_email=email, _connection=conn)
            updated += 1
    return updated


def commit(engine, workspace, audience, planned):
    owner = actor()
    review = responses.import_review
    counters = Counter()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        current = _plan(conn, [item['record'] for item in planned], _eligible(engine, workspace, audience, conn), audience)
        ready = []
        for previous, item in zip(planned, current, strict=True):
            state = item['state']
            if state == 'Ready' and (previous['state'] != 'Ready' or previous['invitation']['id'] != item['invitation']['id']):
                state = 'Needs attention'
                item['reason'] = 'The matching invitation changed after preview.'
            record = item['record']
            identifier = _identifier(record, owner + ':' + audience)
            if state == 'Ready':
                ready.append(item)
                conn.execute(delete(review).where(review.c.id == identifier))
            if state == 'Needs attention' and not conn.scalar(select(review.c.id).where(review.c.id == identifier)):
                conn.execute(insert(review).values(id=identifier, owner=owner, audience=audience,
                    payload=json.dumps(record), reason=item['reason'], created_at=responses._now().isoformat()))
            if state == 'Duplicate':
                conn.execute(delete(review).where(review.c.id == identifier))
            counters[state] += 1
        counters['Statuses updated'] = _record_ready(engine, conn, audience, ready, owner)
        log(conn, owner, 'Correspondence file imported', {'workspace': workspace, 'counts': dict(counters)})
    return counters


def review_rows(engine, audience):
    review = responses.import_review
    with engine.connect() as conn:
        return [{**row, 'record': json.loads(row['payload'])} for row in conn.execute(select(review)
                .where(review.c.owner == actor(), review.c.audience == audience).order_by(review.c.created_at.desc())).mappings()]


def review_choices(engine, workspace, audience, record):
    return {row['id']: row for row in _eligible(engine, workspace, audience) if _fits(record, row)}


def resolve_review(engine, workspace, audience, identifier, target=None):
    owner = actor()
    review = responses.import_review
    match = (review.c.id == identifier, review.c.owner == owner, review.c.audience == audience)
    with engine.begin() as conn:
        lock(conn, 'outreach')
        payload = conn.scalar(select(review.c.payload).where(*match))
        if payload is None:
            raise ValueError('This row is no longer awaiting review.')
        if target is not None:
            record = json.loads(payload)
            item, = _plan(conn, [record], _eligible(engine, workspace, audience, conn), audience, forced=target)
            if item['state'] == 'Ready':
                _record_ready(engine, conn, audience, [item], owner)
            elif item['state'] != 'Duplicate':
                raise ValueError('This invitation no longer matches the candidate email and message date.')
        conn.execute(delete(review).where(*match))
        log(conn, owner, 'Imported correspondence linked' if target else 'Imported correspondence dismissed',
            {'workspace': workspace, 'review_id': identifier})
