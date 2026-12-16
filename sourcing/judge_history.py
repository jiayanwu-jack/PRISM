"""Past or new judge: one classification for import, editing and Outreach.

Every judge candidate needs a chosen value, from an import file, manual entry
or the Edit candidate window. Roster evidence only suggests a value; it also
classifies older records that have no chosen value yet, so Outreach still picks
the returning-judge invitation for them.
"""
from __future__ import annotations

from outreach.reliability import IJP_ROSTER_ORIGIN

PAST, NEW = 'past', 'new'
LABELS = {PAST: 'Past judge', NEW: 'New judge'}
CHOSEN = {'import', 'edit'}
REQUIRED = 'Choose Past judge or New judge in Judge history.'
BASIS_NOTES = {
    'import': 'Set by the import file.',
    'edit': 'Set by a reviewer.',
    'roster': 'Matched to the IJP roster of a previous competition.',
    'default': 'No past IJP roster record was found.',
}
VALUES = {
    PAST: {'past', 'past judge', 'past judges', 'returning', 'returning judge', 'previous', 'previous judge', 'ijp',
           'yes', 'y', 'true', '1'},
    NEW: {'new', 'new judge', 'new judges', 'first time', 'first-time', 'no', 'n', 'false', '0'},
}
ROSTER_SOURCES = {'task 2 previous_judges.csv', 'previous_judges.csv'}


def parse(value):
    """Read an import or form value. Blank means not supplied; anything unknown is an error."""
    text = ' '.join(str(value or '').replace('_', ' ').casefold().split())
    if not text:
        return None
    for history, accepted in VALUES.items():
        if text in accepted:
            return history
    raise ValueError('Judge history must be Past judge or New judge.')


def roster_record(row):
    """Evidence that this person served on an earlier International Judging Panel."""
    if row.get('ijp_roster_checked_at') or row.get('email_origin') == IJP_ROSTER_ORIGIN:
        return True
    if str(row.get('declared_email_source') or '').strip().casefold() == 'ijp roster':
        return True
    if any(str(row.get(field) or '').strip().casefold() in ROSTER_SOURCES for field in ('source_file', 'source_email_list')):
        return True
    return 'ijp roster' in str(row.get('source_name') or row.get('discovery_source_name') or '').casefold()


def classify(row):
    """Return judge_history and its basis for a judge candidate."""
    history, basis = row.get('judge_history'), row.get('judge_history_basis')
    if history in LABELS and basis in CHOSEN:
        return {'judge_history': history, 'judge_history_basis': basis}
    if roster_record(row):
        return {'judge_history': PAST, 'judge_history_basis': 'roster'}
    return {'judge_history': NEW, 'judge_history_basis': 'default'}


def chosen(row):
    return row.get('judge_history') in LABELS and row.get('judge_history_basis') in CHOSEN


def choose(row, history, basis):
    """Record someone's choice; re-confirming an earlier choice keeps where it came from."""
    if history not in LABELS:
        raise ValueError(REQUIRED)
    if chosen(row) and row['judge_history'] == history:
        return {'judge_history': history, 'judge_history_basis': row['judge_history_basis']}
    return {'judge_history': history, 'judge_history_basis': basis}


def is_past(row):
    return classify(row)['judge_history'] == PAST


def label(row):
    return LABELS[classify(row)['judge_history']]


def pool_label(row):
    """Candidates pool label: judges without a chosen value still need one."""
    return LABELS[row['judge_history']] if chosen(row) else 'Not set'
