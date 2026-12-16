"""Use competition names in Sector while retaining original industry wording.

A renamed industry/category is a label, not verified competition suitability.
Only focus_areas.classify controls the evidence-based fit assessment.
"""
from functools import lru_cache
import re

from .focus_areas import CONFIG, NAMES, canonical

POLICY = 'competition-sector-labels-2027-v2-original-fallback'
FIELDS = {'sector', 'industry', 'primary_sector', 'sectors', 'original_sector',
          'original_sector_fields', 'sector_policy', 'sector_label_basis', 'sector_manual'}


def mapped_labels(value):
    """The competition sectors named in ``value``, as a new list."""
    return list(_mapped_labels(tuple(map(str, value)) if isinstance(value, (list, tuple)) else str(value or '')))


@lru_cache(maxsize=20_000)
def _mapped_labels(value):
    tokens = value if isinstance(value, tuple) else re.split(r'[;|/\n]', value)
    result = []
    industry = CONFIG.get('industry_label_aliases', {})
    for token in tokens:
        label = canonical(token)
        matches = [label] if label else industry.get(str(token).strip().casefold(), [])
        result.extend(name for name in matches if name in NAMES and name not in result)
    return result


def sector_names(row):
    raw = row.get('sector') if 'sector' in row else row.get('industry') or row.get('primary_sector') or row.get('sectors') or ''
    names = mapped_labels(raw)
    if not row.get('sector_manual'):
        names = names or mapped_labels(row.get('focus_areas') or [])
    if names:
        return names
    previous = row.get('original_sector_fields') or {}
    original = (raw or row.get('original_sector') or previous.get('sector') or previous.get('industry')
                or previous.get('primary_sector') or previous.get('sectors') or '')
    if not original:
        return []
    return mapped_labels(original) or (list(original) if isinstance(original, (list, tuple)) else [str(original)])


def normalise(row):
    result = dict(row)
    raw = row.get('sector') if 'sector' in row else row.get('industry') or row.get('primary_sector') or row.get('sectors') or ''
    names = sector_names(row)
    label = '; '.join(names)
    if raw and (str(raw) != label or not mapped_labels(raw)) and not result.get('original_sector'):
        result['original_sector'] = raw
    if not result.get('original_sector_fields'):
        previous = {key: row[key] for key in ('sector', 'industry', 'primary_sector', 'sectors') if row.get(key)}
        if previous and any(mapped_labels(value) != [value] for value in previous.values()):
            result['original_sector_fields'] = previous
    basis = ('manual' if row.get('sector_manual') else 'existing_label' if mapped_labels(raw)
             else 'source_evidence' if names and all(name in NAMES for name in names)
             else 'original' if names else 'unmapped')
    if row.get('sector_policy') == POLICY and raw == label and row.get('sector_label_basis'):
        basis = row['sector_label_basis']
    result.update(sector=label, sector_policy=POLICY, sector_label_basis=basis)
    for field in ('industry', 'primary_sector', 'sectors'):
        if field in row:
            result[field] = (names[0] if names else '') if field == 'primary_sector' else names if isinstance(row[field], list) else label
    return result


def tooltip(row):
    previous = row.get('original_sector') or ''
    return ('Previous industry wording: ' + str(previous) + '. ' if previous else '') + (
        'Sector uses the 2027 competition labels. Competition fit is assessed separately from saved evidence.' if mapped_labels(row.get('sector'))
        else 'No matching competition sector; the original industry is shown.' if sector_names(row)
        else 'No sector has been recorded.')
