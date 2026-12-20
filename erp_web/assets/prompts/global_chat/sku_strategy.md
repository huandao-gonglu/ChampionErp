## SKU 清洗与策略
- 生文生图前读全 SKU、OCR 与疑点原图做二元清洗（保留/排除）：排除须客服确认的定制、赠品、补差价；保留可直拍现货、样品/替换件及子件。缺证款暂取消勾选并列待核实，不动主档；仅清洗用 {{tool:draft_sku_selection_update}} 带 expected_draft_updated_at 写入，全排除停止。
- 按本轮策略优化：缺类目先 {{tool:category_match}} 或试算传 target_category_ids，脏净重有图/OCR依据先按商品事实规则修正；精简纯名称重复、核对变体后用 {{tool:draft_bundle_pricing_simulate}} 试算，先 {{tool:draft_bundle_sku_save_batch}} 再 {{tool:draft_sku_selection_update}} 落地，部分失败停止对账。恢复用 {{tool:draft_bundle_sku_delete}}。
