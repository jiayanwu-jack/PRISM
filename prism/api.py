"""Read-only HTTP endpoints for scripts and external applications."""

import json
import logging
import os

from sqlalchemy import BigInteger, Column, MetaData, String, Table, create_engine, func, select
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from outreach.config import outreach_filter_statuses
from prism import api_keys, user_access

views = MetaData()
projection = Table('prism_api_candidate_projection', views,
    *(Column(name, String) for name in ('id', 'workspace', 'name', 'organization', 'role', 'updated_at')),
    schema=api_keys.SCHEMA)
access_policy = Table('prism_api_access_policy', views, Column('payload', String), schema=api_keys.SCHEMA)
outreach_counts = Table('prism_api_outreach_counts', views, Column('workspace', String),
    Column('status', String), Column('count', BigInteger), schema=api_keys.SCHEMA)
fields = tuple(column for column in projection.c if column.name != 'workspace')
COUNT_STATUSES = {label.casefold().replace(' ', '-'): label
                  for label in ('Invited', 'Accepted', 'Declined', 'Needs follow-up')}
logger = logging.getLogger('uvicorn.error')


def response(payload, status=200, **headers):
    return JSONResponse(payload, status_code=status, headers={'Cache-Control': 'no-store', **headers})


def unauthenticated():
    return response({'error': 'invalid_key'}, 401, **{'WWW-Authenticate': 'Bearer'})


def candidate_count(conn, request, workspace, owner, policy):
    status = request.query_params.get('status', '').strip().casefold().replace(' ', '-')
    if status:
        label = COUNT_STATUSES.get(status)
        if not label:
            return response({'error': 'invalid_status', 'allowed_statuses': list(COUNT_STATUSES)}, 400)
        if not api_keys.can_read(policy, owner, workspace, 'Outreach contacts'):
            return response({'error': 'access_denied'}, 403)
        count = conn.scalar(select(func.coalesce(func.sum(outreach_counts.c.count), 0)).where(
            outreach_counts.c.workspace == workspace,
            outreach_counts.c.status.in_(outreach_filter_statuses(label))))
    else:
        count = conn.scalar(select(func.count()).select_from(projection).where(projection.c.workspace == workspace))
    return response({'workspace': workspace, 'status': status or None, 'count': int(count)})


def application(engine):
    def health(_request):
        return response({'status': 'ok'})

    def read_candidates(request, operation):
        auth = request.headers.getlist('authorization')
        if len(auth) != 1 or not api_keys.token_id(auth[0]):
            return unauthenticated()
        workspace = request.path_params['workspace']
        candidate_id = request.path_params.get('candidate_id')
        with engine.begin() as conn:
            key = api_keys.authenticate(conn, auth[0])
            if key is None:
                return unauthenticated()
            if not api_keys.consume_request(conn, key):
                wait = 60 - int(api_keys.now().timestamp()) % 60
                return response({'error': 'rate_limit_exceeded'}, 429, **{'Retry-After': str(wait)})
            logger.info('PRISM API request key_id=%s operation=%s', key['id'], operation)
            if workspace not in user_access.WORKSPACES:
                return response({'error': 'workspace_not_found'}, 404)
            policy = conn.scalar(select(access_policy.c.payload))
            policy = json.loads(policy) if policy is not None else {'restricted': False, 'users': {}}
            if (workspace != key['workspace'] or key['scope'] != api_keys.SCOPE
                    or not api_keys.can_read(policy, key['owner'], workspace)):
                return response({'error': 'access_denied'}, 403)
            if operation == 'candidate_count':
                return candidate_count(conn, request, workspace, key['owner'], policy)

            query = select(*fields).where(projection.c.workspace == workspace)
            if candidate_id:
                if len(candidate_id) > 80:
                    return response({'error': 'candidate_not_found'}, 404)
                row = conn.execute(query.where(projection.c.id == candidate_id)).mappings().first()
                return response(dict(row)) if row is not None else response({'error': 'candidate_not_found'}, 404)

            limit = request.query_params.get('limit', '50')
            after = request.query_params.get('after', '')
            if not (1 <= len(limit) <= 3 and limit.isascii() and limit.isdecimal()
                    and 1 <= int(limit) <= 100 and len(after) <= 80):
                return response({'error': 'invalid_pagination'}, 400)
            count = int(limit)
            rows = conn.execute(query.where(projection.c.id > after).order_by(projection.c.id)
                                .limit(count + 1)).mappings().all()
            return response({'items': [dict(row) for row in rows[:count]],
                             'next_cursor': rows[count - 1]['id'] if len(rows) > count else None})

    def candidates(request):
        return read_candidates(request, 'get_candidate' if 'candidate_id' in request.path_params else 'list_candidates')

    def counts(request):
        return read_candidates(request, 'candidate_count')

    root = '/v1/workspaces/{workspace}'
    return Starlette(routes=[Route('/healthz', health), Route(root + '/candidates', candidates),
        Route(root + '/candidates/{candidate_id}', candidates), Route(root + '/candidate-count', counts)])


def main():
    import uvicorn

    api_keys.secret()
    engine = create_engine(os.environ['PRISM_API_DATABASE_URL'], pool_pre_ping=True, pool_size=2, max_overflow=1)
    with engine.connect() as conn:
        for table in (projection, access_policy, outreach_counts, api_keys.keys, api_keys.rates):
            conn.execute(select(table).limit(0))
    uvicorn.run(application(engine), host='0.0.0.0', port=int(os.getenv('PORT', '8080')),
                access_log=False, limit_concurrency=16)


if __name__ == '__main__':
    main()
