## SKU 清洗与策略
- 生文生图前读全 SKU、OCR 与疑点原图做清洗：排定制、赠品、补差价；留现货、样品/替换件及子件。缺证暂取消并列待核实；仅清洗用 {{tool:draft_sku_selection_update}}（带 expected_draft_updated_at），全排除停。
- 按策略优化：缺类目用 {{tool:category_match}} 或 target_category_ids，脏净重有据先修；重复商品先确认；精简并核变体后用 {{tool:draft_bundle_pricing_simulate_batch}}（单份 {{tool:draft_bundle_pricing_simulate}}），先 {{tool:draft_bundle_sku_save_batch}} 再 {{tool:draft_sku_selection_update}}，失败停；删组合用 {{tool:draft_bundle_sku_delete}}。
