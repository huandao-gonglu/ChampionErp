# ERP 全项目 UI 统一重构实施报告

2026-12-12 开始。用户本次实施指令已取代最终计划中的未授权状态。
最终计划位于 `/Users/hdgl/.codex/plans/champion-erp-ui-review.md`。本文记录工作区实现、回归证据与验收缺口。

## 基线与保护范围

- HEAD `2dcef238`。本任务仅升版一次，版本从 `1.2.349 → 1.2.350`，第三方声明已重新生成（146 项）。
- 保留原有修改。查询覆盖清单与外部请求说明只在末尾追加本次边界。原改动涉及 `docs/business-data-access.md`、`docs/business-query-coverage.md`、`docs/configuration-storage.md`、`docs/external-api-query-audit.md`、`docs/server-deployment.md`、`.vscode/settings.json`。
- 已完整阅读计划、AGENTS、前端规范、apple-design Skill。沿用 ERP Token、40 CSS px 工具栏和紧凑表格。不引入新的视觉风格。
- 前端基线为 142 文件 / 1357 测试通过（10.82s）。后端计划列出的七组定向测试中 148 通过（7.04s）。任务队列、表格、弹窗共 27 通过。
- 未使用 Computer Use 或界面自动化。所有真实视觉、尺寸误差、Web/Electron 视口验收均未验证，不能以 jsdom 或编译替代。
- 万条本地夹具旧路径只返回 2000 条。商品 39ms / 766023 字节，草稿 68ms / 4044023 字节，各 5 条 SQL。

## 阶段任务

勾选项表示代码和相应命令已落地。测试通过范围、失败项与未验收内容单列。

- [x] P0　核查入口、原工作区、旧截断、基线与规模夹具。
- [x] P1　统一骨架与任务队列，落地控件、折叠、重置、轮询和定位。
- [x] P2　两箱查询、统计、排序、分页、AI 与条件请求。
- [x] P3　选集交集、预检和事务复查、在线父行和补查。
- [x] P4　采集、订单、直购、用户管理及局部记录。
- [x] P5　文档级保存、独立设置、编辑和弹窗回归。
- [x] P6　大屏、AI、旧代码清理、规范和查询文档、全量回归与双端构建。
- [ ] Web 和 Electron 真实视觉、触达范围及系统级关闭行为尚未实测。
- [ ] 后端全量仍有原始版本也会失败的用例，详见文末。

## 页面迁移台账

以下列出 20 组页面的改造和沿用范围。末列为已执行的检查，组件测试统一指 Vitest / jsdom，均不包含真实视觉验收。

