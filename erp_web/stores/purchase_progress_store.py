"""采购同步快照和短期占位；网络读取期间不持有事务。"""

import json
import time

from erp_web.schemas.orders import utc_iso
from erp_web.schemas.order_procurement import PurchaseAllocation, PurchaseRecord, PurchaseItem
from uuid import uuid4


class PurchaseProgressStore:
    def __init__(self, procurement):
        self.procurement = procurement
        self.orders = procurement.orders
        with self.orders.connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS purchase_progress (
                record_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                lease_until REAL NOT NULL, value TEXT NOT NULL)""")
            conn.commit()

    def _record(self, conn, order_id, record_id, accounts):
        return self.procurement.checked_purchase(conn, order_id, record_id, accounts)

    def begin(self, order_id, record_id, accounts, *, once=False):
        return self.begin_many(order_id, [record_id], accounts, once=once).get(record_id)

    def begin_many(self, order_id, record_ids, accounts, *, once=False):
        """整组在短事务内占位；任一记录忙碌或失效时不启动部分刷新。"""
        started = {}
        with self.orders.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for record_id in dict.fromkeys(record_ids):
                self._record(conn, order_id, record_id, accounts)
                row = conn.execute("SELECT * FROM purchase_progress WHERE record_id=?", (record_id,)).fetchone()
                if once and row:
                    continue
                if row and row["lease_until"] > time.time():
                    raise ValueError("该采购记录正在同步，请稍后刷新详情")
                previous = json.loads(row["value"]) if row else {}
                generation = (row["generation"] if row else 0) + 1
                value = {**previous, "state": "syncing", "attempted_at": utc_iso(),
                         "message": "正在同步采购进度", "error": "", "data": previous.get("data")}
                conn.execute("INSERT OR REPLACE INTO purchase_progress VALUES (?,?,?,?)",
                             (record_id, generation, time.time() + 120, json.dumps(value, ensure_ascii=False)))
                started[record_id] = (generation, value)
            conn.commit()
        return started

    def guard(self, conn, order_id, record_id, generation, accounts):
        record = self._record(conn, order_id, record_id, accounts)
        row = conn.execute("SELECT generation FROM purchase_progress WHERE record_id=?", (record_id,)).fetchone()
        if not row or row[0] != generation:
            raise ValueError("采购同步结果已过期，请重新刷新")
        return record

    def finish(self, order_id, record_id, generation, accounts, value):
        with self.orders.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            record = PurchaseRecord.model_validate(self.guard(conn, order_id, record_id, generation, accounts))
            products = (value.get("data") or {}).get("products") or []
            mismatch_detected = False
            if products and all(p["quantity"] for p in products):
                items = []
                for product in products:
                    matches = [item for item in record.items if item.product_id == product["offer_id"] and item.sku == product["sku_id"]]
                    alloc_totals: dict[tuple[str, str, str], int] = {}
                    alloc_order: list[tuple[str, str, str]] = []
                    for old_item in matches:
                        old_allocs = old_item.allocations or (
                            [PurchaseAllocation(
                                line_key=old_item.line_key,
                                line_signature=old_item.line_signature,
                                component_key=old_item.component_key,
                                quantity=old_item.quantity,
                            )]
                            if old_item.line_key
                            else []
                        )
                        for alloc in old_allocs:
                            akey = (alloc.line_key, alloc.line_signature, alloc.component_key)
                            if akey not in alloc_totals:
                                alloc_totals[akey] = 0
                                alloc_order.append(akey)
                            alloc_totals[akey] += alloc.quantity
                    merged_allocs = [
                        PurchaseAllocation(
                            line_key=lk,
                            line_signature=ls,
                            component_key=ck,
                            quantity=alloc_totals[(lk, ls, ck)],
                        )
                        for (lk, ls, ck) in alloc_order
                        if alloc_totals[(lk, ls, ck)] > 0
                    ]
                    first_source = next((m.source for m in matches if m.source is not None), None)
                    first_id = matches[0].id if len(matches) == 1 else (product["item_id"] or uuid4().hex)
                    remote_qty = int(product["quantity"])
                    item_mismatch = False
                    if len(merged_allocs) == 1:
                        only = merged_allocs[0]
                        if only.quantity != remote_qty:
                            only = only.model_copy(update={"quantity": remote_qty})
                            merged_allocs = [only]
                        top_line_key = only.line_key
                        top_line_sig = only.line_signature
                        top_comp_key = only.component_key
                    elif len(merged_allocs) > 1:
                        if sum(a.quantity for a in merged_allocs) != remote_qty:
                            item_mismatch = True
                            mismatch_detected = True
                        # 多行/多子件共用同一 1688 SKU 时，归属由 allocations 精确承载，避免顶层重复计数。
                        top_line_key = ""
                        top_line_sig = ""
                        top_comp_key = ""
                    else:
                        top_line_key = ""
                        top_line_sig = ""
                        top_comp_key = ""
                    items.append(PurchaseItem(
                        id=first_id,
                        line_key=top_line_key,
                        line_signature=top_line_sig,
                        component_key=top_comp_key,
                        product_id=product["offer_id"],
                        sku=product["sku_id"],
                        title=product["name"],
                        quantity=remote_qty,
                        image_url=product["image_url"],
                        source=first_source,
                        allocations=merged_allocs,
                        allocation_mismatch=item_mismatch,
                    ))
                record.items = items
                self.procurement._save_record(conn, order_id, record)
            stored_value = dict(value)
            if mismatch_detected and stored_value.get("state") == "synced":
                stored_value["state"] = "pending_review"
                stored_value["error"] = "1688 实采数量与订单分摊不一致，请人工核对"
            conn.execute("UPDATE purchase_progress SET lease_until=0,value=? WHERE record_id=? AND generation=?",
                         (json.dumps(stored_value, ensure_ascii=False), record_id, generation))
            conn.commit()
