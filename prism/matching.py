"""Declared focus-area profiles and input adapters for the matching optimiser."""
from __future__ import annotations

import csv
from copy import deepcopy
from io import BytesIO, StringIO
import json
import math
import re
from zipfile import BadZipFile

import pandas as pd

from prism.runtime import APP_DIR

CATALOG = json.loads((APP_DIR / 'prism/policies/data/focus_areas_2027.json').read_text(encoding='utf-8'))
AREAS = {re.sub(r'[^a-z0-9]+', '-', area['name'].lower()).strip('-'): area['name'] for area in CATALOG['areas']}
AREA_CODES = {
    value.casefold(): code for code, area in zip(AREAS, CATALOG['areas'])
    for value in (code, area['name'], *area['aliases'])
}
ROLES = ('Academic', 'VC', 'Industry', 'Government')
# Organisation types a judge can give. Which required seat each one fills is a setting.
EXPERIENCE_ROLES = (*ROLES, 'Entrepreneur', 'Other')
# Codes the Task 3 optimiser and saved rosters use. Everywhere people read them they are the form's Beta and Infinity.
GROUPS = ('Pre-Revenue', 'Revenue Generating')
CATEGORIES = dict(zip(GROUPS, ('Beta', 'Infinity')))
SEVERITIES = ('DISQUALIFYING', 'REVIEW', 'CLEARED')
# Task 3 starting values for how close two focus areas are: each row lists the areas after it in AREAS order.
_SIMILARITY = {
    'carbon-tech': (0.85, 0.35, 0.7, 0.4, 0.6, 0.1, 0.7, 0.45, 0.4, 0.1, 0.25),
    'climate-tech': (0.4, 0.65, 0.6, 0.6, 0.1, 0.55, 0.5, 0.55, 0.3, 0.6),
    'emerging-tech': (0.45, 0.4, 0.45, 0.6, 0.45, 0.55, 0.6, 0.6, 0.4),
    'energy-solutions': (0.1, 0.55, 0.1, 0.5, 0.75, 0.7, 0.3, 0.3),
    'food-land-use': (0.1, 0.45, 0.65, 0.35, 0.2, 0.1, 0.7),
    'green-buildings-construction': (0.1, 0.8, 0.5, 0.8, 0.35, 0.5),
    'longevity-health-tech': (0.4, 0.1, 0.2, 0.25, 0.4),
    'sustainable-materials-circularity': (0.45, 0.4, 0.1, 0.55),
    'transport-logistics': (0.9, 0.45, 0.25),
    'urban-mobility': (0.5, 0.35),
    'urban-security': (0.3,),
}


def area_pair(left, right):
    return '|'.join(sorted((left, right)))


SIMILARITY = {area_pair(code, other): value for index, code in enumerate(AREAS) if code in _SIMILARITY
              for other, value in zip(tuple(AREAS)[index + 1:], _SIMILARITY[code], strict=True)}
SAME_SECTOR = 'Same sector only'
# From most flexible to most strict: what each level means, and what it makes of a Task 3 starting value.
SECTOR_LEVELS = {
    'Any sector': ('Every sector matches every other in full, so the sector has no effect on who is chosen.', lambda value: 1),
    'Broad': ('Every sector can match, with a light penalty. Only very different sectors are a weak match.', lambda value: round(value ** .5, 2)),
    'Balanced': ('Every sector can match, scored by how similar the two are.', lambda value: value),
    'Close': ('Only very similar sectors can match, such as Transport & Logistics with Urban Mobility.', lambda value: value if value >= .7 else 0),
    SAME_SECTOR: ('A judge must share a sector with the startup.', lambda value: 0),
}


def level_similarity(level):
    return {pair: SECTOR_LEVELS[level][1](value) for pair, value in SIMILARITY.items()}


def sector_level(settings):
    """The level these settings match, or None when the values were edited. Saved settings hold only the values."""
    if not settings['related']:
        return SAME_SECTOR
    return next((level for level in SECTOR_LEVELS if level_similarity(level) == settings['similarity']), None)


DEFAULTS = {'minimum': 9, 'maximum': 15, 'additional': 4, 'threshold': 55, 'cost': 5, 'relax': False,
            'scores': {'primary': 100, 'mixed': 75, 'secondary': 50},
            'required': list(ROLES), 'single_category': True,
            'seats': {**{role: role for role in ROLES}, 'Entrepreneur': 'Industry', 'Other': ''},
            'related': True, 'similarity': SIMILARITY}  # The Balanced level.
FOCUS_FIELDS = ('primary_focus_area', 'secondary_focus_area')
STARTUP_FIELDS = ('startup_id', 'startup_name', *FOCUS_FIELDS, 'revenue_group')
JUDGE_FIELDS = ('judge_id', 'judge_name', *FOCUS_FIELDS, 'primary_experience_role', 'secondary_experience_role',
                'min_assignments', 'max_assignments')
# Former judge checks: experience length, availability, appointment and English acknowledgement are not matching rules.
RETIRED_JUDGE_FIELDS = ('primary_experience_months', 'secondary_experience_months', 'available', 'appointment_confirmed',
                        'english_confirmed')
CONFLICT_FIELDS = ('startup_id', 'judge_id', 'severity', 'reason')
FIELDS = {'startups': STARTUP_FIELDS, 'judges': JUDGE_FIELDS, 'conflicts': CONFLICT_FIELDS}
IMPORT_REQUIRED = {
    'startups': ('startup_id', 'startup_name', 'primary_focus_area', 'revenue_group'),
    'judges': ('judge_id', 'judge_name', 'primary_focus_area'),
    'conflicts': CONFLICT_FIELDS,
}
REGISTRATION_COLUMNS = {
    'startup_id': ('participation id', 'application id', 'project id'),
    'startup_name': ('startup name',),
    'judge_id': ('judge account id', 'user account id', 'user id', 'account id'),
    'judge_name': ('judge name', 'full name'),
    'primary_focus_area': ('which primary focus area does your startup address?', 'primary industry expertise'),
    'secondary_focus_area': ('which secondary focus area does your startup address?', 'secondary industry expertise'),
    'revenue_group': ('categories', 'category'),
    'primary_experience_role': ('primary organization/company - type:',),
    'secondary_experience_role': ('secondary organisation/company - type:',),
}
# Registration columns that are never kept on a profile.
PROFILE_SKIP = ('password', 'terms of service', 'personal data', 'what is your profile', 'upload a picture', 'unnamed:',
                'judging sessions will be conducted in english')
EDGE_FIELDS = ['startup_id', 'startup_name', 'judge_id', 'judge_name', 'revenue_group', 'panel_role',
               'assignment_type', 'total_score', 'focus_area', 'basis', 'qualified_experience_months',
               'good_fit_threshold_violation', 'experience_duration_violation', 'background_relevance_violation']


def text(value):
    return '' if value is None else str(value).strip()


def required(value, label):
    value = text(value)
    if not value:
        raise ValueError(f'{label} is required.')
    return value


def choice(value, options, label, *, optional=False):
    value = text(value)
    if not value and optional:
        return ''
    try:
        return {option.casefold(): option for option in options}[value.casefold()]
    except KeyError:
        raise ValueError(f'Select a valid {label}.') from None


def integer(value, label, low, high, *, optional=False):
    value = text(value)
    if not value and optional:
        return None
    if not re.fullmatch(r'[0-9]+(?:\.0+)?', value) or not low <= int(value.split('.')[0]) <= high:
        raise ValueError(f'{label} must be a whole number from {low} to {high}.')
    return int(value.split('.')[0])


def boolean(value, label):
    value = text(value).casefold()
    if value in ('true', 'yes', '1'):
        return True
    if value in ('false', 'no', '0', ''):
        return False
    raise ValueError(f'{label} must be Yes or No.')


def focus(value, label, *, optional=False):
    value = text(value)
    if not value and optional:
        return ''
    if value.casefold() not in AREA_CODES:
        detail = f' ({value[:100]})' if value else ''
        raise ValueError(f'{label}{detail} must be selected from the 12 LKYGBPC focus areas.')
    return AREA_CODES[value.casefold()]