| 编号 | 页面及主要入口 | 改造、补缺与保留行为 | 阶段 | 实施结果及证据 |
| --- | --- | --- | --- | --- |
| L01 | 任务队列 · TaskQueuePanel | 任务号或商品搜索、来源、发起方式、状态、平台、操作、店铺、起止日期。关键词从 250 调整到 300 毫秒，补重置，日期与下拉等高。保留任务定位、轮询、详情和重试边界。 | P1 | 迁入 WorkspacePage、PageToolbar。TaskQueuePanel 测试覆盖中文输入、竞争响应、定位及恢复。 |
| L02 | 采集箱 · LibraryPanel、LibraryMarketSelector | 后端全量检索，常驻重置入口，来源选项与页签统计取自完整范围。核对跨页选择、批量推送目标市场、导入导出、关联草稿和删除提示。 | P2–P3 | 分页替换全量预热。LibraryPanel 测试核对跨页推送与导出、市场选择、单行操作。关联删除由服务端预检。 |
| L03 | 草稿箱 · DraftBoxPanel、DraftStatusCell | 后端查询、准备阶段和发布状态计数、一键重置。复核跨页复制、导出、发布中禁删、关联采集商品删除、行内菜单与缓存。 | P2–P3 | 迁入共用列表及选择逻辑，行菜单移至 Teleport 浮层。DraftBoxPanel 覆盖复制、删除、导出、AI 和手势。菜单末行位置待实测。 |
| L04 | 在线商品 · OnlineProductsPanel、OnlineProductDetails、OnlineContentEditor | 关键词防抖。恢复店铺与目录内查询，父行按命中 SKU 勾选。价格库存补查、预览、逐项回执、编辑返回、归档后当前页修正。 | P3 | 按平台和目录隔离，核对账号。OnlineProductsPanel 测试覆盖 10 选 3、清空后半选、逐项预览与补查停止。线上写入未执行。 |
| L05 | 采集队列 · CollectView、CollectBatchManager、CollectLinkDetail | 完整本地即时筛选，标题和链接可查，保留键盘、详情焦点、双栏与窄屏切换。保持只处理当前命中已选项的批量规则。 | P4 | 补列表锚点、筛除提示、同步失败锁和批量范围标识。CollectView 覆盖筛选、详情、写入失败及选择。实际分栏宽度待实测。 |
| L06 | 订单中心 · OrderCenterPanel、OrderCenterFilters、OrderListTable、OrderSyncStatusPanel | 手动提交，区分待提交和已生效条件。重置、切页和刷新不引发重复平台同步。深链接、消息已读范围和详情返回独立验收。 | P4 | OrderCenterNavigation 与 orderNotifications 覆盖待提交文本、恢复、店铺、分页、手动同步与失效定位。共享 orderCenter.css 保留。 |
| L07 | 订单详情和履约 · OrderDetailPanel、OrderHandoverPanel、OrderFulfillmentPanel、OrderPurchaseRecords | 复用返回与操作排列。包裹、采购、报单、交货批次分别保留业务确认。长记录增加局部查找，不把筛选绑定为业务提交。 | P4 | 采购、交货及履约记录增加局部查找，复用原确认和详情容器。运行订单详情、采购及履约测试。未对每个子表分别模拟所有失败。 |
| L08 | 1688 直购 · AlibabaDirectPurchaseView | 规格表复用局部控件。历史记录每页 50 条，按现有记录可用标识、付款状态筛选和分页，验证第 51 条可达。沿用个人万邦直购的独立读取边界。沿用 state 接口，不进入 ERP 业务数据目录。 | P4 | 扩展个人 state，未新增 GET。第 51 条、状态、账号隔离、历史重试及规格筛选回归。全选限当前命中可购规格。 |
| L09 | 用户管理 · AccountUsersView | 邮箱、显示名远程防抖，翻页只用已生效条件。保留管理员权限和独立路由。 | P4 | 补 300 毫秒输入、刷新、账号列表会话及页码修正。AccountUsersView 验证无结果、失败、重试、管理员动作。 |
| E01 | 商品编辑 · ProductEditorPanel、ProductSkuEditor、ProductAttributesEditor、ProductImageEditorPanel | 顶栏保存常驻。SKU 结合既有完整度筛选补名称、货号、条码查找。筛选只改变可见行，保存完整文档。 | P5 | 商品工作区改用文档模式。ProductSkuEditor、LibraryProductEditor 验证隐藏行、切换页签、返回和保存。 |
| E02 | 草稿编辑 · DraftWorkspacePanel、DraftEditorPanel、DraftSkuPanel、DraftSkuAttributesEditor | 复用现有 SKU 查找、清空及键盘行为。跨页签保存覆盖文案、图片、类目属性、SKU、核价和预检，既有忙碌与校验原因可见。 | P5 | 草稿工作区改用文档模式，沿用草稿同步与图片保存。DraftWorkspacePanel、WorkflowPageContext 验证保存位置结构、冲突、图片与 SKU 上下文。 |
| E03 | 核价、类目和预检 · PricingPanel、PricingSkuResults、PricingTemplates、DraftCategoryWorkspace、DraftPublishPrecheckWorkspace、PublishPrecheckPanel | 现有核价筛选接入局部工具栏。模板、属性字典按完整性区分查找。预检仅影响展示，保持原有校验和问题定位。 | P5 | 核价结果、模板、属性候选及预检接入局部筛选，验证类别候选和业务校验。远端字典上限未实调。 |
| E04 | 图片与导出 · ImagePoolPanel、DraftImageWorkbench、DraftImageSetDialog、OzonExportDialog | 保留图库、向导的独立布局和二级返回。导出预览补局部规格或 SKU 查找，明确预览结果数与实际导出数。 | P5 | 保留原地图片工作台。OzonExportDialog 预览区分可见与实际数量，运行图库、套图、导出回归。 |
| S01 | 系统设置 · SystemSettingsPanel 及 settings 子页 | 覆盖常规、用户规则、预设、水印、微信、托管、仓库、禁售类目、运费、关于等页签。按激活页注册保存，独立操作保持独立。禁止改写用户规则文件。 | P5 | 独立页签暴露修改与提交状态，离开受保护。SystemSettingsPanel 验证临时分区链接与主动选择恢复，子页按原权限加载。 |
| S02 | 授权配置 · AuthSettingsPanel、AlibabaSettingsPanel、CrossborderBusSettingsPanel、ImageHostingSettingsPanel、OrderIntegrationSettings | 店铺、模型、图片、采购和物流按原授权及保存流程。切页签不能提交旧表单，验证和联网刷新由已有业务动作触发。 | P5 | 沿用模型、店铺及独立业务提交，接入分区状态与离开保护。授权配置、店铺凭据和子页组件回归，无真实授权写入。 |
| S03 | 规则和抽屉 · ForbiddenCategoriesPanel、TariffRulesDrawer、OrderNotificationsDrawer | 保留完整本地集合的先筛后分页，复用精简工具栏。通知阅读游标与列表条件隔离。 | P5 | 禁售、运费与通知复用局部查找。禁售和运费有专项组件回归，通知阅读及刷新沿用领域 Store。 |
| S04 | 个人账号、登录注册 · PersonalAccountView、AccountLoginView、NewAPIAccount | 保留独立居中布局与改密、注册、授权流程。统一字段、反馈与焦点，不引入全局保存和多余搜索。 | P5 | 账号表单统一输入高度和忙碌提示，保留独立路由和原提交方式。运行账号相关测试，未用真实账号改密或注册。 |
| S05 | 操作弹窗 · AlibabaBatchPurchaseDialog、OrderPurchaseDialog、FulfillmentPlanDialog、SkuSourceManagerDialog 等 | 依据实际呈现方式区分原地二级页和弹窗。共享操作栏与状态提示，保留购买、支付、发货等原确认边界及提交锁。 | P5 | 核查后复用 WorkspaceDialog 与 useBackdropDismiss。支付、发货、来源维护沿用原业务锁。共用手势与代表性业务弹窗有回归。 |
| X01 | 数据大屏 · DashboardView、DashboardTrendChart、DashboardOrderDonut | 独立网格占满内容区域。常用桌面视口无多余页面滚动，明细表可局部滚动。保留数据指标口径，不能用采集箱当前页替代全局数据。 | P6 | 移除对当前商品和选集的依赖，改用 analytics 聚合。DashboardView 回归通过。不同高度的网格与图表待实测。 |
| X02 | AI 工作台 · AiWorkView、AiChatPanel、AiChatComposer、AiContextDebugDrawer | 保留会话、流式输出和审批。复用基础控件及抽屉。核对历史查询的覆盖范围和续页能力，验证 AI 页面上下文不会把当前页当全部选择。 | P6 | 保留流式消息与审批。后端按标题、编号和置顶条件先过滤，历史按 100 条续页。AiWorkView 和数据库测试覆盖搜索及翻页。 |


