from __future__ import annotations

import copy
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values

from prism.runtime import legacy_app_dir

from .config import APP_DIR, DATA_DIR, DEFAULTS, KEY_ENVS, MODEL_ENVS, PROJECT_DIR, TEST_MODE
from .budgets import (DEFAULT_PROVIDER_LIMITS, FREE_PROVIDERS, SHARED_REQUEST_LIMITS, USAGE_TIERS,
                      effective_limits, provider_limits, resolve_usage_config)
from .research_depth import RESEARCH_DEPTH_FIELDS, RESEARCH_DEPTH_PRESETS, RESEARCH_DEPTHS, resolve_research_depth


class Settings:
    def __init__(self, store, data_dir=DATA_DIR, project_dir=PROJECT_DIR):
        self.store, self.data_dir = store, Path(data_dir)
        self.legacy = {}
        if TEST_MODE:
            return  # Do not load actual API keys or neighbouring .env files.
        project_dir = Path(project_dir)
        load_local = os.getenv('SOURCING_LOAD_LOCAL_ENV', 'false' if os.getenv('K_SERVICE') else 'true')
        if load_local.strip().casefold() in {'1', 'true', 'yes'}:
            for folder in (legacy_app_dir('task2_judge_sourcing_system', project_dir),
                           legacy_app_dir('task1_startup_sourcing_system', project_dir),
                           project_dir, project_dir / APP_DIR.name):
                path = folder / '.env'
                if path.exists():
                    self.legacy.update({k: v for k, v in dotenv_values(path).items() if v})
        self.legacy.update(os.environ)

    def load(self):
        result = copy.deepcopy(DEFAULTS)
        for provider, envs in MODEL_ENVS.items():
            for env in envs:
                if self.legacy.get(env):
                    result['models'][provider] = self.legacy[env]
                    break
        saved, revision = self.store.pref_snapshot('settings', {})
        result.update({k: v for k, v in saved.items() if k != 'models'})
        result['models'].update(saved.get('models', {}))
        result['provider_limits'] = provider_limits(saved)
        result['usage_tier'] = saved.get('usage_tier', 'Custom' if revision != 'missing' else 'Medium')
        if saved.get('free_defaults_version', 0) < 1:
            # Apply defaults once. Future explicit provider
            # choices saved through Settings.save remain authoritative.
            result.update(search_provider=DEFAULTS['search_provider'], crawler_provider='Built-in reader',
                          search_fallback=True, crawler_fallback=True, paid_enrichment=False,
                          free_defaults_version=1)
        result['_settings_revision'] = revision
        return resolve_usage_config(resolve_research_depth(result))

    @staticmethod
    def validate(values):
        if values.get('research_depth', 'Custom') not in RESEARCH_DEPTHS:
            raise ValueError('Choose a supported research depth.')
        if not isinstance(values.get('adaptive_source_depth', True), bool):
            raise ValueError('Choose whether to adapt source depth automatically.')
        if values['search_provider'] not in {'Brave', 'Tavily', 'DuckDuckGo'} or values['llm_provider'] not in MODEL_ENVS:
            raise ValueError('Select a supported provider.')
        if values.get('crawler_provider', DEFAULTS['crawler_provider']) not in {'Firecrawl', 'Crawl4AI', 'Built-in reader'}:
            raise ValueError('Select a supported crawler.')
        if values.get('enrichment_provider', DEFAULTS['enrichment_provider']) not in {'Hunter', 'Apollo'}:
            raise ValueError('Select a supported contact provider.')
        tier = values.get('usage_tier', 'Custom')
        if tier not in USAGE_TIERS:
            raise ValueError('Choose a supported usage tier.')
        for name in SHARED_REQUEST_LIMITS:
            limit = values.get(name, DEFAULTS[name])
            if limit is None and tier == 'Unlimited':
                continue
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError('Usage limits must be nonnegative whole numbers.')
        limits = values.get('provider_limits', {})
        if not isinstance(limits, dict) or set(limits) - set(DEFAULT_PROVIDER_LIMITS):
            raise ValueError('Choose supported providers for usage limits.')
        for provider, budget in limits.items():
            if not isinstance(budget, dict) or set(budget) - {'daily', 'monthly'}:
                raise ValueError('Provider limits need daily and monthly request counts.')
            for period, limit in budget.items():
                if limit is None and (tier == 'Unlimited' or period == 'monthly' and provider in FREE_PROVIDERS):
                    continue
                if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                    raise ValueError('Provider request limits must be nonnegative whole numbers.')
        for name, lower, upper in (('max_founder_startups_per_source', 1, 100),
                                   ('source_batch_size', 1, 100),
                                   ('max_founder_pages_per_startup', 1, 8),
                                   ('max_founder_searches_per_startup', 0, 4),
                                   ('browser_timeout_seconds', 5, 60), ('max_discovery_pages', 1, 20),
                                   ('max_discovery_queries', 1, 2), ('max_discovery_results', 1, 100),
                                   ('max_openalex_authors', 1, 30)):
            if not lower <= int(values.get(name, DEFAULTS[name])) <= upper:
                raise ValueError('Research limits are outside the supported range.')
        for name, lower, upper in (('crawler_timeout_seconds', 5, 60), ('max_contact_queries', 1, 8),
                                   ('max_contact_pages', 1, 12), ('max_website_queries', 1, 3),
                                   ('max_website_pages', 1, 6), ('max_pages_per_source', 1, 10),
                                   ('max_organizations_per_source', 1, 100),
                                   ('enrichment_max_pages', 1, 12), ('enrichment_max_queries', 0, 4)):
            if not lower <= int(values.get(name, DEFAULTS[name])) <= upper:
                raise ValueError('Research limits are outside the supported range.')

    def save(self, values):
        from prism.access import require_admin, actor
        require_admin()
        values = {**values, 'free_defaults_version': 1}
        revision = values.pop('_settings_revision', None)
        self.validate(values)
        values = effective_limits(values)
        if values.get('usage_tier') in USAGE_TIERS[:-1]:
            preset = resolve_usage_config(values)
            if (provider_limits(values) != preset['provider_limits']
                    or any(values.get(key, DEFAULTS[key]) != preset[key] for key in SHARED_REQUEST_LIMITS)):
                values['usage_tier'] = 'Custom'
        if values.get('research_depth') in RESEARCH_DEPTH_PRESETS:
            preset = effective_limits(resolve_research_depth(values))
            if any(values.get(key, DEFAULTS[key]) != preset[key] for key in RESEARCH_DEPTH_FIELDS):
                values['research_depth'] = 'Custom'
        self.store.save_pref('settings', values, expected=revision)
        self.store.log('founders', 'Shared research settings changed', actor=actor())

    def _cipher(self):
        key = os.getenv('SOURCING_SECRET_KEY')
        if not key:
            if os.getenv('K_SERVICE'):
                raise ValueError('Set SOURCING_SECRET_KEY from Secret Manager before saving credentials online.')
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path = self.data_dir / '.credentials.key'
            if not path.exists():
                try:
                    with path.open('xb') as fh:
                        fh.write(Fernet.generate_key())
                    path.chmod(0o600)
                except FileExistsError:
                    pass
            key = path.read_bytes()
        return Fernet(key)

    def key(self, provider):
        if TEST_MODE or provider not in KEY_ENVS:
            return ''
        encrypted = self.store.pref('secret:' + provider)
        if encrypted:
            try:
                return self._cipher().decrypt(encrypted.encode()).decode()
            except InvalidToken:
                raise ValueError(f'The saved {provider} credential cannot be decrypted. Restore the encryption key or replace the credential.') from None
        envs = KEY_ENVS[provider]
        return next((self.legacy[e] for e in envs if self.legacy.get(e)), '')

    def set_key(self, provider, value, *, expected=None):
        from prism.access import require_admin, actor
        require_admin()
        if TEST_MODE:
            raise ValueError('The test version uses simulated providers.')
        if provider not in KEY_ENVS:
            raise ValueError('Unknown credential type.')
        if value.strip():
            self.store.save_pref('secret:' + provider, self._cipher().encrypt(value.strip().encode()).decode(), expected=expected)
            self.store.log('founders', 'Service credential replaced', provider, actor())

    def credential_status(self, provider):
        if TEST_MODE:
            return 'Simulated'
        if provider == 'DuckDuckGo':
            return 'No key required'
        if provider == 'Built-in reader':
            return 'Built in'
        if provider == 'Crawl4AI':
            from importlib.util import find_spec
            return 'Installed' if find_spec('crawl4ai') else 'Not installed'
        if provider == 'OpenAlex' and not self.key(provider):
            return 'Key optional'
        return 'Configured' if self.key(provider) else 'Not configured'
