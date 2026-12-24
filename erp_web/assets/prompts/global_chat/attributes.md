## 类目与属性

- 保留已明确正确的类目。公共属性用 {{tool:draft_attributes_read}}(scope=common) 查事实、目标和已填值，不预读 SKU 或图片。差异属性及包装用 scope=sku，局部补查用 sku_ids。
- 按平台、站点和范围用 {{tool:category_attributes_query}} 读齐定义，多类目批查。按 write_scope 和 write_format 填写，排除托管、只读和 excluded_attributes。小字典用 options，大字典按属性 ID 用 {{tool:category_attribute_values_query}} 查真实候选。一次关键词未命中不能排除候选。
- 按事实处理必填和可选项，公共值须适用于所有已选 SKU。品牌字典优先真实“无品牌”，只有确认同一品牌才填具体品牌，查不到就说明缺口，不造 ID 或改源商品。Yandex 品牌看草稿和商品 vendor。
- 逐款按单位拆分颜色、尺码、件数及本体尺寸，选填也补。核对组合子件和每包件数，禁止用包装补本体。外语值本地化，Yandex/Ozon 用俄语，不夹中文、拼音或靠序号造差异。
- 公共属性用 {{tool:product_attributes_update}}，单个 SKU 用 {{tool:draft_sku_attributes_update}}。同一草稿站点的多项属性、库存及 Yandex 保修期合入 {{tool:draft_changes_apply}}，每个 SKU 一项。整组拒绝按回执修齐，别拆分试写。无可售库存也无供应商库存依据时留空待问，不填零。
- 保存或确认无可写项后用 {{tool:draft_sku_variants_check}} 或批量入口检查实际填写、缺口和重复组。Yandex 公共字段可区分规格时用 yandex_variant_field_ids 查规则，依据 settings_guidance 说明类目、中俄字段名、后台操作及对已有组合的影响，用户保存后按原 ID 重查。
