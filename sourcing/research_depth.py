"""Shared defaults for the amount of research attempted in each run."""

from .budgets import effective_limits
from .config import DEFAULTS


LOW = {
    'max_pages_per_source': 1,
    'source_batch_size': 10,
    'adaptive_source_depth': False,
    'max_organizations_per_source': 5,
    'max_website_queries': 1,
    'max_website_pages': 1,
    'max_contact_queries': 2,
    'max_contact_pages': 2,
    'enrichment_max_pages': 3,
    'enrichment_max_queries': 1,
    'browser_retry': False,
    'browser_timeout_seconds': DEFAULTS['browser_timeout_seconds'],
    'max_discovery_pages': 2,
    'max_discovery_queries': 1,
    'max_discovery_results': 10,
    'max_openalex_authors': 3,
    'max_founder_startups_per_source': 3,
    'max_founder_pages_per_startup': 2,
    'max_founder_searches_per_startup': 1,
}
HIGH = {
    'max_pages_per_source': 5,
    'source_batch_size': 40,
    'adaptive_source_depth': True,
    'max_organizations_per_source': 20,
    'max_website_queries': 3,
    'max_website_pages': 5,
    'max_contact_queries': 4,
    'max_contact_pages': 8,
    'enrichment_max_pages': 10,
    'enrichment_max_queries': 4,
    'browser_retry': True,
    'browser_timeout_seconds': 30,
    'max_discovery_pages': 8,
    'max_discovery_queries': 2,
    'max_discovery_results': 40,
    'max_openalex_authors': 12,
    'max_founder_startups_per_source': 15,
    'max_founder_pages_per_startup': 8,
    'max_founder_searches_per_startup': 4,
}
RESEARCH_DEPTH_PRESETS = {'Low': LOW, 'Medium': {key: DEFAULTS[key] for key in LOW}, 'High': HIGH}
RESEARCH_DEPTH_FIELDS = tuple(LOW)
RESEARCH_DEPTHS = (*RESEARCH_DEPTH_PRESETS, 'Custom')


def resolve_research_depth(config):
    depth = config.get('research_depth')
    if depth not in RESEARCH_DEPTHS:
        # Older settings have no preset label. Keep any per-run edits.
        saved = effective_limits(config)
        standard = effective_limits(DEFAULTS)
        depth = 'Medium' if all(saved[key] == standard[key] for key in RESEARCH_DEPTH_FIELDS) else 'Custom'
    return {**config, **RESEARCH_DEPTH_PRESETS.get(depth, {}), 'research_depth': depth}


def apply_run_overrides(config, overrides):
    """Apply one run's choices: its depth first, then any limits edited on top of it."""
    if 'research_depth' not in overrides:
        return {**config, **overrides}
    if overrides['research_depth'] not in RESEARCH_DEPTHS:
        raise ValueError('Choose a supported research depth.')
    preset = research_depth_preview(config, overrides['research_depth'])
    result = {**preset, **overrides}
    if any(result[key] != preset[key] for key in RESEARCH_DEPTH_FIELDS):
        result['research_depth'] = 'Custom'
    return result


def research_depth_preview(config, depth):
    return effective_limits(resolve_research_depth({**config, 'research_depth': depth}))
