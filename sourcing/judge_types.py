"""Readable judge types for source catalogue filters."""
import re

from .domain import norm
from prism.policies.judge.config import canonical_category


JUDGE_TYPES = {'industry': 'Industry', 'vc': 'Venture capitalists', 'academic': 'Academics',
               'policymaker': 'Policymakers',
               'tto': 'Technology transfer professionals'}


def judge_type_label(category, default='Not classified'):
    return JUDGE_TYPES.get(canonical_category(category), default)


def source_judge_types(row):
    value = row.get('category_target') or ''
    categories = value if isinstance(value, (list, tuple, set)) else re.split(r'[;,|]', str(value))
    labels = {norm(key): label for key, label in JUDGE_TYPES.items()}
    labels.update({norm(label): label for label in JUDGE_TYPES.values()})
    return sorted({labels.get(norm(category), judge_type_label(category, str(category).strip().replace('_', ' ').capitalize()))
                   for category in categories if str(category or '').strip()}) or ['Not specified']