## 实施和验收记录

- TaskQueuePanel 发现旧轮询读取未生效输入、加载互斥吞新请求。改为已生效条件查询与响应序号，增加 300ms/输入法/回车/重置处理。
- TablePageLayout 只有 barrel 导出、没有业务调用者，已替换为 WorkspacePage。新增 PageToolbar，不保留两套页面骨架。
- 任务列表状态放入 Pinia 会话内存，不落盘。离开停止轮询，返回重新读取。
- P1 原有 TaskQueuePanel + WorkspaceTable 回归共 21 通过。
- P1 新增任务行为回归后 22 项及类型检查通过。T01、T03 像素和短窗待实测。
- P2 新增万条夹具，800 命中跨 16 页。50 条分页商品 125ms / 19294 字节，草稿 180ms / 101274 字节，各 5 条 SQL。响应体缩小，遍历轻量投影导致耗时上升，未请求平台。
- P3 两箱领域 POST、写事务复核及路由架构定向回归 188 项及 30 个子测试通过。

- P3 两箱、在线、任务及表格 132 项前端回归通过，含跨页 20 到 12、过期与失败、AI 1000/1001。后端在线合卡、两箱及架构 182 项通过。在线普通选择只传 listing_ids，分页核对与返回页面同源。
- P4 直购第 51 条、付款状态、个人隔离及订单中心、架构共 101 项后端回归通过。L05 本地完整集合核对，L06 手动输入保存在登录会话，L07 局部查找，L08 复用个人 state，L09 远程防抖。阶段前端 9 文件 73 项通过，补充订单、直购和用户管理回归 21 项通过。

