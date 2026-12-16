from __future__ import annotations

import os
from pathlib import Path

from .budgets import DEFAULT_PROVIDER_LIMITS

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = APP_DIR.parent


def outreach_app_dir(project_dir=PROJECT_DIR):
    return APP_DIR


TEST_MODE = os.getenv('SOURCING_TEST_MODE', 'false').strip().casefold() in {'1', 'true', 'yes'}
ACTUAL_DATA_DIR = (APP_DIR / 'data').resolve()
TEST_DATA_DIR = Path(os.getenv('SOURCING_TEST_DATA_DIR', APP_DIR / 'test_data')).resolve()
TEST_OUTREACH_DIR = Path(os.getenv('SOURCING_TEST_OUTREACH_DIR', outreach_app_dir() / 'test_data')).resolve()


def require_test_path(path, actual_dir, filename=None):
    path = Path(path).resolve()
    actual_dir = Path(actual_dir).resolve()
    if path == actual_dir or actual_dir in path.parents or (filename and path.name != filename):
        raise ValueError('The test version must use its separate test data folder and database.')
    return path


if TEST_MODE:
    require_test_path(TEST_DATA_DIR, ACTUAL_DATA_DIR)
    require_test_path(TEST_OUTREACH_DIR, outreach_app_dir() / 'data')
DATA_DIR = TEST_DATA_DIR if TEST_MODE else Path(os.getenv('SOURCING_DATA_DIR', ACTUAL_DATA_DIR)).resolve()
DATABASE_URL = (f'sqlite:///{(DATA_DIR / "sourcing_test.db").as_posix()}' if TEST_MODE else
                os.getenv('SOURCING_DATABASE_URL', f'sqlite:///{(DATA_DIR / "sourcing.db").as_posix()}'))
TEST_OUTREACH_PATH = TEST_OUTREACH_DIR / 'outreach_test.db'
TEST_OUTREACH_URL = f'sqlite:///{TEST_OUTREACH_PATH.as_posix()}'


def require_test_outreach_url(value=''):
    from sqlalchemy.engine import make_url
    parsed = make_url(value or TEST_OUTREACH_URL)
    if parsed.get_backend_name() != 'sqlite' or not parsed.database or Path(parsed.database).resolve() != TEST_OUTREACH_PATH.resolve():
        raise ValueError('The sourcing test version can update only the separate Outreach test database.')
    require_test_path(parsed.database, outreach_app_dir() / 'data', 'outreach_test.db')
    return TEST_OUTREACH_URL
WORKSPACES = {'founders': 'Startup founders', 'judges': 'Judges'}


def contact_providers(config):
    """The paid contact services and their on/off settings, the default service first."""
    services = [('Hunter', 'hunter_enabled'), ('Apollo', 'apollo_enabled')]
    return sorted(services, key=lambda service: service[0] != config.get('enrichment_provider', 'Hunter'))


RUN_SETTING_KEYS = frozenset({'research_depth', 'search_provider', 'search_fallback', 'crawler_provider', 'crawler_fallback',
    'max_pages_per_source', 'adaptive_source_depth', 'website_discovery', 'pdf_search', 'paid_enrichment', 'hunter_enabled',
    'apollo_enabled', 'sgdi_enabled', 'max_discovery_pages', 'max_discovery_queries', 'max_discovery_results',
    'source_batch_size', 'restart_source_scan', 'enrichment_max_pages', 'enrichment_max_queries'})
AUDIENCES = {'founders': 'Founder', 'judges': 'Judge'}
KEY_ENVS = {
    'Brave': ('BRAVE_SEARCH_API_KEY',), 'Tavily': ('TAVILY_API_KEY',),
    'Google': ('GOOGLE_API_KEY', 'GEMINI_API_KEY'), 'OpenAI': ('OPENAI_API_KEY',),
    'DeepSeek': ('DEEPSEEK_API_KEY',), 'Anthropic': ('ANTHROPIC_API_KEY', 'CLAUDE_API_KEY'),
    'Hunter': ('HUNTER_API_KEY',), 'Apollo': ('APOLLO_API_KEY',),
    'OpenAlex': ('OPENALEX_API_KEY',),
    'Firecrawl': ('FIRECRAWL_API_KEY',),
}
MODEL_ENVS = {'Google': ('GOOGLE_MODEL', 'GEMINI_MODEL'), 'OpenAI': ('OPENAI_MODEL',),
              'DeepSeek': ('DEEPSEEK_MODEL',), 'Anthropic': ('ANTHROPIC_MODEL', 'CLAUDE_MODEL')}
DEFAULTS = {'search_provider': 'Brave', 'llm_provider': 'DeepSeek', 'search_fallback': True,
            'crawler_provider': 'Built-in reader', 'crawler_fallback': True, 'daily_crawl_limit': 200,
            'free_defaults_version': 1,
            'crawler_timeout_seconds': 30, 'max_contact_queries': 4, 'max_contact_pages': 6,
            'enrichment_max_pages': 6, 'enrichment_max_queries': 2,
            'max_website_queries': 2, 'max_website_pages': 3, 'pdf_search': True,
            'website_discovery': True, 'max_organizations_per_source': 10,
            'paid_enrichment': False, 'hunter_enabled': True, 'apollo_enabled': True,
            'enrichment_provider': 'Hunter',
            'daily_search_limit': 200, 'daily_llm_limit': 100, 'daily_enrichment_limit': 30,
            'provider_limits': DEFAULT_PROVIDER_LIMITS,
            'max_pages_per_source': 3, 'adaptive_source_depth': True, 'max_results_per_source': 30,
            'source_batch_size': 30, 'restart_source_scan': False,
            'max_founder_startups_per_source': 10, 'max_founder_pages_per_startup': 6,
            'max_founder_searches_per_startup': 3,
            'max_sources_per_run': 20, 'max_candidates_per_run': 100,
            'browser_retry': True, 'browser_timeout_seconds': 20, 'sgdi_enabled': True,
            'max_discovery_pages': 5, 'max_discovery_queries': 2, 'max_discovery_results': 30,
            'max_openalex_authors': 8,
            'models': {'Google': 'gemini-2.5-flash', 'OpenAI': 'gpt-5-mini',
                       'DeepSeek': 'deepseek-flash', 'Anthropic': 'claude-sonnet-4-5'},
            'outreach_database_url': '', 'event_year': 2027}


def validate_workspace(workspace: str) -> str:
    if workspace not in WORKSPACES:
        raise ValueError('Choose the Founder or Judge workspace.')
    return workspace
