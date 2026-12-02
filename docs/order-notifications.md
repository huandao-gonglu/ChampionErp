# 三平台订单通知

订单通知由统一的本地收件箱、平台读取适配器和订单快照构成，支持 Mercado Libre、Ozon 和 Yandex。仪表盘仅提供通知摘要与订单入口；订单中心提供筛选、分页、同步记录与手动重试，订单详情承载金额、采购来源和采购记录，平台回调配置位于设置页。

订单列表在商品标题旁展示首个 SKU 缩略图，多个 SKU 在详情中分别展示。图片来自已匹配店铺与销售 SKU 的冻结发布资料：先使用该平台 SKU 的图片覆盖，再使用 SKU 事实图片；没有规格图时使用该发布草稿的公共主图。明确指定但缺失的资产不换成其他图片。无关联、关联歧义或图片失效时显示占位，不按标题猜配。API 的 `items[].image_url` 与详情 `lines[].line.image_url` 使用同一补充入口；历史绑定重启服务时幂等补齐图片，既有绑定 ID、采购确认和记录保持有效。

详情顶部展示状态、金额、发货日期和采购数量；每个 SKU 独立卡片包含商品身份、采购规格与操作，金额组成和采购历史展开查看。单 SKU 和多 SKU 都在对应商品卡片内登记采购，底部仅保留关闭入口。

## 边界与所有权

- `erp_web/http_route_units/order_routes.py`：请求校验与响应转换，禁止在回调内读取平台订单。
- `erp_web/facades/order_notification_facade.py`：显式装配三平台适配器及 HTTP/AI 共用查询。
- `erp_web/schemas/orders.py`：事件、订单、状态、提醒及页面返回结构。
- `erp_web/runtime_units/order_notifications.py`：平台回调解析、资源白名单、账号匹配和握手。
- `erp_web/runtime_units/orders_{mercadolibre,ozon,yandex}.py`：平台协议及状态归一化。复用项目已有 HTTP 和外部请求管理器，Ozon 查询 POST 明确归类为只读。
- `erp_web/services/order_notification_service.py`：后台领取、回调重试和页面发起的同步，各平台独立 worker，避免某个平台故障阻塞其他平台。
- `erp_web/stores/order_notification_store.py`：独立领域库 `data/order-notifications.sqlite3` 的唯一写入入口；SQLite 事务不跨网络等待。
- `front/src/stores/orderNotifications.ts`：订单前端状态；发布 store 不再持有订单数据。

## 店铺范围与筛选

订单中心默认展示当前授权范围内的全部店铺，顶部「店铺筛选」仅改变列表及状态计数的查看范围。列表、详情保留真实店铺名称和账号；搜索和翻页保留所选店铺，切换平台或清空筛选时清除店铺条件。筛选不会修改发布配置，也不会缩小平台同步范围。

平台与店铺为两个独立的筛选控件，分别显示「平台」「店铺」标签。全部平台下，店铺下拉以不可选的平台标题分组，只能选择组内具体店铺；指定平台后直接列出该平台店铺。优先展示授权保存的店名，缺失或仅有账号编号时显示「店铺账号 + 编号」，不虚构名称，也不因打开筛选额外请求平台。

Yandex 在后台同步时通过 `marketplaces/yandex_http.py::fetch_yandex_shop_names` 完整读取店铺目录，仅接受当前 API-Key 可访问且属于所配置 Business ID 的 campaign，与在线商品复用同一目录协议。店铺目录由订单领域库 `settings` 按 Business ID 与凭据指纹保存；页面轮询只读本地目录。首次发现之前仅显示现有已配置店铺，完成发现后纳入全部店铺；更换企业或凭据不沿用旧授权目录。

