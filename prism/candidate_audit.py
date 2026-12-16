"""Structured audit entries for committed Candidates pool and outreach changes."""
from collections import defaultdict
import re
from urllib.parse import urlsplit, urlunsplit

from .collaboration import log


APPENDED = 'Candidates appended'
PROFILE = 'Candidate profile edited'
READINESS = 'Candidate status changed'
OUTREACH = 'Outreach status changed'
OUTREACH_ADDED = 'Candidates added to outreach'
OUTREACH_REMOVED = 'Candidates removed from outreach'
ACTIONS = (APPENDED, PROFILE, READINESS, OUTREACH, OUTREACH_ADDED, OUTREACH_REMOVED)

PROFILE_FIELDS = {
    'name': 'Name', 'organization': 'Organisation', 'title': 'Role', 'country': 'Country/region',
    'sector': 'Sector', 'email': 'Email', 'phone': 'Phone', 'company_email': 'Organisation email',
    'linkedin_url': 'LinkedIn page', 'profile_url': 'Personal profile', 'organization_url': 'Organisation website',
    'discovery_source_name': 'Source', 'discovery_source_url': 'Source URL',
    'source_review_required': 'Source needs review', 'email_origin': 'Email source',
    'verification_status': 'Email verification', 'founder_discovery_status': 'Founder identification',
    'judge_category': 'Judge category', 'judge_category_reviewed': 'Judge category reviewed',
    'student_status': 'Student status', 'declared_graduation': 'Graduation year',
    'graduated_after_cutoff': 'Graduated on or after 31 March 2022', 'eligibility_founder': 'Qualifying founder',
    'reported_experience_years': 'Relevant experience (years)', 'reported_total_experience_years': 'Total experience (years)',
    'eligibility_label': 'Eligibility', 'eligibility_review_notes': 'Eligibility notes', 'remark': 'Remark',
}
RESEARCH_FIELDS = {
    'founder_eligibility': ('Founder education', ('name', 'status', 'university', 'degree', 'start_date', 'graduation_year', 'graduation_date',
                                                'dropout_date', 'study_mode', 'reviewed')),
    'judge_experience': ('Judge experience', ('role', 'organization', 'category', 'start_date', 'end_date',
                                              'reported_years', 'experience_scope', 'ongoing', 'reviewed')),
}
PRIVATE_FIELDS = {'email', 'phone', 'company_email', 'eligibility_review_notes', 'remark'}
EMAIL = re.compile(r'[^\s<>(),;:"/]+@[^\s<>(),;:"/]+\.[a-z]{2,}', re.I)


def safe_text(value):
    return EMAIL.sub('[email hidden]', '' if value is None else str(value))


def display_value(field, value):
    if field in PRIVATE_FIELDS:
        return '[hidden]' if value else ''
    if field.endswith('_url') and isinstance(value, str):
        try:
            parts = urlsplit(value)
            value = urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '', ''))
        except ValueError:
            return '[URL hidden]'
    if field in {'student_status', 'graduated_after_cutoff'} and value:
        return str(value).replace('_', ' ').capitalize()
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    return safe_text(value)


def research_value(value, keys):
    return [tuple(item.get(key) for key in keys) for item in value or [] if isinstance(item, dict)]


def research_summary(records, keys):
    return '\n'.join(' · '.join(display_value(key, value) for key, value in zip(keys, record)
                                if value is not None and value != '') for record in records)


def mailbox_label(row):
    from sourcing.readiness import individual_mailbox
    if individual_mailbox(row):
        return 'Individual'
    return 'Shared / role' if row.get('email_type') == 'role_shared' else 'Unclear'


def candidate_summary(row):
    return {'id': row['id'], 'name': safe_text(row.get('name') or row.get('organization')),
            'source': safe_text(row.get('discovery_source_name') or row.get('source_name'))}


def profile_changes(before, after):
    fields = []
    for key, label in PROFILE_FIELDS.items():
        old, new = before.get(key), after.get(key)
        if old != new and (old not in (None, '', False) or new not in (None, '', False)):
            fields.append({'field': label, 'before': display_value(key, old), 'after': display_value(key, new)})
    if (old_mailbox := mailbox_label(before)) != (new_mailbox := mailbox_label(after)):
        fields.append({'field': 'Mailbox type', 'before': old_mailbox, 'after': new_mailbox})
    if (old_review := bool(before.get('source_reviewed_at'))) != (new_review := bool(after.get('source_reviewed_at'))):
        fields.append({'field': 'Discovery source reviewed', 'before': display_value('', old_review),
                       'after': display_value('', new_review)})
    for key, (label, keys) in RESEARCH_FIELDS.items():
        old, new = (research_value(row.get(key), keys) for row in (before, after))
        if old != new:
            fields.append({'field': label, 'before': research_summary(old, keys), 'after': research_summary(new, keys)})
    return fields


