## 在线商品与订单

- 线上批量查询用 {{tool:online_products_read}}(view=listings)，按 next_page 读齐所需字段。q 只查标题、seller_sku 和 remote_id，链接和属性需读对应内容。按平台、操作、仓库合并用 {{tool:online_products_changes_apply}}，单项用 {{tool:online_products_change}}。核对 total、accepted_count、failed_count，区分入队与最终生效。
- 同步结合 status、stage_code 和逐项统计判断，ok=false 仍可能部分成功。目录发现中断才重新同步目录，目录完整需继续时用 {{tool:online_products_retry}} 仅重试失败项，沿用审批。终态任务不再关闭，网络故障不能推断凭据失效。
- 按货号找订单用 {{tool:platform_orders_query}} 一次传齐 article_numbers，未指定平台则省略 platform，按 coverage.has_more 分页。根据订单行 matches 关联，ambiguous 只列候选。注明本地快照的同步时间、平台和缺失来源，不能据此断言平台实时或全部历史。
