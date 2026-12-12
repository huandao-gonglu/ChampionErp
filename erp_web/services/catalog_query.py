"""两箱共用的轻量投影筛选。先匹配和计算页签，再切片。"""
from collections import Counter

from erp_web.schemas.business_data import DraftIndexParameters


def match_rows(store, query, *, ids=None, connection=None):
    drafts = isinstance(query, DraftIndexParameters)
    if drafts:
        rows = store.load_draft_list_rows('all', connection=connection, ids=ids)
    else:
        rows = store.load_product_list_rows(connection=connection, ids=ids)
    key = 'draft_id' if drafts else 'product_id'
    if ids is not None:
        requested = set(ids)
        rows = [row for row in rows if row[key] in requested]
    sources = sorted({row['source_platform'] for row in rows if row.get('source_platform')})
    available = {row[key] for row in rows}
    needle = query.q.strip().casefold()
    fields = ('title', 'product_id', 'source_url', 'source_platform')
    if drafts:
        fields += ('draft_id', 'source_product_id', 'product_title')
    states = ('unpublished', 'publishing', 'published', 'publish_failed') if drafts else ('claimed', 'unclaimed', 'published')
    counts = Counter(dict.fromkeys(('all', *states), 0))
    preparation = Counter(dict.fromkeys(('all', 'category_forbidden', 'ready_to_publish', 'preparing',
                                         'needs_confirmation', 'not_ready', 'pending'), 0)) if drafts else Counter()
    matches = []
    for row in rows:
        if needle and not any(needle in str(row.get(field) or '').casefold() for field in fields):
            continue
        if drafts:
            if query.platform and query.platform not in [row['platform'], *row['platforms']]:
                continue
            state = row['publish_state']
            counts[state] += 1
            counts['all'] += 1
            if state == 'unpublished':
                stage = row['progress']['prep_stage']
                preparation[stage] += 1
                preparation['all'] += 1
                if query.scope == 'unpublished' and query.prep not in ('all', stage):
                    continue
            if query.scope == 'active':
                if state == 'published':
                    continue
            elif query.scope not in ('all', state) and not (query.scope == 'archived' and state == 'published'):
                continue
        else:
            if query.platform and query.platform != row['source_platform']:
                continue
            collected = row['collect_status'] in ('success', 'collected')
            if query.collect != 'all' and collected != (query.collect == 'collected'):
                continue
            counts[row['library_stage']] += 1
            counts['all'] += 1
            if query.stage not in ('all', row['library_stage']):
                continue
        matches.append(row)
    return matches, available, dict(counts=counts, preparation=preparation, sources=sources)


def index_payload(context, query):
    store = context.products
    drafts = isinstance(query, DraftIndexParameters)
    if query.view == 'full':
        if query.model_fields_set - {'scope', 'view'}:
            raise ValueError('分页与筛选请使用 view=list')
        rows = store.load_drafts_index('published' if query.scope == 'archived' else query.scope) if drafts else store.load_products_index()
        return {'ok': True, 'items': rows}
    if not query.model_fields_set - {'scope', 'view'}:
        rows = store.load_draft_list_rows(query.scope) if drafts else store.load_product_list_rows()
        return {'ok': True, 'items': rows}
    rows, _, meta = match_rows(store, query)
    return page_payload(query, rows, meta)


def page_payload(query, rows, meta):
    drafts = isinstance(query, DraftIndexParameters)
    key = 'draft_id' if drafts else 'product_id'
    sort = query.sort or ('created' if drafts else 'updated')
    rows.sort(key=lambda row: row[key])
    rows.sort(key=lambda row: (row.get('product_title') or row.get('title') or row[key]).casefold()
              if sort == 'title' else row[sort + '_at'], reverse=(query.direction or ('asc' if sort == 'title' else 'desc')) == 'desc')
    total = len(rows)
    size = query.per_page
    page = min(query.page or 1, max(1, (total + size - 1) // size))
    if query.page is not None:
        rows = rows[(page - 1)*size:page*size]
    return {'ok': True, 'items': rows, 'total': total, 'page': page, 'per_page': size, **meta}