def category(group):
    """The startup category shown to organisers for a stored group code."""
    return CATEGORIES.get(group, group)


def field_label(field):
    return 'category' if field == 'revenue_group' else field.replace('_', ' ')


def rule_text(value):
    """Optimiser exception notes in the wording used across matching."""
    value = text(value).replace('both revenue groups', 'both Beta and Infinity startups')
    value = re.sub(r'Match score ([\d.]+) is below Good Fit threshold ([\d.]+)',
                   lambda found: f'Match score {float(found[1]):g} is below the minimum of {float(found[2]):g} for a suitable match', value)
    return value.replace('Good Fit', 'suitable match')


def record(kind, row):
    if kind == 'conflicts':
        return {field: required(row.get(field), field.replace('_', ' ')) for field in CONFLICT_FIELDS if field != 'severity'} | {
            'severity': choice(row.get('severity'), SEVERITIES, 'conflict status')}
    primary = focus(row.get('primary_focus_area'), 'Primary focus area')
    secondary = focus(row.get('secondary_focus_area'), 'Secondary focus area', optional=True)
    if primary == secondary:
        raise ValueError('Primary and secondary focus areas must be different.')
    id_field, name_field, *_ = FIELDS[kind]
    result = {id_field: required(row.get(id_field), id_field.replace('_', ' ')),
              name_field: required(row.get(name_field), name_field.replace('_', ' ')),
              'primary_focus_area': primary, 'secondary_focus_area': secondary}
    if kind == 'startups':
        value = text(row.get('revenue_group'))
        value = {name.casefold(): group for group, name in CATEGORIES.items()}.get(value.casefold(), value)
        result['revenue_group'] = choice(value, GROUPS, 'category: Beta or Infinity')
    else:
        for position in ('primary', 'secondary'):
            field = f'{position}_experience_role'
            result[field] = choice(organisation_type(row.get(field)), EXPERIENCE_ROLES, f'{position} organisation type',
                                   optional=True)
        for field in ('min_assignments', 'max_assignments'):
            result[field] = integer(row.get(field), field.replace('_', ' '), 0, 99, optional=True)
    # Registration answers the model does not use are kept for the profile window.
    if details := {text(label): text(value) for label, value in (row.get('details') or {}).items() if text(value)}:
        result['details'] = details
    return result


def organisation_type(value):
    value = text(value)
    return next((name for name in EXPERIENCE_ROLES if name.casefold() == value.casefold()), value)


def default_settings():
    return deepcopy(DEFAULTS)


def migrate_settings(saved):
    """Saved settings with the defaults for any rule added since they were saved."""
    settings = default_settings()
    if saved:
        settings['related'] = False  # Settings saved before this rule existed matched the same sector only.
    for key, value in deepcopy(saved or {}).items():
        if key in settings:
            settings[key] = settings[key] | value if isinstance(settings[key], dict) else value
    return settings


def validate_settings(settings):
    if settings['minimum'] > settings['maximum']:
        raise ValueError('The default minimum panels per judge cannot exceed the default maximum.')
    if not settings['required']:
        raise ValueError('Choose at least one required seat.')
    scores = settings['scores']
    if not scores['primary'] >= scores['mixed'] >= scores['secondary'] >= 0 or not scores['primary']:
        raise ValueError('Match scores must not increase from primary on both, to primary with secondary, to secondary on both, '
                         'and the first must be above 0.')
    if any(not 0 <= value <= 1 for value in settings['similarity'].values()):
        raise ValueError('Similarity values must be between 0 and 1.')


def migrate(data):
    """Bring a saved roster up to the current rules: retired judge checks are dropped and new rules get their defaults."""
    judges = []
    for judge in data.get('judges', []):
        row = {key: value for key, value in judge.items() if key not in RETIRED_JUDGE_FIELDS}
        for position in ('primary', 'secondary'):
            field = f'{position}_experience_role'
            row[field] = organisation_type(row.get(field))
        judges.append(row)
    return data | {'judges': judges, 'settings': migrate_settings(data.get('settings'))}


def row_key(kind, row):
    key_fields = CONFLICT_FIELDS[:2] if kind == 'conflicts' else FIELDS[kind][:1]
    return tuple(row[field].casefold() for field in key_fields)


def panel_matrix(board, threshold, roles=ROLES):
    """One row per startup with its required judge for each role and additional judges in fit order.

    Returns display rows and, cell for cell, the IDs behind them so a selected cell can open the right profile.
    Cells below a suitable match are marked 🔴 and rule exceptions 🚨, as in the Task 3 panel matrix.
    """
    width = max([len(row['additional']) for row in board] or [0])
    extra = [f'Additional {index}' for index in range(1, width + 1)]
    columns = ['Startup', 'Status', *roles, *extra]

    def label(edge):
        mark = '🚨 ' if edge.get('rule_violation') else '🔴 ' if edge['total_score'] < threshold else ''
        return f'{mark}{edge["judge_name"]} · {edge["total_score"]:g}'

    shown, ids = [], []
    for row in board:
        additional = sorted(row['additional'], key=lambda edge: (-edge['total_score'], edge['judge_name']))
        cells = {role: row['required'].get(role) for role in roles} | dict(zip(extra, additional))
        shown.append({'Startup': row['startup_name'], 'Status': row['status'],
                      **{column: label(edge) if edge else ('Unfilled' if column in roles else '')
                         for column, edge in ((column, cells.get(column)) for column in (*roles, *extra))}})
        ids.append({'Startup': row['startup_id'], 'Status': row['startup_id'],
                    **{column: edge['judge_id'] if (edge := cells.get(column)) else '' for column in (*roles, *extra)}})
    return columns, shown, ids


