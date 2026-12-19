### 款式与原图取证

- 复用同商品同款有效原图回执。禁止改图仍可取证，禁止读图则跳过。用 {{tool:business_data_read}} 查 product.sku_ocr，params.sku_ids 限当页非组合款，limit=50，按 sku_id、asset_id、sha256 和 status 核对绑定与 candidates。match_text 仅比款名，疑点查 lines。draft_attributes_read 已含成本、包装和 source_package_dimensions 时无需再查 product.skus；确需补查则限 sku_ids，主键用 id（非 sku_id），不含 source_package_dimensions，版本取 metadata.updated_at。
- 缺证或冲突时用 {{tool:product_image_read}}。绑定原图去重后批量 measure，按图号核对 measurements 的 body 和 note。已知单图直接精读，否则并行 locate 详情规格和装箱图，仅补读必要命中、失败或冲突项。无标注不算失败，不重复快筛。
- 核对型号、结构、规格、材质、件数和配件。单规格或纯颜色变体可采用无冲突的详情图 SKU_BODY，同规格仅花色不同可用代表款精读值。近似色名或花纹差异无需复查或追问。色名与实拍明显不符时核对绑定、外观和同规格证据，归属明确仍可采用，勿改名称、颜色属性或绑图。
- 分清部件、收起总高与伸展范围。单件“重量”“约重”无反证按净重，保留约数。区分整套、主机与包装，排除承重及参照值。可选功能未列全不算冲突，不外推重量或配件。缺单位或端点不明不猜数。
- 在写入范围内，用 {{tool:product_sku_facts_update}} 批量保存明示本体字段，不等包装。规格表逐款明确对应或有 SKU_MATCHES 时，用 reference 提交匹配边长，注明图号和规格。多型号详情图不用 measure，不按行序或多数值认款，不换来源试写。归属未明不能写成商品事实；允许估算时按包装估算规则判断能否参考。核对 sku_ids、changed_count 和版本，冲突只重读未存项。
