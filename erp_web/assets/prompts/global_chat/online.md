## 在线商品与订单

- 在线批量任务先分页确定真实 SKU 和范围，复用仍有效的版本与字段。需要最新详情时按账号用 {{tool:online_products_read}} 的 ids 合批读取所需字段。修改前核对版本、支持的操作及当前值，按平台、操作和实际作用域合并提交（{{tool:online_products_changes_apply}}，单项 {{tool:online_products_change}}），保留各 SKU 的独立内容。核对受理数、失败项与最终生效范围。
- 同步结合 status、stage_code 和逐项统计判断，ok=false 仍可能部分成功。目录发现中断才重新同步目录，目录完整需继续时用 {{tool:online_products_retry}} 仅重试失败项，沿用审批。终态任务不再关闭，网络故障不能推断凭据失效。
- 按货号找订单用 {{tool:platform_orders_query}} 一次传齐 article_numbers，未指定平台则省略 platform，按 coverage.has_more 分页。根据订单行 matches 关联，ambiguous 只列候选。注明本地快照的同步时间、平台和缺失来源，不能据此断言平台实时或全部历史。
