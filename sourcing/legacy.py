from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from prism.runtime import legacy_app_dir, legacy_data_dir

from .config import PROJECT_DIR
from .domain import norm, now, stable_id, web_url
from .store import candidates, sources


def read_rows(path):
    if not Path(path).exists():
        return []
    with Path(path).open(encoding='utf-8-sig', newline='') as fh:
        return list(csv.DictReader(fh))


def add_legacy_paths(project_dir=PROJECT_DIR):
    for directory in ('task1_startup_sourcing_system', 'task2_judge_sourcing_system'):
        path = str(legacy_app_dir(directory, project_dir))
        if path not in sys.path:
            sys.path.insert(0, path)


def qualify(workspace, row, project_dir=PROJECT_DIR):
    """Reuse the existing policies. Discovery scope never supplies qualification."""
    from .eligibility import assess, extracted_founder
    from .focus_areas import classify
    from .sectors import normalise
    row = normalise(classify(row))
    if workspace == 'judges':
        from prism.policies.judge.categorizer import categorize
        from prism.policies.judge.config import DEFAULT_WEIGHTS, DEFAULT_MIN_SENIORITY
        from prism.policies.judge.seniority import score_seniority
        from prism.policies.judge.scoring import score_candidate
        text = row.get('evidence', '')
        category, confidence = categorize(row.get('title', ''), row.get('organization', ''), text, '')
        seniority, tier = score_seniority(row.get('title', ''))
        sectors, fit = row['focus_areas'], 1.0 if row['focus_areas'] else 0.0
        value = SimpleNamespace(seniority_score=seniority, sector_fit_score=fit, category_confidence=confidence,
                                title=row.get('title', ''), judge_category=category)
        score_candidate(value, DEFAULT_WEIGHTS, DEFAULT_MIN_SENIORITY)
        return assess(workspace, {**row,
                'judge_category': row.get('judge_category') if row.get('judge_category_reviewed') else category,
                'seniority_score': seniority, 'seniority_tier': tier,
                'sector': row.get('sector', ''), 'sector_fit_score': fit, 'score': value.total_score})
    from prism.policies.founder.eligibility import enforce_eligibility, compute_priority_score
    from prism.policies.founder.config import Settings as FounderSettings
    founder = {'status': row.get('founder_status', 'unknown'), 'graduation_year': row.get('graduation_year')}
    if not row.get('eligibility_evidence'):
        founder = {'status': 'unknown'}
    result = enforce_eligibility({'founders': [founder]}, FounderSettings())
    result['eligibility_confidence'] = 1.0 if result['eligibility_status'] == 'qualified' else 0.0
    from .domain import norm
    members = list(row.get('founder_eligibility') or [])
    if row.get('name') and not any(norm(p.get('name')) == norm(row['name']) for p in members):
        members.append(extracted_founder(row))
    row = {**row, 'founder_eligibility': members}
    return assess(workspace, {**row, 'score': compute_priority_score(result, 1)})