- P5 编辑保存、设置和页面上下文定向回归 7 文件 49 项通过。收尾又为商品和草稿接入同一文档骨架，并将浅挂载夹具改为真实渲染骨架与插槽。
- P6 撤销大屏从单页推断总数的做法。商品库总量沿用 analytics 对商品主档的口径，不能当作在库采集箱数量。AI 工作台按标题、编号、置顶范围续查。直购状态、账号搜索、订单筛选和批量回执纳入最后一轮回归。

## 架构与业务边界

1. **公共布局**　WorkspacePage 组织列表和文档，PageHeader、PageSaveButton、WorkspaceTable 及 WorkspaceDialog 继续承担原职责。PageToolbar 处理可折叠条件，SelectionBar 提供查看、查找、取消单项和清空。查看已选时的搜索不改变执行集合。列表由 useListSearch、useCatalogPage 和登录会话内的 listSessions 配合，领域规则仍归各自 Store。
2. **B1 查询与权限**　原 products.index、drafts.index 及公开路径保留。catalog_query 从轻量投影推导命中集，统计后稳定排序，最后分页。AI 用同一筛选再执行一次目录投影和 offset/limit。附加查询参数时禁用原 ETag 命中，未分页视图继续保留。新增核对、删除预检和在线选择三个 POST 经路由、请求契约、facade 和领域服务处理，已登记内部边界。直购、聊天历史沿用个人读取入口。
3. **B2 选择与提交**　有效选择只使用当前请求返回的匹配 ID，隐藏或失效项移除且不会因清空条件复活。读取失败、过期和未完成时阻止按旧集合执行。两箱单次核对上限 5,000，在线勾选及草稿 AI 选择分别为 1,000。超过 AI 上限保留列表勾选，页面背景不发送部分选择。批量推送、复制和删除成功后清理已完成项。导出和聊天背景不会改变选择。在线批量预览比对精确 SKU，提交附版本和幂等键并校验入队回执。
4. **B3 导航**　一级切换保存查询、未提交输入、页码、勾选和滚动位置，返回重新加载。任务来源链接只临时覆盖来源，订单链接按 ID 定位，失效时清理定位参数。设置与授权记住主动选择的分区。注销、切换身份沿用页面重载并清空列表会话。业务任务继续由后端管理。
5. **B4 删除**　列表预检返回可执行 ID、排除数与版本，关联删除必须严格一对一且在库。ProductStore 在 BEGIN IMMEDIATE 事务中复用同一连接校验目标、关联、发布状态与版本。缺确认返回 400，变化返回 409，整批零写入。刷新后用户需重新发起确认。原显式单条与 AI 调用保留原协议。
6. **清理和兼容**　删除无人使用的 TablePageLayout 及导出、两箱空闲预热、旧 SWR 专用测试、全局 selectedProductIds 和 libraryRows、按当前页缺席清理选集的逻辑、大屏旧索引输入和父行提交整组的分支。推送和复制支持关闭全量索引回传。原索引调用、既有整组业务协议、跨境巴士和订单共用样式均保留。未更改持久数据格式、用户规则文件或第三方协议。

