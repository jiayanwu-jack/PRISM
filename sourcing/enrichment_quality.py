"""Conservative fact comparison and usefulness rules for enrichment."""
from copy import deepcopy
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .domain import norm


EMPTY = {'', 'unknown', 'unclassified', 'not recorded', 'needs review', 'review', 'not checked', 'unverified', 'not_checked'}
POSITIVE = {'valid', 'provider_verified', 'smtp_verified', 'recent_correspondence'}
NEGATIVE = {'invalid', 'rejected', 'no_mail_service', 'disposable'}


def missing(value):
    return norm(value).replace('_', ' ') in {v.replace('_', ' ') for v in EMPTY}


def title_parts(value):
    text = str(value or '').casefold()
    text = re.sub(r'\bco[\s-]*founder\b', 'cofounder', text)
    for phrase, short in {'chief executive officer': 'ceo', 'chief marketing officer': 'cmo',
            'chief technology officer': 'cto', 'chief financial officer': 'cfo',
            'chief operating officer': 'coo'}.items():
        text = text.replace(phrase, short)
    text = re.sub(r'\bprof\.?\b', 'professor', text)
    return tuple(sorted({norm(part) for part in re.split(r'\s+(?:and)\s+|[&/|,;]', text) if norm(part)}))


def useful_title(value):
    raw = norm(value)
    if raw in {'prof', 'dr', 'mr', 'mrs', 'ms', 'miss', 'sir', 'phd', 'ph d', 'md', 'mba'}:
        return False
    generic = {'athlete', 'entrepreneur', 'innovator', 'visionary', 'leader', 'businessperson',
               'professional', 'speaker', 'enthusiast', 'expert', 'and', 'serial', 'successful'}
    return bool(raw) and not set(raw.split()).issubset(generic)


def value_key(field, value):
    if field == 'sector':
        from .sectors import mapped_labels
        if names := mapped_labels(value):
            return ';'.join(sorted(names))
    if field == 'title':
        return '|'.join(title_parts(value))
    if field.endswith('_url'):
        try:
            parsed = urlsplit(str(value or ''))
            query = [(k, v) for k, v in parse_qsl(parsed.query) if not k.startswith('utm_') and k not in {'trk', 'trackingId'}]
            return (parsed.hostname or '').casefold().removeprefix('www.') + parsed.path.rstrip('/') + ('?' + urlencode(query) if query else '')
        except ValueError:
            return str(value or '').strip()
    text = norm(value)
    if field == 'country':
        return {'usa': 'united states', 'us': 'united states', 'u s': 'united states',
            'united states of america': 'united states', 'uk': 'united kingdom', 'u k': 'united kingdom'}.get(text, text)
    return text


def equivalent(field, first, second):
    return value_key(field, first) == value_key(field, second)


def title_addition(existing, incoming):
    old, new = set(title_parts(existing)), set(title_parts(incoming))
    return bool(old and old < new)


def supported_title(value, quote):
    """Allow source-worded conjunction/abbreviation variants, never a new role."""
    if not useful_title(value):
        return False
    words = ' ' + norm(re.sub(r'\bco[\s-]*founder\b', 'cofounder', str(quote), flags=re.I)) + ' '
    for part in title_parts(value):
        alternatives = [part]
        long_forms = {'ceo': 'chief executive officer', 'cmo': 'chief marketing officer',
            'cto': 'chief technology officer', 'cfo': 'chief financial officer', 'coo': 'chief operating officer'}
        if part in long_forms:
            alternatives.append(long_forms[part])
        if not any(' ' + candidate + ' ' in words for candidate in alternatives):
            return False
    return True


def verification_resolution(current, incoming):
    """An incomplete retry must never erase a more informative saved result."""
    old, new = str(current or '').casefold(), str(incoming or '').casefold()
    old = 'provider_verified' if old == 'valid' else old
    new = 'provider_verified' if new == 'valid' else new
    if old == new:
        return 'refresh'
    if missing(old) or old in {'unknown', 'verification_failed'}:
        return 'automatic'
    if old in POSITIVE and new in POSITIVE:
        return 'refresh'
    if old in POSITIVE or old in NEGATIVE or new in NEGATIVE:
        return 'conflict' if new in POSITIVE | NEGATIVE else 'history'
    if new in POSITIVE:
        return 'automatic'
    rank = {'mx_valid': 1, 'mx_valid_unverified': 1, 'accept_all': 2}
    return 'automatic' if rank.get(new, 0) > rank.get(old, 0) else 'history'


def grouped_findings(results):
    """One fact with all corroborating sources, including earlier saved runs."""
    grouped = {}
    for report in results:
        for original in report.get('findings') or []:
            item = deepcopy(original)
            if item['kind'] == 'profile' and item['field'] == 'title' and not useful_title(item['value']):
                continue
            if item['kind'] == 'founder' and not item.get('identity_discovery'):
                item.update(new=False, context=True, label='Founder relationship',
                    status=item.get('status') if str(item.get('status', '')).startswith('Not applied') else 'Supporting evidence')
            if item['kind'] == 'verification':
                item.update(new=False, context=True)
            # Already-known scalar values add no actionable information.
            if not item.get('new') and item['kind'] in {'profile', 'sector', 'category', 'email', 'inferred_email'}:
                continue
            key = (report['id'], item['kind'], item['field'], value_key(item['field'], item['value']))
            entry = grouped.setdefault(key, {'candidate_id': report['id'], 'name': report.get('name') or report.get('organization') or report['id'],
                **item, 'corroborating_sources': [], 'supporting_records': [], 'proposal_ids': []})
            entry['new'] = entry.get('new', False) or item.get('new', False)
            if item.get('proposal_id') and item['proposal_id'] not in entry['proposal_ids']:
                entry['proposal_ids'].append(item['proposal_id'])
            proofs = item.get('corroborating_sources') or [{'source_url': item.get('source_url', ''), 'evidence': item.get('evidence', '')}]
            for proof in proofs:
                if proof not in entry['corroborating_sources']:
                    entry['corroborating_sources'].append(deepcopy(proof))
            for record in item.get('supporting_records') or [item.get('record') or {}]:
                if record and record not in entry['supporting_records']:
                    entry['supporting_records'].append(deepcopy(record))
    return list(grouped.values())


def email_checks(results):
    checks = []
    for report in results:
        if report.get('action') != 'Verify email':
            continue
        check = report.get('verification_attempt')
        if check:
            checks.append({'candidate_id': report['id'], 'name': report.get('name') or report['id'], **deepcopy(check)})
            continue
        finding = next((item for item in report.get('findings') or [] if item.get('kind') == 'verification'), None)
        if finding:
            checks.append({'candidate_id': report['id'], 'name': report.get('name') or report['id'],
                'value': finding['value'], 'detail': finding.get('evidence', ''), 'at': report.get('at', ''),
                'proposal_id': finding.get('proposal_id', ''), 'disposition': 'Recorded check'})
    return checks