def bootstrap(store, project_dir=PROJECT_DIR):
    """Read-only, one-time copy. No web calls and no writes to legacy files."""
    if store.pref('legacy_import_v1'):
        if not store.pref('org_domains_v1'):
            domains = {norm(r.get('Organization')): web_url(r.get('Domain')) for r in
                       read_rows(legacy_data_dir('task2_judge_sourcing_system', project_dir) / 'org_domains.csv')
                       if r.get('Verified') and r.get('Domain')}
            with store.engine.begin() as conn:
                for row in store.list(candidates, 'judges'):
                    website = domains.get(norm(row.get('organization')))
                    if website and not row.get('organization_url'):
                        store._put(conn, candidates, 'judges', {**row, 'organization_url': website}, expected=row['_revision'])
            store.save_pref('org_domains_v1', True)
        return
    counts = {}
    for workspace, directory in [('founders', 'task1_startup_sourcing_system'), ('judges', 'task2_judge_sourcing_system')]:
        root = legacy_app_dir(directory, project_dir)
        existing = {r['id'] for r in store.list(sources, workspace)}
        n = 0
        with store.engine.begin() as conn:
            for raw in read_rows(root / 'data/seed_sources.csv'):
                url = web_url(raw.get('Seed URL'))
                if not url:
                    continue
                id = stable_id(workspace, 'S', url)
                if id in existing:
                    continue
                row = {'id': id, 'name': raw.get('Program / Source Page') or raw.get('Organization / University') or raw.get('Organization') or url,
                       'organization': raw.get('Organization / University') or raw.get('Organization') or '', 'url': url,
                       'country': raw.get('Country', ''), 'source_type': raw.get('Source Type', ''),
                       'sector_target': raw.get('Sectors Covered', ''), 'category_target': raw.get('Judge Category', ''),
                       'legacy_id': raw.get('ID', ''), 'priority': raw.get('Priority (1=highest)', '1')}
                store._put(conn, sources, workspace, row)
                existing.add(id)
        rows = read_rows(root / 'data/founders.csv') if workspace == 'founders' else read_rows(root / 'outputs/latest/judges_ranked.csv')
        contact_rows = read_rows(root / 'outputs/contacts/contacts_found.csv') if workspace == 'judges' else []
        contacts = {(norm(r.get('name')), norm(r.get('organization'))): r for r in contact_rows}
        org_domains = {norm(r.get('Organization')): web_url(r.get('Domain'))
                       for r in read_rows(root / 'data/org_domains.csv') if r.get('Verified') and r.get('Domain')}
        seen = {r['id'] for r in store.list(candidates, workspace)}
        if workspace == 'founders':
            from .source_recovery import LegacySources
            legacy_sources = LegacySources(project_dir)
            catalog = store.list(sources, workspace, include_deleted=True)
        with store.engine.begin() as conn:
            for raw in rows:
                name = raw.get('founder_name', '') if workspace == 'founders' else raw.get('name', '')
                org = raw.get('startup_name', '') if workspace == 'founders' else raw.get('organization', '')
                if not name.strip() or not org.strip():
                    continue
                id = stable_id(workspace, 'P', name, org)
                if id in seen:
                    continue
                contact = contacts.get((norm(name), norm(org)), {})
                email = contact.get('email') or raw.get('email', '')
                verification = contact.get('verification_status') or raw.get('verification_status', '')
                if workspace == 'founders':
                    q = raw.get('startup_eligibility_status') or 'review'
                    qualification = q if q in {'qualified', 'not_qualified'} else 'review'
                else:
                    qualification = 'qualified' if str(raw.get('eligible')).lower() == 'true' else 'review'
                ownership = contact.get('ownership_confidence') or raw.get('ownership_confidence', '')
                row = {'id': id, 'name': name.strip(), 'organization': org.strip(), 'title': raw.get('title') or raw.get('founder_role', ''),
                       'country': raw.get('country', ''), 'sector': raw.get('industry') or raw.get('sectors', ''),
                       'organization_url': web_url(raw.get('website') or raw.get('official_domain', '')) or org_domains.get(norm(org), ''),
                       'linkedin_url': web_url(raw.get('linkedin_url', '')), 'source_url': web_url(raw.get('source_url', '')),
                       'email': email.strip().casefold(), 'email_type': contact.get('email_type') or raw.get('email_type', ''),
                       'email_origin': contact.get('email_origin') or raw.get('origin', ''), 'verification_status': verification or 'not_checked',
                       'verified_at': contact.get('verified_at') or raw.get('verified_at', ''),
                       'verification_method': contact.get('verification_origin') or raw.get('verification_provider', ''),
                       'ownership_status': 'confirmed' if ownership in {'confirmed', 'high', 'profile-section', 'name-match'} else 'unknown',
                       'evidence': contact.get('evidence') or raw.get('bio_or_expertise') or raw.get('eligibility_evidence', ''),
                       'email_source_url': web_url(contact.get('source_url') or raw.get('email_source_url', '')),
                       'qualification': qualification, 'qualification_reason': raw.get('eligibility_evidence') or raw.get('exclusion_reason', ''),
                       'judge_category': raw.get('judge_category', ''), 'score': raw.get('priority_score') or raw.get('total_score') or 0,
                       'source_observed_at': raw.get('source_observed_at', ''), 'legacy_source': str(root.relative_to(project_dir)),
                       'legacy_id': raw.get('founder_id', ''), 'review_status': raw.get('review_status', ''),
                       'team_eligibility': raw.get('team_eligibility', 'unknown'), 'event_year': 2027}
                row['import_origin'] = 'Task 1' if workspace == 'founders' else 'Task 2'
                from .provenance import source_view
                if source_view(row, catalog if workspace == 'founders' else ())['discovery_source_label'] == 'Not recorded':
                    recovered, reason = legacy_sources.recover(row, catalog) if workspace == 'founders' else ({}, 'Record the original discovery source.')
                    row.update(recovered or {'source_review_required': True, 'source_review_reason': reason})
                store._put(conn, candidates, workspace, row)
                seen.add(id)
                n += 1
        counts[workspace] = n
    store.save_pref('legacy_import_v1', {'counts': counts, 'at': now()})
    store.save_pref('org_domains_v1', True)
    return counts