## 验收矩阵

| 项目 | 已执行证据及限制 |
| --- | --- |
| T01 / T03 | 组件结构、同排控件样式、吸顶与滚动容器、菜单交互有代码与组件检查。1 px 误差、末行裁切、短窗可达性未实测。 |
| T02 | 299/300 毫秒、输入法、回车、清空、重置、迟到的失败响应及手动条件与轮询隔离有组件测试。 |
| T04 / T05 | tests/test_catalog_pages.py 在独立库生成 10,000 条，800 项匹配，16 页无重无漏，验证尾项、每页 25/50、目录投影与越权拒绝。HTTP 参数、旧 ETag 隔离、索引投影与 AI 查询有专项回归。 |
| T06 | 两箱组件注入 21 项，当前页 3、其他页 9、筛掉 8、另 1 项失效，断言推送、复制、导出、删除、AI 准备和页面背景精确收到 12 个 ID。另测选择清除、查询失败、迟到、AI 1,000/1,001。组件请求为模拟，事务用真实临时 SQLite。 |
| T07 | 关联增加、发布中、版本变化、商品标题变化及成功路径，检查拒绝状态和库内行数。没有自动重放删除。 |
| T08 | 含整卡 10 个 SKU 仅命中 3 个及原先全选两种路径。核验半选、取消、导出明细、停售和归档预览参数。 |
| T09 | 任务定位、同页切换与返回、两箱第 8 页、订单详情、403/404、设置分区、会话隔离及重新挂载有自动化回归。实际滚动锚点误差及多窗口体验未实测。 |
| T10 | 模拟价格库存过期、去重、100 条分批、条件变化停止后续批次、失败保留内容及 Ozon 候选限制。未请求实际外部店铺。 |
| T11 / T12 | 覆盖文档保存、隐藏行、设置注册、脏状态、遮罩内按外松、正常点击、取消与提交锁。不同业务组合未逐个实机验证，窗口关闭及原生焦点待实测。 |
| T13 | 大屏聚合、AI 历史、消息和会话切换完成代码回归。亮暗主题、屏幕尺寸、侧栏与实际键盘路径待验。 |
| T14 | WorkspacePage.test.ts 覆盖空槽、滚动区与动作隔离、文档单层头部、查看已选。接口覆盖守卫、共享类型检查、静态检查及构建见下。 |

## 最终命令与结果

以下为本地开发环境回归。同一测试文件多次运行的数字不能累加。

| 检查 | 结果 |
| --- | --- |
| `.venv/bin/python -m compileall -q erp_web` | 通过 |
| 后端计划定向、架构、配置和请求守卫、两箱规模与事务、能力覆盖及数据库 | 353 通过，30 个子测试通过，耗时 19.73 秒 |
| `.venv/bin/python -m pytest tests -n auto --dist loadgroup -q` | 4,696 通过，34 个子测试通过，10 失败，耗时 37.11 秒 |
| `pnpm --dir front types:check` 及 `typecheck` | 共享类型一致，Vue 类型检查通过 |
| `pnpm --dir front lint:check` | 0 错误，54 警告，包括 Vue 模板缩进、属性顺序、可选属性默认值和测试中的多组件声明 |
| `pnpm --dir front test:run` | 143 文件全部通过，1,380 项通过。测试输出含部分 mock 注入及浏览器环境警告 |
| `pnpm --dir front test:desktop` | 85 通过，0 失败 |
| `pnpm --dir front build` 与 `build:desktop` | 两种 Vite 产物构建通过，提示部分压缩后分块超过 500 kB、Browserslist 数据需更新。未打包安装程序 |
| `git diff --check` | 通过。原始用户修改保留，未提交或发布 |

定向复现命令如下。