订单查询按企业合批，每批最多 50 个 campaign，并完整读取分页。每笔订单使用平台返回的真实 `campaignId` 入库，交货批次仍按实际店铺分别批量查询。平台级同步任务沿用既有持久化任务身份，不为每个店铺重复拉取同一企业订单。回调、采购、收货仓、履约、面单与买家聊天统一校验精确的平台与店铺范围；采购来源按各店铺发布身份匹配，不能因销售 SKU 相同而跨店铺关联。Yandex 商品图片继续读取同一企业的已同步在线商品目录。

履约设置与后台扫描通过 `FulfillmentStore.snapshots` 读取订单，统一使用 `account_pairs` 展开平台与店铺范围，支持单店铺、多店铺和空范围；不得将整个店铺元组直接传入 SQLite。回归见 `tests/test_fulfillment_multishop.py`，覆盖仓库设置读取及跨平台、跨店铺隔离。

多店铺不会扩大平台订单的初次全量列表窗口（仍为最近 30 天）。Yandex 快照持久化平台 `creationDate`（`OrderSnapshot.created_at`）；同步时对默认 30 天列表未覆盖的本地未终态订单，按创建日期聚合成跨度不超过 30 天的窗口并以最多 50 单合批调用 `POST /v1/businesses/{businessId}/orders`（携带 `dates.creationDateFrom/creationDateTo` 与 `orderIds`）。尚未保存 `created_at` 的历史旧快照以最早已知时间锚点向前回溯有限个 30 天窗口（最多 6 个窗口），查回后补齐 `created_at`；单批缺失不阻断其余批次更新，仍未返回的订单保留原快照并记录同步失败，不推断为取消。回调回读同样优先复用本地已知 `created_at`（或旧快照有限回溯），避免超 30 天在途单的状态回调撞窗失败。

2026-11-12 多店铺验证：覆盖目录分页与企业隔离、50 店铺合批、真实店铺归属、重启读取、回调、跨店铺同 SKU 来源隔离、店铺筛选及分页、非默认店铺面单与聊天。订单及架构专项 224 项、筛选补充回归 29 项、前端订单页面 34 项通过；Python 编译、前端类型契约检查、相关 ESLint 与生产构建通过。后端全量 4346 项及 53 个子测试通过，另有既有的 `test_business_endpoints_are_capability_or_internal_only` 失败（选品 `source-registry` 被标为 `excluded`，相关实现与检查未修改）。此次未部署线上。

