"""在当前工作空间解析明确选集，删除确认绑定条件、实际目标、关联和版本。"""
import hashlib
import json

from erp_web.schemas.business_data import CatalogConfirmation, CatalogSelection, DraftIndexParameters, ProductIndexParameters
from erp_web.services.catalog_query import match_rows, page_payload


class SelectionChanged(ValueError):
    pass


def resolve(store, request: CatalogSelection, *, preview=False, connection=None):
    drafts = request.kind == 'drafts'
    model = DraftIndexParameters if drafts else ProductIndexParameters
    query = model.model_validate(request.query)
    if query.view != 'list' or any(not item.strip() or item != item.strip() or len(item) > 256 for item in request.ids):
        raise ValueError('请选择有效的列表记录。')
    ids = list(dict.fromkeys(request.ids))
    # 有勾选时从同一份投影返回分页内容与核对结果。预检及事务复查只读取候选。
    with_page = not preview and query.page is not None
    rows, available, meta = match_rows(store, query, ids=None if with_page else ids, connection=connection)
    key = 'draft_id' if drafts else 'product_id'
    by_id = {item[key]: item for item in rows}
    matched = [item for item in ids if item in by_id]
    result = dict(ok=True, matched_ids=matched, hidden_ids=[i for i in ids if i in available and i not in by_id],
                  unavailable_ids=[i for i in ids if i not in available], items=[by_id[i] for i in matched])
    if not preview:
        if with_page:
            result['listing'] = page_payload(query, rows, meta)
        return result
    targets = [i for i in matched if by_id[i].get('publish_state') != 'publishing']
    linked = drafts and bool(targets) and all(by_id[i]['product_in_library'] and by_id[i]['product_draft_count'] == 1 for i in targets)
    if request.delete_product and not linked:
        raise SelectionChanged('关联商品已变化，请重新确认。')
    facts = [request.kind, query.model_dump(), request.delete_product, [by_id[i] for i in targets]]
    version = hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return dict(ok=True, ids=targets, version=version, can_delete_product=linked,
                detached=sum(bool(by_id[i].get('draft_count')) for i in targets),
                blocked=len(matched)-len(targets), unavailable=len(ids)-len(matched))


def delete_checked(store, kind, ids, body):
    confirmation = CatalogConfirmation.model_validate(body.get('confirmation'))
    request = CatalogSelection(kind=kind, ids=ids, query=confirmation.query, delete_product=body.get('delete_product', False))

    def verify(connection):
        current = resolve(store, request, preview=True, connection=connection)
        if current['ids'] != ids or current['version'] != confirmation.version:
            raise SelectionChanged('选中的记录、发布状态或关联关系已变化，请刷新后重新确认。')

    if kind == 'drafts':
        try:
            return store.delete_draft_from_index(ids, delete_product=request.delete_product, verify=verify, include_indexes=False)
        except ValueError as exc:
            raise SelectionChanged(str(exc)) from exc
    return store.delete_products_from_index(ids, verify=verify, include_indexes=False)