```bash
.venv/bin/python -m pytest tests/test_ai_context_architecture.py tests/architecture \
  tests/test_config_queries.py tests/test_http_request_security.py tests/test_draft_list_projection.py \
  tests/test_business_data.py tests/test_online_product_listing.py tests/test_online_product_batch.py \
  tests/test_order_center_query.py tests/test_task_queue.py tests/test_alibaba_direct_purchase.py \
  tests/test_catalog_pages.py tests/test_ai_capability_coverage.py tests/test_erp_db.py -q
```

### 全量后端失败对照

从 HEAD `2dcef238` 导出独立源码副本，使用同一 Python 环境、同一并行测试命令运行。基线为 4,683 通过、34 个子测试通过、12 失败。按完整 pytest 用例 ID 比较，新增失败 0，减少 2。接口覆盖登记修复了 test_ai_capability_coverage 的两项失败。以下 10 项在原始副本和本次工作区都失败。

- `tests/test_ai_capability_architecture.py::test_read_only_capabilities_have_no_write_side_effects`
- `tests/test_ai_chat_routes.py::test_provider_payment_required_has_stable_sse_and_claim_error`
- `tests/test_ai_tool_discovery.py::test_full_catalog_starts_small_and_restores_only_discovered_tools[False]`
- `tests/test_ai_tool_discovery.py::test_full_catalog_starts_small_and_restores_only_discovered_tools[True]`
- `tests/test_draft_image_prepare.py::test_auto_selects_references_and_completes_set[False]`
- `tests/test_draft_image_prepare.py::test_auto_selects_references_and_completes_set[True]`
- `tests/test_external_requests.py::test_ozon_64_keywords_share_one_failure`
- `tests/test_online_product_capabilities.py::test_repeated_invalid_online_fields_stop_at_native_retry_limit[direct]`
- `tests/test_online_product_capabilities.py::test_repeated_invalid_online_fields_stop_at_native_retry_limit[python]`
- `tests/test_order_query_service.py::test_pagination_searches_beyond_first_batch_and_has_bounded_sql`

涉及只读能力副作用守卫、聊天 SSE 错误内容、AI 工具发现、草稿图片准备、Ozon 并发失败合并、AI 在线字段重试上限，以及订单查询 SQL 预算（实际 16 次，断言 10 次）。这些失败不能视为通过，未通过放宽断言、跳过测试或变更无关 AI 执行机制消除。订单中心列表使用的 order_center_query 和相关导航回归单独通过。

## 剩余风险和验收缺口

- 真实视觉仍待授权后观察。Web 与 Electron 都需覆盖 1366×768、1440×900、1920×960、2560×1440，宽度 767/768、1279/1280 和高度 559/560 两侧。重点检查明暗主题、侧栏收展、控件对齐、冻结边界、末行菜单、切换后滚动锚点、键盘焦点与大屏滚动。当前没有截图或真实像素通过结论。
- 性能数据是同机夹具单次观测，不代表线上分位数。两箱返回体明显变小，分页仍需扫描完整轻量投影，样本首屏耗时高于原先只读 2,000 条的路径。更多数据或同时核对大选集时需要继续评估 CPU、内存和延迟。
- 平台动作靠模拟响应验证参数、合批和任务回执，未实调支付、发货、发布、归档或真实店铺。登录切换、离线恢复、真实并发及原生窗口关闭没有跨端端到端证据。
- 本次交付为工作区改动。回退时按依赖逆序撤除本次变更，保留查询契约和原有用户内容，避免整文件还原用户同时修改的文档。

## 2026-12-12 · 顶部功能区专项实施（1.2.351）

用户确认设计稿并授权 Computer Use 后实施。本节补充 1.2.350 的视觉验收记录。此项前端任务升版一次，重新生成第三方声明（146 项）。没有引入依赖或修改后端契约。

### 页面清单和实机观察

在 macOS Electron 开发版深色主题下逐页查看，内容区约 1440 × 855 CSS px。高度从工作区顶部起算，不含窗口标题栏，取到表头或首块业务内容的近似距离。表内数值针对当时数据及侧栏展开状态，不是固定高度约束。勾选、异常、换行和不同权限可能改变实际高度。

