"""Safe, structured usage notices shared by workers and the interface."""
import hashlib
import json
import re


SHARED_LABELS = {'daily_search_limit': 'Daily search request limit',
    'daily_llm_limit': 'Daily model request limit', 'daily_crawl_limit': 'Daily crawler request limit',
    'daily_enrichment_limit': 'Daily enrichment request limit'}


def event_id(event):
    fields = ('feature', 'provider', 'scope', 'period', 'setting_key')
    return hashlib.sha256(json.dumps({k: event.get(k) for k in fields}, sort_keys=True).encode()).hexdigest()[:20]


def setting_label(event):
    if event.get('scope') == 'account':
        if event.get('provider') == 'DuckDuckGo':
            return 'DuckDuckGo search settings'
        return (event.get('provider') or 'Service') + ' account settings'
    if event.get('scope') == 'shared':
        return SHARED_LABELS.get(event.get('setting_key'), 'Shared usage limits')
    if event.get('scope') == 'provider':
        return f'{event["provider"]} {event["period"]} request limit'
    return 'Usage & limits'


def settings_section(event):
    if event.get('scope') != 'account':
        return 'Usage & limits'
    provider = event.get('provider')
    if provider in {'Firecrawl', 'Crawl4AI'}:
        return 'Crawlers'
    if provider in {'Google', 'OpenAI', 'DeepSeek', 'Anthropic'}:
        return 'Language models'
    if provider in {'Hunter', 'Apollo'}:
        return 'Contact enrichment'
    return 'Search provider'


def limit_events(run):
    """Keep older saved runs actionable without inventing an affected provider."""
    if run.get('usage_limits'):
        return run['usage_limits']
    events = []
    for message in run.get('errors', []):
        match = re.search(r'shared daily (search|crawl|llm|enrichment) limit', message, re.I)
        if not match:
            continue
        category = match[1].lower()
        event = dict(feature='Candidate search' if run.get('kind') == 'candidate' else run.get('operation', 'Contact search'),
            provider=None, scope='shared', period='daily', category=category,
            setting_key=f'daily_{category}_limit', limit=run.get('config', {}).get(f'daily_{category}_limit'),
            subject=message.split(': ', 1)[0] if ': ' in message else '')
        if event_id(event) not in {event_id(e) for e in events}:
            events.append(event)
    return events
