"""Fictitious correspondence for the isolated PRISM Test database."""
import hashlib
import json
import uuid
from datetime import timedelta

from sqlalchemy import insert, select, update

from outreach.database import campaigns, contacts, messages
from outreach.reliability import source_evidence
from prism import outlook_tracking as tracking, responses
from prism.access import actor, cloud_mode
from prism.collaboration import lock, log
from prism.testing import is_test_instance, validate_test_url
from sourcing.config import AUDIENCES
from sourcing.outreach_sync import QUEUES
from sourcing.store import candidates, locks, outreach

SCENARIOS = {
    'awaiting': ('Awaiting reply', '', False, ''),
    'interested': ('Replied', 'Interested', True, 'I am interested. Could you confirm the dates?'),
    'automatic': ('Automatic reply', '', False, 'I am away this week and will reply when I return.'),
    'bounce': ('Delivery failed', '', True, 'The mailbox is temporarily unavailable.'),
    'review': ('', '', False, 'This reply came from another address.'),
}
SIMULATIONS = ('Human reply', 'Automatic reply', 'Delivery failed', 'Reply that needs matching')


def require_test_database(engine):
    if not is_test_instance():
        raise ValueError('Sample correspondence is available only in PRISM Test.')
    validate_test_url(engine.url, cloud=cloud_mode())


def _sample(workspace, scenario):
    tag = f'prism-test-replies-{workspace}-{scenario}'
    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, tag))
    return tag, identifier, f'{scenario}.{workspace}@prism-test.invalid'


def is_sample_invitation(row, workspace):
    return any((row['id'], row['recipient_email']) == _sample(workspace, case)[1:] for case in SCENARIOS)


def _add_review(conn, invitation, owner, now, key):
    device = str(uuid.uuid5(uuid.NAMESPACE_URL, 'prism-test-fictitious-correspondence'))
    if not conn.scalar(select(tracking.devices.c.id).where(tracking.devices.c.id == device)):
        # This disabled record only supplies provenance for the existing review queue.
        conn.execute(insert(tracking.devices).values(id=device, owner=owner, secret='', active=False,
            created_at=now.isoformat(), status='PRISM Test sample messages'))
    payload = {'message_id': '<' + key + '@prism-test.invalid>', 'sender': 'alternate@prism-test.invalid',
               'subject': 'Re: ' + invitation['subject'], 'received_at': now.isoformat(), 'automatic': False,
               'delivery_failure': False, 'mailbox': 'PRISM Test sample inbox'}
    conn.execute(insert(tracking.inbox).values(id=key, device_id=device, payload=json.dumps(payload),
        suggestions=json.dumps([invitation['id']]), state='review', reason='Fictitious reply from an alternate address.',
        created_at=now.isoformat()))


