"""用独立工作空间验证两箱分页、选择与事务冲突。"""
from contextlib import contextmanager
import json
import time

import pytest

from erp_web.context import get_context
from erp_web.business_query_composition import build_business_data_catalog
from erp_web.schemas.business_data import DataReadRequest


def seed(ctx, size):
    with ctx.db._connect() as conn:
        conn.executemany(
            "INSERT INTO products(product_id, title, source_platform, created_at, updated_at) VALUES (?, ?, '1688', '1', '1')",
            [(f'p{i:05}', '命中' if i < size * .08 else '其他') for i in range(size)],
        )
        conn.execute("INSERT INTO platform_drafts(draft_id,product_id,platform,created_at,updated_at) "
                     "SELECT 'd'||product_id, product_id, 'ozon', '1','1' FROM products")
        conn.execute("INSERT INTO products(product_id,title,in_library,created_at,updated_at) VALUES ('out','命中',0,'1','1')")
        conn.commit()
    ctx.products.load_draft_list_rows('all')


def test_http_list_parameters_do_not_reuse_unpaged_etags(app_dir):
    from erp_web.facades.business_data_facade import business_query_payload, draft_list_etag, product_list_etag
    seed(get_context(), 25)
    for name, etag in [('products.index', product_list_etag), ('drafts.index', draft_list_etag)]:
        query = {'view': ['list'], 'page': ['2'], 'per_page': ['1'], 'q': ['命中']}
        assert etag(query) is None
        result, status = business_query_payload(name, query)
        assert status == 200, result
        assert result['total'] == 2 and result['page'] == 2
        assert [row['product_id'] for row in result['items']] == ['p00001']
        assert business_query_payload(name, {**query, 'page': ['0']})[1] == 400


def test_catalog_scale(app_dir, monkeypatch):
    ctx = get_context()
    seed(ctx, 10000)
    queries = []
    original = ctx.db._connect

    @contextmanager
    def traced():
        with original() as conn:
            conn.set_trace_callback(queries.append)
            yield conn

    monkeypatch.setattr(ctx.db, '_connect', traced)
    catalog = build_business_data_catalog(ctx)
    for resource in ('products.index', 'drafts.index'):
        params = {'view': 'list', 'q': '命中', 'page': 1, **({'scope': 'all'} if resource == 'drafts.index' else {})}
        queries.clear()
        start = time.perf_counter()
        result = catalog.load(resource, params)
        print(resource, round(time.perf_counter()-start, 3), len(json.dumps(result).encode()), len(queries), len(result['items']))

        field = 'draft_id' if resource == 'drafts.index' else 'product_id'
        assert result['total'] == result['counts']['all'] == 800
        assert len(queries) < 12
        actual = [item[field] for page in range(1, 17)
                  for item in catalog.load(resource, {**params, 'page': page})['items']]
        assert len(set(actual)) == len(actual) == 800
        small = catalog.load(resource, {**params, 'page': 2, 'per_page': 25})
        assert small['total'] == 800 and [row[field] for row in small['items']] == actual[25:50]
        ai = catalog.read(DataReadRequest(resource=resource, params={**params, 'page': 2}, offset=25,
                                          limit=25, fields=[field]))
        assert ai.total == 800 and [row[field] for row in ai.data] == actual[25:50]
        tail = catalog.read(DataReadRequest(resource=resource, params={**params, 'q': ''}, offset=9999, fields=[field]))
        assert tail.total == 10000 and tail.data[0][field].endswith('09999')
        assert catalog.load(resource, {**params, 'q': 'p09999', 'page': 16})['page'] == 1
        with pytest.raises(ValueError):
            catalog.read(DataReadRequest(resource=resource, params=params), permissions=set())


@pytest.mark.parametrize("change", ["relation", "publishing", "version", "product", "success"])
def test_confirmed_delete_is_atomic(app_dir, change):
    from erp_web.facades.product_facade import catalog_selection_payload, delete_draft_payload, delete_products_payload
    ctx = get_context()
    seed(ctx, 25)
    drafts = change != 'product'
    prefix = 'dp' if drafts else 'p'
    ids = [f'{prefix}{i:05}' for i in range(25)]
    request = dict(kind='drafts' if drafts else 'products', ids=ids + ['gone'], query=dict(view='list', q='命中', page=1, per_page=1), delete_product=drafts)
    result, status = catalog_selection_payload(request)
    assert status == 200
    assert result['listing']['total'] == 2 and len(result['listing']['items']) == 1
    assert result['matched_ids'] == ids[:2] and result['hidden_ids'] == ids[2:] and result['unavailable_ids'] == ['gone']
    preview, status = catalog_selection_payload(request, preview=True)
    assert status == 200 and preview['ids'] == ids[:2]
    with ctx.db._connect() as conn:
        if change == 'relation':
            conn.execute("INSERT INTO platform_drafts(draft_id,product_id,platform,created_at,updated_at) VALUES ('extra','p00001','ozon','1','1')")
        if change == 'publishing':
            conn.execute("UPDATE platform_drafts SET status='publishing' WHERE draft_id='dp00001'")
        if change == 'version':
            conn.execute("UPDATE platform_drafts SET updated_at='2' WHERE draft_id='dp00001'")
        if change == 'product':
            conn.execute("UPDATE products SET title='变化' WHERE product_id='p00001'")
        conn.commit()
    action = delete_draft_payload if drafts else delete_products_payload
    payload = {'draft_ids' if drafts else 'product_ids': ids[:2], 'list_action': True, 'delete_product': drafts}
    assert action(payload)[1] == 400
    payload['confirmation'] = dict(query=request['query'], version=preview['version'])
    result, status = action(payload)
    assert status == (200 if change == 'success' else 409), result
    if change == 'success':
        assert result['deletedDraftIds'] == ids[:2]
        assert set(result['deletedProductIds']) == {'p00000', 'p00001'}
        assert not {'product', 'imagePool', 'productsIndex', 'draftsIndex'}.intersection(result)
    with ctx.db._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM products WHERE in_library=1").fetchone()[0] == (23 if change == 'success' else 25)
        assert conn.execute("SELECT COUNT(*) FROM platform_drafts WHERE draft_id LIKE 'dp%'").fetchone()[0] == (23 if change == 'success' else 25)