def inputs_xlsx(data):
    """The Inputs tab as an Excel workbook: startups, judges and conflicts, with every kept registration answer."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    settings = data['settings']
    # Conflict IDs match profiles without regard to case, as in matching.
    startups = {row['startup_id'].casefold(): row['startup_name'] for row in data['startups']}
    judges = {row['judge_id'].casefold(): row['judge_name'] for row in data['judges']}
    active = [row for row in data['conflicts'] if row['severity'] != 'CLEARED']

    def details(rows):
        labels = []
        for row in rows:
            labels += [label for label in (row.get('details') or {}) if label not in labels]
        return labels

    def area(code):
        return AREAS.get(code or '', code or '')

    workbook = Workbook(write_only=True)

    def add_sheet(title, headings, rows):
        sheet = workbook.create_sheet(title)
        sheet.freeze_panes = 'A2'
        for index, heading in enumerate(headings, 1):
            sheet.column_dimensions[get_column_letter(index)].width = min(max(len(heading) + 4, 14), 45)
        header = [WriteOnlyCell(sheet, value=heading) for heading in headings]
        for cell in header:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='2459BB')
        sheet.append(header)
        count = 1
        for values in rows:
            cells = []
            for value in values:
                if isinstance(value, int) and not isinstance(value, bool):
                    cell = WriteOnlyCell(sheet, value=value)
                else:
                    # Stored as text so imported answers are never evaluated as formulas.
                    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub('', '' if value is None else str(value)))
                    cell.data_type = 's'
                cells.append(cell)
            sheet.append(cells)
            count += 1
        sheet.auto_filter.ref = f'A1:{get_column_letter(len(headings))}{count}'

    extra = details(data['startups'])
    add_sheet('Startups', ('Startup ID', 'Startup name', 'Category', 'Primary focus area', 'Secondary focus area', *extra),
              ((row['startup_id'], row['startup_name'], category(row['revenue_group']), area(row['primary_focus_area']),
                area(row.get('secondary_focus_area')), *((row.get('details') or {}).get(label, '') for label in extra))
               for row in data['startups']))
    extra = details(data['judges'])
    counts = {}
    for row in active:
        counts[row['judge_id'].casefold()] = counts.get(row['judge_id'].casefold(), 0) + 1
    add_sheet('Judges', ('Judge ID', 'Judge name', 'Primary organisation type', 'Secondary organisation type',
                         'Required seats', 'Primary focus area', 'Secondary focus area', 'Minimum panels',
                         'Maximum panels', 'Custom limits', 'Conflicts', *extra),
              ((row['judge_id'], row['judge_name'], row.get('primary_experience_role') or '',
                row.get('secondary_experience_role') or '', ', '.join(sorted(judge_roles(row, settings))) or 'Additional only',
                area(row['primary_focus_area']), area(row.get('secondary_focus_area')), *limits(row, settings),
                'Yes' if row.get('min_assignments') is not None or row.get('max_assignments') is not None else 'No',
                counts.get(row['judge_id'].casefold(), 0), *((row.get('details') or {}).get(label, '') for label in extra))
               for row in data['judges']))
    add_sheet('Conflicts', ('Judge ID', 'Judge name', 'Startup ID', 'Startup name', 'Severity', 'Reason'),
              ((row['judge_id'], judges.get(row['judge_id'].casefold(), ''), row['startup_id'], startups.get(row['startup_id'].casefold(), ''),
                row['severity'].capitalize(), row['reason']) for row in active))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def csv_bytes(fields, records=()):
    out = StringIO(newline='')
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    # Prevent text fields supplied by importers being evaluated as spreadsheet formulas.
    for row in records:
        writer.writerow({key: "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r', '\n'))
                         else value for key, value in row.items()})
    return out.getvalue().encode('utf-8-sig')


def read_upload(filename, data):
    reader = pd.read_excel if filename.lower().endswith('.xlsx') else pd.read_csv
    try:
        frame = reader(BytesIO(data), dtype=str, keep_default_na=False)
    except (ValueError, OSError, BadZipFile) as exc:
        raise ValueError('Open a valid CSV or Excel workbook with headers in the first row.') from exc
    frame.columns = frame.columns.map(str)
    return frame


def suggest_columns(kind, columns):
    def normalize(value):
        label = ' '.join(text(value).casefold().split())
        # Agorize can prefix exported judge field labels with their form question number.
        return re.sub(r'^\d+ of \d+\.\s*', '', label).rstrip(':?')

    lookup = {normalize(column): column for column in columns}
    result = {}
    for field in FIELDS[kind]:
        names = (field, field.replace('_', ' '), *REGISTRATION_COLUMNS.get(field, ()))
        result[field] = next((lookup[normalize(name)] for name in names if normalize(name) in lookup), None)
        if result[field] is None:
            # Platform exports may number long questions, e.g. "11 of 13. I acknowledge ...".
            result[field] = next((column for name in REGISTRATION_COLUMNS.get(field, ()) if len(name) > 30
                                  for label, column in lookup.items() if normalize(name) in label), None)
    if kind == 'judges' and result['judge_name'] is None:
        parts = [next((lookup[label] for label in aliases if label in lookup), None)
                 for aliases in (('first name / given name', 'first name', 'given name'),
                                 ('last name / family name', 'last name', 'family name'))]
        if all(parts):
            result['judge_name'] = tuple(parts)
    return result


def preview_upload(kind, frame, mapping, roster=None):
    if missing := [field for field in IMPORT_REQUIRED[kind] if not mapping.get(field)]:
        raise ValueError('Map these fields before previewing: ' + ', '.join(map(field_label, missing)))
    columns = [column for value in mapping.values() if value for column in ((value,) if isinstance(value, str) else value)]
    if len(columns) != len(set(columns)):
        raise ValueError('Use each source column for only one field.')
    existing = {row_key(kind, row): row for row in (roster or {}).get(kind, [])}
    extra = {'secondary_focus_area_2', 'secondary_sector_2', 'tertiary_focus_area'}
    extra_columns = [column for column in frame.columns if text(column).casefold() in extra and column not in columns]
    detail_columns = [] if kind == 'conflicts' else [
        column for column in frame.columns if column not in columns and column not in extra_columns
        and not any(word in text(column).casefold() for word in PROFILE_SKIP)]
    rows, errors, preview, keys = [], [], [], set()
    id_fields = CONFLICT_FIELDS[:2] if kind == 'conflicts' else FIELDS[kind][:1]
    if roster is not None and kind == 'conflicts':
        parties = [{row[field].casefold() for row in roster[party]}
                   for party, field in zip(('startups', 'judges'), id_fields)]
    for number, source in enumerate(frame.to_dict('records'), start=2):
        values = {field: text(source[column]) if isinstance(column, str) else ' '.join(
            part for piece in column if (part := text(source[piece]))) for field, column in mapping.items() if column}
        details = {text(column): text(source[column]) for column in detail_columns if text(source[column])}
        if not any(values.values()) and not details and not any(text(source[column]) for column in extra_columns):
            continue
        if details:
            values['details'] = details
        key = tuple(text(values.get(field)).casefold() for field in id_fields)
        try:
            if any(text(source[column]) for column in extra_columns):
                raise ValueError('Select a maximum of two focus areas.')
            if key in keys:
                raise ValueError('Duplicate ID in this file.')
            parsed = record(kind, existing.get(key, {}) | values)
            if roster is not None and kind == 'judges':
                low, high = limits(parsed, roster['settings'])
                if low > high:
                    raise ValueError('Minimum workload exceeds maximum workload.')
            if roster is not None and kind == 'conflicts':
                unknown = [field.replace('_', ' ') for field, value, ids in zip(id_fields, key, parties) if value not in ids]
                if unknown:
                    raise ValueError('Unknown ' + ' and '.join(unknown) + ' in the roster.')
            keys.add(key)
            rows.append(parsed)
            preview.append((number, 'Update' if key in existing else 'Add', parsed))
        except ValueError as exc:
            errors.append({'Row': number, 'ID': ' / '.join(text(values.get(field)) for field in id_fields), 'Issue': str(exc)})
    return rows, errors, preview


def parse_upload(kind, filename, data):
    frame = read_upload(filename, data)
    rows, errors, _ = preview_upload(kind, frame, suggest_columns(kind, frame.columns))
    return rows, [f'Row {row["Row"]}: {row["Issue"]}' for row in errors]


def required_roles(settings):
    return tuple(role for role in ROLES if role in settings['required'])


def judge_roles(judge, settings):
    """Required seats a judge can fill, from their primary and secondary organisation types."""
    seats = {settings['seats'].get(organisation_type(judge.get(f'{position}_experience_role')), '')
             for position in ('primary', 'secondary')}
    return seats & set(required_roles(settings))


def judge_issues(judge, settings):
    issues = []
    if not judge_roles(judge, settings):
        given = any(judge.get(f'{position}_experience_role') for position in ('primary', 'secondary'))
        issues.append(('Organisation type fills no required seat' if given else 'No organisation type')
                      + ', so additional seats only')
    return issues


def limits(judge, settings):
    minimum, maximum = judge['min_assignments'], judge['max_assignments']
    return (settings['minimum'] if minimum is None else minimum,
            settings['maximum'] if maximum is None else maximum)


def validate_inputs(data):
    validate_settings(migrate_settings(data['settings']))
    for judge in data['judges']:
        minimum, maximum = limits(judge, data['settings'])
        if minimum > maximum:
            raise ValueError(f"{judge['judge_name']}: minimum workload exceeds maximum.")
    startups = {row['startup_id'].casefold() for row in data['startups']}
    judges = {row['judge_id'].casefold() for row in data['judges']}
    if any(row['startup_id'].casefold() not in startups or row['judge_id'].casefold() not in judges
           for row in data['conflicts']):
        raise ValueError('A conflict refers to an unknown startup or judge ID.')


FIT_PAIRS = ((0, 0, 'primary', 'Primary on both profiles'), (0, 1, 'mixed', 'Startup primary · Judge secondary'),
             (1, 0, 'mixed', 'Startup secondary · Judge primary'), (1, 1, 'secondary', 'Secondary on both profiles'))


def sector_fit(startup, judge, settings):
    """The best (score, focus area, basis) over the declared focus areas, or a score of 0 when none are related.

    A shared area scores in full. With related areas switched on, two different areas score in proportion to their similarity.
    """
    best = (0, '', '')
    for left, right, name, basis in FIT_PAIRS:
        area, other = startup[FOCUS_FIELDS[left]], judge[FOCUS_FIELDS[right]]
        if not area or not other:
            continue
        share = 1 if area == other else settings['similarity'].get(area_pair(area, other), 0) if settings['related'] else 0
        score = round(settings['scores'][name] * share, 1)
        if score > best[0]:
            score = int(score) if score == int(score) else score
            best = ((score, AREAS[area], basis) if area == other else
                    (score, f'{AREAS[area]} ~ {AREAS[other]}', f'{basis} · {share:.0%} similar'))
    return best


def candidates(data):
    settings = data['settings']
    blocked = {row_key('conflicts', row) for row in data['conflicts'] if row['severity'] != 'CLEARED'}
    fits = {}
    for judge in data['judges']:
        roles = judge_roles(judge, settings)
        for startup in data['startups']:
            if row_key('conflicts', startup | judge) in blocked:
                continue
            key = tuple(row[field] for row in (startup, judge) for field in FOCUS_FIELDS)
            if key not in fits:
                fits[key] = sector_fit(startup, judge, settings)
            score, area, basis = fits[key]
            if not score:
                continue
            edge = {key: startup[key] for key in ('startup_id', 'startup_name', 'revenue_group')} | {
                key: judge[key] for key in ('judge_id', 'judge_name')}
            # The optimiser still reads the experience columns; they are always clear now that duration is not a rule.
            edge.update(total_score=score, focus_area=area, basis=basis, qualified_experience_months=0,
                        good_fit_threshold_violation=0, experience_duration_violation=0, background_relevance_violation=0)
            for role in ROLES:
                if role in roles:
                    yield edge | {'panel_role': role, 'assignment_type': 'MANDATORY'}
            yield edge | {'panel_role': 'Additional', 'assignment_type': 'ADDITIONAL',
                          'good_fit_threshold_violation': int(score < settings['threshold'])}


def coverage(data):
    counts = {}
    capacity = {row['judge_id']: limits(row, data['settings'])[1] for row in data['judges']}
    for edge in candidates(data):
        if edge['assignment_type'] == 'MANDATORY' and capacity[edge['judge_id']] > 0:
            key = (edge['startup_id'], edge['panel_role'])
            counts[key] = counts.get(key, 0) + 1
    return [{'Startup': row['startup_name'], 'Primary focus area': AREAS[row['primary_focus_area']],
             **{role: counts.get((row['startup_id'], role), 0) for role in required_roles(data['settings'])}} for row in data['startups']]


STABILITY_BONUS = 1  # Keeps the previous draft's judge unless another fits more than one point better.


# Matching stops once no draft can beat its total fit score by more than this share. Proving the rest takes minutes.
OPTIMALITY_GAP = 0.001

# Taken off a weak fit in a required seat, so that no gain in fit elsewhere can make up for one. Saved scores leave it out.
WEAK_FIT_PENALTY = 1000


def solve(data, keep=None, prefer=()):
    """Build draft panels.

    ``keep`` maps startup ids to current candidate edges that must stay exactly as they are. ``prefer`` holds
    (startup_id, judge_id, panel_role) keys from a previous draft; among equally good options the solver keeps them.

    Required seats go to suitable matches. A weak match is used only where a seat would otherwise stay empty.
    """
    validate_inputs(data)
    if not data['startups'] or not data['judges']:
        raise ValueError('Add startup and judge profiles before running matching.')
    try:
        from prism.optimiser.staged_optimizer import (
            MandatoryStageError, _flag_stage_two_violations, optimise_additional_stage, optimise_mandatory_stage,
        )
    except ImportError as exc:
        raise ValueError(f'The PRISM optimiser could not load: {exc}. Check the PRISM dependencies.') from exc
    settings = data['settings']
    engine_settings = {'max_additional_judges': settings['additional'],
                       'minimum_relevant_experience_months': 0,
                       'additional_score_threshold': settings['threshold'],
                       'additional_assignment_cost': settings['cost'], 'optimality_gap': OPTIMALITY_GAP}
    # A shortage is found in seconds here, where the full model can need minutes to prove it.
    if (check := seat_check(data))['status'] == 'short':
        return _blocked(data, check, MandatoryStageError)
    startups = pd.DataFrame(data['startups'])
    # The optimiser still reads three confirmations; none is a PRISM matching rule.
    judges = pd.DataFrame([row | {'available': True, 'appointment_confirmed': True, 'english_confirmed': True}
                           | dict(zip(('min_assignments', 'max_assignments'), limits(row, settings)))
                           for row in data['judges']])
    conflicts = pd.DataFrame(data['conflicts'], columns=CONFLICT_FIELDS)
    edges = pd.DataFrame(candidates(data), columns=EDGE_FIELDS)
    prefer = set(prefer)
    penalty = WEAK_FIT_PENALTY * (edges['assignment_type'].eq('MANDATORY') & edges['total_score'].lt(settings['threshold']))
    if prefer:
        keys = edges[['startup_id', 'judge_id', 'panel_role']].itertuples(index=False, name=None)
        edges['total_score'] = edges['total_score'] + [STABILITY_BONUS if key in prefer else 0 for key in keys]
    edges['total_score'] = edges['total_score'] - penalty
    keep = keep or {}
    pinned = pd.DataFrame([edge for panel in keep.values() for edge in panel], columns=EDGE_FIELDS)
    if not settings['single_category']:
        # The optimiser always keeps a judge within one group, so when judges may serve both it sees only one.
        edges['revenue_group'] = pinned['revenue_group'] = GROUPS[0]
    groups = {row['startup_id']: row['revenue_group'] for row in data['startups']}

    def records(frame):
        """Assignments with their true fit scores and categories."""
        if prefer:
            keys = frame[['startup_id', 'judge_id', 'panel_role']].itertuples(index=False, name=None)
            frame = frame.assign(total_score=(frame['total_score'] - [STABILITY_BONUS if key in prefer else 0 for key in keys]).round(1))
        return frame

    def rows(frame):
        return json.loads(frame.assign(revenue_group=frame['startup_id'].map(groups)).to_json(orient='records'))

    if keep:
        # A kept panel offers the solver only its own required judges and no new additional judges.
        pins = set(pinned[['startup_id', 'judge_id', 'panel_role']].itertuples(index=False, name=None))
        kept = edges['startup_id'].isin(keep)
        own = pd.Series([key in pins for key in edges[['startup_id', 'judge_id', 'panel_role']].itertuples(index=False, name=None)],
                        index=edges.index, dtype=bool)
        edges = edges.loc[~kept | (own & edges['assignment_type'].eq('MANDATORY'))]
    stage_one = judges
    held = pinned.loc[pinned['assignment_type'].eq('ADDITIONAL')]
    if len(held):
        # Kept additional seats use up capacity and fix the judge's revenue group before required roles are filled.
        counts = held.groupby('judge_id').size()
        stage_one = judges.assign(max_assignments=judges['max_assignments'] - judges['judge_id'].map(counts).fillna(0).astype(int))
        group = held.groupby('judge_id')['revenue_group'].first()
        fixed = edges['judge_id'].map(group)
        edges = edges.loc[fixed.isna() | edges['revenue_group'].eq(fixed) | edges['assignment_type'].ne('MANDATORY')]
    plan, plan_limited = plan_categories(data, keep, prefer)
    planned = edges
    if plan or not settings['single_category']:
        # Seats within a plan are quick to settle exactly, and its allowance is used up. Nothing needs planning without categories.
        engine_settings['optimality_gap'] = 0.0
    if plan:
        serves = edges['judge_id'].map(plan)
        planned = edges.loc[serves.isna() | edges['revenue_group'].eq(serves) | edges['assignment_type'].ne('MANDATORY')]
    stage_one, stage_one_edges, stand_ins = _stand_ins(data, stage_one, planned)
    try:
        stage = optimise_mandatory_stage(startups, stage_one, stage_one_edges, engine_settings)
    except MandatoryStageError as exc:
        shortages = [row for row in exc.shortages.to_dict('records') if row['panel_role'] in settings['required']]
        # Gaps counted before time ran out are not proven, so they are not reported as shortages.
        return {'status': 'blocked', 'error': str(exc), 'shortages': [] if exc.time_limited else shortages, 'edges': [],
                'time_limited': exc.time_limited}
    mandatory = stage.assignments
    mandatory = mandatory.loc[~mandatory['judge_id'].isin(stand_ins)].reset_index(drop=True)
    mandatory['total_score'] = (mandatory['total_score'] + WEAK_FIT_PENALTY * mandatory['total_score'].lt(0)).round(1)
    edges = edges.loc[~edges['startup_id'].isin(keep)]
    if len(held):
        # Kept additional judges count towards workloads as fixed assignments.
        mandatory = pd.concat([mandatory, held], ignore_index=True, sort=False)
    strict = edges.loc[edges['good_fit_threshold_violation'] == 0]
    relaxed = edges.loc[edges['assignment_type'] == 'ADDITIONAL']
    try:
        result, mode = optimise_additional_stage(
            startups, judges, conflicts, mandatory, strict, settings=engine_settings,
            relaxed_candidates=relaxed, allow_relaxation=settings['relax'],
        )
    except ValueError as exc:
        return {'status': 'mandatory only', 'error': str(exc), 'shortages': [], 'edges': rows(records(mandatory)),
                'time_limited': stage.time_limited or plan_limited}
    assignments = records(result.assignments)
    if prefer:
        # Rebuild the exception notes from the true fit scores.
        assignments = assignments.assign(violated_rules='', workload_capacity_violation=0, mixed_revenue_violation=0)
        assignments = _flag_stage_two_violations(assignments, judges, {
            'minimum_relevant_experience_months': 0, 'additional_score_threshold': settings['threshold']})
    return {'status': 'ready', 'mode': mode, 'shortages': [], 'edges': rows(assignments),
            'time_limited': stage.time_limited or plan_limited or result.time_limited}


def _blocked(data, check, error):
    """The result for inputs whose required seats cannot all be filled."""
    demand, shortages = len(data['startups']), []
    for role in required_roles(data['settings']):
        missing = sum(row['seats'] for row in check['gaps'] if row['role'] == role)
        shortages.append({'panel_role': role, 'required': demand, 'maximum_feasible': demand - missing, 'shortage': missing})
    return {'status': 'blocked', 'error': str(error(pd.DataFrame(shortages))), 'shortages': shortages, 'edges': [], 'time_limited': False}


def _stand_ins(data, judges, edges):
    """Add a placeholder judge to every seat that is not required, as the optimiser always fills all four."""
    unused = [role for role in ROLES if role not in data['settings']['required']]
    if not unused:
        return judges, edges, set()
    single = data['settings']['single_category']
    extra, seats = [], []
    for role in unused:
        for group in GROUPS if single else GROUPS[:1]:
            key = f'(not required) {role} {group}'
            extra.append({'judge_id': key, 'judge_name': key, 'available': True, 'appointment_confirmed': True,
                          'english_confirmed': True, 'min_assignments': 0, 'max_assignments': len(data['startups'])})
            seats += [dict.fromkeys(EDGE_FIELDS, 0) | {
                'startup_id': row['startup_id'], 'startup_name': row['startup_name'], 'judge_id': key, 'judge_name': key,
                'revenue_group': group, 'panel_role': role, 'assignment_type': 'MANDATORY', 'focus_area': '', 'basis': ''}
                for row in data['startups'] if not single or row['revenue_group'] == group]
    return (pd.concat([judges, pd.DataFrame(extra)], ignore_index=True),
            pd.concat([edges, pd.DataFrame(seats, columns=EDGE_FIELDS)], ignore_index=True), {row['judge_id'] for row in extra})


def workloads(data, edges):
    groups = {}
    flagged = {}
    for edge in edges:
        groups.setdefault(edge['judge_id'], []).append(edge['revenue_group'])
        if edge.get('rule_violation'):
            flagged[edge['judge_id']] = flagged.get(edge['judge_id'], 0) + 1
    result = []
    for judge in data['judges']:
        minimum, maximum = limits(judge, data['settings'])
        assigned = groups.get(judge['judge_id'], [])
        result.append({'Judge': judge['judge_name'], 'Judge ID': judge['judge_id'], 'Assigned': len(assigned),
                       'Minimum': minimum, 'Maximum': maximum, 'Category': ', '.join(sorted(map(category, set(assigned)))),
                       'Flagged assignments': flagged.get(judge['judge_id'], 0),
                       'Status': ('Below minimum' if len(assigned) < minimum else 'Above maximum' if len(assigned) > maximum else
                                  'Mixed categories' if len(set(assigned)) > 1 and data['settings']['single_category'] else 'Within limits')})
    return result


def role_capacity(data):
    """Judges needed against qualified judges for each required role, per category (Task 3 supply check)."""
    settings = data['settings']
    groups = {group: sum(row['revenue_group'] == group for row in data['startups']) for group in GROUPS}
    if not settings['single_category']:
        groups = {'': sum(groups.values())}
    rows = []
    for role in required_roles(settings):
        qualified = [judge for judge in data['judges'] if role in judge_roles(judge, settings)]
        capacity = sum(limits(judge, settings)[1] for judge in qualified)
        per_group = {group: -(-count // settings['maximum']) if count and settings['maximum'] else 0
                     for group, count in groups.items()}
        needed = sum(per_group.values())
        slots = sum(groups.values())
        status = ('Short' if len(qualified) < needed or capacity < slots else
                  'No slack' if len(qualified) == needed else 'OK')
        rows.append({'role': role, 'qualified': len(qualified), 'needed': needed, 'needed_by_group': per_group,
                     'capacity': capacity, 'slots': slots, 'slack': len(qualified) - needed, 'status': status})
    return rows


def _grouped_seats(data, time_limit, gap=0.0, goal='seats', kept=(), held=None, previous=None, most_weak=None):
    """Solve the required seats with startups and judges the rules treat alike counted together.

    That leaves a problem small enough to solve in seconds. Every ``goal`` first minimises empty seats: 'seats' stops there,
    'good fit' then uses as few weak matches as possible, and 'score' maximises the total fit score with at most
    ``most_weak`` weak matches. ``kept`` startups are already seated, ``held`` maps a judge to the (panels,
    category) those use, and ``previous`` maps a judge to the (panels, category) of the last draft, which breaks ties.
    """
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    settings, held, previous, scored = data['settings'], held or {}, previous or {}, goal == 'score'
    seats, single = required_roles(settings), settings['single_category']
    blocked = {}
    for row in data['conflicts']:
        if row['severity'] != 'CLEARED':
            blocked.setdefault(row['startup_id'].casefold(), set()).add(row['judge_id'].casefold())
    named = set().union(*blocked.values())
    startups, judges = {}, {}
    for row in data['startups']:
        if row['startup_id'] not in kept:
            kind = (*(row[field] for field in FOCUS_FIELDS), row['revenue_group'],
                    frozenset(blocked.get(row['startup_id'].casefold(), ())))
            startups[kind] = startups.get(kind, 0) + 1
    for row in data['judges']:
        used, fixed = held.get(row['judge_id'], (0, ''))
        roles, room, key = judge_roles(row, settings), limits(row, settings)[1] - used, row['judge_id'].casefold()
        if roles and room > 0:
            # A judge with a recorded conflict is kept apart from otherwise identical judges.
            kind = (*(row[field] for field in FOCUS_FIELDS), tuple(sorted(roles)), room, key if key in named else '',
                    fixed, previous.get(row['judge_id'], (0, ''))[1])
            judges.setdefault(kind, []).append(row['judge_id'])
    upper, cost, rows, low, high = [], [], [], [], []

    def variable(most, price=0):
        upper.append(most)
        cost.append(price)
        return len(upper) - 1

    def rule(terms, least, most):
        rows.append(terms)
        low.append(least)
        high.append(most)

    vacancy = {'seats': 1, 'good fit': 1 + sum(startups.values()) * len(seats), 'score': 1000}[goal]
    # One variable counts the seats left empty for each kind of startup and role; filling them always comes first.
    empty = {(kind, role): variable(count, vacancy) for kind, count in startups.items() for role in seats}
    filled = {key: {index: 1} for key, index in empty.items()}
    serving, weak = {}, []
    for judge, ids in judges.items():
        person, count, loads, shared = dict(zip(FOCUS_FIELDS, judge)), len(ids), {}, []
        for startup, size in startups.items():
            if judge[4] in startup[3] or (single and judge[5] and judge[5] != startup[2]):
                continue
            score = sector_fit(dict(zip(FOCUS_FIELDS, startup)), person, settings)[0]
            if not score:
                continue
            below = score < settings['threshold']
            places = [variable(size * count, -score if scored else int(below and goal == 'good fit')) for _ in judge[2]]
            weak += places if below else []
            for role, place in zip(judge[2], places):
                filled[startup, role][place] = 1
            if len(places) > 1:
                shared.append((startup[2] if single else '', places, size))
            loads.setdefault(startup[2] if single else '', []).extend(places)
        for group, places in loads.items():
            loyal = sum(previous[key][0] for key in ids) / count if scored and judge[6] and judge[6] == group else 0
            serving[judge, group] = variable(count, -loyal * STABILITY_BONUS)
            rule(dict.fromkeys(places, 1) | {serving[judge, group]: -judge[3]}, -np.inf, 0)
        for group, places, size in shared:
            # Nobody takes two seats on one panel, so only the judges serving this category count.
            rule(dict.fromkeys(places, 1) | {serving[judge, group]: -size}, -np.inf, 0)
        if loads:
            rule({serving[judge, group]: 1 for group in loads}, 0, count)
    if weak and most_weak is not None:
        rule(dict.fromkeys(weak, 1), 0, most_weak)
    for (startup, _), terms in filled.items():
        rule(terms, startups[startup], startups[startup])
    entries = [(number, index, value) for number, terms in enumerate(rows) for index, value in terms.items()]
    numbers, indexes, values = zip(*entries)
    # How many judges serve each category is the hard choice; the seats follow from it, so scoring leaves them free.
    whole = np.zeros(len(upper)) if scored else np.ones(len(upper))
    whole[list(serving.values())] = 1
    result = milp(cost, integrality=whole, bounds=Bounds(0, upper),
                  constraints=LinearConstraint(coo_matrix((values, (numbers, indexes)), shape=(len(rows), len(upper))).tocsr(), low, high),
                  options={'time_limit': float(time_limit), 'mip_rel_gap': gap})
    return result, empty, serving, judges, weak


def seat_check(data, time_limit=20):
    """Whether every required seat can be filled at the same time, without choosing who sits where.

    Judge minimums and additional seats are not part of it.
    """
    validate_inputs(data)
    if not data['startups'] or not data['judges']:
        raise ValueError('Add startup and judge profiles before checking feasibility.')
    seats = required_roles(data['settings'])
    result, empty, *_ = _grouped_seats(data, time_limit)
    # Stopping early proves a gap only as far as the solver's own lower bound.
    proven = math.ceil((result.mip_dual_bound or 0) - 1e-6)
    places = {}
    for ((primary, _, group, _), role), index in empty.items():
        if result.x is not None and (gap := round(result.x[index])):
            places[role, primary, group] = places.get((role, primary, group), 0) + gap
    if result.x is not None and not places:
        status = 'ok'
    else:
        status = 'short' if proven > 0 else 'unknown'
    gaps = [{'role': role, 'area': AREAS[area], 'category': category(group), 'seats': count}
            for (role, area, group), count in sorted(places.items(), key=lambda item: (seats.index(item[0][0]), -item[1], item[0]))]
    return {'status': status, 'missing': proven if status == 'short' else 0, 'gaps': gaps if status == 'short' else [],
            'seats': len(data['startups']) * len(seats)}


def plan_categories(data, keep, prefer, time_limit=120):
    """Decide which category each judge serves, as (judge id to category, whether time ran out), or (None, False).

    This is the slow part of matching. Once it is settled, seating the judges takes seconds.
    """
    groups = {row['startup_id']: row['revenue_group'] for row in data['startups']}
    if not data['settings']['single_category'] or not set(groups) - set(keep):
        return None, False

    def loads(pairs):
        found = {}
        for startup_id, judge_id in pairs:
            if startup_id in groups:
                by_group = found.setdefault(judge_id, {})
                by_group[groups[startup_id]] = by_group.get(groups[startup_id], 0) + 1
        return {key: (sum(counts.values()), max(counts, key=counts.get)) for key, counts in found.items()}

    held = loads((edge['startup_id'], edge['judge_id']) for panel in keep.values() for edge in panel)
    previous = loads((startup_id, judge_id) for startup_id, judge_id, role in prefer if role != 'Additional')
    fewest, *_, weak = _grouped_seats(data, time_limit / 2, 0.0, 'good fit', keep, held)
    most_weak = None if fewest.x is None else round(sum(fewest.x[index] for index in weak))
    result, empty, serving, judges, _ = _grouped_seats(data, time_limit, OPTIMALITY_GAP, 'score', keep, held, previous, most_weak)
    if result.x is None or any(result.x[index] > 1e-6 for index in empty.values()):
        return None, False
    plan = {key: group for key, (_, group) in held.items()}
    for judge, ids in judges.items():
        order = [(group, round(result.x[index])) for (kind, group), index in serving.items() if kind == judge]
        if order:
            # Judges the plan does not need join the first category, where they can still take a seat.
            names = [group for group, count in order for _ in range(count)]
            plan |= dict(zip(ids, names + [order[0][0]] * (len(ids) - len(names))))
    return plan, 1 in (fewest.status, result.status)


def mandatory_candidates(data):
    capacity = {row['judge_id']: limits(row, data['settings'])[1] for row in data['judges']}
    return [edge for edge in candidates(data) if edge['assignment_type'] == 'MANDATORY' and capacity[edge['judge_id']] > 0]


def area_capacity(data, edges=None):
    """Eligible judges and their shared capacity against demand, by startup primary focus area and role."""
    edges = mandatory_candidates(data) if edges is None else edges
    maximum = {row['judge_id']: limits(row, data['settings'])[1] for row in data['judges']}
    areas = {}
    for startup in data['startups']:
        areas.setdefault(startup['primary_focus_area'], set()).add(startup['startup_id'])
    eligible = {}
    for edge in edges:
        area = next((code for code, ids in areas.items() if edge['startup_id'] in ids), None)
        eligible.setdefault((area, edge['panel_role']), set()).add(edge['judge_id'])
    rows = []
    for code in sorted(areas, key=lambda code: (-len(areas[code]), AREAS[code])):
        row = {'code': code, 'area': AREAS[code], 'startups': len(areas[code])}
        for role in required_roles(data['settings']):
            judges = eligible.get((code, role), set())
            capacity = sum(maximum[key] for key in judges)
            ratio = capacity / len(areas[code])
            row[role] = {'judges': len(judges), 'capacity': capacity, 'ratio': ratio,
                         'status': 'Short' if ratio < 1 else 'Tight' if ratio < 1.5 else 'OK'}
        rows.append(row)
    return rows


def area_detail(data, code, role, edges=None):
    """Judges who can fill a role for startups led by one focus area, and the startups that depend on them."""
    edges = mandatory_candidates(data) if edges is None else edges
    startups = {row['startup_id']: row for row in data['startups'] if row['primary_focus_area'] == code}
    judges = {row['judge_id']: row for row in data['judges']}
    by_judge, by_startup = {}, {key: 0 for key in startups}
    for edge in edges:
        if edge['startup_id'] in startups and edge['panel_role'] == role:
            by_judge[edge['judge_id']] = by_judge.get(edge['judge_id'], 0) + 1
            by_startup[edge['startup_id']] += 1
    judge_rows = [{'Judge': judges[key]['judge_name'], 'Primary focus area': AREAS[judges[key]['primary_focus_area']],
                   'Secondary focus area': AREAS.get(judges[key]['secondary_focus_area'] or '', ''),
                   'Maximum': limits(judges[key], data['settings'])[1], 'Eligible startups': count}
                  for key, count in by_judge.items()]
    startup_rows = [{'Startup': startups[key]['startup_name'], 'Category': category(startups[key]['revenue_group']),
                     f'Eligible {role} judges': count} for key, count in by_startup.items()]
    return (sorted(judge_rows, key=lambda row: (-row['Eligible startups'], row['Judge'].casefold())),
            sorted(startup_rows, key=lambda row: (row[f'Eligible {role} judges'], row['Startup'].casefold())))


def _change_issue(data, edges, judge_ids, check_minimum=True):
    """Workload or category rule broken for the touched judges, as a reason, or '' when the change fits.

    Adding a seat never lowers a load, so additions skip the minimum check: a judge below their minimum can still gain seats.
    """
    judges = {row['judge_id']: row for row in data['judges']}
    for judge_id in judge_ids:
        judge = judges[judge_id]
        assigned = [edge['revenue_group'] for edge in edges if edge['judge_id'] == judge_id]
        minimum, maximum = limits(judge, data['settings'])
        if check_minimum and len(assigned) < minimum:
            return f'{judge["judge_name"]} would fall below their minimum of {minimum}'
        if len(assigned) > maximum:
            return f'At maximum ({maximum}/{maximum})'
        if len(set(assigned)) > 1 and data['settings']['single_category']:
            other = next(group for group in GROUPS if group in assigned and group != assigned[-1])
            return f'Serves {category(other)} startups'
    return ''


def _clean(edge, assignment_id):
    return edge | {'assignment_id': assignment_id, 'rule_violation': 0, 'violated_rules': ''}


def replacement_review(data, run, edge_id):
    """Rank every judge who shares a focus area with the startup: direct replacements, swaps and rejection reasons."""
    review = {'current': None, 'options': [], 'rejected': [], 'unrelated': 0}
    if run['status'] != 'ready' or run['mode'] != 'strict':
        return review
    current = next((edge for edge in run['edges'] if edge['assignment_id'] == edge_id), None)
    if current is None or current['startup_id'] in run['approved']:
        return review
    review['current'] = current
    startup_id, role, outgoing = current['startup_id'], current['panel_role'], current['judge_id']
    startup = next(row for row in data['startups'] if row['startup_id'] == startup_id)
    settings = data['settings']
    others = [edge for edge in run['edges'] if edge['assignment_id'] != edge_id]
    on_panel = {edge['judge_id'] for edge in others if edge['startup_id'] == startup_id}
    conflicts = {row_key('conflicts', row): row for row in data['conflicts'] if row['severity'] != 'CLEARED'}
    # Only pairs with this startup or the outgoing judge can change hands, so no other pair is worked out.
    index = {(edge['startup_id'], edge['judge_id'], edge['panel_role']): edge
             for pairs in ({'startups': [startup]}, {'judges': [row for row in data['judges'] if row['judge_id'] == outgoing]})
             for edge in candidates(data | pairs) if not edge['good_fit_threshold_violation']}
    seats = _seats_by_judge(run['edges'])
    outgoing_panels = {edge['startup_id'] for edge in others if edge['judge_id'] == outgoing}
    for judge in data['judges']:
        key = judge['judge_id']
        if key == outgoing:
            continue
        score, area, basis = sector_fit(startup, judge, settings)
        if not score:
            review['unrelated'] += 1
            continue
        minimum, maximum = limits(judge, settings)
        row = {'judge_id': key, 'judge_name': judge['judge_name'], 'total_score': score, 'focus_area': area, 'basis': basis,
               'load': len(seats.get(key, ())), 'maximum': maximum,
               'group': ', '.join(sorted({category(edge['revenue_group']) for edge in seats.get(key, ())}))}
        conflict = conflicts.get(row_key('conflicts', startup | judge))
        reason = ('Already on this panel' if key in on_panel else
                  f'Conflict of interest ({conflict["severity"].lower()}): {conflict["reason"]}' if conflict else '')
        edge = index.get((startup_id, key, role))
        if not reason and edge is None:
            reason = (f'Organisation type does not fill the {role} seat' if role in ROLES else
                      f'Below the minimum score of {settings["threshold"]} for a suitable match')
        if reason:
            review['rejected'].append(row | {'reason': reason})
            continue
        incoming = _clean(edge, edge_id)
        both = [other for other in others if other['judge_id'] in (outgoing, key)]
        issue = _change_issue(data, [*both, incoming], (outgoing, key))
        if not issue:
            review['options'].append(row | {'action': 'replace', 'edge': incoming})
            continue
        best = None
        for moved in both:
            target = moved['startup_id']
            if moved['judge_id'] != key or target in run['approved'] or target in outgoing_panels:
                continue
            back = index.get((target, outgoing, moved['panel_role']))
            if back is None:
                continue
            back = _clean(back, moved['assignment_id'])
            after = [back if edge['assignment_id'] == moved['assignment_id'] else edge for edge in both]
            if _change_issue(data, [*after, incoming], (outgoing, key)):
                continue
            gain = score + back['total_score'] - current['total_score'] - moved['total_score']
            if best is None or gain > best[0]:
                best = (gain, moved, back)
        if best:
            gain, moved, back = best
            review['options'].append(row | {'action': 'swap', 'edge': incoming, 'swap_edge': back, 'swap_from': moved,
                                            'net_fit': gain})
        else:
            review['rejected'].append(row | {'reason': issue})
    review['options'].sort(key=lambda row: (row['action'] != 'replace', -row['total_score'], row['load'], row['judge_name']))
    review['rejected'].sort(key=lambda row: (-row['total_score'], row['judge_name']))
    return review


def replacement_options(data, run, edge_id):
    return [option['edge'] for option in replacement_review(data, run, edge_id)['options'] if option['action'] == 'replace']


def _seats_by_judge(edges):
    seats = {}
    for edge in edges:
        seats.setdefault(edge['judge_id'], []).append(edge)
    return seats


def _additions(data, run, startups, judges):
    """Additional seats that could be added between these startups and judges without exceptions or a broken workload rule.

    Pairing everyone with everyone is slow for a large roster, so callers pass only the profiles they ask about.
    """
    if run['status'] != 'ready' or run['mode'] != 'strict':
        return []
    panels = {row['startup_id']: [] for row in startups if row['startup_id'] not in run['approved']}
    for edge in run['edges']:
        if edge['startup_id'] in panels:
            panels[edge['startup_id']].append(edge)
    open_panels = {key for key, panel in panels.items()
                   if sum(edge['assignment_type'] == 'ADDITIONAL' for edge in panel) < data['settings']['additional']}
    seated = {(edge['startup_id'], edge['judge_id']) for panel in panels.values() for edge in panel}
    seats = _seats_by_judge(run['edges'])
    numbers = [int(match.group(1)) for edge in run['edges'] if (match := re.fullmatch(r'A-(\d+)', str(edge['assignment_id'])))]
    assignment_id = f'A-{max(numbers, default=0) + 1:05d}'
    asked = data | {'startups': [row for row in startups if row['startup_id'] in open_panels], 'judges': judges}
    options = []
    for edge in candidates(asked):
        judge_id = edge['judge_id']
        if (edge['assignment_type'] != 'ADDITIONAL' or edge['good_fit_threshold_violation']
                or (edge['startup_id'], judge_id) in seated):
            continue
        added = _clean(edge, assignment_id)
        if not _change_issue(asked, [*seats.get(judge_id, ()), added], (judge_id,), check_minimum=False):
            options.append(added)
    return options


def addition_options(data, run, startup_id):
    """Additional judges who fit this panel, best fit first."""
    startups = [row for row in data['startups'] if row['startup_id'] == startup_id]
    return sorted(_additions(data, run, startups, data['judges']),
                  key=lambda edge: (-edge['total_score'], edge['judge_name'], edge['judge_id']))


def judge_additions(data, run, judge_id):
    """Panels this judge could join as an additional judge, best fit first."""
    judges = [row for row in data['judges'] if row['judge_id'] == judge_id]
    return sorted(_additions(data, run, data['startups'], judges),
                  key=lambda edge: (-edge['total_score'], edge['startup_name'], edge['startup_id']))


def add_seats(data, run, judge_id, startup_ids):
    """The run's edges with this judge added to each panel in turn, or a ValueError if one no longer fits."""
    edges = list(run['edges'])
    for key in startup_ids:
        added = next((edge for edge in addition_options(data, run | {'edges': edges}, key) if edge['judge_id'] == judge_id), None)
        if added is None:
            raise ValueError('One of the added startups no longer fits this judge. Review the draft and try again.')
        edges.append(added)
    return edges