| 页面 | 改造前 → 实机观察 | 功能及验收 |
| --- | --- | --- |
| 采集箱 | 416 → 125 px | 标题行保留刷新、操作、市场和推送，第二行整合状态与查询。首屏完整显示 11 行。打开市场、试选墨西哥、核对语言半选、取消，未推送。勾选及清空均可用。 |
| 草稿箱 | 375 → 125 px | 待发布保留准备阶段筛选，说明和图例按需查看。切换全部草稿，勾选后显示批量操作，清空并恢复待发布。 |
| 订单中心 | 316 → 127 px | 平台和店铺就地切换。状态与手动搜索同排，更多筛选容纳 12 个条件。已打开筛选及订单详情并返回。 |
| 在线商品 | 311 → 167 px | 含同步失败、快照时效和处理入口。状态计数兼作快捷筛选，核对平台切换、市场或目录和更多筛选。Yandex 标明当前目录范围。 |
| 采集 | 241 → 125 px | 粘贴、方式、添加、配额同排，筛选移到双栏上方。打开右侧详情仍为两行。批量入口按目标和可执行数量显示。 |
| 任务队列 | 180 → 75 px | 标题与搜索、来源、状态、更多筛选、重置、刷新共用一行，已打开附加筛选。 |
| 用户管理 | 166 → 129 px | 保留即时查询、新增及刷新，去掉重复查询动作。 |
| 1688 直购 | 约 129 px | 保留独立直购标识、链接解析和记录入口，详细说明按需查看。 |
| 平台授权 | 约 141 px | 分类与右上角保存入口分层，保留分区切换和脏状态保护。 |
| 系统设置 | 约 141 px | 宽屏分区栏，窄屏可搜索分区，复用同一切换和保存逻辑。 |
| 仪表盘 | 约 77 px | 指标和趋势直接进入正文。 |
| 个人账户 | 约 72 px | 账户信息优先，退出保留为次级操作。 |
| AI 工作页 | 查看工作页及会话入口 | 对齐会话栏与工作区页头。工作区 AI 助手默认停靠侧栏底部，保留悬停、拖动和会话恢复。 |

商品编辑、草稿编辑及订单详情已实际进入并返回，检查标题、返回按钮、页签及适用的保存位置。同步整理在线商品内容编辑、Ozon 导出和 1688 批量采购的二级页头，未在真实店铺逐步执行业务流程。

### 组件和业务边界

- 复用 WorkspacePage、PageHeader、PageToolbar、SelectionBar、ListPagination。标题旁的上下文和右侧操作按需组合，状态与查询共用一行。单行主控件为 40 px，列表区块间距为 10 px，表格保留独立滚动。
- ToolbarPopover 统一低频筛选、帮助、市场选择及窄屏设置导航。关闭或取消市场选择不会提交暂选。订单维持手动提交，其他列表延续原来的生效时机。勾选、跨页核对、批量目标和数据读取沿用既有业务入口。
- 清理常驻市场大面板、重复标题说明、批量空占位和重复按钮，主列表不再为默认 AI 气泡遮挡分页。编辑及设置仍走原来的保存和离开保护。

### 测试与限制

- 前端全量 `pnpm test:run`，143 个测试文件，1,384 项通过。新增浮层 Escape、外部点击与焦点、助手侧栏收展、窄屏分区搜索和失效授权入口不重发操作等覆盖。订单详情导航按实际选中语义断言。
- `pnpm test:desktop` 85 项通过。`pnpm types:check`、`pnpm build` 和 `git diff --check` 通过。ESLint 零错误，54 条警告集中于其他文件。构建保留大分块和浏览器数据更新提示。该任务只改前端，未重跑后端，前一节记录的后端失败仍是独立待处理项。
- 逐页查看后又复查了采集双栏、在线商品提示和三个二级页面。Mac 随后锁屏，前往授权的真实落点、侧栏收展及最新 AI 工作页对齐未完成最后一轮实机复核。助手收展、分区查找和授权事件有组件测试，未据此判定视觉通过。其他分辨率、浅色主题及独立 Web 端未全矩阵复验。未执行真实发布、支付、发货、删除、授权或保存操作。