def load_samples(store, workspace):
    require_test_database(store.engine)
    owner = actor()
    audience = AUDIENCES[workspace]
    now = responses._now()
    count = 0
    batch = None
    with store.engine.begin() as conn:
        conn.execute(update(locks).where(locks.c.id == 'usage').values(value=locks.c.value + 1))
        lock(conn, 'outreach')
        for offset, (scenario, (status, outcome, follow_up, notes)) in enumerate(SCENARIOS.items()):
            tag, invitation_id, email = _sample(workspace, scenario)
            if conn.scalar(select(responses.invitations.c.id).where(responses.invitations.c.id == invitation_id)):
                continue
            name = 'Sample ' + audience + ' ' + scenario.title()
            profile = {'id': tag, 'name': name, 'organization': 'Fictitious PRISM Test Organisation',
                       'email': email, 'fictitious': True}
            profile_exists = conn.scalar(select(candidates.c.id).where(candidates.c.workspace == workspace, candidates.c.id == tag))
            if not profile_exists:
                store._put(conn, candidates, workspace, profile)
                store._put(conn, outreach, workspace, profile)
            contact = conn.execute(select(contacts.c.contact_id, contacts.c.status, contacts.c.source_metadata).where(
                contacts.c.email == email, contacts.c.contact_type == audience, contacts.c.active.is_(True),
                contacts.c.source_queue == QUEUES[workspace])).mappings().one_or_none()
            if not contact or source_evidence(contact).get('prism_candidate_id') != tag:
                continue
            if batch is None:
                batch_ref = 'test-replies-' + workspace
                batch = conn.scalar(select(campaigns.c.id).where(campaigns.c.campaign_ref == batch_ref))
                if batch is None:
                    batch = conn.execute(insert(campaigns).values(campaign_ref=batch_ref, name='Fictitious reply examples',
                        audience_type=audience, subject_template='', body_template='', mode='outlook_classic',
                        created_at=now)).inserted_primary_key[0]
            sent = now - timedelta(days=2, minutes=offset)
            subject = f'PRISM Test sample invitation · {scenario.title()}'
            invitation = dict(id=invitation_id, draft_key=hashlib.sha256(tag.encode()).hexdigest(),
                contact_id=contact['contact_id'], contact_type=audience, recipient_email=email, name=name,
                organization=profile['organization'], subject=subject, created_by=owner, created_at=sent.isoformat(),
                sent_at=sent.isoformat(), expires_at=(now + timedelta(days=180)).isoformat(), revision=0)
            conn.execute(insert(responses.invitations).values(**invitation))
            conn.execute(insert(messages).values(campaign_id=batch, invitation_id=invitation_id, contact_id=contact['contact_id'],
                recipient_email=email, recorded_by=owner, subject=subject, status='Sent', sent_at=sent))
            if contact['status'] in {'Not contacted', 'Ready'}:
                conn.execute(update(contacts).where(contacts.c.contact_id == contact['contact_id']).values(
                    status='Invited', last_contacted_at=sent, updated_at=now))
            received = sent + timedelta(hours=5)
            if scenario == 'review':
                _add_review(conn, invitation, owner, received, hashlib.sha256((tag + ':review').encode()).hexdigest())
            elif status in responses.REPLY_STATUSES:
                conn.execute(insert(responses.events).values(id=str(uuid.uuid4()), invitation_id=invitation_id,
                    source='simulation', actor=owner, action='reply', received_at=received.isoformat(),
                    recorded_at=received.isoformat(), reply_status=status, outcome=outcome, notes=notes, follow_up=follow_up))
                conn.execute(update(responses.invitations).where(responses.invitations.c.id == invitation_id).values(revision=1))
                responses._project(conn, contact['contact_id'], audience, candidate_reply=invitation_id)
            count += 1
        if count:
            log(conn, owner, 'Fictitious replies loaded', {'workspace': workspace, 'invitations': count})
    return count


def simulate_reply(engine, workspace, invitation_id, scenario, revision):
    require_test_database(engine)
    owner = actor()
    with engine.begin() as conn:
        lock(conn, 'outreach')
        row = conn.execute(select(responses.invitations).where(responses.invitations.c.id == invitation_id,
            responses.invitations.c.contact_type == AUDIENCES[workspace])).mappings().first()
        if not row or not is_sample_invitation(row, workspace) or not row['sent_at']:
            raise ValueError('Choose a sample invitation to simulate a reply.')
        contact = responses._contact(conn, row['contact_id'], row['contact_type'])
        if contact['email'] != row['recipient_email'] or row['revision'] != revision:
            raise ValueError('This invitation changed. Reopen it before simulating a reply.')
        if scenario not in SIMULATIONS:
            raise ValueError('Choose a reply to simulate.')
        if scenario == 'Reply that needs matching':
            _add_review(conn, row, owner, responses._now(), hashlib.sha256(uuid.uuid4().bytes).hexdigest())
            return 'Fictitious reply added to Replies to review.'
        latest = responses._last_event(conn, invitation_id)
    status = 'Replied' if scenario == 'Human reply' else scenario
    if latest and latest['reply_status'] == 'Replied' and status != 'Replied':
        raise ValueError('Choose a sample without a human reply to simulate this notice.')
    responses.record(engine, invitation_id, reply_status=status,
        outcome=(latest['outcome'] if latest and status == 'Replied' else ''),
        notes='Fictitious correspondence generated in PRISM Test.', follow_up=status != 'Automatic reply',
        request_id=str(uuid.uuid4()), expected_revision=revision, simulated=True)
    return 'Fictitious reply recorded.'