def _edge_issue(data, startup, edge):
    """Why a previously approved assignment no longer fits the current roster, or '' if it still does."""
    judge = next((row for row in data['judges'] if row['judge_id'] == edge['judge_id']), None)
    name = edge['judge_name']
    if judge is None:
        return f'{name} was removed from the roster'
    blocked = {row_key('conflicts', row) for row in data['conflicts'] if row['severity'] != 'CLEARED'}
    if row_key('conflicts', startup | judge) in blocked:
        return f'{name} now has a conflict with this startup'
    if not sector_fit(startup, judge, data['settings'])[0]:
        return f'{name} no longer shares a focus area'
    if edge['assignment_type'] == 'MANDATORY' and edge['panel_role'] not in judge_roles(judge, data['settings']):
        return f'{name} is no longer listed as {edge["panel_role"]}'
    return ''


def carry_plan(data, previous):
    """Split a previous run's approved panels into those that still fit ``data`` and those to reopen.

    Returns (keep, reopened): keep maps startup ids to current candidate edges; reopened lists
    {startup_id, startup_name, reason} for approvals that can no longer stand.
    """
    result = previous['result']
    startups = {row['startup_id']: row for row in data['startups']}
    names = {row['startup_id']: row['startup_name'] for row in previous['inputs']['startups']}
    current = {(edge['startup_id'], edge['judge_id'], edge['panel_role']): edge for edge in candidates(data)}
    settings = data['settings']
    keep, reopened = {}, []

    def reopen(key, reason):
        reopened.append({'startup_id': key, 'startup_name': names.get(key, key), 'reason': reason})

    for key in sorted(result['approved'], key=lambda key: result['approved'][key]['at']):
        panel = [edge for edge in result['edges'] if edge['startup_id'] == key]
        if key not in startups:
            reopen(key, 'Startup was removed from the roster')
            continue
        startup = startups[key]
        if any(edge['revenue_group'] != startup['revenue_group'] for edge in panel):
            reopen(key, 'Startup category changed')
            continue
        if sum(edge['assignment_type'] == 'ADDITIONAL' for edge in panel) > settings['additional']:
            reopen(key, 'Panel has more additional judges than the rules now allow')
            continue
        seats = {edge['panel_role'] for edge in panel if edge['assignment_type'] == 'MANDATORY'}
        if seats != set(required_roles(settings)):
            reopen(key, 'The required seats changed')
            continue
        missing = [edge for edge in panel if (key, edge['judge_id'], edge['panel_role']) not in current]
        if missing:
            reopen(key, '; '.join(dict.fromkeys(_edge_issue(data, startup, edge) or
                                                 f"{edge['judge_name']} no longer qualifies as {edge['panel_role']}"
                                                 for edge in missing)))
            continue
        keep[key] = [current[key, edge['judge_id'], edge['panel_role']] for edge in panel]

    # Kept panels cannot push a judge past the current maximum or across revenue groups; drop the latest approvals first.
    judges = {row['judge_id']: row for row in data['judges']}
    for key in reversed(list(keep)):
        load, groups = {}, {}
        for edge in (edge for panel in keep.values() for edge in panel):
            load[edge['judge_id']] = load.get(edge['judge_id'], 0) + 1
            groups.setdefault(edge['judge_id'], set()).add(edge['revenue_group'])
        over = [edge['judge_name'] for edge in keep[key]
                if load[edge['judge_id']] > limits(judges[edge['judge_id']], settings)[1] or (settings['single_category'] and len(groups[edge['judge_id']]) > 1)]
        if over:
            del keep[key]
            reopen(key, f'{name_list_text(over)} would exceed the current workload rules')
    return keep, reopened


