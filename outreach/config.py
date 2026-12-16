"""PRISM's local outreach configuration; no connected mailbox or inbox access."""
from prism.runtime import APP_DIR, OUTREACH_DIR as DATA_DIR, OUTREACH_PATH, active_database_url, legacy_data_dir

TEST_MODE = False
APP_TITLE = 'PRISM'
EVENT_YEAR = 2027
DATABASE_URL = active_database_url()
PACKAGED_GEOGRAPHY_PATH = APP_DIR / 'assets/contact_geography.csv'
CONTACT_SEED_MODE = 'none'
TASK1_FOUNDERS_PATH = legacy_data_dir('task1_startup_sourcing_system') / 'founders.csv'
_TASK2_DATA_DIR = legacy_data_dir('task2_judge_sourcing_system')
TASK2_CANDIDATES_PATH = _TASK2_DATA_DIR / 'candidates_input.csv'
TASK2_PREVIOUS_JUDGES_PATH = _TASK2_DATA_DIR / 'previous_judges.csv'
TASK2_ORG_DOMAINS_PATH = _TASK2_DATA_DIR / 'org_domains.csv'
CONTACT_TYPES = ('Founder', 'Judge')
OUTREACH_STATUSES = ('Invited', 'Needs follow-up', 'Accepted', 'Declined', 'Outreach blocked')
INVITED_STATUSES = ('Invited', 'Accepted')
INVITED_FILTER_HELP = '**Invited** includes candidates whose status is **Invited** or **Accepted**.'
OUTREACH_STATUS_DESCRIPTIONS = (
    ('Invited', 'a formal invitation was sent and the candidate’s position is open.'),
    ('Needs follow-up', 'the candidate has questions or cannot yet confirm and has not declined.'),
    ('Accepted', 'the candidate explicitly accepted the invitation.'),
    ('Declined', 'the candidate declined.'),
    ('Outreach blocked', 'further outreach is blocked.'),
)
OUTREACH_STATUS_HELP = '\n\n'.join(f'**{status}**: {description}' for status, description in OUTREACH_STATUS_DESCRIPTIONS)
# Legacy storage values are shared with contact imports and the suppression list.
# 'Closed by team' can no longer be chosen; its label remains so old records do not look uninvited.
_LEGACY_OUTREACH_STATUS = {'Closed by team': 'Rejected', 'Outreach blocked': 'Do not contact'}
CONTACT_STATUSES = ('Not contacted', 'Ready', 'Invited', 'Accepted', 'Declined',
                    'Needs follow-up', 'Send failed', 'Do not contact')


def stored_outreach_status(status):
    return _LEGACY_OUTREACH_STATUS.get(status, status)


def outreach_filter_statuses(status):
    return INVITED_STATUSES if status == 'Invited' else (status,)


def outreach_status_label(status, suppression_status=''):
    if suppression_status == 'blocked':
        return 'Outreach blocked'
    for label, legacy in _LEGACY_OUTREACH_STATUS.items():
        if status == legacy:
            return label
    return status if status in OUTREACH_STATUSES else ''