def readiness_change(before, after):
    from sourcing.domain import candidate_status
    old, new = candidate_status(before), candidate_status(after)
    return [{'field': 'Candidate readiness', 'before': old, 'after': new}] if old != new else []


STATUS_FIELDS = {'status': ('Outreach status', 'Not contacted'), 'response_status': ('Reply status', 'No reply')}
SOURCE_FIELDS = {'name': 'Name', 'url': 'URL', 'country': 'Country/region', 'remark': 'Remark'}


def saved_changes(kind, before, after):
    """Fields to summarise for one source, candidate or outreach save, with contact data hidden."""
    if before is None:
        return [('New records', '', '')]
    if kind == 'sources':
        fields = [{'field': label, 'before': display_value(key, before.get(key)), 'after': display_value(key, after.get(key))}
                  for key, label in SOURCE_FIELDS.items() if str(before.get(key) or '') != str(after.get(key) or '')]
        timestamps = {'last_searched_at': 'Last searched'}
    else:
        # Statuses lead the summary because they identify an automatic refresh.
        fields = [{'field': label, 'before': safe_text(before.get(key) or default), 'after': safe_text(after.get(key) or default)}
                  for key, (label, default) in STATUS_FIELDS.items() if (before.get(key) or default) != (after.get(key) or default)]
        fields += profile_changes(before, after)
        if kind == 'candidates':
            fields += readiness_change(before, after)
        timestamps = {'last_contacted_at': 'Last contacted'}
    changes = [(row['field'], row['before'][:200], row['after'][:200]) for row in fields]
    return changes + [(label, '', '') for key, label in timestamps.items() if str(before.get(key) or '') != str(after.get(key) or '')]


class CandidateAudit:
    """Collect the before and after values for one operation in its write transaction."""

    def __init__(self, workspace, actor, origin, *, automated=False, run_id=''):
        self.workspace = workspace
        self.actor = actor
        self.origin = origin
        self.automated = automated
        self.run_id = run_id
        self.candidates = {}
        self.outreach = []

    def capture(self, before, after):
        identifier = after['id']
        first = self.candidates.get(identifier, (before, None))[0]
        self.candidates[identifier] = (first, after)

    def outreach_status(self, identifier, name, before, after):
        if before != after:
            self.outreach.append({'id': identifier, 'name': safe_text(name),
                'fields': [{'field': 'Outreach status', 'before': before, 'after': after}]})

    def _log(self, conn, event, entries):
        for entry in entries:
            log(conn, self.actor, event, {'workspace': self.workspace, 'origin': safe_text(self.origin),
                'applied_by': 'PRISM' if self.automated else 'User', 'run_id': self.run_id, 'candidates': [entry]})

    def write_outreach_membership(self, conn, records, *, added):
        """Put membership and its related changes in one entry per candidate."""
        entries = []
        before_list, after_list = ('Outside outreach list', 'On outreach list') if added else (
            'On outreach list', 'Outside outreach list')
        for row in records:
            before, after = self.candidates.get(row['id'], (None, None))
            fields = [{'field': 'Outreach list membership', 'before': before_list, 'after': after_list}]
            if before is not None:
                fields.extend(readiness_change(before, after))
                fields.extend(profile_changes(before, after))
            entries.append({**candidate_summary(after or row), 'fields': fields})
        self._log(conn, OUTREACH_ADDED if added else OUTREACH_REMOVED, entries)

    def write(self, conn):
        groups = defaultdict(list)
        for before, after in self.candidates.values():
            entry = candidate_summary(after)
            if before is None:
                groups[APPENDED].append(entry)
                continue
            profile = profile_changes(before, after)
            readiness = readiness_change(before, after)
            if profile or readiness:
                groups[PROFILE if profile else READINESS].append({**entry, 'fields': [*profile, *readiness]})
        if self.outreach:
            groups[OUTREACH] = self.outreach
        for event, entries in groups.items():
            self._log(conn, event, entries)