def name_list_text(names):
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def redraft_changes(previous, result, kept):
    """Summarise how panels outside the kept set and judge workloads moved between two drafts."""
    def panels(run_result):
        out = {}
        for edge in run_result['edges']:
            out.setdefault(edge['startup_id'], set()).add((edge['judge_id'], edge['panel_role']))
        return out

    def loads(run_result):
        out = {}
        for edge in run_result['edges']:
            out[edge['judge_id']] = out.get(edge['judge_id'], 0) + 1
        return out

    before, after = panels(previous['result']), panels(result)
    changed = sorted(key for key in set(before) | set(after) if key not in kept and before.get(key) != after.get(key))
    names = {edge['judge_id']: edge['judge_name'] for run_result in (previous['result'], result) for edge in run_result['edges']}
    old, new = loads(previous['result']), loads(result)
    moved = [{'judge_id': key, 'judge_name': names[key], 'before': old.get(key, 0), 'after': new.get(key, 0)}
             for key in sorted(set(old) | set(new), key=lambda key: names[key].casefold()) if old.get(key, 0) != new.get(key, 0)]
    return changed, moved


STATUSES = ('Needs attention', 'Ready to approve', 'Approved')


def panel_board(run, current=True):
    """Summarise each startup's panel for the review board, in review order."""
    result = run['result']
    data = run['inputs']
    threshold = data['settings']['threshold']
    approved = result['approved']
    reopened = {row['startup_id'] for row in result.get('carried', {}).get('reopened', [])}
    panels = {row['startup_id']: [] for row in data['startups']}
    for edge in result['edges']:
        panels.setdefault(edge['startup_id'], []).append(edge)
    rows = []
    for startup in data['startups']:
        key = startup['startup_id']
        edges = panels[key]
        required = {edge['panel_role']: edge for edge in edges if edge['assignment_type'] == 'MANDATORY'}
        additional = [edge for edge in edges if edge['assignment_type'] == 'ADDITIONAL']
        unfilled = [role for role in required_roles(data['settings']) if role not in required]
        blocker = ('Generate a new draft with the current profiles and settings.' if not current else
                   'Required judging roles are unfilled.' if unfilled else
                   'Additional assignments need to meet the workload rules.' if result['status'] != 'ready' else '')
        flagged = any(edge.get('rule_violation') for edge in edges)
        scores = [edge['total_score'] for edge in edges]
        lowest = min(scores) if scores else None
        status = ('Approved' if key in approved else 'Needs attention' if blocker or flagged else 'Ready to approve')
        reasons = [*(['Approval reopened'] if key in reopened and key not in approved else []),
                   *(f'{role} unfilled' for role in unfilled), *(['Flagged exception'] if flagged else []),
                   *(['Weak match'] if lowest is not None and lowest < threshold else [])]
        rows.append({
            'startup_id': key, 'startup_name': startup['startup_name'], 'revenue_group': startup['revenue_group'],
            'primary_focus_area': AREAS.get(startup['primary_focus_area'], ''),
            'secondary_focus_area': AREAS.get(startup['secondary_focus_area'] or '', ''),
            'required': required, 'additional': additional, 'unfilled': unfilled, 'blocker': blocker,
            'flagged': flagged, 'lowest_fit': lowest, 'weak_fit': lowest is not None and lowest < threshold,
            'status': status, 'reasons': reasons,
            'search': ' '.join([startup['startup_name'], AREAS.get(startup['primary_focus_area'], ''),
                                AREAS.get(startup['secondary_focus_area'] or '', ''),
                                *(edge['judge_name'] for edge in edges)]).casefold(),
        })
    return sorted(rows, key=lambda row: (STATUSES.index(row['status']), row['startup_name'].casefold(), row['startup_id']))
