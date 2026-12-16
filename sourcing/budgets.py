"""App request allowances; these do not represent an account's credit balance."""
from copy import deepcopy
from contextlib import contextmanager
from functools import wraps
from inspect import signature


# Free local adapters are separate from the shared credit-service allowances.
# OpenAlex has a free daily allowance and paid usage, so it keeps its own cap.
PROVIDER_GROUPS = {'DuckDuckGo': 'free_search', 'Crawl4AI': 'local_crawl', 'OpenAlex': 'openalex',
                   'Brave': 'search', 'Tavily': 'search', 'Firecrawl': 'crawl',
                   'Google': 'llm', 'OpenAI': 'llm', 'DeepSeek': 'llm', 'Anthropic': 'llm',
                   'Hunter': 'enrichment', 'Apollo': 'enrichment'}
FREE_PROVIDERS = frozenset({'DuckDuckGo', 'Crawl4AI'})
SEPARATE_PROVIDERS = FREE_PROVIDERS | {'OpenAlex'}
DEFAULT_PROVIDER_LIMITS = {
    'DuckDuckGo': {'daily': 1000, 'monthly': None},
    'Crawl4AI': {'daily': 2000, 'monthly': None},
    'OpenAlex': {'daily': 1000, 'monthly': 10000},
    'Brave': {'daily': 100, 'monthly': 1000},
    'Tavily': {'daily': 100, 'monthly': 1000},
    'Firecrawl': {'daily': 50, 'monthly': 500},
    'Google': {'daily': 100, 'monthly': 1000},
    'OpenAI': {'daily': 25, 'monthly': 250},
    'DeepSeek': {'daily': 100, 'monthly': 1000},
    'Anthropic': {'daily': 25, 'monthly': 250},
    'Hunter': {'daily': 15, 'monthly': 50},
    'Apollo': {'daily': 15, 'monthly': 100},
}

ONLINE_RESEARCH_LIMITS = {
    'max_sources_per_run': 8,
    'max_candidates_per_run': 25,
    'source_batch_size': 20,
    'max_pages_per_source': 2,
}
ONLINE_DAILY_MODEL_LIMIT = 50
GOOGLE_ONLINE_LIMITS = {'daily': 20, 'monthly': 250}
USAGE_TIERS = ('Low', 'Medium', 'High', 'Unlimited', 'Custom')
SHARED_REQUEST_LIMITS = tuple(f'daily_{group}_limit' for group in ('search', 'llm', 'enrichment', 'crawl'))


def capped_limit(value, ceiling):
    return ceiling if value is None else min(int(value), ceiling)


def apply_online_limits(config):
    from prism.access import cloud_mode

    if not cloud_mode():
        return config
    result = deepcopy(config)
    for key, ceiling in ONLINE_RESEARCH_LIMITS.items():
        result[key] = capped_limit(result.get(key, ceiling), ceiling)
    tier = result.get('usage_tier')
    if tier != 'Unlimited':
        model_ceiling = 2 * ONLINE_DAILY_MODEL_LIMIT if tier == 'High' else ONLINE_DAILY_MODEL_LIMIT
        result['daily_llm_limit'] = capped_limit(result.get('daily_llm_limit'), model_ceiling)
        google = result.setdefault('provider_limits', {}).setdefault('Google', {})
        for period, ceiling in GOOGLE_ONLINE_LIMITS.items():
            google[period] = capped_limit(google.get(period, ceiling), ceiling)
    result['adaptive_source_depth'] = False
    return result


def provider_limits(config):
    limits = deepcopy(DEFAULT_PROVIDER_LIMITS)
    for provider, values in config.get('provider_limits', {}).items():
        if provider in limits:
            limits[provider].update(values)
    return limits


def effective_limits(config):
    from prism.testing import apply_limits
    return apply_limits(apply_online_limits(config))


def request_allowances(config, category, provider):
    if provider is None:
        return config[f'daily_{category}_limit'], None, None
    budget = provider_limits(config)[provider]
    shared = budget['daily'] if provider in SEPARATE_PROVIDERS else config[f'daily_{PROVIDER_GROUPS[provider]}_limit']
    return shared, budget['daily'], budget['monthly']


def usage_tier_settings(config, tier):
    """Preview a preset using the deployment's standard allowances, retaining zeros."""
    from .config import DEFAULTS
    baseline = effective_limits(DEFAULTS)
    current = provider_limits(config)
    standard = provider_limits(baseline)

    def allowance(value, default):
        if tier == 'Custom':
            return default if value is None else value
        if value == 0 or default is None:
            return value if value == 0 else None
        if tier == 'Unlimited':
            return None
        if tier == 'Low':
            return max(1, default // 2)
        return default * 2 if tier == 'High' else default

    budgets = {
        provider: {period: allowance(limits.get(period), standard[provider][period])
                   for period in ('daily', 'monthly')}
        for provider, limits in current.items()
    }
    return effective_limits({
        **config, 'usage_tier': tier, 'provider_limits': budgets,
        **{key: allowance(config.get(key), baseline[key]) for key in SHARED_REQUEST_LIMITS},
    })


def resolve_usage_config(config):
    tier = config.get('usage_tier')
    return usage_tier_settings(config, tier) if tier in USAGE_TIERS[:-1] else effective_limits(config)


class BudgetExceeded(ValueError):
    """A request blocked by a specific app allowance, without parsing prose."""

    def __init__(self, message, *, category, provider, period, scope, limit, used):
        super().__init__(message)
        self.details = dict(category=category, provider=provider, period=period,
                            scope=scope, limit=limit, used=used,
                            setting_key=f'daily_{category}_limit' if scope == 'shared' else 'provider_limits')


def usage_feature(label, *, provider_param='providers'):
    """Attribute even swallowed budget failures to the innermost research feature."""
    def decorate(function):
        parameters = signature(function)
        @wraps(function)
        def wrapped(*args, **kwargs):
            arguments = parameters.bind_partial(*args, **kwargs).arguments
            provider = arguments.get(provider_param)
            feature = label(arguments) if callable(label) else label
            with feature_context(provider, feature):
                return function(*args, **kwargs)
        return wrapped
    return decorate


@contextmanager
def feature_context(provider, feature):
    if provider is None:
        yield
        return
    previous = getattr(provider, 'usage_feature', None)
    provider.usage_feature = feature
    try:
        yield
    finally:
        provider.usage_feature = previous


@contextmanager
def fallback_context(provider, free_options):
    """Keep recovered free failures quiet, including page-reader warnings."""
    warnings = []
    previous_warning = getattr(provider, 'warning', None)
    outcome = {}
    if previous_warning:
        provider.warning = warnings.append
    try:
        handler = getattr(provider, 'fallback_notices', None)
        if handler:
            with handler(free_options) as outcome:
                yield outcome
        else:
            yield outcome
    finally:
        if previous_warning:
            provider.warning = previous_warning
            if not outcome.get('succeeded_with'):
                for warning in warnings:
                    previous_warning(warning)