2026-11-12 后续发布验收：1.2.65（`4b372d37f23f`）已上线，独立发布版本的后端相关检查 509 项、前端 1191 项与桌面 27 项通过。真实 HTTP 查询确认 4 个 Yandex 店铺共 12 笔订单，各店铺筛选计数之和等于汇总；订单 `64348262851` 已同步到 GUOO-Express，列表、详情保留实际 campaign 和店名。历史未完成订单的日期窗口读取仍报错，已导入的新订单不受影响。备份及发布记录见[服务器部署](server-deployment.md#当前公网部署2026-11-12)。

这是平台订单领域任务，不涉及模型调用、Agent 暂停/恢复、审批或消息历史，因此不适用 Pydantic AI Deferred Tools。没有新增 Agent loop 或自研 AI 协议。AI 的 `platform_orders_query` 直接查询同一份本地订单快照，支持三个平台；回调接入凭据不进入模型输出。

## 接收与处理

1. 平台 POST 到固定回调路径，携带订单中心生成的专用 `token` 查询参数。校验平台账号、Mercado Libre 应用 ID 和资源路径；未知但合法的事件类型忽略，不生成订单。
2. 事件去重和持久化完成后才返回 HTTP 200。回调写锁等待最多 200 毫秒，保存失败返回 503，允许平台重投；请求体上限 256 KiB。
3. 后台领取任务，按平台与账号串行执行。租约过期后可重领，旧 claim 不得提交订单状态。一个平台的失败不阻止另一平台领取任务。
4. 平台详情成功读取后更新唯一订单快照。带平台更新时间的数据拒绝旧版本覆盖；Ozon 没有状态更新时间时依赖串行实时回读，不把创建时间当作状态版本。
5. 可重试故障使用指数退避，普通退避最多 8 次（接口冷却恢复按请求管理器给出的时间重试）；授权、权限、确定性协议错误进入失败记录。用户修复原因后可重新处理；不会绕过外部请求管理器的限流或账号阻断。
6. 新进入“待发货”的订单生成一条持久提醒，同状态重复通知不重复提醒。离开待发货状态后自动清除对应未读提醒。已读操作只确认用户已读取的提醒游标。

进入订单中心时主动同步一次，之后通过“同步订单”按钮发起；后台不再每 5 分钟主动对账。Ozon 使用 `/v4/posting/fbs/list` 和 `/v3/posting/fbo/list`，按不透明 `cursor` 翻页，要求根级 `postings` 和 `has_next`；不使用已退役的 offset 列表端点。Ozon/Yandex 初次列表为最近 30 天，Mercado Libre 使用平台 recent 查询；本地已知的窗口外未完成订单继续核对（Yandex 按 `created_at` 分窗最多 50 单合批，其余平台逐单回查）。没有声称导入平台全部历史订单。分页失败保留已核实订单，同时将主动同步任务标为失败，等待再次进页或点击同步；回调任务保留原有重试；列表中缺席不等于取消。

待发货依据明确状态：

- Mercado Libre：订单 `paid`、物流 `ready_to_ship`，排除平台 fulfillment 和风险订单。读取物流详情，不从订单中缺失的 shipping status 推测。
- Ozon：FBS/rFBS 的 `awaiting_packaging`、`awaiting_deliver`；FBO 不计作卖家待发货。
- Yandex：FBS/DBS/EXPRESS 的 `PROCESSING` 且阶段为 `STARTED`、`READY_TO_SHIP` 或 `PACKAGING`。FBY 不计作卖家待发货。
- 未知或缺失状态显示“状态待确认”，不计入待发货。

订单中心列表和详情将 Yandex `PROCESSING` 的具体阶段展示为 `STARTED`「备货中」、`PACKAGING`「打包中」、`READY_TO_SHIP`「已备妥」。统一的「待发货」筛选与计数仍包含这些阶段；备妥不表示已交接或已发货，采购记录也不会修改平台状态。状态以平台同步结果为准，在 Yandex 后台操作后可等待回调，或点击「同步订单」。未知阶段保留统一状态文案，原始状态可通过状态标签提示查看。[Yandex FBS 状态流程](https://yandex.ru/dev/market/partner-api/doc/ru/step-by-step/fbs)。

页面每 5 秒读取本地数据，无需等待平台授权或远端查询。保留上次成功结果并显示读取错误。桌面通知须用户点击开启并由浏览器授权；首次加载不重复弹出历史提醒。页面未读提醒可跨重启保留。

## 商品金额口径

Yandex 的订单和 SKU 行主金额 `amount` 为同币种 `payment + subsidy + cashback`，展示为“商品金额（含平台补贴）”，不含 `prices.delivery`，也不代表扣除佣金、物流等费用后的净到账。`amount_breakdown` 分别保存付款、平台补贴和积分抵扣，币种沿用平台返回值。金额使用 Decimal 精确加总；SKU 行接口已按数量汇总，不得再乘数量。

订单可展开查看每个 SKU 的数量及小计。缺失付款信息时显示“金额待确认”；零金额正常展示，金额非法或币种不一致时停止本次更新。旧持久快照继续可读，缺少 `amount_breakdown` 的 Yandex 金额明确标为“付款金额（待同步明细）”，经平台重新读取后转为当前口径，不从旧付款值猜测补贴。其他平台保留其现有金额口径。

## HTTP 契约

| 方法与路径 | 用途 |
| --- | --- |
| `POST /api/mercadolibre/notifications` | 接收 `orders_v2`、`shipments` |
| `POST /api/ozon/notifications` | 握手、FBS/FBO 发运单及订单变更；订单级事件触发列表核对 |
| `POST /api/yandex/notifications` | `PING` 与订单创建、更新、取消等通知 |
| `GET /api/orders` | 本地快照，支持 `platform`、`shop`（`平台:账号`）、`state`、`q`、`offset`、`limit`（最多 100）及订单中心组合筛选 |
| `GET /api/orders/summary` | 仪表盘摘要，独立于订单列表筛选；异常计数覆盖完整收件箱 |
| `GET /api/orders/address-note` | 根据本地订单、批次及原地址读取共享备注，不请求平台 |
| `POST /api/orders/address-note` | 保存或清空该地址的备注，校验地址未变及备注版本 |
| `GET /api/orders/detail` | `order_id` 为本地订单身份；返回 SKU 来源、候选与采购记录 |
| `POST /api/orders/select-source` | 人工确认发布来源候选或录入采购来源，带来源版本 |
| `POST /api/orders/record-purchase` | 记录采购单号及数量，携带幂等请求 ID |
| `POST /api/orders/cancel-purchase` | 作废本地采购记录，保留原记录，不取消外部订单 |
| `GET /api/orders/integrations` | 本机可信界面的平台接入状态与带凭据回调地址 |
| `POST /api/orders/configure` | `public_url`：公网 HTTPS 源地址 |
| `POST /api/orders/sync` | 可选 `platform`；入队后台对账，合并重复请求 |
| `POST /api/orders/retry` | `event_id`：重新处理当前账号的失败事件 |
| `POST /api/orders/acknowledge` | `through_id`：标记该游标以内的当前账号提醒已读 |

订单列表返回 `items`、`total`、`pagination`、`shops`；每行的 `shop_name` 来自本地店铺目录。`counts` 为当前平台、店铺和组合筛选范围的本地状态总数，不受分页和所选状态页签影响。`notifications` 为最近 50 条处理记录；`alerts` 为最近 50 条未读提醒，`unread` 为完整未读总数，`latest_alert_id` 用于有界确认。公开输出不含平台原始响应、买家个人资料或店铺密钥。

旧 `GET /api/mercadolibre/orders`、专用 runtime/facade、前端旧类型与刷新路径已删除。主库历史 `order_notifications` 表仅作为持久化导入源保留，不再写入；有明确账号归属的历史事件单次幂等导入，原库不删除，无可靠账号身份的历史行不猜测归属。

## 平台接入

1. 在店铺授权设置中配置账号。Yandex 需有效的 Business ID、Campaign ID 及订单读取权限；Ozon 需 Client ID 和 API Key；Mercado Libre 需已授权 seller/user ID 和 App ID。
2. 在“设置 → 订单通知接入 → 平台回调接入”填写公网 HTTPS 源地址。
3. 复制对应平台地址，在卖家后台配置通知。Mercado Libre 订阅 `orders_v2` 和 `shipments`；Yandex 配置订单相关 API 通知；Ozon 配置所使用履约模型的订单/发运单通知。
4. 公网代理仅暴露三个回调路径，改写 `Host` 为本机回环地址，不公开 ERP 其他接口。后台仍只监听回环地址，不放宽全局 Host/Origin 检查。

Nginx 路径示例（HTTPS 证书在部署环境配置）：

```nginx
location ~ ^/api/(mercadolibre|ozon|yandex)/notifications$ {
    if ($request_method != POST) { return 405; }
    client_max_body_size 256k;
    proxy_set_header Host 127.0.0.1;
    proxy_pass http://127.0.0.1:5000;
    # token 属于接入凭据；公网代理不得把查询参数写入访问日志。
    access_log off;
}
location / { return 404; }
```

回调地址含专用凭据，不能公开分享。配置 URL 本身不意味着平台已经订阅，也不意味着公网代理已部署；“最近回调”可核实实际接收时间。

## 协议依据与验证范围

核对日期：2026-10-05。

- [Mercado Libre 通知](https://developers.mercadolibre.com.ar/en_us/products-receive-notifications)：快速 HTTP 200、重复投递、订单与物流主题。
- [Yandex API 通知](https://yandex.ru/dev/market/partner-api/doc/en/push-notifications/reference/sendNotification)、[官方握手示例](https://yandex.ru/dev/market/partner-api/doc/en/push-notifications/concepts/quick-start-notifications-node-express)、[Business Orders](https://yandex.ru/dev/market/partner-api/doc/en/reference/orders/getBusinessOrders)：快速应答、事件类型、`name/version/time` 和当前订单分页契约；另核对官方 OpenAPI 仓库。
- [Ozon Seller API](https://docs.ozon.ru/api/seller/) 与[官方通知变更公告](https://t.me/s/OzonSellerAPI?before=695)：覆盖 FBS/FBO/订单级主题。文档站本次返回反机器人验证页；读取了官方 Swagger 的[公开存档副本](https://github.com/MissiaL/ozon-api/blob/main/references/ozon-seller-openapi.json)，并与官方退役公告交叉核对端点版本。存档内容包含当前列表游标、握手、FBO/订单通知示例；仍需真实账号联调确认，不能视为当前文档站逐字段核验通过。

测试覆盖原子去重、状态乱序、未知状态、完整计数、账号隔离、重启重领和迟到提交、重试退避、历史导入、三平台协议样例与分页、实际本机 HTTP 接收/查询隔离，以及页面筛选、轮询、错误保留和提醒去重。模拟接口测试不能证明平台权限、真实回调配置或公网可达性；此次未向真实店铺写入设置，也未部署公网代理。

2026-10-05 订单中心与采购关联验证结果：

- 后端全量：2253 项测试、47 个子测试通过。补充架构检查与采购测试 62 项通过；最终发布链路与采购回归 82 项通过。
- 前端全量：67 个测试文件、550 项测试通过，覆盖摘要跳转、详情金额、来源确认、链接标识、重复提交与采购历史。
- Python 编译、新增 Python 文件 Ruff 检查、前端类型检查、相关文件 ESLint 与 Vite 生产构建通过。构建保留项目已有的大包体积提示。
- 只读检查历史发布记录，订单 `62668010304` 的两个销售 SKU 均可追溯到来源 SKU 与规格；未向真实业务库创建采购记录。实际平台权限、通知订阅、HTTPS 代理及公网可达性仍需在部署环境验证。

## 订单处理与采购来源

- 仪表盘 `OrderSummaryCard` 只展示完整待发货数、未读提醒、同步异常数和最近五笔订单。全局轮询读取 `/api/orders/summary`；仅进入订单中心时才轮询订单列表。
- 订单中心为工作台独立导航 `/?tab=orders`。订单详情通过 `/?tab=orders&order=<本地订单身份>` 直接定位，保留平台、店铺和履约身份。采购进度与平台状态分开；平台未提供发货期限时明确显示未提供，不推算截止时间。
- `runtime_units/order_source_bindings.py` 仅从成功 SKU 的发布结果、发布任务冻结商品和受信 `store_identity` 建立关联；不读取当前可编辑草稿推测历史，也不拆解销售 SKU 编码。匹配按平台、店铺身份和销售 SKU 限定，远端商品身份可进一步消歧。
- 发布终态写入 `sales_sku_bindings`；订单采购服务首次装配时从持久发布任务幂等补齐，因此历史已发布商品及终态写入中断均可恢复。没有成功发布证据或存在多个来源时，页面要求人工关联或选择，不按商品标题相似度自动匹配。
- 来源快照保存采购商品 URL、来源 SKU 编号和原始规格。未验证的来源只显示“打开采购商品”和可复制规格，不声称已预选 SKU。允许用户提供同站点规格链接，并明确勾选已打开确认该 SKU；没有为 1688 等平台拼造未经验证的深链接规则。链接使用 HTTP(S)，拒绝带登录凭据的 URL；服务端不抓取采购 URL。
- 人工来源只作用于该订单行的后续采购，不修改商品原始采集事实或已经确认的发布映射。采购记录冻结当次来源；改来源后旧记录保持原供应商、SKU 和规格。缺失唯一行身份、跨店铺访问、过期版本和超量采购均拒绝。
- `OrderProcurementStore` 与订单快照共用领域 SQLite，事务内校验订单现状、来源版本、幂等键和剩余数量；网络调用不进入事务。作废记录保留审计事实，可以重新采购，不向第三方发送取消或下单请求。
- 新持久表为增量扩展，不删除原订单、发布、来源或采购数据。通知已读不代表采购完成，打开采购链接不生成采购记录，内部采购进度不自动推进平台发货状态。

订单采购是领域数据与人工操作，不涉及模型运行、Deferred Tools 或 Agent 等待恢复，不新增 AI 执行循环。人工采购端点被明确标记为界面内部入口。

## Penpot 紧凑版界面

设计来源为 Penpot 文件「新建文件 1」（`a5ac146a-5787-80fa-8008-b223ab616bb6`）的「订单管理」页（`a364e47c-7b2a-8052-8008-be5aaa1a748c`），交接版本「订单中心紧凑版原型 · 2026-10-05」。通过 MCP 读取页面 `order-redesign-brief`、26 个画板及两条交互流程，并导出首页、详情、采购登记、来源编辑和通知抽屉核对。

- 列表使用 60px 行高、每页 9 条、状态标签筛选和独立金额/平台状态/采购进度/截止时间列。示例订单和示例金额不进入代码；状态计数来自全店铺服务端统计，搜索与平台筛选作用于列表结果。
- 详情为 720px 右侧抽屉（窄屏适配视口宽度），保留 `order` 查询参数直达能力。关闭详情保留列表、平台、状态、搜索及页码；采购更新后刷新列表进度。每个 SKU 卡片均提供采购入口，底部仅关闭详情，避免误操作其他规格。
- 通知与同步记录为 540px 抽屉，保留完整未读数、服务端任务状态、错误与重试。列表最近刷新时间不冒充平台同步完成时间；同步请求提交成功不等于远端同步完成。订单中心不常显平台同步状态卡或异常计数；用户操作实际受阻后弹出统一提醒，链接至「授权配置 → 中断与恢复」。同步状态和最后完整成功时间可主动打开通知抽屉查看。
- 采购来源编辑、登记和作废确认分别使用 `WorkspaceDialog`，来源修改后历史记录不变；表单请求失败保留输入，重复登记重试复用幂等键。直达链接、来源 SKU 或规格变化后清除链接核验勾选。
- `WorkspaceDialog` 统一支持右侧抽屉、宽度、固定底部操作区和禁止关闭状态，仍由 `useBackdropDismiss` 校验完整主指针左键手势。采购弹窗打开或提交中，外层详情禁止关闭。
- 沿用应用现有全局导航，原型的侧栏与登录身份示例不替换整个工作台。订单区域样式隔离在 `orderCenter.css`，支持窄屏横向表格和深色主题。

缩略图与详情布局更新验证：前端全量 72 个文件、572 项测试通过；后端全量 2261 项测试及 47 个子测试通过；相关 ESLint、Ruff、Python 编译检查、Vue 类型检查和 Vite 构建通过。真实订单数据副本验证了两个 SKU 各自的图片文件存在，原采购确认不受补图影响。构建保留已有的大包提示；未使用浏览器界面自动化进行视觉验收。

## 发货日期与截止精度

### 平台交货信息

Yandex FBS 订单详情在“商品与采购”列表下方展示交货模块，与其他订单字段使用同一份本地订单快照。打开详情、切换页签或再次打开均不触发平台交货查询；在进入订单中心、点击同步订单或处理平台通知时更新。没有独立刷新入口。

`runtime_units/orders_yandex.py` 在每页订单归一化后调用 `services/order_handover_service.py`，通过官方只读 `PUT /v2/campaigns/{campaignId}/first-mile/shipments` 批量查询。日期覆盖本页订单发货日期前后七天，`orderIds` 仅包含该页当前店铺的 FBS 订单；逐批次核对订单归属，完整读取分页后才随订单保存。查询失败走现有订单任务的失败、冷却及重试机制，保留已保存快照，不以空地址覆盖。旧快照缺少 `handover` 时仍可读取，并提示同步订单。官方接口定义见 [交货批次搜索](https://yandex.ru/dev/market/partner-api/doc/ru/reference/shipments/searchShipments)。

自行送货（`IMPORT`）展示 `warehouseTo` 的交货地址；平台揽收（`WITHDRAW`）展示 `warehouse` 的揽收地址。地址缺失时明确提示，不以始发仓替代目的仓。计划开始、截止时间保留平台 ISO 时区并转换至浏览器本地时间，显示 UTC 偏移；不会把订单仅含日期的发货字段补成具体时刻。

2026-10-07 使用当前店铺授权只读查询发货批次 `90457934` 及其订单关联，确认能取得 `UNI Jinhua Futian` 交货点及地址。平台计划截止 `2026-10-13T15:00:00+03:00` 对应北京时间 20:00。没有修改平台订单或发货状态。

### 交货地址备注

交货地址旁的“备注”打开气泡，常态只显示一个多行输入框。点击外部空白处或按 Esc 关闭时保存变化，无保存、确定按钮；选中文字时从内部拖出不关闭。未修改不写入，清空后关闭会清除备注内容。保存期间禁止重复提交及关闭外层订单；失败保留气泡和输入，下一次关闭重试。并发修改展示最新备注供核对，保留当前输入，核对后再次关闭才可覆盖。

`order_address_note_store.py` 使用订单领域库的 `order_address_notes` 独立表。映射按平台、店铺和原始地址确定，只合并空白，不依赖订单号、发货单号、交货点名称或跨境巴士 ID。相同地址的新订单复用备注，修改会影响同地址后续查看；平台同步不覆盖备注。原地址变动不会静默沿用旧地址备注。旧数据库通过已有订单库初始化过程新增空表，不改写历史订单。这版没有统一管理页面，也不自动把备注替换为平台地址。

HTTP 通过 `order_address_note_facade.py` 装配本地 Store，只接受当前店铺订单中的真实批次，提交前再次核对原地址与备注版本。备注正文最多 4000 字，按纯文本显示，不解析 HTML，不外发给平台。

### 订单快照中的发货日期

- Yandex 使用 `delivery.shipment.shipmentDate` 和可选 `shipmentTime`，不使用买家送达区间 `delivery.dates`。只有日期时保存 `YYYY-MM-DD`，没有时区的时分保留平台原值；前端分别显示“仅提供日期”或“平台时间（未提供时区）”，不擅自补零点或生成倒计时。字段定义见 [Yandex Business Orders](https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders/getBusinessOrders)。
- Mercado Libre 待发货且由卖家履约的订单读取 `/shipments/{id}/sla` 的 `expected_date`；已验证为 CBT 的跨境父账号使用 `/marketplace/shipments/{id}/sla`。取消订单和 Fulfillment 不请求 SLA，不使用买家预计送达时间冒充发货截止。依据：[本地账号 SLA](https://developers.mercadolibre.com.mx/es_mx/envios)、[Global Selling SLA](https://global-selling.mercadolibre.com/devsite/manage-shipments)。
- Ozon 保留 `shipment_date`；带时区的时间才按绝对时刻计算剩余小时。
- 2026-10-05 只读核对真实订单 `62668010304`，Yandex 返回 `shipmentDate=2026-10-13`，未提供 `shipmentTime`。先前缺失来自适配器漏接，旧快照会在新后端重新同步时补齐，不需要数据库迁移或手动造日期。

发货日期补齐验证：后端全量 2264 项、47 个子测试通过；前端日期精度与订单交互相关 16 项通过，类型检查、Ruff、ESLint 和生产构建通过。
