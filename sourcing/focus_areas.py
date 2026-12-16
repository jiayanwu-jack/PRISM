"""Versioned competition fit, separate from the original industry description.

Only attributed product/role quotations establish a match. Imported labels and
old taxonomy aliases are hints; they never establish competition suitability.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from .domain import web_url

CONFIG = json.loads((Path(__file__).resolve().parents[1] / 'prism/policies/data/focus_areas_2027.json').read_text(encoding='utf-8'))
POLICY = CONFIG['version']
NAMES = tuple(area['name'] for area in CONFIG['areas'])
ALIASES = {name.casefold(): area['name'] for area in CONFIG['areas'] for name in [area['name'], *area['aliases']]}


def canonical(value):
    return ALIASES.get(str(value or '').strip().casefold(), '')


def labels(value):
    items = value if isinstance(value, (list, tuple)) else re.split(r'[;|\n]', str(value or ''))
    return list(dict.fromkeys(canonical(item) for item in items if canonical(item)))


def evidence_blocks(row):
    """Saved evidence is candidate-specific; never inspect whole fetched pages."""
    url = web_url(row.get('source_url')) or web_url(row.get('discovery_source_url')) or web_url(row.get('organization_url'))
    blocks = []
    for field in ('sector_evidence', 'description_evidence', 'description', 'evidence'):
        quote = str(row.get(field) or '').strip()
        if quote and len(quote) <= 3000 and url:
            blocks.append({'evidence': quote, 'source_url': url})
    for item in [*(row.get('focus_findings') or []), *(row.get('profile_findings') or []), *(row.get('judge_experience') or [])]:
        if item.get('evidence') and web_url(item.get('source_url')):
            blocks.append({'evidence': str(item['evidence'])[:3000], 'source_url': web_url(item['source_url'])})
    return blocks


def _hits(text, keyword):
    return bool(re.search(r'(?<!\w)' + re.escape(keyword) + r'\w*', text, re.I))


def classify(row):
    result = dict(row)
    review = row.get('focus_review') or {}
    declared = labels(row.get('declared_focus_areas') or row.get('sector'))
    matches = []
    if review.get('reviewed') is True and review.get('evidence') and web_url(review.get('source_url')):
        selected = labels(review.get('areas') or [])
        matches = [{'area': name, 'evidence': review['evidence'], 'source_url': web_url(review['source_url']), 'basis': 'reviewed'} for name in selected]
    else:
        for area in CONFIG['areas']:
            for block in evidence_blocks(row):
                text = block['evidence']
                if not any(_hits(text, keyword) for keyword in area['keywords']):
                    continue
                # Generic enabling technologies are not evidence of a relevant
                # application. Require an explicit societal/urban outcome.
                if area['name'] == 'Emerging Tech' and not any(_hits(text, word) for word in
                        ('public safety', 'urban infrastructure', 'disability', 'accessibility', 'disaster response')):
                    continue
                matches.append({'area': area['name'], **block, 'basis': 'source_evidence'})
                break
    result.update(focus_policy=POLICY, focus_areas=[m['area'] for m in matches],
                  focus_area_label='; '.join(m['area'] for m in matches), focus_evidence=matches,
                  focus_suggestions=declared, focus_status='Matched' if matches else 'Needs review',
                  focus_review_required=not bool(matches))
    return result


def tooltip(row):
    return '\n'.join(f"{m['area']}: {m['evidence']} ({m['source_url']})" for m in row.get('focus_evidence') or []) or 'Focus-area fit needs evidence or review.'


def prompt():
    return ('Competition focus areas: ' + '; '.join(area['name'] + ': ' + area['description'] for area in CONFIG['areas'])
            + '. Keep original industry wording in sector. Return focus_evidence as an exact candidate-specific product or expertise quote. '
            'Generic AI, fintech, education or sustainability claims alone do not prove fit. Do not exclude uncertain candidates; leave fit for review. ')
