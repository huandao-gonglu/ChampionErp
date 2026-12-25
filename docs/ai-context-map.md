# AI 上下文地图

本文是按需查阅的维护索引，记录当前入口及不明显的业务边界；全项目开发约定见 [AGENTS.md](../AGENTS.md)。字段和函数签名以代码及 Schema 为准，当前依赖版本见 `requirements.txt` 和 `front/package.json`；下文带版本的核对记录只表示当时采用该能力的依据。

文档作用域：

- 当前领域契约：见各节链接的 SKU、AI Work、在线商品、外部请求、订单和物流说明。
- 历史方案与验收：类目 Schema 分离、币种迁移、原生 Agent 重构及旧 Global Task 验收记录只用于追溯；其中的实施步骤、未勾选清单和数据删除授权不作为当前任务指令。
- 产品 Agent 指令由发布包的 `erp_web/assets/systemAgents.md`、`erp_web/assets/prompts/` 与运行时工具提供。主对话的规则归属见[提示词维护说明](global-chat-prompts.md)。
- 主对话评估见[操作说明](../evals/README.md)和[实施计划](agent-evals-prompt-as-code-plan.md)。开发入口 `scripts/agent_evals.py` 负责选择用例及版本，`evals/worker.py` 从固定提交启动隔离的原生主对话，`evals/evaluators/` 只在运行结束后评分。[场景覆盖矩阵](../evals/matrix.yaml) 将风险点映射到用例，`coverage` 可关联同一评估器的实验并在工作区生成图表。`evals/dashboard/` 在报告落盘后同步本地汇总索引，`output/agent-evals/versions.html` 为固定看板入口。评估依赖、用例和报告均不随应用发布。
- `evals/sandbox.py` 按注入服务隔离外部依赖，临时库内的商品、草稿写入和目标校验走生产绑定。未模拟的外部操作记录为环境缺口。用户要求与可修改字段由 `evals/evaluators/` 根据请求、回执和前后快照事后核对，判据不传给 Agent。
- 桌面主模型的真实评估由 `evals/desktop.py` 与 `evals/desktop.cjs` 接入开发桌面。每个隔离应用拥有独立的 DesktopConnections，无法继承开发服务器的桌面会话。评估只连接已有设备，沿用模型工厂、DesktopApiTransport 和 LocalApi，业务工具仍使用固定夹具。若隔离应用能原生复用相同账号与设备的对话通道，可移除该接入层。

## 主 Agent 的通用 Python 执行

`erp_web/services/ai_code_mode.py` 装配官方 CodeMode、原生调用额度检查和脚本输出限制；
`ai_agent_factory.py` 依据 Execution Profile 接入，主对话启用。
`DirectAndPythonToolset.get_tools` 通过官方公开扩展点保留业务工具直接入口，并提供可选的 `run_code`；`PythonToolBudget.wrap_tool_execute` 经原生 Capability hook 在调用 Monty `0.0.23` 前经 AST 拦截运行期不支持且会触发 `ruff_source_file 0.0.9` UTF-8 边界 panic 的 `typing.cast`，并在发生上游 `char boundary` 崩溃时给出明确非 OOM 诊断（待升级 `pydantic-monty` 修复后移除）；`DirectAndPythonCodeMode._announce_newly_discovered` 按 `self.tools` 区分新发现的沙箱工具与仅顶层直调工具（审批、持久 Job、`direct_only`），避免将不可在 `run_code` 中调用的工具误广播进沙箱；
简单操作及工具原生支持的批量请求优先直调。跨页比对、转换、计算或压缩大结果时可选 Python。选择由模型按任务决定，无 SKU 数量阈值。两种入口复用同一个 Tool Bridge 和业务执行边界，
调用、REPL、审批与生命周期仍由官方实现负责，不另建数据接口或业务批量 DSL。
当前依赖为 Pydantic AI 2.44.0 / Harness 0.34.0 / Monty 0.0.23；旧条目中的版本号记录当时核对依据。
当前安装的 Harness 只在同一 run 保留 Python 变量。上下文摘要不重置变量。[原生 Deferred Tools](https://pydantic.dev/docs/ai/tools-toolsets/deferred-tools/) 在用户答复后用新 run 续接消息。本地版本没有新版 [Code Mode 文档](https://pydantic.dev/docs/ai/harness/code-mode/#repl-state) 中的跨运行存储选项。模型请求投影仅在切换运行时提示重新核对回执、补读缺口，不另存变量或重放脚本。以后若启用原生跨运行会话，应同步移除重置提示和相应执行规则。
主对话的最终输出校验识别模型误写到正文开头的工具协议封装，交给原生 ModelRetry 纠正；不得从文本解析并执行工具。脚本异常时可使用报错前已返回的事实，已执行写入仍以实际回执为准。
职责、限制、原生机制选型及验收见 [通用 Python 执行](agent-python-execution.md)。
脚本对外结果通过原生输出 hook 转为 JSON 可编码值，避免 `type(...)` 等 Python
对象使整轮历史编码失败；内核与业务回执不变，版本缺口与移除条件见[共用业务数据读取](business-data-access.md)。
`PythonToolBudget` 对 `run_code` 内嵌套工具调用发射原生 `CodeProgressEvent(CapabilityEvent)`（限频 150ms），并在遭遇 402/401/403 等致命模型故障时附带去重的 `fatal_errors` 立即推送；`vercel_ai_ui_service.py` 通过 `VercelAIEventStream.handle_capability_event` 映射为瞬态 `DataChunk(type="data-code-progress", transient=True)`；前端 `aiChat` 经 `onData` 接收并仅作实时展示，不写入消息历史。`ai_model_errors.py` 与 `ai_agent_factory.py` 在 402/401/403 时统一注入「功能 + 模型」归属文案及 `use_case_id`/`use_case_label`/`model_id`/`model_name` 详情，前端 `aiMessagePresentation.ts` 将 `business_write_receipts` 中嵌套的致命模型故障按模型去重提取至关注区红色告警卡并提供直达授权配置的入口。
`ai_model_config.resolve_ai_model` 以 `global.chat` 作为默认通用模型：未单独覆盖时，文本/多模态通用功能（`category.product_match`/`copy.generate`/`copy.preview`/`text.translate`）显式继承 `global.chat`，能力不足时明确报错而非按列表顺序静默回落；已移除独立的 `image.plan` 子规划模型绑定（旧配置中的历史键在规范化时自动剥离）；前端「功能绑定」主视图收敛为「默认通用模型 + 图片翻译/重绘模型」，其余用例及超时/生成参数收纳于折叠的「高级：按功能单独覆盖」。
当原生 `PrepareTools` 因工具额度耗尽或进入最后收尾保留窗口清空内部工具时，`DirectAndPythonToolset.get_tools` 同步返回空工具集；对于允许文本输出的 Agent（如 `global.chat`），`AiAgentFactory._bounded_model_settings` 同步设置 `ToolOrOutput(function_tools=[])` 避免继续调用空壳 `run_code`，而纯结构化输出 Agent（如 `category.product_match`）保留 `tool_choice` 未显式强制（由 `PrepareTools` 清空 `function_tools` 仅留 `final_result`），防止思考/不支持 `required` 的模型触发 `pydantic_ai.UserError`；若出现 `UserError`，`_safe_agent_error` 显式映射为不可重试的 `AI_MODEL_REQUEST_UNSUPPORTED`。

`ai_tool_bridge.py` 将已有输出 Schema 通过原生 `Tool.prepare` / `ToolDefinition.return_schema`
交给 CodeMode 生成返回类型；`ai_tool_contract_description.py` 只补充 Python 签名不显示的参数约束说明。
`draft_attributes_read(scope=sku)` 默认读取全部已选启用 SKU；`sku_ids` 用于局部核实，
任一 ID 超出已选启用范围即报错。分页在指定范围中过滤后进行，`sku_count` 为该范围总数，
并无论 `scope` 或分页均返回全范围 `missing_stock_sku_count` 与 `missing_package_sku_count`，
可用 `limit` 和 `next_offset` 主动分段。
返回 `updated_at` 与具名 `DraftAttributeSku` 字段，脚本无需为了猜测结构反复读取。
多款任务从首次取数就在脚本内分段处理。直接调用 `draft_attributes_read` 或 `draft_attributes_read_batch` 时，超过 30 行或超过 10 行且明细大于 16,000 字符的单份草稿，在模型输入中只保留范围、缺口、版本和分页位置等信息。用 `sku_ids` 或每页至多 10 条可逐项查看，脚本内始终取得本页完整数据。
`schemas/draft_changes.py` 定义成组局部修改契约；`runtime_units/draft_changes_capability.py`
提供 `draft_changes_apply`：同一草稿和平台/站点的公共/SKU 属性、库存及 Yandex `guarantee_period`（复用 `compile_yandex_guarantee_period` 校验，传 `{}` 清空）可混合或单独提交，平台校验在商品锁外，
锁内重读版本、范围和状态，全部通过后只调用一次 `save_draft_content`。
`category_attribute_updates.AttributeUpdateValidation` 在一次提交内复用类目定义及已核验候选，经 `validate_entries` 全量收集并按 `(code, attribute_id, scope, message)` 去重公共与全部 SKU 的校验错误（输出 `details.errors` 与自描述 `write_format`，精确诊断裸列表、单值多传、超限、拼接多值、缺/错单位与非有限数值，杜绝逐字段试写），并拒绝外语平台（Yandex/Ozon/MercadoLibre）无字典 ID 的中文自定义值（`ATTRIBUTE_LANGUAGE_INVALID`），`draft_sku_variants_check` 同步标记未本地化中文变体值；
`product_attribute_patch.py` 由单项和成组工具共用纯属性合并规则，不包含脚本执行或模型循环。
SKU 编排按本轮属性集合合并，避免按颜色、规格分别重读整批；原生 REPL 可保留读取结果，
跨脚本使用保存回执中的实际值与新版本。相关修改完成后统一核价、预检，窄任务不扩展。
回归见 `tests/test_draft_changes_capability.py`（多属性单次读写及跨脚本复用）和
`tests/test_main_chat_attributes.py`（局部读取、分页与范围校验）。这些受控模型测试验证
执行契约，不保证任意真实模型都遵循最少调用路径。


内部业务通过 `ProductStore.load_draft_content` / `save_draft_content` 读取和保存规范化内容；
后者是草稿保存规则的唯一实现，保留互斥、版本冲突、归一化和发布状态失效检查。
`load_draft_detail_from_index` / `save_draft_detail` 为页面薄包装，另行生成商品上下文和列表索引。
草稿箱通过 `drafts.index(view=list)` 读取 `platform_drafts.list_summary_json` 写时派生投影（`db.py::build_draft_list_summary` 在全部草稿写入点同事务维护，存量空摘要旧行首次读取惰性回填且不改 `updated_at`，主查询零扫描 `draft_json` 大字段），并经纯函数 `product_model/draft_progress.py::compute_draft_progress` 实时派生 6 步进度（类/文/图/属/价/检）、分市场摘要与 `category_forbidden` 阻断态（综合实时共享禁售名单 + `target_sites[].category_block` 服务端落库记录；任一目标市场命中禁售即标为 `禁售类目`，`draft_query_service.py` 同步复用 `forbidden`/`prep_stage`/`completed_steps`）；`ProductStore.load_draft_list_rows` 单次读取共享 `app_config` 同时提取禁售名单与共享 S3 目标。

采集箱通过 `products.index(view=list)` 读取轻量商品行与写时派生投影（`products.in_library`、`platform_drafts.list_summary_json` 与 `publish_jobs.platform_summary_json`；`publish_jobs` 轻量投影同时服务草稿箱与采集箱发布态解析，零扫描 `product_json`/`draft_json`/`payload_json` 大字段，存量空摘要行按需惰性回填且不改 `updated_at`）。

两箱的普通 GET 由 `business_query_composition.py` 绑定 `services/catalog_query.py`。页面传 `view=list`、条件、页码与页量，在授权范围内先筛选、统计和稳定排序，再切页。AI 目录用相同条件保留完整结果，交由 `BusinessDataCatalog.read` 做一次 offset/limit 投影。仅未附加分页、排序或筛选参数的原列表视图可使用既有 ETag。页面经 `useCatalogPage` 在进入、返回和写后重新查询，不再预热两箱全量数组。看板读独立汇总。

有勾选时走 `POST /api/catalog/selection`，同时返回当前页与跨页选集。删除由 `/api/catalog/delete-preview` 预检后提交精确 ID。`services/catalog_selection.py` 通过 ProductStore 将复核放在同一写事务内，变化时返回 409。在线商品的 `POST /api/online-products/selection` 按当前账号及命中 SKU 解析。以上三个领域 POST 均为页面内部操作，不能从 AI 目录发现。回归见 `tests/test_catalog_pages.py`、`tests/test_online_product_listing.py` 与 `tests/test_ai_capability_coverage.py`。

直购历史在个人直购 state 内查询。AI 工作台历史在 `ai_work_routes.py`、`ai_chat_facade.named_conversations` 和 `db.list_pydantic_message_histories` 按标题、会话编号与置顶范围匹配后分页，继续遵循会话可见范围。
工作台商品进度按商品和平台批量读取当前草稿摘要。在线商品页使用 `/api/online-products?view=list`，分组及仓库状态来自本地快照，编辑内容及逐项同步回执通过所选刊登或任务的详情读取。
编辑器通过 `/api/load-draft` 的 `editor_only` 读取所选草稿和商品上下文，省去两份全库索引及商品的其他草稿。
图片任务检查携带已加载版本，版本一致时只返回批次状态。属性、图片、文案、核价、`draft_read`/`draft_save`/`inspect_source_facts` 及 SKU 包装/勾选操作使用内容入口，不构建全库页面索引。`batch_generate_copy_for_products` 严格按 `find_indexed_product` / `find_draft_from_index` 查目标（不静默回落默认商品），支持 `draft_ids` 与 `product_ids` 二选一并对互不重叠目标采用有界并发（默认 16 并发，经 `copy_context` 保持空间隔离）并保留输入顺序；AI 工具 `copy_generate_batch` 传入 `include_products=False, include_index=False` 只返回紧凑逐项回执，HTTP `/api/generate-copy-batch` 保持原有字段兼容。多草稿 AI 批量工具还包括 `draft_attributes_read_batch`（8 并发一次返回多份草稿目标属性、SKU 事实与商品主档重量/尺寸）、`category_match_batch`（6 并发滑动窗口，无分批屏障，支持单条瞬时错误自动重试 1 次与成功清零的真连续失败熔断）、`category_attributes_query_batch`（8 并发自动翻完多类目属性分页，默认 `scope="writable"`、`compact=True` 与 `max_options_per_attribute=6`，非字符串字段输出自描述 `write_format`、省略 `dictionary_id` 与默认 `string`，俄语站点西里尔候选优先、可选非变体属性超出上限或 `has_more_values=True` 时省略内联 `options` 并置 `has_more_values=True`，常规带单位字段省略冗长 `format_hint`）、`draft_sku_variants_check_batch`、`draft_pricing_preview_batch` / `draft_pricing_apply_batch`（多份草稿共享单一 `PricingSession` 合批请求汇率/物流方案/Yandex 200-offer 佣金接口，经 `unify_yandex_warehouse` 的 `try/finally` 还原 `yandex_plans` 保持每份草稿独立选仓、独立并发校验与独立 `preview_id` 缓存，单份缺资料仅记录该项失败并同步触发 `agent_tool_visibility` 暴露包装估算工具）与 `product_publish_validate_batch`（8 并发共享只读 `PublishValidationSession` 并对本地 SKU 索引、类目祖先与 Yandex 物流方案加按 key 单飞锁，默认省略 `summary.sku_items` 保持紧凑并保留 `sku_count`；`evaluate_publish_validation` 保持纯计算无副作用，而写权限会话下 `product_publish_validate(_batch)` 通过 `draft_publish_context.persist_draft_precheck_if_current` 与 `db.update_draft_precheck_if_current` 在短锁内按 `updated_at` CAS 同步派生 `last_precheck`/`status` 与 `list_summary_json` 的 `precheck_checked_at`，不改 `updated_at` 且刷新列表 ETag，使草稿箱 6 步进度与 AI 预检结果一致）；`draft_image_prepare` 与 `image_batch_service.run_image_batch(background=True)` 的后台生图线程统一通过 `request_operation(..., trigger="background", detach=True)` 剥离父对话/请求 `deadline_at` 与外部请求上限（仍经 `copy_context` 保留账号空间与桌面连接），`DesktopConnections.call` 在连接仍在线时的未发送超时抛出 `DESKTOP_CALL_TIMEOUT`（区别于真实断连 `DESKTOP_UNAVAILABLE`，不连坐熔断同批排队图），`DraftImageJobStatusReader` 汇报各草稿 ID、实际成功张数及可部分采用提示；`product_image_read` 将识图超时与 401/402/403 模型故障映射为可读 `BusinessCapabilityError`（`IMAGE_READ_TIMEOUT` / 归属错误码），避免被工具层吞为通用失败文案。，避免模型在 `run_code` 内循环读取或同时 `asyncio.gather` 数十个外部调用触发沙箱调度瓶颈或 40 次外部请求上限。`GlobalAgentChatService.open_chat_run` 仅在纯 `request_user_input` 用户回复开启新交互回合时重置本回合 `UsageLimits`（审批/后台续跑继续沿用累计额度）；`AgentCallStore.user_facts` 按时间顺序还原普通消息的 `page_context` 草稿范围，并在回答 `request_user_input` 卡片时继承当前活动页面草稿及前序用户已提及且问题点名的草稿范围（不修改显式授权 `selected_drafts`），保证 `capability_input_provenance` 识别卡片选项点击且严守未选草稿隔离；`PythonToolBudget` 对 `run_code` 内超额嵌套调用返回结构化 `TOOL_BUDGET_EXHAUSTED` 错误，避免并发 `UsageLimitExceeded` 触发 Monty `asyncio scheduler stalled` 并丢失同批已完成写回执。`PreparedPublishContext` 按当次 `CategoryDefinition` 实例缓存 `category_record` / 属性字典投影，`sku_context` 共享只读 `source`/`image_pool` 避免逐 SKU 深拷贝；`prepare_publish_context` 与 `PublishValidationSession.yandex_ancestor_ids` 均改用 O(log N) `cached_category_ancestor_ids` 单条查询，本地 SKU 冲突检测使用 SQLite `json_each` 提取并在 `product_publish_validate_batch` 中经线程安全 `for_sku_group()` 批次共享。`ai_generation_settings.LOW_THINKING_USE_CASES` 为 `copy.generate` 与 `category.product_match` 在用户未显式配置推理策略时按真实模型档案应用默认低/关闭 Thinking（非思考模型保持原样，用户绑定/模型开关/自定义请求体优先覆盖），`category_match_agent_service` 收紧单商品补查预算（`max_model_requests=6, max_tool_calls=4`）。`ai_direct_request_service` 复用 `ai_model_factory.omit_unsupported_reasoning_temperature`，在 OpenAI 推理启用且协议不支持 `temperature` 时主动省略默认采样温度。`ai_agent_budget.agent_budget_instructions` 仅在临近/耗尽额度时切换提示（不向模型注入时间倒计时），常规轮次保持静态以避免击穿模型前缀缓存；`ai_model_context_projection.project_model_request` 将 `code_failure_instructions` 附加到末尾 `run_code` `RetryPromptPart`（不再改写系统前缀），基于 `AgentRunStorage` 在原生合并前记录的稳定 `user_message_id` 与有序 `UserPromptPart` 位置/内容指纹将页面背景 `page_context_instructions` 精确投影至对应 `UserPromptPart`（无法唯一确定归属时省略而非按时间戳错挂；关闭背景读取时在新回合附带不沿用旧位置提示，`request_user_input` 回答续跑不改写前缀；静态业务规则通过 `Agent(instructions=[static, dynamic])` 前置为 `dynamic=False`，`ai_model_factory` 对 Chat Completions 模型默认设置 `openai_chat_supports_multiple_system_messages=False` 合并前置 system 指令避免兼容网关丢失基础指令），在工具额度耗尽时于尾部追加明确禁调收尾提示，并在 `_prior_tool_result_previews` 中跳过 `request_user_input` 回答续跑的旧回执改写以保住活跃前缀缓存；CodeMode `_script_result_with_failures` 在 `failure_samples` 中保留 `scope`/`bucket`/`used`/`limit`/`remaining`/`local_rejection`/`recovery` 等结构化限流诊断字段。文案护栏已从 `copy_sku_ids` 升级为纯逻辑模块 `product_model/copy_coverage.py` 的 `copy_basis` 事实覆盖证明（仅摘要影响文案的 SKU 身份、规格、组合子件及数量、平台与语言，不含价格/库存/包装/普通时间戳；保留旧 `copy_sku_ids` 弱读取降级），`schemas/copy.py` + `copy_service.py` + `merge_model.py` 强制逐 SKU 标题校验拒绝漏返/空白/重复/未知 ID，生成前冻结事实摘要并在 `save_draft_copy_result` 与 `market_prepare_capabilities._prepare_copy` 落盘前比对漂移，`save_draft_content` 仅在显式 `confirm_copy_coverage=true` 时更新人工核对基线，SKU 勾选与组合保存回执显式返回 `copy_invalidated` / `copy_coverage_summary` / `invalidated_items`，`db.py` 升级 `_DRAFT_LIST_SUMMARY_VERSION = 2` 与 `draft_progress.py` 联动标示文案失效态，`SkuGroupPublishingAdapter.validate_draft` 统一委派 `evaluate_copy_coverage` 判定 `error`/`warning` 边界，发布审批快照 `ProductPublishSkuSummary` 展示逐 SKU 实际生效 `title` 与 `title_source`。`PublishValidationSession` 缓存 `store_config`（支持显式上下文）、`watermark_enabled`、`yandex_validated_plan` 与脱敏阶段耗时统计并贯穿单草稿/批量预检及 payload 编译校验；`publish_adapter.py` 移除以 `session is not None` 隐式推断商品归一化并统一 `validate_payload(..., allow_pending_images=..., session=...)` 签名；`request_product_publish` 改用 `persist_draft_precheck_if_current` 短锁 CAS 回写派生预检投影（清除整库 `load_products_index` / `load_draft_list_rows` 重建），与 `AgentRunStorage.before_tool` 同步输出脱敏阶段耗时日志；新增 `product_publish_request_batch` 经单份原生 Deferred 审批覆盖全部显式目标（审批准备与获批执行期分别共用一个 `PublishValidationSession`，由批量 `operation_key` 派生逐目标幂等键并保留逐草稿 Job 与部分入队回执，任一校验失败或漂移整批拒绝；`agent_capability_facade` 递归校验嵌套 `items[].draft_id` 授权范围并聚合 `saved_user_facts`）；`online_product_capabilities._call()` 在 `PublishAdapterError` 前显式保留 `ExternalRequestBlocked` / `ExternalRequestOutcomeUnknown` 原始错误码与白名单 `details`/`recovery`；`yandex_http` 统一 HTTP 200/4xx 脱敏截断与 `results[].errors` 规范化，`publish_yandex.map_yandex_publish_error` 严格分离直接报错 SKU 与无辜同批邻居（`YANDEX_BATCH_REJECTED`），并在 `status=OK` 时保留 `results[].warnings`；`agent_tool_visibility.prepare_chat_tools` 常驻通用查询，在有读取权限时按当前页面明确选择或本轮草稿目标预载单份或批量属性读取入口。显式清空选择时不沿用此前目标。预载不扫描历史、不加载商品内容，其他能力由原生 ToolSearch 按需发现和恢复；`AgentJobService` 经 `ai_chat_facade.build_job_service` 注入 `conversation_factory`，在后台续跑和持久工具领取时实时重建 `ChatConversationService` 以读取最新 AI 配置与工具集（不再复用进程启动时的过期快照）；包装尺寸估算改为两步协议：先在 `run_code` 内分组调用 `draft_package_estimates_propose` 校验完整覆盖与范围并在 `PricingCache.package_proposals` 存为短期提议，再在顶层仅传 `proposal_id` 调 `draft_package_estimates_confirm`（前端 `PackageEstimateReview.vue` 按分组展示并支持展开明细，审批通过后服务端分批逐 SKU 写入，不受 100 项限制）。`ai_context_compaction.py` 作为 `pydantic_ai_harness.compaction` 唯一边界，在 `project_model_request` 投影层依次执行 55% 水位门槛的阶段边界收口（类目/文案/属性/包装/核价/预检，保护活跃阶段依赖的只读属性与 SKU 查询、按切分点单调缓存并无损保留用户原话与失败/禁售/读取异常清单）、65% `ClearToolResults`（按已清理 `tool_call_id` 集合单调锁住，78% 以下保护活跃只读准备工具，杜绝投影锚点回落引发的锯齿乒乓）、78% `SummarizingCompaction`（按原始消息索引单调缓存，异常降级确定性摘要）与 90% 收尾提醒，全层受缓存 ROI 最小净回收守卫（常规水位 `max(1500, window * 6%)`，90% 紧急水位放宽至 1500）约束以避免为少量节省击穿大前缀 KV 缓存，且绝不修改持久化原生历史；同时装配官方 `ReportContextUsage` 经 `vercel_ai_ui_service.py` 映射为瞬态 `data-context-usage` 事件。`ai_context_diagnostics.py` 提供只读上下文构成、时间线与进程内压缩事件投影，经管理员专用 `GET /api/v1/ai-work/conversations/<conversation_id>/context-usage` 供前端 `AiContextDebugDrawer.vue` 查看。`chat_reply_text.py`、`global_agent_chat_service.py` 与前端 `aiThinkingPresentation.ts` 同步拦截并折叠 `<thinking>`、`<analysis>`、`<summary>` 及 `<final><parameter ...></parameter></result>` 泄露标记块。`category_tools` 混合模式下联合统计 `search_categories` 与 `browse_categories` 总调用次数以准确输出 `must_finalize`；`ai_tool_discovery.match_tool_queries` 对连续中文词补充双字子词匹配，并在存在强命中时剔除纯 1 分说明词与低于单查询最高基分 2/3 的低分噪声。

本机 SKU 原图识别由前端 `stores/skuOcr.ts` 调度，按需加载 `ocr/engine.ts` 的单个 PaddleOCR Worker。采集成功、打开商品或草稿、从采集箱成功推送到草稿箱、在草稿列表新增勾选商品时都会触发。推送按成功商品去重，多站点共用一次识别。列表按选中的源商品去重，刷新和取消勾选不重复排队。仅调用后端接口不会启动前端 Worker。

网页与桌面版使用随包的 PP-OCRv6 Tiny，最长检测边 768。页面和 AI 通过 `product.sku_ocr` 查询同一批原文及候选，只有客户端请求传输原图时返回个人空间的本地地址。内部 POST `/api/products/sku-ocr` 只保存经 SKU、原图 ID、内容摘要核对的识别回执。缓存位于个人空间 `data/cache/sku-ocr/识别版本/`，按图像 SHA-256 复用，不推进商品版本。更换模型、参数或 SDK 时同步核对版本。识别中断后下次打开补齐缺项。

缺少本地原图时，前端按每批至多 24 款调用内部 POST `/api/products/sku-ocr/originals`，只传商品和 SKU ID。服务端 `services/sku_originals.py` 由当前绑定解析原始地址，经受管下载和图片校验，在个人空间 `data/images/sku-originals` 按地址缓存 1 小时。原文件、图片池和商品版本保持不变。页面 OCR 与 AI 共用原件，识别回执按实际内容摘要核验。业务查询和商品写锁内只读本地文件，不触发下载。

`services/sku_ocr.py` 按实时商品关联投影结果，`product_model/ocr_candidates.py` 按单位、语义、置信度和冲突筛选候选。单款重量可保留约数，整箱、包装和多件合计不作单件净重。主 Agent 先按商品、SKU 与当前原图核对 OCR，仅针对缺口、冲突或结构问题精读。`dimension_source.kind=ocr` 只接受该 SKU 当前原图摘要对应的候选，不能直接写发货包装或作为其他 SKU 的同组代表。独立资料 `reference` 可补缺，与本款 OCR 或已保存原图标注冲突时需精读裁决。当前任务的单图 `image` 证据可以纠正 OCR。

`product.skus` 与 `product.sku_ocr` 支持按 `params.sku_ids` 补读，返回商品版本 `metadata.updated_at`。先限定当前商品内的有效范围，再读取原图摘要或计算包装状态。OCR 的 `match_text` 只用于跨行、空白和全半角差异的款名核对。数值候选仍来自独立原文行和置信度，疑点可用 `lines` 查原文。商品事实写入时只复核涉及的原图，同组推断仍检查范围外的同组证据。

批量取证使用 `product_image_read(mode="measure")`。仅显式列出的本款绑定原图参与，`runtime_units/sku_image_measurements.py` 按批内 SHA-256 去重，每组最多 4 张独立原图，按编号核对完整性和归属，再将结果按原图号分别返回。同批内容相同的绑定图在备注中标明共用原件，各图的写入凭据仍独立核验。未读到标注和模型未能处理该图分开报告。本地原件的 OCR、批量精读和跨轮回执统一采用实际文件摘要，远程原件仍核对采集摘要。独立标注行允许连续多条带单位的边长，忽略末尾容量，不推断其它边。多规格未绑定详情图不参与批量精读。详情精读的多档本体标注（`SKU_SIZES`）须有共用的至少两个明确方向，逐档唯一对应各款原始申报，才可生成 `SKU_MATCHES`。数值仅来自图示，申报只核对归属。引用该结果时 `sku_image_readings.py` 复核版本、款式及逐字段取值。其他详情图跨规格填入相同值时，`sku_image_readings.py` 核对原文中的完整型号和提交依据，不能换成 `reference` 绕过适用范围。用户另行确认的资料可在答复时单独补充。核对包装时从 `draft_attributes_read` 的 `source_package_dimensions` 读取采集时申报的原始边长和重量，和当前有效值分开。

本体资料按 SKU 和字段保留 `product_dimension_sources`。单图和批量精读的结构化标注由 `runtime_units/sku_image_readings.py` 按对话、商品和图片隔离，只用于核对。列表与联系表不产生单图依据。单规格和纯颜色变体可用当前商品未绑定的详情或尺寸原图。读取时和写入锁内都按完整 SKU 范围核对 `dimension_checks.product_spec_assets`，只接受精读 `SKU_BODY` 逐字段匹配的值，按 `reference` 保留实际图号，不得覆盖冲突的本款数据或用作同组代表。详情图的净重还需 `weight_source` 明确为本体标注或实物称重读数，排除承重、参照物和比较值。`product_model/dimension_checks.py` 在商品锁内校验本款关联、同批和历史代表字段、组内已知冲突，编辑数值时清除失效来源。分组依据为 `package_facts.dimension_group_key`，采集时也检查颜色值中的器型、尺寸和件数。

用户答复后会重建工具，续写本体资料时 `facades/agent_capability_facade.py` 从同一会话的服务端原生历史读取成功的 `product_image_read`，包括 CodeMode 的嵌套回执。Pydantic AI 2.44.0 的[消息历史](https://pydantic.dev/docs/ai/core-concepts/message-history/)和 Harness 0.34.0 的 [CodeMode](https://pydantic.dev/docs/ai/harness/code-mode/) 保留工具结果，商品图片与规格是否仍适用由 ERP 核验。每张原件的内容摘要、商品、SKU 规格和绑定共同生成 `evidence_key`，只复用当前版本仍匹配且本轮未重读的图。历史摘要、用户文字、脚本自报结果及旧版无凭据的回执不可代替原图证据。沿用商品版本校验和写锁，不另建历史、视觉缓存或重试流程。若原生框架支持按业务版本核验回执，可移除本地历史筛选。

单件包装有独立的原图依据。精读的 `SKU_PACKAGE` 保留原始三边和单位，写入时用 `package_image_asset_id` 指向同一商品的本款原图或可共用的规格图。续答按上述原生回执规则核验。ProductStore 在版本校验后整组采用三边，保留毛重和已有同值实测来源，冲突时整批拒绝。原图申报沿用 `supplier` 及运费区间，在依据中保存图号与原标注。采集表的占位值筛查不适用于图上的带单位三边，缺少单位、跨规格或多组冲突时不能自动套用。

SKU 的售卖内容、材质、装箱方式和标称容量是否适用由用户或 AI 逐款核实。读图正文描述实际摆放，结构化数值仍须核对原图。后端不从标题、规格、发货描述或估算理由猜测包材和容量，也不据此放宽校验。商品编辑器、`product_sku_facts_update`、商品查询和草稿读取共享同一组 SKU 字段。

- `product_model/common.py::package_mode` 区分按本体推算、独立估算和手动填写。`packaging_profile` 只决定包材余量，未指定时按普通纸箱估算。独立估算仍按净重和模板推算毛重，手动填写停用模板，组合毛重未覆盖时仍汇总子件。旧 `flat_pack` 读成独立估算加普通纸箱，旧 `manual` 转为手动方式。保存时写入新字段，重采集保留用户设置。
- `product_model/package_facts.py` 分开处理本体尺寸与净重、发货外尺寸与毛重，只刷新规则派生字段，保留实测、供应商申报和已审批的 AI 估算。仅已核实的发货刚性容量 `rigid_capacity_ml` 可用作体积下限。按本体合箱时按实际配比合计子件已确认容量，独立装箱只使用本款明确值。`bundle_model.bundle_package_bounds` 分开返回各轴下限、总体积和可行摆法。单品外箱仅作参考。组合或子件不按本体装箱时，不用组装尺寸限制合箱。
- `dimension_checks.package_warnings` 将疑点送到草稿读取、事实写入回执、试算及审批明细。按旋转后的边长核对本体，保留供应商原始申报并与 AI 区间比较。新写实测毛重不能小于净重，估算下限须大于净重。试算已有值仍需 `allow_overwrite=true`，多字段更正的 `overwrite_reasons` 按字段进入审批快照和估算依据。

采集侧 `attribute_matching.py` 将 `外箱/箱规/整箱` 独立归入 `carton_dimensions` 仅作参考，产品级尺寸仅在单规格或纯颜色变体下分配到 SKU；单规格采集不再把产品尺寸直抄为实测包装。核价（`draft_pricing.py`）对所有非实测包装字段一律按上端点（`high`）保守计算，并对非 Mercado 目标整草稿额外按 `low` 端点独立核价判档（渠道、发布仓一致且两端售价差 ≤ 1% 标为 `locked`，跨档及 Mercado 估算标为 `pending_review` 待核定；不阻断应用与发布，仅在预检发出非阻断 `PACKAGE_ESTIMATE_PENDING` 提示）；`sku_publish_projection.sku_quote_errors` 与 `publish_validation.py` 共用 `pricing_package_dimensions` 避免误报报价过期，发布仍提交建议值。页面内提供 `POST /api/products/sku-package-confirm`（仅页面内部动作，登记于 `ai_capability_coverage.py`）将估算值锁定为实测。`product_model/sku_model.py::package_measurement_warnings` 继续提供量级复核提示；读图、包装缺项与核价错误均不自动展开包装工具组；存量数据读取完全兼容（无估算标记仍视为实测），离线迁移工具见 `scripts/migrate_sku_dimension_semantics.py`。

`draft_package_estimates_preview` 只把本次估算叠加到副本，投影两个端点，按平台各读一次有效本地运费表。由 `services/package_freight_preview.py` 复用 `international_shipping/tables.py` 和 `ogl.py` 的包装筛选和计费规则，比较 Yandex 卢布基础费与 Ozon 各货值区间的人民币基础费。先逐 SKU、市场和货值区间生成 `tier_verdicts`，再限制端点展示样本。缺数据或仅支持在线报价的市场单独标注，包装阶段不启动核价会话。货值、仓库、汇率、佣金和实际可用渠道由正式核价确认。

## 共用业务数据目录

`business_query_composition.py::BUSINESS_QUERIES` 是普通只读查询的单一入口：一份
`BusinessQuery` 定义自动派生 `business_query_routes.py` 的 GET handler、共用数据目录
和主 Agent 查询权限，不再分别登记页面、AI 或覆盖清单。默认普通路径为
`/api/business-queries/{name}`；原公开路径通过 `http_path` 保留。查询声明显式绑定真实
Store/service，发现时不执行 loader；不扫描包或依赖装饰器注册。`services/business_data.py` 统一处理发现、字段投影、过滤、分页
和 12,000 字符预算，保留逐项展开路径。HTTP `/api/business-data/catalog`、`/read`
与 `business_data_catalog` / `business_data_read` 共用同一目录，权限与空间由可信作用域决定。
报单货代配置 `logistics.settings`、`fulfillment.settings` 与设置页共用本地查询；枚举/合作
目录不等于已保存承接规则。公开业务结果不包含内部授权身份指纹，读取不刷新远端。
原运费/仓库/核价与报单查询之外，普通设置及索引/发布只读入口也已迁移；原生 Agent Profile 与 ToolSet 的查询权限均从同一组合根推导。
`business_query_inventory.py` 对每个配置段及 GET 记录查询 owner 或保留边界，见
[覆盖清单](business-query-coverage.md)。`services/config_queries.py` 由原 Store 生成不含凭据
及本机连接的公开业务视图，不刷新远端。
`services/pricing_data.py` 读取已保存和短期预览的原始核价结果，不触发模型或重新核价。
`services/dashboard_analytics.py` 提供 `dashboard.analytics`（`/api/business-queries/dashboard.analytics`），仅从本地 SQLite 聚合三平台订单履约分布、近 7/14/30 天订单与商品产出趋势、在线商品与任务概览，不刷新远端。
Yandex 新核价保留实际筛选与整组选仓依据；历史缺失依据不推测补造。
开发边界、字段展开、预算与验证见[共用业务数据读取](business-data-access.md)。

## 运行时边界

### 个人账号与空间隔离

- `accounts.py` 是交互式管理员初始化入口，先备份现有数据库、配置和素材；原目录绑定初始管理员，业务 ID 不变。账号库为根目录 `accounts.sqlite3`，新用户空间位于 `users/<id>/`。部署见[账号版本切换](server-deployment.md#账号切换记录)。
- `schemas/accounts.py`、`stores/account_store.py`、`services/account_service.py` 分别持有账号形状、SQLite 事实与 Argon2/限流业务。账号路由经 `account_facade.py` 编排，不加入模型工具清单。
- 账号库 v2 迁移保留用户和会话，从现存会话补录最近登录时间。账号中心经 `/api/account/devices` 仅展示本人有效登录的设备类别、时间和当前标记。退出其他设备保留当前登录，管理员强制下线只针对普通用户。两者均按被撤销的登录通知 New API，失败进入重试队列。
- 管理员经 `/api/admin/events` 查询操作记录，时间区间含起点、不含终点。用户管理操作和记录在账号库同一事务写入。万邦余额实际改变、企业共享配置或图片托管保存成功后由门面另记结果。配置只记录操作类别，不保存请求体、凭据或配置值。
- 公开注册发码由 `services/registration_verification.py` 校验 Turnstile 后发送 SMTP 邮件，账号库在建号事务内消费验证码；管理员建号仍走独立的角色校验入口。
- `schemas/newapi.py` 持有交接的共享形状；`services/newapi_bridge.py` 处理固定 New API 服务的自动登录票据、敏感验证与账号联动；`newapi_http.py` 是不记录凭据或票据的账号控制面传输，不使用业务请求历史。普通入口经当前会话与 CSRF 签发 60 秒票据，通过来源绑定的表单 POST 自动建立原生会话；Electron 主进程经本机一次性页面交接。敏感操作仍需重新验证 ERP 密码，已有 New API MFA 不降级。
- 普通退出和已登录时切换账号先核实当前会话的 New API 撤销回执，成功才结束 ERP 登录；失败保留本次登录，由用户重试。未配置 New API 时只执行本地退出。普通退出不入队。改密和启停通知以及升级前遗留的待办仍由账号扫描器重试（默认 30 秒）。个人账号页面只读取本人待同步状态。内部交换、会话核验和运营绑定查询只接受独立服务凭据，不接受浏览器 Cookie；不实例化个人业务上下文。
- `server.py::ERPHTTPServer` 为网页并行请求保留连接接入队列，账号 HTTP 回归复用同一入口。`Handler` → `services/account_request.py` 先检查来源、会话、CSRF 与角色，再由 `account_runtime.py::AccountRuntime` 取得业务上下文。客户端业务 ID、owner 和桌面连接标识不能选择空间。
- `context.py::bind_context` 用 ContextVar 绑定请求及后台执行，线程、线程池和 detached AI 协程延续原空间。默认上下文用于启动与离线入口，不在并发用户间切换。`AccountRuntime` 统一恢复与关闭资源，注册不启动领域 worker。
- 新用户只使用 `assets/account-defaults/` 的公开模板，不读取管理员 `.env` 或个人模型环境密钥。`workspace_files.py` 限制素材和模板路径；文件、AI 流、图片上传均受当前空间约束。
- 新平台回调带 owner 或归属 state，目标空间继续校验 token/state/PKCE；旧回调定位初始管理员。Electron 的 `account-session.cjs` 在主进程管理内存 Cookie，`desktop_connection_service.py` 校验空间和会话，失效时断开，不重放已发送操作。

完整范围和验收见[个人账号实施方案](personal-account-management-plan.md)。

### 配置与授权

`ConfigStore` 统一持有应用、店铺、跨境巴士、订单回调和微信绑定的授权读写入口；
密钥本体集中于主库 `store_auth` / `runtime_secrets`，业务 Store 不保存重复凭据。
1688 企业自用应用、跨境 ERP 服务商应用及跨境巴士企业密钥由管理员在「系统设置 → 企业共享配置」维护，保存至根库
`runtime_secrets / enterprise_applications / active`；尚未保存时可读取后端环境变量或既有根库凭据。
`ConfigStore.crossborderbus_credentials/save_crossborderbus_credentials` 负责企业密钥与用户授权绑定，
首次管理员保存会显式接管当前配置。凭据变化使用新的配置代次，旧 Token、待完成授权及 `app_uid` 失效，换回旧密钥也须重新授权。已有主库密钥保留读取及同值配置升级能力。
普通用户授权接口只接受账号和密码；配置方式及桌面分发边界见
[跨境履约说明](crossborder-fulfillment.md#开发入口)。
微信渠道库只保存主库凭据引用，收发队列、代次和游标仍属于渠道事务。
物流地址与履约规则保留在订单库，以维持订单创建时的事务校验。
旧数据通过 `scripts/migrate_credentials.py` 离线备份迁移；`server.main` 在后台任务启动前
调用 `assert_credentials_migrated`，拒绝未迁移布局。存储清单、迁移与恢复边界见
[配置与授权存储](configuration-storage.md)。

### 企业共享配置与个人费率

- `AccountRuntime.context_for` 将每个空间的 `ConfigStore.shared_config` 和 `AppContext.shared_paths` 绑定到根配置与路径，客户端不能选择共享 owner。汇率 API 配置、禁售名单、企业应用、共享 Gemini Canvas 地址与图片托管（S3）使用此共享来源。个人核价模板、手动汇率、店铺授权与 Mercado 应用配置仍由个人持有。
- GET/POST `/api/admin/settings` 经 `managed_settings_facade`、`schemas/managed_settings.py` 和 `ConfigStore.managed_settings/save_managed_settings` 管理企业应用、汇率 API 与共享 Gemini Canvas 修图项目地址（`gemini_canvas_url`）；请求带配置 revision，冲突拒绝整次更新。POST `/api/admin/settings/exchange-rates/test` 仅限管理员直接探测当前表单填写的汇率 API 地址与超时配置（经 `ExchangeRateService.probe_rates` 执行，不读写缓存或持久化汇率表）。企业密钥只返回是否配置。通用设置和 AI 设置不能改写汇率 API、共享 Canvas 地址或图片托管，普通配置视图不下发汇率地址与图片托管；汇率缓存记录来源，切换 API 不复用旧来源缓存。
- 管理员共享图片托管（S3）由 `ConfigStore.shared_config` 统一持久化于根配置及根库 `runtime_secrets`；`POST /api/image-hosting/{save,default,delete,test}` 校验管理员角色并写入根配置，普通账号的 `save_app_config` 不落盘共享 S3 配置或凭据。普通账号调用 `GET /api/image-hosting` / `settings.image_hosting` 仅返回当前默认目标的脱敏公开状态，不暴露上传端点、桶名、前缀或备选配置。前端入口位于「系统设置 → 企业共享配置」（`SystemSettingsPanel.vue` 挂载 `ImageHostingSettingsPanel.vue`），已移除「授权配置 → 图片托管」旧页签。
- `AppContext.tariffs` 装配 `TariffSettingsService`。共享费率位于根 `data/tariffs`，普通用户覆盖位于其空间 `data/tariffs`，根管理员的个人覆盖位于 `data/personal-tariffs`。按平台选择来源，未自定义者自动跟随；自定义表记录 `customized_from`，管理员版本改变时提示更新，用户显式确认覆盖后恢复跟随，原版本文件保留。
- GET `/api/shipping/tariffs`、POST `/import` 与 `/upgrade` 位于 `pricing_workspace_routes`。仅管理员可写 shared scope，所有用户可写 personal scope。导入复用模块 XLSX 解析和差异比较，限制文件/解压大小，校验表头、单位、明确数值和完整规则，失败保留生效版本。预览后显式发布，写入与升级均核对预期版本，尚未生效日期拒绝发布。
- 核价 `ShippingModule`、Yandex 发布仓运输模式和 `draft_pricing._pricing_environment` 使用同一份有效费率来源；单次核价固定快照，更新后旧预览须重算。发布校验会比较已保存报价的运费版本与当前有效版本，单次 SKU 批次由 `PublishValidationSession` 固定版本读取，历史报价保留展示。当前导入支持 Yandex 官方跨境 3PL 俄/英费率附件（中国大陆 FBS，跳过乌鲁木齐/黑河 FBP，自动计入 2026-12-15 合同固定 FBS 代理费 12.20 RUB 含税，逐渠道校验最大重量、尺寸、电池、液体与 `÷6000` 体积重）与 Ozon OGL，Mercado 按个人店铺授权调用远端试算。
- GET `/api/shipping/tariffs/rules?platform=yandex|ozon&scope=effective|shared` 提供已导入有效规则。读取范围由会话空间及共享 owner 决定，不接收 owner、路径或任意版本；响应只含文件名和公开规则。按计算器口径展示原币固定费／每克费、平台固定代理费（`agency_fee_rub`）、重量、货值、包装（含 `max_dims_cm`）及准入规则（含 `battery_note` / `min_monthly_orders`），轻小件限制从同一政策快照读取。前端 `TariffRulesDrawer.vue` 支持当前表、管理员默认表、搜索和分页。
- 前端入口为系统设置 `settings_section=managed`（仅管理员）和 `settings_section=tariffs`（所有账号）；`TariffUpdateNotice` 在核价页提示个人表可升级。禁售名单所有账号只读，原导入入口单独校验管理员角色。
- 真实双账号权限、共享读取、凭据换回仍失效、导入校验和升级冲突见 `tests/test_managed_settings.py`。

### 1688 授权与接入方式

`ConfigStore` 持有管理员所选方案、企业凭据及个人通道授权。`AlibabaAuthorizationService` 负责官方 OAuth、续期、万邦自助授权和本地公开状态。个人万邦授权要求登录 1688 并经服务端核验买家信息。

商品、采购、支付和物流经 `alibaba_runtime_config` 按当前账号空间解析 1688 方案：管理员（根空间）使用共享设置所选方案，普通用户（个人空间）在任何前台、后台任务和 AI 路径下固定使用万邦，访问企业自用或跨境授权入口返回 403，旧企业凭据保留不删但不再读取。每套方案有单独的授权卡（普通用户仅见万邦卡），状态与授权操作显式指定方案。官方回调按发起时的用户及方案验证。企业自用卡的管理员可通过 `POST /api/alibaba/authorization/self-use-token` 绑定开放平台签发的 Token。企业自用回调返回非正有效期时验证实际凭据后再保存。

万邦卡发起授权后，用户粘贴万邦回跳地址至 `POST /api/alibaba/authorization/onebound/complete`。完成入口只使用当前登录账号的待完成记录，按企业配置核对固定回跳地址与 `state`，兑换一次性授权码后用外层 `access_token` 核对 1688 会员 ID 和登录名。核验成功后将 Token、身份和有效期保存至该用户的 `onebound` 凭据，并为新买家发放一次默认基础额度。等待网络期间允许发起新授权，迟到回执须通过凭据快照校验才能写入。旧 Session 凭据保留原协议。

万邦两层额度与持久化状态由企业共享库 `stores/onebound_quota_store.py`（`shared_paths.data_dir / onebound-quota.sqlite3`，schema v2，含 `grant/earn/spend/adjust` 流水）和 `services/onebound_quota_service.py` 维护：`onebound_api_transport.py` 通过 `RequestContext.before_send` 原子执行平台层（Key 停用/过期/每日上限与 `max(50, max×5%)` 保留额度）与买家层（按企业 Key 指纹 + `member_id` 共用余额）先扣后发，`trade`/`auth` 始终放行并记账，`collect` 余额不足或触达保留线时本地拒绝；响应中的 `api_info` 按白名单更新快照；自采购服务与独立万邦直购服务在免密支付成功或对账确认已付款时按 `floor(实付元) × 2` 幂等入账（不扣回）；管理员在「账号中心 → 用户管理」经 `GET /api/admin/users`（只读查看各用户万邦绑定与余额，不给未登录账号建库）和 `POST /api/admin/users/onebound-quota` 按目标余额写入 `adjust` 差值流水；`shop_bind_list` 对同一买家 10 分钟限频一次；管理员通过 `POST /api/alibaba/onebound/key/restore` 或在 `/api/admin/settings` 更新/提交万邦 Key/Secret 时同步清除 4016/4007/4005 持久停用、已过期的 `key_snapshots.expires` 快照、当日限流冷却与内存熔断；页面与 AI 共用 `BusinessQuery` `alibaba.onebound_quota`，支持按买家分页读取流水，普通用户仅能读取当前授权买家。

独立 1688 万邦直购由 `stores/alibaba_direct_purchase_store.py`（独立库 `data/alibaba-direct-purchases.sqlite3`）、`services/alibaba_direct_purchase_service.py`、`facades/alibaba_direct_purchase_facade.py` 与 `http_route_units/alibaba_direct_purchase_routes.py` 实现，前端入口为左侧独立 Tab `directPurchase`（`AlibabaDirectPurchaseView.vue`，面向所有登录用户）。经 `alibaba_onebound_runtime_config` 固定走万邦企业 Key + 当前已核验买家的万邦授权（经 `onebound_trade_ready` 统一校验，支持自助授权 `access_token` 与历史已核验 `session`），支持多 SKU 复选、1688 地址选取及手动输入/解析地址、预览下单与收银台/免密付款；不导入也不写入 `ProductStore`、订单、履约或 AI 工具目录（覆盖清单标记为 `internal_only`，GET 入口在 `business_query_inventory.py` 登记为个人万邦直购边界）。

`services/alibaba_read_cache.py`（挂载在 `AppContext.alibaba_read_cache`，地址缓存持久化在当前空间 `data/alibaba-read-cache.sqlite3`）按 `account_scope` 隔离并缓存 1688 只读查询：24 小时持久化收货地址缓存（ERP 自采购与 1688 直购共用，`refresh=1` 穿透）、6 小时免密签约 `ready=True` 内存缓存（未签约不缓存，支付远端拒绝即时失效，`refresh=true` 穿透）及 10 分钟商详内存缓存（跨 `source_collect_1688_api`、`sku_procurement_service` 与 `alibaba_direct_purchase_service` 共享）。ERP 自采购与 1688 直购在预览后 60 秒内下单跳过重复二次 `preview_order`（本地校验与超时重验保留）；`alibaba_purchase_sync_service.py` 对 `waitbuyerpay`/`cancel`/`terminated` 及 `once=True` 且无承运商的 `waitsellersend` 跳过物流查询。

`alibaba_provider(config)` 按配置选择企业自用、跨境 ERP 或万邦实现。`AlibabaProvider` 定义商品、采购、支付和物流的业务方法，平台报文在供应商适配内转换，调用方使用 `schemas/alibaba_provider.py` 及既有业务 Schema。采购预览以业务形状保存，已有记录按原字段读取。万邦通过 `1688/custom` 转发 `fastCreateOrder` 和 `preparePay`，使用已保存且核验通过的顶层 `session`，沿用现有采购和支付的占位、回执与对账。买家 Token 统一使用外层 `access_token`，`_o_args` 只包含业务参数。

管理员维护企业 Key、Secret 和业务接入方案。个人万邦授权在授权卡完成。历史目录绑定的核验结果和采购归属随已存凭据读取，核验失败的旧记录提示用户重新授权。

万邦买家身份在自助授权换码后核验。商品、采购、支付和物流请求使用已保存的个人授权，采集每件商品发出一次 `product.search.queryProductDetail` 请求。

`onebound_api_transport.py` 持有固定网关、换码、轮换 Token 同步、读写语义及展开响应适配。采购库 v4 别名表保留旧数据和网络中请求的回执读取能力。有效的买家核验须使用个人 Token，并与换码昵称核对；万邦后台轮换导致只读接口返回 `error_code=2000` (`Request need user authorized`) 时，按已核验 `member_id`（`memo`）从 `/sys/shop_bind_list/` 唯一拉取最新 Token 并再次核验买家身份后更新本地凭据并仅重放一次只读请求（写入不自动重试）。无效 Session 的对照请求曾返回企业默认买家。协议与联调状态见 [1688 授权与接入](alibaba-authorization.md)。

### 桌面与统一业务后端

网页和 Electron 共用 Vue 业务界面与统一后端；前端程序资源跟随代码目录，`ERP_APP_DIR` 仅选择业务数据/配置目录。`front/desktop/main.cjs` 只提供前端代理、
本机执行器生命周期和当前桌面连接；`runtime.cjs` / `connection.cjs` 分别持有进程管道和后端等待通道。
`desktop_runtime/__main__.py` 不导入 `erp_web`、数据库或后台业务服务。
浏览器/CDP、Gemini 登录和 CLI 实现在 `desktop_runtime/`；无副作用契约、站点识别和页面提取在 `erp_shared/`。

`http_route_units/desktop_routes.py` → `facades/desktop_facade.py` →
`services/desktop_connection_service.py` 只做进程内调用关联。普通调用不创建领域 Job；
`front/desktop/connection.cjs` 禁用 keep-alive 连接池以避免半开连接复撞，轮询瞬时故障在租期内退避重试而不误杀在途任务或主动 `/disconnect`，服务端 `DesktopConnections.poll` 按 `poll_generation` 接管同连接重发的新长轮询（旧半开轮询立即空返回且不消费队列，避免返回 400 触发主动断连），`desktop_routes.py` 安静收尾写回阶段 `BrokenPipeError`/`ConnectionResetError`；大体积 `/api/desktop/result` 与 `/api/desktop/asset` 回执幂等重试；后端租期 60 秒，活动回执持续续期，Canvas 尚未发出的新调用允许等待同一登录会话或委派桌面短时重连（最多 8 秒），已发送操作仍不重放、不跨账号/跨会话回落。HTTP 的当前桌面绑定由 Electron 代理注入；
图片批次沿用原 `copy_context`，原生工具审批/Deferred 的 metadata 只补充任务执行需要的连接引用，
现有 Job 和 Agent 生命周期仍由原 owner / Pydantic AI 负责。

当前端可用性由 `services/operation_availability.py` 按实际模型绑定和当前请求的桌面连接计算。
`GET /api/operation-availability` 返回限制原因及需要桌面的模型用例。网页通过
`utils/desktopHandoff.ts`、`desktopHandoffDirective.ts` 在提交有效的本机操作时唤起桌面。模型配置错误在原地展示，桌面已打开但执行器断连时提示恢复连接。草稿和商品的修图确认框可随工作台恢复所选图片和修改要求。
新增本机动作继续经 `call_desktop` 投递。业务工具需要按端筛选时，在应用装配的
`AiToolBinding.unavailable_reason` 声明依赖；原生工具发现和运行时复核共用该判断。
混合工具按参数检查，例如链接采集仅在浏览器模式需要桌面。后台长任务在创建前检查，
按已存在的请求 ID 查询或恢复原结果仍可用。
图片翻译、修图、自动套图、视频制作与浏览器采集（`draft_videos_prepare` / `draft_images_prepare` / `image_translate` / `image_edit` / `collect_1688` / `source_collect` / `collect_batch`）的工具定义按会话权限发现，且通过 `AiToolBinding.direct_only` 排除出 `run_code` 沙箱，强制走顶层直接调用；动态背景指令不提前向模型声明当前无本机执行器，避免模型在网页端跳过图片/采集工具直接拒绝。工具执行时经 `AiToolBinding.desktop_policy` 检查实际模型和设备：
当前请求未携带桌面连接但本账号有唯一在线桌面且属于允许委派的动作（Canvas 图片或 `collect.read`）时直接借用在线桌面静默执行；若网页端无唯一在线桌面，通过 Pydantic AI 原生 `CallDeferred` 将调用落盘为 `waiting_desktop` 并由网页前端 `aiChat` 自动触发 `launchDesktop` 唤起桌面端（`ChatPendingDesktop.vue` 提供重试与取消等待）。桌面端启动连上后经 `POST /api/v1/ai-chat/desktop-resume`（或 `AgentJobService._scan` 检测到唯一在线桌面自动认领）绑定连接并入队执行，正常结果回传 AI；仅当桌面拉起失败、用户取消、等待超时（默认 60 秒）或非网页渠道无在线桌面时，才把失败回执返回 AI（图片工具仍附 `IMAGE_DESKTOP_REQUIRED` 与原调用引用，前端保留「在桌面继续」兜底；兼容历史脚本 `business_write_receipts` 中的嵌套回执）。
`POST /api/image-processing/continue` 在当前账号内从服务端回执恢复原范围与版本，沿用原批次标识防重，
以页面操作回执呈现后续结果。手动页面操作与对话复用 `runtime_units/image_processing.py`，
逐图持久化并按原图 ID 采用，草稿默认仅替换请求中的原图，结果待核对的请求不重发。

网页到桌面的页面交接由 `desktop_routes.py` → `desktop_facade.py` →
`desktop_handoff_service.py` 管理，POST `/api/desktop-handoff/{create,status,resolve,acknowledge,installers}`
全部经过账号与请求体验证。短期请求属于来源账号与网页会话，领取和确认绑定实际桌面连接，
恢复页面、编辑内容、对话输入或待续接的桌面 AI 工具（`state.desktopTools`）。`front/desktop/deep-links.cjs` 验证 `champion-erp://continue`
所属站点与配置一致，主进程处理冷启动、macOS `open-url` 和 Windows `second-instance`，preload 仅让主页面接收编号；`front/desktop/main.cjs` 在转发 `/api/v1/ai-chat/runs`、`/api/v1/ai-chat/desktop-resume`、`/api/image-processing/continue` 等桌面敏感 POST 前先校验/恢复本机连接。
`DesktopHandoffNotice.vue` 在登录后接收，所有页面内容恢复完成后才确认，未确认时显示重试与安装入口。
安装包列表复用 `desktop_version_policy.RELEASES` 下发布清单，文件由现有 Nginx 发行目录提供。

每条聊天输入的设备引用保存在服务端收件箱。主 Agent 在模型请求边界应用新输入，
通过原生消息的输入 ID 恢复来源；同批混合来源不授予本机能力。审批和领域 Job 只用原调用
的 Deferred metadata，审批窗口、后台扫描和微信连接的启动端都不能换设备。

网页与 AI 工具的同账号代执行：`image_facade` 对草稿图片处理、套图生成及商品图片翻译/修改入口、以及 `ai_tool_bridge` 对声明 `desktop_policy(delegatable=True)` 的 AI 图片/采集工具
套用 `delegate_desktop_connection`。请求未携带桌面连接、且本账号只有一台会话有效的在线桌面时，
借用该连接在后台执行；`DesktopConnections.call` 在委派范围内只放行 `canvas.check` / `canvas.edit` / 只读 `canvas.accounts` / `collect.read`，
授权写入、CLI 与本机配置仍须桌面本机发起。页面可用性在 `delegated_use_cases` 中声明（仅 Canvas 的 `image.translate`），
前端 `modelRequiresDesktop` 据此直接提交；没有或多台在线桌面时走桌面交接（AI 工具经 `waiting_desktop` 自动唤起桌面等待，失败才返回 AI）。审批恢复与
`/api/image-processing/continue` 不使用代执行。回归见 `tests/test_desktop_runtime_boundary.py` 与 `tests/test_chat_image_processing.py`。

Gemini Canvas 作为内置固定不可删模型（`gemini_canvas_browser`，`canvas_managed=True`，自动匹配跳过，需显式绑定到 `image.translate`）展示于「授权配置 → AI 模型」左侧列表；支持在设置卡中直接选择图片模型（默认且当前实测可用 `gemini-3.1-flash-image-preview`，并支持自定义模型名）与思考深度（`thinking_level`：留空默认启用推荐的 `high` 视觉自检，或显式选 `high` / `minimal`），由 `erp_shared/browser_ai.py` 声明能力目录并经 `ai_model_config.public_ai_config` 下发，`LocalConfig.model()` 作为业务字段保留且不影响 `local_config_fingerprint`；桌面端执行 `canvas.edit` 时默认传 `responseModalities=["IMAGE"]` 与 `maxOutputTokens=32768`，按需写入 `imageConfig.aspectRatio` 与 `thinkingConfig.thinkingLevel`，偶发 `MAX_TOKENS` / `STOP` 无图时原地静默兜底重试 1 次，失败态仍经 `DesktopReply.trace` 透传并落盘到批次失败项。其修图项目地址（`canvas_url`）由管理员在「系统设置 → 企业共享配置」（`/api/admin/settings`）统一维护并经根库 `ConfigStore.gemini_canvas_url()` 下发，桌面端 `LocalConfig.model()` 经 `erp_shared.browser_ai.normalize_canvas_url` 白名单校验后生效（不破坏用户本机代理的 `local_config_fingerprint`）。Electron `embedded-browser.cjs` 按 ERP 账号哈希持久化多 Google 账号分区与元数据（兼容承接旧 `canvas` 分区，写回加锁重读防并发覆盖，配置文件损坏/不可读时拒绝覆盖原文件，支持原子 `only_if_exists`、邮箱去重延迟清理在用旧分区与空闲保活 5 分钟），桌面端提供 `canvas.accounts` / `canvas.account.login` / `canvas.account.logout` / `canvas.account.toggle` 与后端 `/api/ai-config/canvas/account-{login,logout,toggle}`；登录态校验提取 Google 邮箱与名称，取消登录先核对 Python 侧在途/抢占/独占槽位与 Electron 侧任务未占用再彻底清空对应分区存储；多启用账号默认回落 `canvas` 会话，单账号上限 2 路、总护栏 8 路并经 `AdaptiveAccountPool` 做阶梯退避与 AIMD 缩放；多账号首轮预检并行且不弹窗，准备失败的账号在剩余时间内按顺序各重开一次隐藏页面。只在没有可用账号且确需验证时允许一次交互。停用、受限及限流中的账号不纳入恢复。账号登录与修图通道分别展示，登录待验证的账号在后续预检中可重新核验。`preview_cached` 由 Electron 依据空闲预览页实时派生，不写入账号档案。详见 [Gemini Canvas 修图](gemini-canvas-image-edit.md)。`owner_hash` 变化时自动清空常驻执行器内上一个 ERP 账号的限流与热页缓存；Canvas 请求过滤 `thought` 中间图并在单图模式收敛至最后一张有效终图，同时提取轻量执行追踪（`actual_model_version`、`thought_summary`、`thought_image_count`、`has_thought_signature`、`usage`、`attempts`/`retried_reasons`），兼容中英文共享应用确认弹窗、HTTP 401 非 JSON 自动重登与 `AbortSignal.timeout`。网页端只读展示在线桌面账号摘要，任何配置/账号操作均经 `launchDesktop` 唤起桌面端。

`source_collect_workflows.collect_browser_url` 调用本机 `collect.read`，后端才读目标商品、
规范化、登记图片并经 `ProductStore` 保存。采集页面按已保存 URL 的方式执行。浏览器采集由桌面打开商品页，1688 API 采集由后端解析商品编号并使用当前账号授权。独立接口 `/api/collect-1688` 仍支持显式提交 URL 与模式。
`/api/collect-snapshot`（经 `collect_routes.py` → `collect_facade.collect_snapshot_payload` → `source_collect_workflows.collect_extension_snapshot`，契约见 `schemas/collection.py::ExtensionSnapshotInput`，在 `ai_capability_coverage.py` 标记为 `internal_only`）仅接收浏览器插件（`extensions/ozon-selector/`，Ozon 页仅提供 `chrome.storage.local` 本地收藏与 1688 图搜/标题搜，不再允许 Ozon 商品直接入采集箱）在 1688 页面经用户手动点击抓取的 1688 商品页 HTML 快照（含可选独立 `detail_html`）；后端直接复用 `source_site("1688").diagnose`（未登录/滑块/安全验证返回 409 `verification_required` 且不污染库）、`parse_source_snapshot("1688", ...)`（`parse_1688_product`）与 `normalize_collect_source_images(..., mode="extension")` 下载远程图片入池（`image_service.download_remote_image` 对 `1688.com`/`alicdn.com` 等域名附带 `Referer: https://detail.1688.com/`），并按规范化 `https://detail.1688.com/offer/{offer_id}.html` 与 Offer ID 去重写入 `ProductStore`（不走 API 采集、不推入待采集链接队列；已从 `erp_shared/source_sites.py` 移除不再使用的 `ozon` 采集源）；`http_request.py::validate_request_metadata` 对本机回环（或显式加入 `ERP_ALLOWED_ORIGINS` 的部署）放行严格匹配 32 位 ID 的 `chrome-extension://` 来源，仍强制经过会话 Cookie 与 `X-CSRF-Token` 校验。桌面端 `front/desktop/extension-bridge.cjs`（正式版监听 `127.0.0.1:18923`、开发版监听 `127.0.0.1:18924`，与 `frontendServer` 隔离，请求体上限 24MB、上游超时 120s）提供本机免登录桥接：强制校验 `chrome-extension://<32位ID>`，首次连接经桌面系统确认框颁发绑定该扩展 ID 的随机密钥（`userData/extension-bridge-clients.json` 仅存 SHA-256），仅开放 `/bridge/{health,pair,context,collect-snapshot,open-library}` 极窄白名单（`context` 返回 1688 `offerIds`/`alibabaCount` 查重，`collect-snapshot` 仅放行 1688 HTML 快照），由主进程 `AccountSession` 代为转发至业务后端且不泄露 Cookie/CSRF；回归见 `front/desktop/extension-bridge.test.cjs` 与 `tests/test_extension_collect_snapshot.py`。
`/api/collect-verification` 检查原页面验证，`/api/collect-resume` 在验证完成后沿用原桌面连接读取该商品页。
采集素材逐张交接，`desktop_asset_service` 复用图片服务生成后端引用。
个人 API 模型由 `api_location` 选择连接位置，旧配置缺省为服务器，系统托管模型固定在服务器。桌面连接独立于 Browser/CLI 和 Canvas 的委派规则。
`desktop_model_config_service.validate_api_binding` 要求新增或变更连接的请求来自目标设备。网页使用已有引用时，`DesktopConnections.api_connection` 在本账号有效会话中匹配设备凭据摘要，离线或匹配不唯一时拒绝请求。
`front/desktop/local-api.cjs` 按站点和账号管理设备身份，经 `configureApi` 接收本机密钥。目录和能力测试临时使用内存，保存时用系统加密存储。ERP 只保存模型参数、地址和设备与连接引用，不接收本机 API 密钥。

Agent、直接请求、能力探测和模型目录共用 `ai_provider_catalog.create_pydantic_provider`。Pydantic AI 的[原生 Provider](https://pydantic.dev/docs/ai/api/pydantic-ai/providers/) 支持注入 `http_client`，没有项目的设备绑定和分段传输能力。
仅本机 API 使用 `desktop_api_transport.py`，经 `api.request` 投递原生 SDK 请求，Electron 核对地址、路径和方法后注入认证，按序回传响应分段。取消、超时、失联均不换设备或改走服务器。若原生支持同等设备约束与流传输，可移除此适配。Anthropic SDK 版本约束见 `requirements.txt` 与[上游兼容问题](https://github.com/pydantic/pydantic-ai/issues/10923)。
回归见 `tests/test_desktop_api.py` 和 `front/desktop/local-api.test.cjs`。

Browser/CLI Provider 与后端 Canvas 适配器按现有桌面绑定规则执行。
`desktop_model_config_service` 维护业务连接引用和指纹，具体命令、资料、代理由本机配置 owner 管理。新桌面缺少连接记录时，设置读取和执行器仅在指纹完全一致时采用随版本发布的 Canvas 公开预置；
配置写入只通过来源受限的 preload IPC，后端调用通道不能修改本机命令。

`scripts/build_desktop_runtime.py` 和 `scripts/desktop_runtime.spec` 构建本机执行器。
`requirements-desktop-build.txt` 引用运行依赖 `requirements-desktop.txt` 并指定打包工具。
桌面构建和服务器部署共用 `scripts/install_release_dependencies.py` 安装各自的 Python 依赖并复用本机 wheel 缓存。
统一发布等待由 `scripts/release.py` → `deploy/release_server.py` 协调，服务端入口为
`erp_web/release_guard.py`。新增能启动业务工作的入口须在领取前检查准入；已接工作的异步分支须在提交到线程或队列前登记，
直到真实工作返回。排队和线程交接期间同样受保护。可恢复的外部确认由原领域服务处理，平台待确认状态本身不占用发布等待。
运行细节与首次接入步骤见[统一编译与发布](server-deployment.md#统一编译与发布)。
整次发布的公网及桌面验收通过后，`deploy/cleanup_releases.py` 持有服务器/桌面发布锁，
校验当前版本与清单后清理旧程序、旧桌面包及 staging 上传副本；发布失败前不清理回退程序。
当前版、待续发版本、发布记录、业务数据和手工备份保留，清理失败沿用既有发布续发入口重试。

统一发布默认分发可选桌面更新，构建用 Mac 同样通过客户端升级。`--server-only` 跳过桌面打包和分发；本地需忽略工作区未提交修改仅按 `HEAD` 构建时可加 `--allow-dirty`，CI 环境可通过 `--known-hosts` 指定独立主机公钥文件。`.github/workflows/release.yml` 复用同一 `scripts/release.py` 入口按 `server-only`（`ubuntu-latest`）与 `full`（`macos-15` 导入固定自签 `.p12` 证书）分流发布。
桌面版本发布由 `scripts/release.py` 和 `deploy/publish_desktop.py` 写入同一套平台/架构清单，Nginx 独立提供安装包。
`front/desktop/updates.cjs` 负责检查、断点续传下载、后台静默预下载、校验及过期缓存清理。下载使用固定 `.part` 与 `.part.json` 配合 HTTP `Range`/`If-Range` 与无数据空闲超时自动续传（仅校验失败或清单变更时清理，中断保留断点）；同一路径下载任务单飞复用，关闭常规进度窗仅隐藏并转入后台继续下载（强制启动更新除外），完成后自动弹出安装提示。登录在线期间，服务端 `desktop_connection_service.DesktopConnections.poll` 复用 `services/desktop_version_policy.available_update`（按 `latest.json` stat 缓存）在长轮询响应附带 `desktop_update` 通知客户端，客户端 `connection.cjs` 触发 `updates.notifyAvailable`（及 30 分钟 `watch()` 兜底）经随机延迟静默下载目标包并在校验落盘后弹窗提示安装（不阻塞窗口关闭退出）。符合条件的 Mac 可在业务运行中自动预下载或手动下载 ZIP 后直接「立即安装并重启」（先经原生更新器完成验签与暂存并展示状态窗，成功后再经 `main.cjs` 优雅停机释放 `desktopConnection`/`runtime`/`embeddedBrowser`，再调用 `quitAndInstall`；存在在途本机任务时提前提醒确认，验签失败不中断当前会话），也可选择「稍后」在菜单或下次启动时复用缓存一键安装；
`update-signature.cjs` 共用固定自签身份并核验原生更新资格，
`native-update-feed.cjs` 只向原生更新器提供已校验的本机 ZIP，退出替换和重启由 Electron / Squirrel 负责。
自签和 Developer ID 均分发 DMG 与 ZIP；原生隔离验收入口为 `scripts/test_desktop_auto_update.py`。
`services/desktop_version_policy.py` 在已上报版本的桌面新提交上执行最低版本规则，并向在线长轮询提供当前可用版本通知。
桌面回执和网页继续使用原入口。发布与撤回见[桌面更新发布服务](server-deployment.md#桌面更新发布服务)。

部署、配置、迁移门禁和隔离验收见 [桌面与统一后端](desktop-packaging.md)；当前服务器、访问通道及备份位置见 [服务器部署记录](server-deployment.md)。

### 微信 ClawBot 对话窗口

`services/chat_conversation_service.py` 是网页和微信共用的输入接收、归属、取消和原生运行投递入口；
`vercel_ai_ui_service.py` 只保留网页协议适配，领域 Job 恢复不再依赖 Vercel 编码。
`services/wechat_channel_service.py` 通过固定版本 `wechatbot-sdk` 转发文字，不提供业务工具或独立 Agent。
`stores/wechat_channel_store.py` 用独立库保存渠道收件、游标与回复投递，原生消息仍是唯一对话历史。
`AgentRunStorage` 复用原生 `before_node_run`，在工具节点前保存已完整生成的中途正文，
`finish` 将最终回答标记随历史同次保存；原生消息仍是唯一事实源，不观察逐字片段。
历史提交和运行结束后的进程内通知唤醒渠道，按设置生成文字投影，失败只重试投递。
五类转发选择由 `schemas/wechat_channel.py` 定义，保存于 `app_config.system_settings.wechat_forward_types`；
关闭某类停发该类排队内容，不影响输入、工具执行、审批或 `/new`，重新勾选不补发。
绑定接口位于 `http_route_units/wechat_routes.py`，只供受信设置界面使用，不作为 AI Capability。
扫码确认后自动创建空普通会话，可信归属保存在渠道库；不要求选择旧会话，也不伪造消息或运行。
微信独立 `/new` 直接新建并切换绑定，保留接收游标和后续收件，旧历史及已提交任务继续由原 owner 管理。
范围、SDK 适配缺口、恢复语义和验收见 [微信对话窗口](wechat-channel.md)。

- `erp_web/runtime.py` 与原 `runtime_units` 兼容转发模块已经删除，不得重建聚合入口。
- 直接 import 具体 facade、service、store 或 schema owner。
- 新 HTTP 行为从 `erp_web/http_route_units/` 的显式 handler map 进入；路由把编排交给
  `erp_web/facades/` 或职责单一的 service。
- `erp_web/runtime_units/json_store.py`：运行时 JSON 文件原子读写的依赖轻量 owner；
  配置、发布产物和其他领域模块不得再从类目 Store 借用通用文件写入能力。

## 统一外部请求管理

自动查询、延迟确认、失败重试及仅本地轮询的逐项审核清单见 [外部 API 查询审核](external-api-query-audit.md)。

- `schemas/external_requests.py` 定义 RequestContext（含授权测试穿透 `bypass_auth_block` 与 AI 单轮请求上限 `max_operation_requests`）、阻断与写入未知契约；
  `ExternalRequestNotSent` 表示传输层确认尚未发送 HTTP 请求，记为 `not_sent` 且退回预算、不触发写入未知。平台错误由 `schemas/platform_errors.py` 持有。
- `services/external_request_context.py` 关联 HTTP、领域 Job、AI Tool（默认单轮上限 40 次真实外发）的来源与取消/时间边界，仅读本地账号绑定。
- `erp_shared/adaptive_concurrency.py` 提供无副作用纯内存 AIMD 缩放、阶梯退避与半开单探针恢复核，由后端 `services/external_request_limiter.py` 与桌面端 `desktop_runtime/gemini_canvas_runtime.py` 共用。
- `erp_shared/image_trace.py` 提供跨生图通道（Gemini Canvas、OpenAI/Pydantic API 及未来网页绘图 Provider）共用的轻量执行追踪契约（`normalize_image_trace`、`enrich_image_trace`）与单原图像素差异度计算（`compute_image_diff_mad` / `suspected_unchanged`），在 `image_translate_service` 统一落盘到 `media_assets.raw.image_edit.trace` / `raw.image_translate.trace`。
- 开发态单图干跑探针：`POST /api/dev/image-probe`（`http_route_units/dev_routes.py` → `services/dev_image_probe_service.py`）仅在 `scripts/dev.sh` 显式注入 ≥32 字节随机 `ERP_DEV_DEBUG_TOKEN`（写 `data/logs/dev-debug.token`、`0600`、退出清理）且本机回环非浏览器无反代头请求携带匹配 `X-Dev-Debug-Token` 时放行，生产/默认环境返回 `404`；支持内存态覆盖 `model`/`thinking_level`/`aspect_ratio`/`max_output_tokens`/`response_modalities`/`reframe_to_square` 委托在线桌面端试跑，不写商品素材池也不改 `app_config`，成功与无图失败态均返回完整 `trace`。
- `services/external_request_limiter.py` 是进程内纯内存并发闸门、令牌桶、共享背压退避（429/420 按轮次 2s→5s→15s→60s，并发在途不重复升级）、5xx 内存短熔断与鉴权/账号熔断；Ozon 默认 3 并发 / 15 RPS，Yandex 默认按 `quota_key` 4 并发，Mercado 默认 4 并发。平台常量是上限：账号/并发配额级 429 按 AIMD 把有效并发与 RPS 减半（下限 1/4，同批在途只减一次），之后每 10 秒有成功加回 1/8；配额余量偏低时按 `QuotaPace` 均匀放行到重置时间。零 SQLite 轮询写锁。
- `services/external_request_manager.py` 是 urllib API 外发唯一入口；普通 JSON、表单、图片上传与采集请求均接入。
  外部 Chrome 的版本检查、标签页查询/创建及外部标签验证轮询统一经 `desktop_runtime/browser_debug_http.py`；
  只访问固定回环地址的 CDP 接口，禁用代理与重定向，保留任务取消、期限及响应大小限制。
  这些本地控制请求不读写外部请求审计或限流；远端网页和图片下载仍经外部请求管理器。
  AI 推理经 `ai_provider_catalog.py` 使用原生 Provider/SDK 客户端，不接入业务请求排队、限流、熔断或写入未知阻断。
  SDK 使用原生有限重试，模型超时、Agent 总任务期限与取消仍有效；AI 调用的业务工具仍经过业务请求管理器。
  AI HTTP 402 按 `*_PAYMENT_REQUIRED` 记录余额或计费问题，不自动重试。
  Pydantic AI 仍独占模型/Agent 生命周期，不新增模型请求旁路。
- `services/platform_request_policy.py` 优先按 HTTP 状态码与平台结构化业务 `code` 纯解析拒绝、限流与响应配额头（Ozon `Ratelimit-Remaining`、Yandex `X-RateLimit-Resource-Remaining/Until`；余量低于上限 20%、无上限头时低于 10 次时由 `response_quota_pace` 产出均匀节奏），不通用推断任意 JSON 的 `success` / `status`。
  1688 物流查询 HTTP 200 的 `500_2` 为正常空物流；万邦 HTTP 200 的 `error_code`（4013/4008/4016/4007/4005/4006/4012/4009/4003/2000）按平台契约分类，`sys/shop_bind_list` 的 2000 视为空结果；请求级业务拒绝仅在内存中保护同操作原参数，不累计接口故障熔断。
  Ozon 403 `code 7` 默认仅单接口短防重撞，不锁整店；命中 `/v1/seller/info`、明确停用文案、同凭据曾成功的只读接口突报 403 或 10 分钟内无成功且 ≥3 不同接口 403 时，升级为整号熔断并持久化到店铺 `auth_status`。401/账号受限统一在「授权配置 → 测试连接」验证通过后自动恢复。
- `stores/external_request_store.py` 用独立 `external-requests.sqlite3`（schema v3，单表 `external_attempts`）做纯观测审计、24 小时写入 `outcome_unknown` 跨重启防重放与同凭据只读历史核验；v1/v2 旧库自动无损迁入 v3，并将旧账号封禁承接到店铺 `auth_status`。
- 默认不自动重试；显式只读预算最多 3 次，写入未知禁止重放。平台适配器解释业务，管理器不推进领域任务。
- `scripts/external_requests.py` 提供只读 `query` 统计；已退役独立「中断与恢复」控制台、观察头及 v16 主库一次性迁出脚本。
  具体边界见 [外部请求管理与限流边界](external-request-management.md)。

## 草稿操作后的继续保存

- `copy_facade.generate_copy_payload` 通过 `current_draft_id` 绑定用户选中的独立草稿。`copy_generation.save_copy_result` 将该操作上下文交给 `ProductStore.save_draft_copy_result`；Store 必须在商品归一化前取出草稿 ID，不能丢失后改为同平台最新草稿。文案仅合入指定草稿的最新内容，已删除的目标不得被重建。
- `/api/category-precheck` 会持久化目标的预检结论，因此响应包含保存后的 `draft`、`productContext` 和索引。前端 `runCategoryPrecheck` 与类目动作同步这份草稿及其 `updatedAt`，后续保存沿用新版本；预检记录只保留检查结论，不嵌套整个保存响应。
- `/api/save-draft` 继续拒绝真正过期的版本；不得通过省略 `updated_at` 或自动强制重试绕过并发修改保护。`tests/test_draft_save_after_actions.py` 验证同商品同平台双草稿的文案隔离、预检后继续保存以及旧版本仍被拒绝。
- 草稿箱支持通过 `POST /api/drafts/export`（返回 `application/zip`）与 `POST /api/drafts/import`（接收 `application/zip` 二进制流，`product_routes.py` → `product_facade.py` → `services/draft_transfer_service.py`）将勾选草稿打包导出与跨账号导入。ZIP 包内含 `manifest.json`（`format="champion-erp.drafts"`、`version=2`、`product_schema_version`）与 `assets/` 原始图片及视频文件：按宿主商品归并并仅打包草稿与 SKU 实际引用到的本地图片（含溯源原图闭环），剥离采集日志、平台发布运行态、图片平台上传与 S3 托管交付态以及全部 UPC/条码字段，完整保留文案、类目、属性、核价、运费、物流方案与 SKU 编码；导入先完成 ZIP 路径安全、版本、结构与图片内容全量预校验，有视频时另经同账号桌面执行器校验原文件并生成封面，再落盘至目标账号 `data/images/<new_product_id>/` 并以新 `product_id`/`draft_id` 与固定 `in_library=False` 入库（不污染采集箱）。发布预检（`publish_validation.py` / `publish_validation_session.py`）补充校验 Yandex 草稿指定 `shipping_selection` 在当前账号有效方案中的归属（`YANDEX_SHIPPING_SELECTION_INVALID`）以及三平台卖家 SKU 与当前账号其他草稿或本地在线商品快照的重复提醒（`LOCAL_SKU_CONFLICT`）。回归见 `tests/test_draft_transfer.py`。

## 商品采集

- 1688 图片由 `source_collect_parsers.py` 优先读取 `gallery.fields.mainImage`，再通过 `html_extract_service.fetch_1688_detail_html` 读取独立 `description.fields.detailUrl` 的详情内容；SKU 图仅由规格关联入池。`collect_helpers.normalize_collect_source_images` 统一下载全部公共图和规格图，以原 URL 保留稳定资产身份，不再截断前五张，也不重复保存本地路径和远程 URL。详情读取失败显式报告采集失败，不能以已有 SKU 图片假报完整采集。

- 采集箱详情通过 `/api/load-product` 按商品 ID 或已有 `sqlite://products/…` 引用精确读取；所选商品已不存在时返回 404。编辑入口传 `editor_only`，只返回所选商品和图片池。
- 采集箱支持通过 `POST /api/products/export` 与 `POST /api/products/import`（`product_routes.py` → `product_facade.py` → `services/product_transfer_service.py`）将勾选商品导出为 ZIP 文件及重新导入。导出剥离草稿与平台上传身份，写入 `format`/`version`/`product_schema_version` 及溯源用 `app_version`，并将当前账号空间内的本地图片内嵌为 `assets`；导入前先全量预校验外层格式与版本、商品 `schema_version`、退役字段及内嵌图片引用完整性（不以 `app_version` 拦截），全部通过后再还原图片至目标账号 `data/images` 并入库，遇到已有商品 ID 自动分配新 ID，不覆盖原商品。
- 采集箱推到草稿统一从 `/api/claim-products` → `collect_facade.claim_products_payload` → `collect_helpers.claim_products_to_platforms`，请求必须显式携带 `product_ids` 与 `targets`（平台、销售市场、注册语言）。每个商品按语言创建一份独立草稿，市场只包含该语言下勾选的项目；美客多销售市场按授权物流操作归入 CBT 的 `sites_to_sell`。响应的 `claimed_count` 统计成功商品数，`draft_count` 统计实际创建草稿数。
- 采集箱商品行内仅保留「编辑」与「删除」；「推到草稿」「重采」「复制」「批量删除」统一置于顶部按勾选条目生效。顶部推到草稿经 `claimProductsToDrafts` 提交明确勾选商品 ID 与顶部市场选择，不使用当前平台或整库兜底。AI 认领与市场准备任务仍使用其显式平台参数，复用同一个商品复制、草稿持久化循环。

- `source_sites.py` 的采集质量门槛与核价/发布条件分开：1688 有标题和图片且未被验证拦截即可入库。缺失包装长宽高、重量通过 `collect_helpers.py` 的 `missing_fields` / `next_action` 提示在 SKU 页补齐，不触发采集失败；有规格时逐 SKU 判断包装完整性，不用首项资料代表整组。
- 采集入口与采集箱已融合为统一「采集箱」（`LibraryPanel.vue`、`UncollectedLinksTable.vue`、`CollectLinkDetailDialog.vue`）；旧路径 `/collect` 与 `/?tab=collect` 重定向至 `/?tab=library&library_tab=uncollected`。页头单行保留快速输入框（回车加入、多行粘贴进批量弹窗）、采集方式切换（`浏览器` / `1688 API`，万邦额度放入 `1688 API` 悬停提示并在余额为 0 或 Key 异常时显示红点）与「批量」按钮，右侧操作按当前页签自适应。浏览器和 1688 API 链接共用个人空间 `stores/collection_links.py` 的 SQLite 清单；1688 商品以 Offer ID 去重，保留首条链接的原始查询参数与模式；其他链接按规范化 URL 去重。当已有 `success` 记录对应的商品已不在采集箱在库范围（含已彻底删除或保留草稿但 `in_library=0` 移出采集箱）时，再次添加同链接会将其重新激活为 `pending`，生成独立新 `product_id` 而不碰撞已移出采集箱的旧草稿主档。商品原文、SKU 与图片继续归 ProductStore。
- 添加链接时，浏览器和 API 模式共用 `collection_link_resolution.py` 从 1688 分享文案提取链接，并通过固定 `qr.1688.com` 短链地址解析商品编号。写入清单前转换短链，按标准商品 URL 保存和去重，同时保留所选采集方式。执行时由既有采集入口读取已保存地址。
- 主 Agent 的 `collection_links_add` 与页面的快速/批量添加共用 `add_collection_links`，只写当前空间的待采集清单，返回规范化链接、新增和重复数量。浏览器模式是默认值，保存链接不需要桌面连接。`source_collect` 和 `collect_batch` 仍用于用户要求实际采集商品的情况。
- `collection.links` 与 `collection.history` 为页面与 AI 共用只读查询。「未采集」页签只展示未入箱的链接（`pending` / `running` / `waiting_verification` / `failed` / `unconfirmed`），单条诊断、错误、截图、HTML 快照与执行日志通过 `CollectLinkDetailDialog.vue` 轻弹窗呈现；采集成功后自动移出「未采集」并刷新商品列表进入「未推草稿」与「全部商品」，已入箱商品通过勾选后顶部「重采」复用同一链接通道并携带 `recollect=true`。前端进入页面、恢复焦点和页面可见期间刷新清单；旧浏览器队列按账号导入，成功后清除旧缓存。编辑、移除、切换采集方式和启动均携带链接版本；删除记录不删除采集箱商品。换商品时清除原链接的结果和日志；只修改同一 1688 商品的跟踪参数或仅更换采集方式（`/api/collection-links/manage` 的 `edit` / 原子批量 `set_mode`，支持在列表行内、诊断弹窗及勾选批量切换）时保留已有非验证态记录，待验证链接切方式时重置为 `pending` 并清除旧验证会话。
- `CollectionLinks` 单独保存记录的添加时间，编辑和采集时保留。旧记录用仍保留的首条添加或导入日志补齐，缺少该日志时返回空值。
- `erp_shared/collection.py` 统一解析 1688 商品编号。API、浏览器和插件在网络处理后通过 `collect_helpers.save_collection_result` 与 `ProductStore.collection_mutation` 锁内重读再合并。仅匹配采集箱内的商品，已有多条时优先最近成功的记录，不自动合并历史商品，新采集也不隐式碰撞已移出采集箱（`in_library=0`）的旧草稿主档 `product_id`。合并时读取草稿的图片引用，不回写未认领的草稿；来源变更仍按业务规则使相关结果失效。
- `collection.links` 将已有在库成功商品的历史失败链接展示为成功，执行历史和版本不变。客户端批量执行前刷新，服务端按当前商品再次核对，跳过已成功商品；已入箱商品勾选后顶部「重采」传 `recollect=true`。
- `/api/collection-links/manage` 管理链接，`/run` 只执行指定版本的单条链接。桌面交接传递本次选择的 ID、版本和显式重采标记。网页可直接执行 API 采集。后台先持久化本条结果，再返回完成回执。前端短时断线只查询原回执。后台异常中断的执行保留为待确认，不参与失败项批量重试。
- `/api/collection-links/verify` 按链接版本检查服务端保存的原验证标签。正常完成后继续原页，关闭原标签则记录失败。取消等待或关闭页面保留验证状态和后续未开始链接；后续条目仍由打开的客户端逐条派发。
- 浏览器标签页选择与独立保存 HTML/截图的操作已移除；URL 采集仅使用指定商品页，验证码页不会作为部分商品写入。
- 上述等待是 ERP 浏览器采集的领域交互，不创建 Agent run、审批或消息协议，不涉及 Pydantic AI 生命周期。
- `front/desktop/embedded-browser.cjs` 持有 1688 和 Gemini Canvas 的内置网页。桌面执行器经私有进程管道操作当前 ERP 账号的页面。站点存储按后端、账号、服务和会话名称持久化，退出 ERP 后同一账号可以继续使用有效登录。
- `desktop_runtime/embedded_collection.py` 将 1688 首次读取、验证轮询和恢复绑定到同一商品及页面。只有商品页包含当前买家 ID 且通过验证检查才继续；等待期间只返回页面标识和原因。内置 1688 商品页确认需要登录后，桌面端尝试一次点击可见的官网登录入口；随后在同一网页中局部显示登录或人机验证面板。桌面验证窗口位于 `front/desktop/verification/`。其他采集站点沿用外部浏览器。

## 草稿描述

- 商品采集和主档只保存标题、属性、SKU、图片等事实资料，不采集或维护描述与独立卖点；采集诊断不再统计描述。新建草稿的描述为空，不从来源继承，也不拼接模板描述。
- `services/copy_service.py` 根据标题、商品/来源属性和 SKU 规格生成平台草稿 `description`，允许在草稿中人工编辑；发布与生图读取草稿文案。缺少事实依据的优势、用途、认证等不得编造。
- `stores/product_description_migration.py` 在数据库读取边界移除历史商品/来源描述及卖点，保留各草稿的描述，历史草稿卖点并入各自描述。保存后仅写入当前契约；不改变 SQLite schema，也不改写发布历史。
- 文案生成继续使用 Pydantic AI 原生 `PromptedOutput` 和输出校验，没有新增 Agent 基础设施。

## SQLite 数据库版本边界

- `erp_web/db.py` 是当前结构与版本门禁的唯一 owner，当前 `SCHEMA_VERSION=18`。仅真正空库自动建表，已有库须完整匹配 v18。运行时不补列、不删表、不升级。
- `scripts/migrate_research_v18.py --app-dir <业务根目录>` 离线检查根库和 `users/*/erp.sqlite3`。对已知 v15、v16、v17 结构先做 SQLite 一致性备份，再补齐必要的列表派生列及在线商品结构，删除调研候选表、任务表及所属索引，校验 v18 签名。已无调研对象的完整过渡版 v17 仍会备份并升版。既有调研数据只保留在备份中。发布时的停服、自动回滚和手工恢复见[服务器部署](server-deployment.md#业务主库升级到-v18)。
- `upc_pool.json` 是已购买 UPC 的显式资产导入，不属于 schema 迁移。
- 结构拒绝信息列出多余、缺失或定义不一致的对象，不再把同版本结构差异误报为版本过旧。

## 统一任务队列

- `/publish`（原导航键保留）展示「任务队列」，首期包含商品发布、店铺商品同步和在线商品修改。`TaskQueuePanel.vue` 每五秒读取本地投影，支持来源、页面/AI、状态、平台、店铺、操作、日期和任务/商品搜索；不由页面触发平台轮询。
- `http_route_units/task_queue_routes.py` → `facades/task_queue_facade.py` → `services/task_queue_service.py` 为统一入口。`stores/task_queue_reader.py` 直接读取原领域结果；`schemas/task_queue.py` 定义任务视图和查询策略。
- 原发布/修改任务在外发前保存，原任务号继续作为统一请求 `operation_id`，发起方式同时冻结。确认计划和已用预算单独保存在 `task-confirmations.sqlite3`，不复制业务回执或创建第二套业务终态。
- `TaskQueueService` 在启动时运行后台有限确认；自动和人工确认共用账号占位与 30 秒冷却，自动计划有效时共享剩余轮数、真实 HTTP 请求数及截止时间。自动确认停止后，显式人工核验使用受限的单轮请求额度与期限，不清零累计用量或重启自动计划；近期回读证据仍由原领域服务校验。`request_operation.before_send` 在每笔请求发出前持久扣减预算，继承单轮期限与取消约束；统一请求管理器继续负责平台配额及阻断。
- 同步成功直接完成，只有 Ozon 发布、Yandex 发布/价格/内容、Mercado 真实异步任务及可定位的未知结果进入确认。价格隔离立即转需要处理；确认到期/耗尽只停止查询，不改写为业务失败，不自动重放或解除未知结果保护。
- Yandex 发布确认在 `publish_yandex._confirmation_readback` 解释店铺状态与卡片详情：
  `PUBLISHED` + `HAS_CARD_CAN_UPDATE_ERRORS` 仅在 `/offer-cards` 返回无 errors 且有 warnings 时确认成功，
  逐 SKU 保存详情证据和警告，任务抽屉显示内容警告；真实错误仍阻断，详情缺失或读取失败保留原结果。
  同时提取 `/v2/campaigns/{campaignId}/offers` 的 `errors` / `warnings` 记入确认证据，在 `DISABLED_AUTOMATICALLY`、卡片拒绝等终态失败中直接透出平台原文，并仅在到达终态时合并警告（未完成写步骤的观察回执同步保留）。
  `yandex_publish_batch.confirm_many` 按 Business 为这些候选合批补查（每批最多 200），不逐 SKU 请求。
  历史卡片失败任务中已完成写步骤的 SKU 可直接通过「查询平台结果」核对，查询次数单独统计。
- 查询结果回写原业务任务；发布终态回填暂时失败时后台仅恢复本地持久化，不重新请求平台。旧记录全部进入列表，旧确认标记不启动新的自动预算。自动查询中断后可重新领取过期租约，已停止的计划不会因人工查询或重启而恢复。过期任务可显式查询或在平台后台核对，在线修改人工结束继续使用原证据与版本校验。
- 旧发布列表/详情/分页 Store、页面专用 API 封装、展示类型及旧测试已移除；导航和入队不再额外加载旧发布队列。公开确认入口统一经过任务队列，不保留缺少队列时直接查询的分支。领域层只保留业务互斥、版本和证据校验，不再另设查询冷却或查询占位；历史提交状态、查询字段和回执继续读取。
- 在线商品页旧「操作记录」列表、详情及专用读取封装已移除，提交、同步进度和冲突提示通过 `open-task` 进入统一队列，`task_id` / `source` 查询参数定位原任务。同步进度仅读原任务，不进入确认调度；失败项重试和人工核对复用原领域接口。已有较新修改的旧失败任务不显示重试入口。
- 发布提交重启后仅标记 `interrupted`，不自动继续写入。`server.py` → `publish_adapter.mark_interrupted_publish_jobs` → `PublishingBus.mark_interrupted_jobs` 只更新本地中断状态和已有回填；已完整提交的任务继续原只读确认。任务页「继续提交未完成步骤」通过 `POST /api/publish-bus/retry` → `publish_facade` / `publish_workflows` → `PublishingBus.retry` 显式继续原批准内容，累计执行次数并保留每次重试的日志；查询次数与执行次数分开。
- `SkuGroupPublishingAdapter` 逐 SKU 保存后续写步骤的发送边界和结果；中断时从真实 owner 的最新记录重建任务进度，结果未知项不重发。单项异常保留原计划、检查点及其他 SKU 结果；已受理项可独立只读核验，剩余明确未完成项等待用户重试。重试重新校验原批准绑定，不重置已有结果确认预算或截止时间。业务回归见 `tests/test_publish_manual_retry.py`。
- Yandex 在发送前超时或取消时保留已受理的步骤，兼容原先记作失败的逐 SKU 回执。「查询平台结果」按店铺批量读取状态，即使价格、库存尚未提交也可独立核对在售情况。平台在售和本次批准内容是否全部完成分别记录。所有写步骤已有回执的 SKU 只开放结果查询；「继续提交未完成步骤」以原任务和当前草稿回执限定续提范围。
- 查询策略数值与回归入口见 [任务队列](task-queue.md)。Ozon 在线写入、采购/支付/履约及未开放的 Mercado 商品族编辑不在本次接入范围。

## 在线商品管理

- 价格列的店名提示通过 `GET /api/online-products/yandex-shop-names` 按当前账号读取 Yandex 店铺目录；商品列表、库存仓名和历史快照均可独立使用。

- Yandex 在线属性编辑通过 `GET /api/online-products/attributes` 按刊登身份和版本读取类目字段、当前值与分页候选；
  AI 的 `online_products_attributes` 复用同一服务，从真实刊登解析类目，不接受模型指定或猜测类目。
  `OnlineProductService.attribute_options` 从真实快照解析类目，复用注入的 `CategoryCatalog`，不接受客户端指定类目。
  `OnlineYandexAttributes.vue` / `OnlineAttributeField.vue` 展示缺失必填项，支持枚举搜索、单/多值、自由文本及单位。
  `services/online_product_attributes.py` 在入队、AI 审批与实际发送前核对字段、候选 ID/原文、类型、数量、单位和约束；
  只读及分组字段不开放。枚举编号在页面及新提交中使用字符串，平台发送时转换为整数，历史数字编号继续读取。
  `product_model/online_attribute_model.py` 持有纯形状校验与属性合并，网络查询由服务负责。
  修改按属性替换完整值集合，保留未编辑属性；多值回读逐组核对。定义和候选不写回商品或草稿。
  现阶段只扩展 Yandex，其他平台继续按其已实现的编辑契约执行。
- 离线模板导出：`POST /api/online-products/ozon-export/preview` / `download` →
  `online_product_facade.export_ozon`、`POST /api/online-products/ozon-export/ai-fill` →
  `online_product_facade.export_ozon_ai_fill` → `OnlineOzonExportService`；只读取当前 Yandex 店铺快照（重算模式额外只读反查本地关联草稿/商品采购成本、本地 OGL 运费表、本地类目缓存及汇率），
  不调用 Ozon/Yandex Seller API、不修改在线商品或草稿、不进入发布队列。
  `ozon_category_template.py` 解析官方 XLSX 的隐藏元数据（含 `8229` 类型 `ID` 映射及主表全部可写必填/选填属性字典与约束）并替换商品数据区，保留字典、校验和样式；
  `ozon_export_attributes.py` 持有纯确定性属性映射（简介、商品颜色、颜色名称、配套、物品数量、原厂包装数量、原产国、高频材质、净重、成品尺寸/长度、性别/受众）与 AI 输出硬校验；
  `ozon_export_ai_fill.py` 通过 `ai_gateway_providers.chat_structured`（用例 `copy.generate`）按同款分组补全剩余类目专属属性并经模板字典/类型硬校验过滤，不覆盖规则已填值，不填写 HS 编码/标记代码/富内容/图片 URL 等受限列；
  `ozon_export_pricing.py` 的 `OzonExportPricingEngine` 为导出页面默认定价入口，省略定价参数的原 HTTP 请求仍沿用 Yandex 价。优先匹配本店发布记录，缺失时核对唯一的草稿及商品主档货号，冲突要求补填。用导出包装、OGL（GLS）六档和限额服务费、Ozon 收单、退货及俄罗斯进口 VAT 情景分别求目标价和最低保本价。按最终卢布价选择佣金档，优先本次手填，再用有效店铺修正，其余使用基础表。手填售价也须完成盈亏核算。
  `ozon_commission_library.py` 在个人空间通过 `OzonCommissionStore` 保存原表版本、模板类目与类型 ID 到俄文类目与类型的映射、分店分品牌分档的限期修正。首次自动核价读取公开公告建库，日常使用本地快照。与上架前核价共用 `OzonCommissionTariffs` 解析器，普通草稿不使用导出修正。
  `pricing.ozon_commissions` 派生只读 GET 与 AI 数据目录。更新、导入、候选推荐、映射和店铺修正经 `POST /api/online-products/ozon-export/commission` → `online_product_facade.ozon_commission`。推荐只返回表内候选，实际写入需人工确认并校验版本。
  类目和类型字典取自上传的 CNY 模板，按表头和属性元数据识别必填与选填属性，支持编辑抽屉逐 SKU 修改或一键同步已改属性到全部已选 SKU。
  生成时重建预览并检查 `preview_fingerprint`（覆盖商品快照、模板、重算参数、佣金库修订、OGL 运费表版本与汇率），编辑与 AI 补全只作用于本次请求的导出覆盖值。
  无品牌值取自模板元数据；中文型号只在整个已同步分组的俄文标题一致且无跨组重名时自动复用标题，
  不以选中子集决定型号。中文型号、完整字典中的无效品牌阻止导出；品牌字典不完整时提示到平台核对。
  前端 `OzonExportDialog.vue` 以原地二级页承载导出向导（含定价模式切换、快捷利润率预设、费用与盈亏拆解、一键 AI 补全剩余属性、选填特征查看/编辑与批量同步，行内编辑抽屉与标题修正对比复用 `WorkspaceDialog`）；列表仅增加选择列和筛选栏的“操作”菜单。
  字段与输出契约见 `schemas/ozon_template_export.py`，操作与验证说明见 [Ozon 模板导出](ozon-template-export.md)。
- `http_route_units/online_product_routes.py` 是列表/详情及同步、单件状态刷新、修改、回读、人工结束、失败重试的唯一 HTTP 入口。
  `facades/online_product_facade.py` 负责请求转换；`facades/online_product_factory.py` 显式装配三个平台适配器。
- `POST /api/online-products/change-batch/preview` / `change-batch` 经 facade → `OnlineProductService` →
  `services/online_product_batch.py` 处理 Yandex 所选商品的停售、恢复销售、归档和恢复归档。
  预览只读本地：父节点展开当前目录全部 SKU，不受关键词和销售状态筛选影响；单件选择只包含该 SKU，重叠去重。
  预览返回实际商品数、SKU、版本及不可执行原因；提交固定这份目标清单，不在执行时扩大范围。
  同账号批量校验与 `OnlineProductStore.enqueue_batch` 短事务原子入队，仍使用逐 SKU 的 `online_jobs`、版本、冲突及幂等约束。
  批次标识保存在任务 JSON，不新增数据库结构；批量重试键绑定完整目标、版本与变更，HTTP 回执只返回精简任务引用。
  原有 worker 按批次领取，Yandex 停售/恢复最多 500 SKU、归档/恢复归档最多 200 SKU，可跨商品合并，超量拆批；此外同账号同作用域内仅修改纯文本 `title`/`description` 的 Yandex `content` 排队任务由 `OnlineProductStore.claim` 按平台上限（100）自动合批领取，经 `YandexOnlineAdapter.write_text_content_batch` 按 `offerId` 绑定各自独立文本提交 `offer-mappings/update`（不把 `content` 加入共享 `changes` 的 `batch_limits`），写前经 `read_many` 批量核对版本并按直接错误与无辜邻居 `YANDEX_BATCH_REJECTED` 分别留存回执；含图片、属性或保修期的 `content` 任务保持原有单件二次校验路径。
  `YandexOnlineAdapter.read_many` 复用按目标目录及批量详情读取；写前再次逐项校验，单件冲突不发送该项，其他有效成员继续合批。
  `dispatch_batch` 在一个短事务中保存全批写前日志和停售意图，网络等待在事务外；逐项平台回执保存回原任务。
  逐项拒绝、超时和中断保持对应失败/未知语义，已经发出的整批不自动拆成单件重发；回读与明确失败重试继续使用原入口。
- `services/online_product_service.py` 编排 ERP 领域任务，通过注入访问适配器，不反向导入 runtime。
  `POST /api/online-products/refresh-detail` → facade → `refresh_detail` 只读取指定刊登详情；本地列表与 GET 详情不外发。
  页面打开 Yandex 商品时显式调用一次；AI 的 `online_products_read(id=...)` 自动取得单件当前完整详情，扩展的 `online_products_read(ids=...)`（1–100 个同平台同账号真实 ID，必传 `fields`，与单件/分页筛选/源图互斥）经 `OnlineProductService.details` → `OnlineProductDetailReader.read_many` 复用平台 `adapter.read_many` 合批读取并有界投影返回 `records`、`failures`、`unattempted_ids` 与超预算/超字节截断续读提示（不新增在线工具）。
  `services/online_product_detail.py::OnlineProductDetailReader` 为自动单件读取、批量读取与主动刷新共用的 owner；批量单飞严格执行短锁登记 owner/waiter → 锁外合批调用 → 逐项身份/完整性核验与 `update_detail` 落盘 → 先结算全部 owner Future 再等待 waiter Future（杜绝 `[A,B]` 与 `[B,C]` 并发死锁；不完整结果不标 `ready`，失败不隐式回退逐 SKU 读）。`OnlineProductService` 同时为 Yandex `warehouses` 与 `settings` 提供 15 分钟 TTL 缓存及按 key 并发单飞，在详情与同步路径共用。
  同一原生 Task/attempt、账号和 SKU 复用成功快照，并发查询共用正在执行的请求；快照变化、提交修改或新执行重新读取。
  标记按单次 I/O 时限过期，不再绑定整轮对话截止时间；列表及 HTTP GET 不外发，不因字段为空隐式同步店铺，不增加自动重试或后台调度。
  服务在网络前后核对当前账号；`OnlineProductStore.update_detail` 在短事务核对版本、基础与详情时间、状态时间及活动任务，拒绝迟到响应覆盖新记录。
  `refresh_status` 直接查询单件状态；`POST /api/online-products/refresh-status` 不入同步队列，返回更新后的公开商品。
  `stores/online_product_store.py::update_status` 校验并发版本后合并状态、平台反馈及 `status_checked_at`，保留价格、库存、内容和完整同步时间。
  `services/online_product_sync.py` 消费 `OnlineSyncBatch`、保存目录记录与详情进度，详情失败保留旧业务快照。
  Yandex 的 `basic` 批次通过 `OnlineProductStore.save_basic` 保存基础资料、销售状态及卡片/店铺错误警告，同步列表价格、库存，读取异常按价格或仓库范围保留旧值和原时间。
  `basic_synced_at` 标识基础资料读取时间，`synced_at` 标识完整详情读取时间；新商品为 `details_state=unloaded`，不伪造零库存。
  旧快照缺少新时间字段仍可读取，完整快照原时间保持含义；页面按服务端返回的到期 SKU 调用 `POST /api/online-products/refresh-sales`。
  `OnlineProductSalesReader` 合并进行中的 SKU 读取，60 分钟内复用结果，按批最多 100 件，仅合并销售字段；GET 和 AI 列表仍只读本地。
  同步请求与持久任务保存 `catalog=current/archived`，默认普通商品；Yandex 每次只发现该目录，页面确认、最新进度和失败重试保持同一范围。
  三平台同步均支持 `mode=hot`（`sync_hot` → `OnlineProductStore.save_hot_many`）与按批单事务落库（`save_many` / `save_basic_many` / `save_hot_many`）：Yandex 跳过 `offer-mappings`/`offer-cards`、按窗口扁平并发多仓店铺与隐藏清单并流水线并行库存/合并价格（仓库目录 15 分钟 TTL 缓存、全量刷新）并保留冷数据快照；Ozon 跳过 `/v3/product/list` 并以 3 批并发（同批普通/归档价格并行）刷新，缺项经 `/v3/product/info/list` 定向复核清理；Mercado Libre 跳过 `/items/search` 并以 4 路商品并发 + 单品内并发读取 `mapping`/`user-products` 及多站点子 Item。
  发布终态落库（`runtime_units/publish_bus.py::persist_publish_bus_terminal_results`）对确认已发布的 SKU 最佳努力入队 `source=publish` 的定向在线入库任务（不覆盖 `latest_sync_summary`）；发布任务状态留在任务队列，不混入在线商品页。
  列表查询经 `services/online_product_listing.py::_matching_groups` 统一执行多维筛选（关键词、目录、仓库/市场、销售状态、库存状态、平台反馈、价格状态、商品形态）。
  指定 SKU 重试不混传平台禁止的归档过滤条件，读取目标目录身份后排除已移出原目录的商品；单件修改前读取与批量写入校验仍按明确 SKU 读取，不受页面目录限制。
  `services/online_product_changes.py` 负责确定性变更校验与字段回读比较；详情未完整同步时禁止修改。
  `services/online_product_images.py` 按发布记录中的远端身份和账号精确关联源草稿，
  `GET /api/online-products/source-images?listing_id=...` 返回可选图片资产与内容版本；
  新图仅接受 `{asset_id, fingerprint}`，提交及执行前均校验归属和版本，禁止手填地址绕过来源。
  `online_products_read` 的 `include_source_images=true` 在读取单件详情时复用相同选图查询，不新增工具。
  HTTPS 图集复用 `ImageDeliveryService`，Mercado 图集经 `online_mercadolibre_images.py`
  复用现有上传客户端取得图片 ID；传统 Item 先关联新图片，User Products 提交完整图片 ID 列表。
  准备后的实际目标图集写入领域任务回执，人工回读比较该图集，不比较本地资产引用。
  图片准备不修改源草稿、SKU 默认图或源图片池，临时上传文件随准备作用域清理。
  `services/online_product_listing.py` 从快照中的平台组合标识生成父节点，筛选 SKU 后按节点分页，组合不跨页；
  列表与 AI `online_products_read` 默认按 `product_model/online_published_at.py` 解析的 UTC 发布时间倒序排列（最新在前，合卡按组内最新发布 SKU 排序且组内成员同步倒序；缺失发布时间时按 `max(basic_synced_at, synced_at)` 倒序兜底）：Mercado Libre 取 `parent.date_created` / `parent.start_time` / `user_product.date_created`（`platform`），Ozon 取 `info.created_at`（`platform`），Yandex 因 Partner API v2 不返回创建时间，优先取同 `business_id` 本地发布任务或 `source=publish` 定向入库时间（`local_publish`，`OnlineProductService` 按 `publish_jobs` 水位缓存只读叠加，同步时写回快照），无本地记录时取首次同步到的 `basicPrice.updatedAt`（`price_updated`）并在后续同步/热刷/改价时按来源优先级（`platform > local_publish > price_updated`）与同级最早时刻保留，`published_at` / `published_at_source` 不进入 `snapshot_version` 并发校验；
  `total` 统计节点，`listing_total` 统计匹配刊登，公开 `groups.item_ids` 引用本页 `items`，父节点不接受修改。
  `catalog=current/archived/all` 在分组和统计前限定普通商品、归档商品或全目录，默认普通商品；
  `groups.feedback_summary` 汇总当前目录内整个组合的受影响 SKU 数、平台错误和警告条数，覆盖其他筛选隐藏的 SKU；
  前端父行在折叠时也显示汇总，单件状态刷新按该 SKU 的变化调整父行计数，不影响其他 SKU 的反馈。
  AI 列表唯一入口为 `OnlineProductService.read_page` → `listing_summary_page`，复用页面的组合身份、顺序和筛选。
  默认 `view=groups` 仅返回父节点和代表刊登；`view=listings` 按 SKU 分页，可用 `group_id` 限定成员。
  `limit` 为 1–50，按 `next_page` 遍历，组合可跨页；默认摘要不携带内容详情、完整成员 ID 列表或历史任务。
  `fields` 支持公开业务字段和对象点路径，批量与单件均通过 `records` 返回所选 `values`，
  身份、版本、同步时间、详情状态和错误固定保留，缺失路径列入 `missing_fields`，不混同于真实 null 或零值。
  价格、库存、属性等数组整体读取，保留币种、仓库、名称和单位；平台原始 `snapshot` 不开放。
  编号匹配、条件组合、排序、关联和统计由主 Agent 在原生 `run_code` 中处理，分页取数只输出必要汇总；
  不逐件读取已能按页取得的字段。既有 `q` 仅匹配标题、卖家 SKU 和远端编号，不作为链接或属性搜索。
  `OnlineProductStore.latest_sync_summary` 仅读取最新同步的固定状态与进度；AI 详情和写入仍复用原有领域服务。
- `runtime_units/online_mercadolibre.py`、`online_yandex.py`、`online_ozon.py` 负责平台发现、读取和最小变更。
  复用现有授权与 HTTP 客户端；Mercado mapping 身份校验抽至 `marketplaces/mercadolibre_mapping.py`。
  `runtime_units/online_yandex_read.py` 负责目录分页、隐藏清单分页和每批 100 个 SKU 的基础状态/反馈读取，最多 3 个接口并发；
  逐页消费后即保存基础结果，不累积全店目录后再读取价格和库存。`online_yandex_snapshot.py` 只做响应投影。
  Business 库存模式按 v3 仓库 `models[].campaignId` 关联实际店铺：卡片及基础价按 Business 合批，
  店铺状态按 Campaign 合批、库存按仓库合批，保留各仓库独立的数量、状态与操作范围。
  `product_model/online_listing_summary.py` 是同步、回读及列表共用的状态汇总 owner；
  在售优先，其次为审核/建卡、待处理状态、停售和缺货；旧记录缺少其他仓库状态时显示待核实，
  不将默认店铺缺货代表全部仓库，也不依据正库存推断在售。列表按当前仓库范围重新汇总后再筛选和统计。
  库存列只显示当前仓库筛选范围内的数量合计，不嵌套仓库表；部分数量未知时展示已知合计及简短说明。
  单仓筛选仅做查询投影，不改写刊登身份、保存的库存范围或版本；修改库存仍明确选择目标仓库。
  `OnlineReadRequest.warehouse_id` 与页面仓库筛选共用此投影；页面去掉原店铺名称控件。
  `product_model/online_scope_model.py` 校验 `campaign:<id>` 只指向已核验的关联店铺；停售和独立价
  按该 Campaign 写入及回读，单仓停售不写全局停售意图。库存操作仍使用真实仓库 ID。
  已持久化的 `global` / `campaign` 旧任务继续指向原授权店铺，不重写历史任务的目标。
  单件详情与修改前核验统一使用 `read`，批量写入使用 `read_many`；写前核验独立执行，不复用 AI 取数跳过并发检查。
  Yandex 属性名称通过统一 `CategoryCatalog.attribute_definitions` 按类目关联，适配器一次运行内共用名称查询；
  名称查询失败保留属性值及平台反馈，并公开 `content.attribute_names_error`，不让整件详情同步失败。
  `online_yandex_snapshot.py::card_issues` 将卡片 `errors` / `warnings` 投影为具名 `PlatformIssue`，保留平台原文及补充说明；
  基础同步、完整读取、单件状态刷新及内容回读共用此投影，店铺错误以 `source=campaign` 保留。
  缺少目标卡片响应时查询失败，避免误清除旧反馈；单件详情成功不清除旧基础读取错误或更新基础状态的时间。
  `runtime_units/online_change_confirmation.py` 按修改字段和范围回读，不重复下载完整聚合。
  `runtime_units/online_product_status.py` 是三个平台的单件状态读取入口，限定目标身份，不扫描全店，不调用独立价格或库存接口。
  `online_mercadolibre_read.py` 先完整扫描目录，再用最多 3 件的并发窗口读取父商品及关联站点，保留 User Products mapping 校验；
  `online_ozon_read.py` 先扫描 ALL 与 ARCHIVED 目录，再每批最多 100 件读取详情与价格，`online_ozon_snapshot.py` 只做投影。
  三个平台统一产出同步批次，`marketplaces/online_sync.py` 仅提供目录占位和授权/限流中断规则，旧通用串行读取器已移除。
- Yandex 停售仍使用 campaign 级 `hidden-offers`；独立 `archive` 操作通过 business 级
  `offer-mappings/archive` / `unarchive` 归档或恢复，影响该商家全部店铺，保留库存与隐藏设置。
  `changes.archived` 必须为布尔值、`scope_id=business`；归档商品须先恢复归档才能调整销售状态。
  平台成功回执只列失败 SKU，单件无失败时直接 `confirmed` 并更新各店铺同 SKU 的本地目录归属；
  HTTP 200 中的逐项失败记为失败，未知回执/超时保留未知结果，手动核验只读取目标 `offer-mappings`，不重发写入。
  `OnlineProductStore.archive_state` 在短事务内校验租约、更新归档字段和版本，不改库存或完整同步时间；
  归档与同 business 同 SKU 的其他店铺执行互斥，未知归档只保护归档、库存及销售状态等相关修改。
  `OnlineListing` 从旧快照 `offer.archived` 读取归档事实并派生当前归档能力，无需数据库迁移或强制全店同步；
  单件状态刷新也读取目标归档状态，恢复归档不推断立即在售。协议见
  [归档](https://yandex.ru/dev/market/partner-api/doc/ru/reference/business-offer-mappings/addOffersToArchive)和
  [恢复归档](https://yandex.ru/dev/market/partner-api/doc/ru/reference/business-offer-mappings/deleteOffersFromArchive)。
- `schemas/online_products.py` 定义平台刊登、市场、具名价格/库存范围、平台错误/警告及变更契约；
  `platform_issues` 与 ERP 同步错误 `errors` 分开，旧快照缺字段时默认空列表；平台反馈不改变销售状态。
  属性展示名称、名称读取提示及平台反馈不参与业务内容版本；编号、值和单位仍参与并发校验。
  `stores/online_product_store.py` 独占 `online_listings` / `online_jobs`。远端商品不要求有本地商品或草稿，
  不伪造 publication，不修改 `ProductStore` 的归属。
- `marketplaces/online_buyer_links.py` 纯函数提取平台买家链接，规范化为 `BuyerLink`，随列表/详情返回。
  Yandex 使用 B2C `showcaseUrls`，Mercado 使用站点子刊登 `permalink`；不猜测缺失地址。
- `product_model/online_operation_model.py` 是回执语义与冲突范围的纯逻辑 owner，Service 和 Store 共用。
  Yandex 库存/隐藏接口的 `OK`、Mercado 同步成功回执记为 `confirmed`（本次操作已完成），不占用商品；
  Mercado 传统 PUT 允许空对象，User Products 按目标身份和逐项 `success/errors` 判断。Yandex 价格/内容审核及 Mercado `task_id`
  记为 `waiting_confirmation`；价格隔离转 `needs_attention`，不可识别回执及写入超时保留 `outcome_unknown`。
  历史 `submitted` 按保存的回执投影，缺少回执不能视为受理；读取不改写原任务或发起平台请求。
- 任务以提交键防重，`queued/running` 执行阶段保留同目标互斥；真实异步或未知结果只阻止相关修改。
  同类修改仍互斥；Mercado 库存与销售状态相互关联；Yandex 隐藏不受旧库存任务阻塞，但恢复销售需排除未知库存修改。
  全店同步只与该账号排队或执行中的任务互斥。同步仅更新商品快照，不确认旧修改或解除其防重发保护；
  同步和同商品执行期间不能并发查询修改结果，避免快照互相覆盖。写前核对当前店铺及平台业务版本，
  写前日志区分已发送与未发送；未知结果只回读、不自动重放。每次领取生成独立租约，过期执行者不可提交结果。
  工作线程在应用启动时恢复队列，前端轮询仅负责展示；部分同步失败保留旧快照，不推断删除。
  结果查询由统一任务队列有限调度或用户显式发起，连续查询间隔 30 秒；失败也保留冷却。同步成功不要求回读后才能继续修改，
  后续查询失败、查询进程中断或展示尚未更新不撤销已持久化的受理事实。历史自动确认标记不参与任务领取。
  局部确认更新版本与对应字段，保留完整同步时间；旧任务核验不能覆盖更新的销售意图。
- 修改或同步被已有任务拦截时，`OnlineConflictResponse.conflict_job_id` 返回实际阻塞任务编号；前端错误提示可直接跳到任务队列中的对应任务。
  AI 工具错误的 `details.conflict_job_id` 同样保留该编号。
  `GET /api/online-products?job_id=...` 经 facade → `OnlineProductService.job_detail` 校验当前店铺归属后读取任务，不受最近 100 条列表限制，不执行平台查询或重放修改。
- `POST /api/online-products/close` → `OnlineProductService.close_operation` → `OnlineProductStore.close_operation`
  允许人工核对后结束仍未确认的本地修改，终态为 `closed_unconfirmed`，不判定原写入成功或失败、不撤销平台请求、不自动重放。
  `CloseOnlineOperationRequest` 要求明确确认及所见 `job.updated_at`；短事务校验五分钟内成功回读的 `evidence.checked_at/observed`、商品版本和同目标执行互斥；平台仍处理中、查询失败、缺失当前值或证据过期均拒绝。
  每次开始回读先使旧证据失效，`checked_at` 与保留的完整同步时间 `synced_at` 分开；旧历史必须重新查询才能获得结束资格。
  人工决定与证据保存于原任务 `result.resolution`，清除租约防止旧执行者覆盖；旧幂等键和外部请求阻断保持有效，只允许重新读取商品后提交新的操作。
  `OnlineOperationRecovery.vue` 在任务队列提供核对当前值、原目标值及明确结束的共享弹窗；AI 的 `online_products_close` 复用原生审批快照和同一领域入口，绑定任务与商品版本。
- Yandex 在线内容编辑支持 `content.guarantee_period`（时长、单位、可选说明），从官方 `offer.guaranteePeriod` 读取。草稿与在线编辑共用 `YandexGuaranteePeriodFields.vue`，后端共用纯领域 `product_model/yandex_warranty_model.py` 校验编译。只有勾选的字段进入现有 content 修改任务，按 offerId 局部更新账号商品，不重新发布或改写草稿。空对象不作为清除命令；完整填写后可新增或修改。
  保修字段纳入快照版本及写前并发检查；历史无保修字段的快照与空值保持相同版本，已有原始字段可读取。回读 `getOfferMappings` 中的实际期限与目标逐项比较，缺失字段不沿用旧值；内容审核和未知结果继续使用原任务流程。页面预览显示原值与目标值，接口受理不等于修改已生效。测试见 `tests/test_online_yandex_warranty.py`。
- `runtime_units/online_product_capabilities.py` 将现有读取、单件状态刷新、统一修改、同步、回读、重试接口直接装配进主 Agent。
  `online_products_changes_apply` 按明确清单和固定范围复用逐项修改，整组提交校验成员完整性；
  `online_products_job_read` 仅读取本地任务。任务回执由 `services/online_product_tool_results.py` 精简投影，完整数据留在原领域任务。
  同步保留进度和有界失败样例；`OnlineProductJobReader` 保留 `partial` 终态，不能解释为全部失败。
  目录完整时继续处理仅重试失败项，目录发现中断才重新全量发现；多次尝试不能覆盖已保存的成功结果。
  `services/online_product_completion.py` 在主对话的原生输出校验中检查本轮实际尝试的可恢复遗漏，
  不把只读目标变为写入授权、不保存计划或增加执行循环；契约、退出条件及验证见 [在线商品 AI](online-product-ai.md)。
  `schemas/online_product_capabilities.py` 只声明现有接口形状；公共 `OnlineProduct` 与 `OnlineChange` 契约从持久快照/HTTP 请求中复用。
  商品数量、SKU 分析等由读取返回值与已有 Code Mode 组合完成，不新增场景工具、查询 DSL 或平台写入旁路。
  列表和单件均可通过 `fields` 读取所需业务字段及固定身份、版本；已有足够字段时不再读取完整详情。
  父子字段重叠在参数校验阶段拒绝，避免完整内容与属性重复返回；常用路径说明及分页边界见 [在线商品 AI](online-product-ai.md)。
- 审批和持久调用直接使用现有 Tool Bridge 的 Pydantic Deferred 机制；修改和重试返回 `OnlineSubmissionResult`，任务入队即完成 AI 工具调用，批量提交继续处理剩余目标，不等待远端终态。
  平台写入由后台处理，确认由统一任务队列管理；`online_product_job_reader.py` 为同步及已持久化引用读取领域回执。
  历史 `submitted` 只完成提交职责，新同步成功及最终确认写入 `confirmed`；部分完成、未知结果和等待人工确认保留原状态并结束本次工具等待，不自动重放。
  协议依据：[Yandex 隐藏](https://yandex.ru/dev/market/partner-api/doc/ru/reference/hidden-offers/addHiddenOffers)、
  [Yandex 库存](https://yandex.ru/dev/market/partner-api/doc/ru/reference/stocks/updateStocksOnPartnerWarehouses)、
  [Mercado 普通修改](https://global-selling.mercadolibre.com/devsite/sync-and-modify-listings-gs)、
  [Mercado 异步任务](https://global-selling.mercadolibre.com/devsite/en_us/price-per-variation-cbt)。
  改库存、调价、内容、停售与归档共用一个 `online_products_change`，所需权限、审批和提交身份由原有 Runtime 处理。
- 前端复用工作台的 `/online-products` 导航及 `OnlineProductsPanel.vue` / `OnlineContentEditor.vue`。
  在线图片编辑使用内嵌源草稿多选区，图集第一张为主图；排序和移除按钮提供禁用原因及操作提示。
  `OnlinePicturePreview.vue` 提供失败占位与重试；进入预览时保留编辑组件，返回继续编辑。
  `OnlineBuyerLinks.vue` 在列表和详情提供单链接直达、多站点选择及缺失提示；点击不调用后端或 AI。
  `OnlineProductDetails.vue` 在详情直接展示属性名称、编号、值和平台错误/警告，保留换行及原文；
  `onlineAttributeDisplay.ts` 统一详情及编辑表单的展示。列表显示反馈数量，需关注统计包含平台反馈，
  Yandex 卡片处理中、修改未被接受与销售状态分别展示；刷新状态会更新反馈，属性名称由完整同步补齐。
  Yandex 提供普通/归档目录；操作菜单统一提供所选商品的停售/恢复销售、归档/恢复归档，确认弹窗复用 `WorkspaceDialog`。
  勾选父行在这些修改操作中选择整件商品，单独取消成员后退回明确选中的 SKU；导出仍使用当前筛选选中的成员。
  前端一次调用批量入口，连接失败保留完整原请求及幂等键，受理后逐 SKU 结果在任务队列查看。
  页面背景传递当前平台、目录 `catalog`、最近点击或键盘聚焦的 `group_id` / `listing_id`，区分组合与单件；转入聊天保留定位，切换平台、目录、筛选、页码、离开在线商品页或目标消失时清理。无焦点不能推断首项，不混用本地商品或草稿 ID，也不作为授权。
  旧本地 publication 列表、旧独立暂停 HTTP/AI 工具及其前端已删除；持久化 publication 的读取迁移保留。
- AI 接入边界、平台限制及验收方式见 [在线商品 AI](online-product-ai.md)。

## AI Provider 与 AI Work

### 当前统一边界

最终目标不是只统一 Agent loop，而是统一全部 `connection_type=api` 的 AI 推理请求：需要工具
循环的用例使用 Pydantic Agent，不需要 Agent 的普通 chat/JSON/stream/typed output 使用
Pydantic Direct Model Requests，图片等能力使用锁定版本提供的 Pydantic capability/native tool。两类调用都
必须复用 `erp_web/services/ai_model_factory.py` 创建的 Model/Provider。

OpenAI 预设连接自定义 Responses 地址时，Factory 通过原生 profile 关闭 `additional_tools`。
Pydantic AI 2.44.0 的 OpenAIProvider 将该能力用于官方服务，自定义网关可能把历史中的
命名空间和函数名拼接为重名。此设置让本地工具搜索揭示的函数通过普通工具列表声明，
原生消息、失败调用和执行回执均保留。SDK 能按实际端点识别该能力后，可移除覆盖。

Responses 流经 `services/ai_responses_stream.py` 校验 SDK 已解码的错误与结束事件，
随后原样交给原生 `OpenAIResponsesModel`。这是 Pydantic AI 2.44.0 对顶层
`ResponseErrorEvent` 只警告、前台 EOF 可被记为完成的适配缺口；不解析正文、
不编码 SSE、不重试或重新执行工具，保留原生后台暂停与取消。上游支持这些错误后，
通过 `tests/test_ai_responses_stream.py` 的实际 SDK 回放再删除适配。
依据为安装源码及 [官方模型实现](https://github.com/pydantic/pydantic-ai/blob/v2.44.0/pydantic_ai_slim/pydantic_ai/models/openai.py)。

聊天流式展示由 `front/src/utils/aiChatMessages.ts` 从 SDK 消息派生浅快照，历史消息和
工具回执保留引用，禁止逐 token 深拷贝全历史。折叠过程及详情在展开后挂载，
正文只在显示时移除尾部空白，原始消息不变；滚动依赖尺寸观察，不深遍历消息。
回归覆盖 392 条历史回执、4090 次空白更新、SDK 原地 part 更新、取消和错误恢复。

阶段 6 已完成：普通 chat/JSON/stream 统一由 Pydantic Direct Model Requests 发送；图片请求
也先进入 Pydantic Direct Model，再由集中 Factory 创建的 focused Images Model 执行。CLI 与
浏览器 AI 不属于 API Provider，继续使用独立适配器。
Gemini Canvas 图片编辑经 `gemini_canvas_runtime.GeminiCanvasProvider` 独立执行；
复用浏览器连接和页面原生模型转发，不进入 API Direct Model，也不创建 Agent loop。
`desktop_runtime/gemini_browser_session` 在配置的 Canvas 页面检查登录。已有账号复核先等待自动跳转，新增账号直接显示登录窗口。Google 登录主文档跳转中止后，内置浏览器用同一会话的隐藏 Gemini 页面确认登录；仅确认已登录时恢复原目标页，原页再次通过登录检查后才继续。验证码未完成时保留原验证页。需要登录或人机验证时显示原页，验证后隐藏并继续。工作台翻译、修改及套图在后台检查 Canvas 后逐张派发。预览加载慢时保持后台运行。用户可以在通道异常的账号行主动打开预览。校验成功的同账号、会话、目标页与代理可短暂复用。预检失败及中途准备失败均由图片批次库一次结算剩余排队项；已发送项保留各自回执。
“添加网页模型”的预置目录由 `ai_model_config.browser_model_presets` 经公共 AI 配置的
`browser_presets` 提供，形状见 `schemas/config.py::AiBrowserPreset`，不混入 API Provider Catalog。
预置独立于已保存模型，删除后可以重新添加；不携带用户代理、登录资料或已验证的能力回执，能力仍需实测启用。
网页服务商下拉由该目录中的稳定 `model.browser_provider` ID 生成，显示名称不参与适配器选择；
界面保留已保存但未在目录中开放新增的服务商值，新增连接须明确选择，切换时清除旧能力回执。
Canvas 预览准备在配置地址的顶层 Google 页面识别中英文共享应用确认框，核对风险说明与唯一可用的确认按钮。预览未出现且弹窗仍在时才间隔重试，逻辑与模型请求分开。
自有 Canvas 的最小单文件源码在 `erp_web/assets/gemini_canvas_host.html`；维护者创建并分享应用，
部署时浏览器模型绑定公开 `/share/<分享 ID>` 页面，使用者各自登录 Google。
私有 `/app/<对话 ID>` 仅作维护入口，不作为跨账号分发地址；不依赖第三方工作台。
连接设置、已验证范围及限制见 [Gemini Canvas 修图](gemini-canvas-image-edit.md)。

- `erp_web/services/ai_provider_contracts.py`：CLI/Browser 等独立连接的最小产品能力协议；不拥有
  API 厂商 wire protocol。
- `erp_web/services/ai_gateway.py`：稳定 AI gateway 门面，不包含协议解析或 SDK client。
- `erp_web/services/ai_gateway_providers.py`：业务调用编排和 `AiProviderClient`；API 分支直接进入
  `ai_direct_request_service`，非 API 注册表只包含 CLI/Browser。
- `erp_web/services/ai_provider_catalog.py`：产品已正式接入的 Provider Catalog、旧配置迁移和
  Pydantic Provider 公共构造器的唯一 owner。公开下拉目录收口为 5 项（OpenAI 官方/兼容协议、Anthropic、Google Gemini、阿里云百炼/Qwen、oMLX），已保存的 `deepseek` 配置以未列示兼容项保留无损读取与运行。前端只消费 Catalog，不扫描 Pydantic 包，也不根据 Base URL 或模型名猜测厂商；仅当 OpenAI 兼容网关使用非官方地址时，通过 `custom_gateway_model_profile` 复用 Pydantic AI 内置家族档案（DeepSeek、Qwen、Moonshot/Kimi、Grok、Claude、Gemini）并过滤非 OpenAI 原生工具标记。
- `erp_web/services/ai_direct_request_service.py`：普通 API chat/JSON/stream/typed output/image 的唯一
  Pydantic Direct Model 执行入口，负责公开 Pydantic message/event 转换和项目结果归一化；类型化输出
  使用 `OutputObjectDefinition` 的 prompted output，业务 Prompt 无需复述字段。对话从业务 owner 读取结果回执。
- `erp_web/services/ai_structured_output.py`：非 Agent 类型化输出的 dependency-light Schema 适配边界；
  从同一个 Pydantic 类型生成 JSON Schema 并验证返回值。CLI/Browser 尚无 Pydantic `Model` 适配器，
  因而仅在这两个非 API 边界附加自动生成的 Schema；适配器就绪后删除该提示式分支。
- `erp_web/services/ai_gateway_probe.py`：API/CLI/Browser 共用的能力探测编排、四态结果
  （`supported` / `unsupported` / `unavailable` / `inconclusive`）、确定性探测素材、连接指纹与
  versioned capability profile owner；探测结果归一化进 capability profile；
  未接入能力不得静默跳过，临时网络错误不得记为不支持。API、CLI 与 Browser 的测试消息、
  图片提示词和素材全部由系统提供，请求只选择待测能力；设置页展示固定测试说明并等待确认。
- `erp_web/services/ai_model_probe_service.py`：API 模型能力探测 adapter；chat、JSON、联网、
  Function Call、图片理解、图片生成和图片编辑全部使用独立 probe binding。图片理解用两张随机图形的原生二进制输入核验识别结果及顺序。探测不读取待测 capability
  声明与该能力的旧探测档案；Function Call 必须完成 tool call → tool result → final response 的完整往返，先按强制工具选择（`allow_text_output=False`）探测，遇 HTTP 400 回退到 `allow_text_output=True` 并记录 `supports_tool_choice_required=False`，chat/Function Call 观测到 `ThinkingPart` 时记录 `observed_thinking=True`。
- `erp_web/services/ai_model_config.py`：保存带 `configuration_fingerprint` 的 v2 能力证明；Provider、
  Base URL、模型名、API style、模型 Thinking 开关、transport 配置或受控 `extra` 改变后，规范化阶段会移除失效证明及
  对应 capability，旧版无指纹配置仍可读取并通过重新探测升级。
- `erp_web/services/ai_model_discovery.py`：与推理解耦的远端模型目录发现；按 Catalog 的可选发现
  策略复用 Pydantic Provider 持有的 client。设置页打开模型选择框时才读取目录，单项能力测试直接请求所选模型。
- `erp_web/services/ai_model_errors.py`：Provider/Pydantic Model 错误的最薄脱敏透传边界；保留
  HTTP 状态、Provider code/message/request ID，不得改写为其他业务含义。
- `erp_web/services/ai_gateway_cli_provider.py`：CLI Provider 实现。
- `erp_web/services/ai_gateway_browser_provider.py`：浏览器 Provider 实现。
- `erp_web/services/ai_gateway_provider_types.py`：Provider 共享请求 shape。
- `erp_web/services/ai_generation_settings.py`：模型 Thinking 默认值、功能绑定统一生成配置的
  归一化、能力描述与 Pydantic `ModelSettings`/受控 `extra_body` 映射；功能绑定覆盖模型默认，
  模型默认覆盖高级请求 JSON。OpenAI、Anthropic、Google Gemini 与 DeepSeek 统一走 Pydantic AI 原生 `ModelSettings(thinking=...)`（Anthropic / Google 的 `budget_tokens` 分别映射为原生 `anthropic_thinking` / `google_thinking_config`），oMLX 通过显式 Catalog 项映射 `chat_template_kwargs.enable_thinking`，
  能力探测和正式请求共享映射；业务层不得直接拼接 `reasoning_effort`、`enable_thinking` 等厂商字段。`pydantic_openai_*_profile_payload` 与 `pydantic_native_model_profile_payload` 将探测到的 `supports_tool_choice_required` / `observed_thinking` 合入原生模型 Profile，并暂保留 Pydantic AI 2.44.0 尚未收录的 `deepseek-flash` 与 `gpt-6` 系列（如 `gpt-6.2-sol`）思考档案补齐（升级到原生支持的 SDK 版本后可移除）。
- `erp_web/services/ai_model_factory.py`：Pydantic AI Model/Provider 的唯一创建入口；正式业务
  使用 `create_pydantic_model_binding` 并校验已启用能力，能力发现使用
  `create_pydantic_probe_binding`，只根据待测操作选择 Chat/Responses/Anthropic/Google/Images Model，不允许用
  尚未产生的 capability 声明阻断探测。两条入口共享私有构造器和同一套 API style、认证、
  timeout、模型类型与密钥脱敏规则。用户显式配置 Thinking 时，若新模型或中转别名不在 SDK 静态名称表中，
  Factory 为该次请求声明 `supports_thinking=True` 以确保原生 `prepare_request` 实际下发协议参数，由能力探测与上游校验真实支持情况；对原生声明不可关闭 Thinking 的模型仍在配置边界拒绝关闭。
- Responses 全部使用原生 `OpenAIResponsesModel`。曾按 PinCC/Grok 正文 `<think>` 标签
  重分类并拒绝未闭合输出的适配已删除：真实响应会把业务答复接在未闭合标签之后，
  重分类会丢失答复并将已完成任务误报为失败。不能从普通文本标签推导执行状态。
  已核对 Pydantic AI 2.44.0 与[原生 Thinking 文档](https://pydantic.dev/docs/ai/capabilities/thinking/)；
  原生 reasoning、工具调用、用量及历史仍按真实协议保存，旧原生历史保持可读，不作改写。
  `front/src/utils/aiThinkingPresentation.ts` 只做显示投影：开头闭合标签中的内容折叠，
  未闭合内容整段折叠保留（包含可能混入的答案），不猜语言/标题分界；正文复制排除折叠内容。
  `tests/test_ai_responses_text.py` 验证流式/非流式均不因文本标签报错或额外请求，工具只执行一次。
- `erp_web/services/ai_agent_factory.py`：唯一 Pydantic Agent 装配与运行入口。`ai_model_errors.py` 统一保留嵌套 Direct Model 错误的 HTTP 状态、可重试性和安全原因，供 Agent 与业务工具边界使用。
  原生 `UsageLimits` 限制模型请求和工具调用；`PrepareTools` 在预算耗尽后隐藏业务工具，
  不预留可执行的额外额度。`Hooks.before_node_run` 在 `UserPromptNode` 和
  `ModelRequestNode` 开始前更新页面背景，通过 `RunContext.enqueue` 接收用户更新；
  消息注入和事件编码由原生队列负责，不按用户文本生成或重置工具权限。
  主 Agent 使用 `str | DeferredToolRequests`，focused Agent 保留其类型化输出与独立领域能力。
- `erp_web/services/copy_service.py`：`copy.generate` 通过同一工厂运行独立文案 Agent。
  使用原生 `PromptedOutput` 校验输出结构，生成后不再额外调用 AI 复核语言、事实或营销措辞。
  主标题及每个备选标题的字符上限由平台注册表注入输出 Schema，超长与格式错误均通过原生反馈改写；
  CBT 根英文标题同样由输出 Schema 校验。字段校验通过后直接交给领域层保存，原生重试
  最多两次，整个生成过程最多三次模型请求，单次请求与领域截止均为 240 秒（静音截止，不向模型注入时间提示）。
  事实摘要保留重量的 kg 单位，不复制主 Agent 的全部消息。已核对安装的 Pydantic AI 2.43.0
  与[原生结构化输出文档](https://ai.pydantic.dev/output/#prompted-output)：直接复用原生格式
  校验及重试，不增加业务 Agent loop。文案生成使用集中 Agent 工厂支持的 API 模型连接。
- `erp_web/services/ai_model_context_projection.py`：原生模型请求 Hook 的纯输入投影；旧大工具结果只在发送副本中形成摘要，完整原生 run 历史与持久化不裁剪。`ai_tool_result_projection.py` 在普通业务结果的模型输入副本中将重复 JSON 集合转换为共享引用，可完整展开；脚本读取、执行回执及审计仍保留原值。Tool Search 等原生协议结果不摘要、不重编码，确保后续回合与审批恢复能重建工具可见性。保留工具配对及 Provider 需要的思考信息，不维护第二套历史或恢复协议。
- Code Mode 在脚本没有末行表达式时可能只返回空对象，同时在原生消息元数据里保留业务回执。请求 Hook 在发给模型的副本里展示最近四条回执的计数、版本与标识，单列失败，保留原生错误和重试次数。若原生实现已随空结果发送等价信息，移除这项投影。
  已核对 Pydantic AI 2.44.0 的 [ToolReturn 说明](https://pydantic.dev/docs/ai/tools-toolsets/tools-advanced/) 和 Harness 0.34.0 的 CodeMode 实现。嵌套业务回执保存在 `metadata.tool_returns`，模型只接收脚本输出。若脚本汇总丢失 `ok=false`，`_script_result_with_failures` 在原生请求副本中保留汇总并补充失败调用次数和至多五个去重样本，不追加原始参数，不自动重试。上游支持向模型提供同等失败摘要后移除此投影。
- `erp_web/services/ai_tool_bridge.py`：`Tool.from_schema` 的输入校验通过原生
  `args_validator` 在执行前复用现有 JSON Schema 与可选的纯领域参数校验器；参数错误抛出 `ModelRetry`
  让模型纠正，授权、执行及输出错误仍由 Runtime 处理，不重试已产生副作用的操作。
- `erp_web/services/ai_agent_budget.py`：通用的本地额度诊断与动态指令。保留资源类型、限制值、
  实际用量和拒绝阶段；本地额度异常不冒充 Provider 限流或领域无匹配。不修改原生消息、
  不实现第二套 Agent loop；重试次数与逐工具请求/返回的闭合仍由 Pydantic AI 管理。
- `erp_web/services/ai_agent_instrumentation.py`：独立 OpenTelemetry 技术 trace owner；
  关闭 prompt/tool 内容采集并在 JSONL exporter 再次脱敏。观测写失败不影响业务结果。
- `erp_web/services/ai_pydantic_image_model.py`：登记过的 focused 例外，见下文；它是仅支持
  Images API 的 Pydantic `Model`，只能由 `ai_model_factory` 创建，并且只能经 Pydantic Direct
  Request 调用。
- `front/src/views/AiWorkView.vue`：AI Work 页面。左侧 conversation 列表按 `updated_at` 倒序；
  活动 `global.chat` 使用共享 `Chat.messages`，服务端 `/ui-messages` 从原生历史派生恢复快照。
  “原始消息”标签提供规范 Pydantic JSON 树、Raw JSON 与下载，支持 `conversation_id` query 定位。
  工作台、浮窗、页面 AI 操作与草稿箱批量准备共享 `front/src/stores/aiChat.ts`。
  网页聊天通过原生 Deferred 工具 `request_user_input` 等待填写或选择。人工答复按运行范围和调用 ID 与真实用户消息同事务关联。人工提问不投递给后台任务执行器。工作台与浮窗的 `ChatPendingActions.vue` 合并主任务和即时回复的未决提问与审批。
  运行期间网页输入框以 `queue_if_busy` 提交排队消息，前一任务及其审批结束后自动投递。排队行支持逐条删除及立即发送。其他渠道的原生队列将输入加入模型上下文后，`before_model_request` 同事务提交完整原生历史与收件箱状态；输入框上方只展示仍在等待的消息。后台只发送历史版本变更通知，
  前端用官方 Adapter 派生的历史恢复消息，不在浏览器推进 Agent。
  老版本已保存的 `presentation_user_message` 和图片批次索引仍可通过历史详情读取。

```text
API use case
  → centralized Pydantic Model Factory
      ├─ Agent use case → AiAgentFactory → Pydantic Agent
      ├─ plain chat/json/stream/typed output → Pydantic Direct Model Requests
      └─ image/model capability → Pydantic capability 或登记过的 focused 例外

CLI / Browser use case
  → focused CLI / Browser Adapter
```

不得为了让普通调用复用 Pydantic 而把它们包装成虚假 Agent；也不得因为普通调用不需要 Agent，
就继续维护 Pydantic 之外的通用 API Provider 请求栈。

### Focused 例外登记：专用 Images API

- 先用 `draft_read` 读 `image_preparation` 和 `video_preparation`。整套准备只对有条件、未说明的套图和视频合并询问一次，单项修改保持其他选择。图片内容入口为 `draft_images_prepare` → `runtime_units/draft_image_prepare.py`，
  只在需要出图时检查规划 API 模型、重绘模型、桌面连接和可用参考图，通过后才登记准备任务并返回 `queued`。
  缺少桌面时保留当前图片指纹供继续处理，直到真正提交前不写入失败批次。
  后台使用提交时的原图与 SKU 执行生成与采用（零子规划模型等待）。
  多草稿先提交，主对话继续做文案、属性和核价。商品事实读图默认仅接受来源原图。
  无关资料更新可与出图并行；逐页入池时，内容相同的草稿保留版本，整套采用前复核素材、目标语言和 SKU，再合入最新草稿。使用 Gemini Canvas 的批次在建批前检查通道，失败即返回原因且不落死批次。
  独立工作完成后，`draft_images_wait` 经 Pydantic AI 原生 Deferred 和领域 Job 读取器等待实际采用结果。
  多草稿等待先逐项核对草稿归属，再将去重后的批次编号保存在同一份任务引用中。等待工具只读，旧版已落库的等待组仍可恢复。
  当前安装的 Harness BackgroundTools 在 run 因审批或补问暂停时会取消未完成任务，因此任务必须由领域库持有；
  若原生后台工具支持跨暂停恢复已登记领域任务，可重新评估此适配。服务重启结算为待核对，不重放生成。
  新调用必须显式指定 `scope`。仅补图传 `sku_only`，只写入已勾选、启用且未绑定图片的 SKU，已绑定但本机不可读的图片也保留。共用图和既有 SKU 图不进入生成计划。保留此前有效的整套决定，补图本身不确立整套决定。
  同款多件装先用 `product_image_read` 核对子件图，再经 `sku_source_checks` 指定核对结果。后端校验子件绑定与数量，画面内容由读图者判断。仅复用无需生图模型或桌面。混合批次在新图全部成功并核对草稿及组合事实后一起采用。超量确认须沿用本次回执的指纹和请求范围，整套重绘不能沿用该确认。
  `scope=all` 时，`auto` 对未加工图片按预设直出共用套图、已有原图 SKU 及缺图 SKU 补画；人工修改或历史加工素材返回待确认，
  等待确认期间其他资料可继续准备。共用参考优先使用当前草稿，草稿尚无共用图时，
  从本商品适用于目标平台的非 SKU 素材中选取（最多 12 张，优先主图与不同用途）。
  SKU 缺图由 `image_set_service.inspect_draft_sku_images` 自动分为三档：有独立原图直接走 SKU 主图预设；缺独立原图但规格文本明确（颜色/数量/组合清楚）按视觉维度去重（同款不同服装尺码合并为 1 组）自动走缺图预设合成；缺原图且外观模糊（如仅写“A款/规格1”）严禁盲画，返回 `status="needs_sku_visual_facts"` 及 `missing_skus` 引导主 AI 先调 `product_image_read` 查看来源原图并用 `sku_visual_specs` 传入真实外观描述与基准参考图（原图与资料均看不清时询问用户）。主 AI 如需深度重组杂乱素材，可直接以 `mode="custom_plan"` 传入 `custom_pages` 逐页策划。
  明确保留使用 `keep`，明确要求套图或确认重做使用 `regenerate`；
  两者绑定当前图片内容指纹，确认期间图片变化则拒绝旧决定。
  HTTP 草稿保存以共用图集合及 SKU 配图变化记录 `images_manually_modified_at`，
  排序、角色调整和 SKU 勾选不算人工内容修改；手动修图结果在资产 `raw.image_content_actor` 记录来源。
  `image_preparation` 是 Store 维护的当前版本决定，普通保存不能伪造或清除。
  缺少历史操作者证据时仅保护已加工素材，不推断由谁完成。
  全批成功后一次采用（含合成 SKU 图覆盖），原图留在素材池；部分失败或结果未知保留原引用，按原批次核对，
  不自动重放计费。当前已生成或已保留版本重复准备直接复用；新图片使旧决定失效。
  工作台手动生成或部分成功的已有套图批次可通过共用查询 `draft.image_set`（`BUSINESS_QUERIES`）与 `draft_read.image_preparation.pending_image_set` 只读查看，
  并由 `draft_image_set_apply`（纯本地写入，不依赖桌面或模型，支持全量采用、`scope` 范围、`page_keys` 顺序/子集及 `allow_partial` 部分采用）直接应用到草稿的共用主图与 SKU 图片覆盖，
  含共用图的套图全成功完整采用时同步写入 `image_preparation.mode="generated"`；`draft_images_prepare(decision="auto")` 检测到未采用的手动套图时返回 `needs_confirmation` 并提示采用，避免重复生图。
  内容状态与上传、水印、托管链接独立，预检经 `product_publish_validate(_batch)` 检查源图与图床配置，水印合成与上传在提交发布时由 `PublishingBus` 自动完成。
  `draft_prepare_for_market` 的图片步骤只整理现有引用，不能替代套图内容准备。
  回归见 `tests/test_draft_image_prepare.py`。
- 套图视觉风格预设与三层提示词体系：内置系统提示词 `erp_web/assets/prompts/image_generation_system.json`（`ai_prompt_templates` 以 `image.generate` 加载）与 `platforms.json`（含 MercadoLibre / Yandex / Ozon 图片规范）构成不可违背的商品事实与平台红线；`schemas/image_presets.py` 与 `services/image_preset_service.py` 提供 4 套开箱内置预设及用户自定义预设（持久化于 `app_config.image_presets`，受保护不被通用客户端保存覆盖），经 `BusinessQuery` `settings.image_presets`（`GET /api/image-presets`）由页面与 AI 共用只读查询，`POST /api/image-presets/save` 保存；`ImagePresetsSettingsPanel.vue` 挂载于「系统设置 → 套图风格预设」。`compose_generation_prompt` 按实际 `aspect_ratio` 对齐平台参考画幅与版式描述（消除方图与竖版文案冲突），对 `no_text_page=True`（首图与已绑图 SKU 主图）采用极简直达提示词（锁定纯白 `#FFFFFF` 背景并去除多余中文属性 JSON 与多层重复红线），固定槽位参考图上限收敛至 2 张且无数字尺寸时 `size` 槽位自动切换为「核心结构与收纳」展示；`image_set_service.generate_page` 显式透传 `aspect_ratio` 至 `image_translate_service` → `ai_gateway`，且仅在 Gemini Canvas 单图无文字近似方图重构 `1:1`（无自定义 `user_prompt`）时自动走 `3:4` 生成 + `image_input_optimizer.expand_clean_studio_image_to_square` 边缘平滑无缝扩方以破除 `1:1→1:1` 复制锁定（不影响场景/卖点等副图）。用户补充要求（`user_prompt`）优先覆写预设默认视觉风格，但不可突破系统事实红线。
- 草稿图片工作台「生成套图」与出图热路径优化：`POST /api/draft-images/plan-set` 经 `image_facade` → `image_set_service.build_preset_image_set` 确定性按预设与规格事实组装可编辑方案（支持共用图 `redraw_each` 原图 1 对 1 换风与 `preset_slots` 固定槽位直出、已有原图 SKU 及缺图 SKU 合成），无需独立规划模型或识图 API；`DraftImageSetDialog.vue` 支持「预览/微调方案」与「按预设直出」一键提交，并展示 `skuInspection` 缺图分档与合成图核对徽章。`POST /api/draft-images/generate-set` 注册既有 `ImageBatchStore` 批次，经 `image_translate_service` / `ai_gateway` 生成；`services/image_input_optimizer.py` 在送往 Gemini Canvas 与 API 生图模型前将大图等比压缩至长边 ≤ 1280px 高质 JPEG（保留磁盘无损原图，小图原样直通）；`desktop_runtime/gemini_canvas_runtime.py`、`gemini_browser_session.py` 与 Electron `embedded-browser.cjs` 支持单账号同热页面共享并发租约（单账号保守天花板 2 并发，按已启用健康账号数线性扩容至总护栏 8 路，桌面执行器将 `canvas.edit` 与控制/账号/1688 采集分池隔离），并复用 `erp_shared.adaptive_concurrency.AdaptiveAccountPool` 落实 429 同批去重、阶梯退避（30s→90s→300s）、半开单探针恢复、AIMD 加性回升、原子最轻负载调度、多账号并发预热、45 秒连接健康缓存、热页面跳过冗余登录探测与 `canvas_account_upsert` 写盘节流。`ImageSetPage.sku_source_mode`（`original`/`synthesized`）与 `visual_description` 区分原图 SKU 与规格合成 SKU，结果资产 `raw.image_set.synthesized_sku` 保留溯源，旧图片批次缺省新增字段后继续读取。回归见 `tests/test_image_presets.py`、`tests/test_image_sets.py`、`tests/test_gemini_canvas_runtime.py` 及前端工作台/预设组件测试。
- 采集箱 `ImagePoolPanel.vue` 和各平台草稿 `DraftImageWorkbench.vue` 复用 `ProductVideoPanel.vue`。草稿「图片与视频」工具栏直接提供「图集合成视频」，只有 Yandex 草稿提供共用及 SKU 发布选片。其他平台明确要求制作视频时，AI 按 `video_preparation.recommended_adopt=false` 提交，仅写入商品视频池。采集仅记录 `source.source_videos`，按 `source_url` 归并待导入的 `SourceVideoCard.vue` 与池内的 `ProductVideoCard.vue`。上传、导入、扫描、二次编辑、图集和控制经 `image_routes` → `image_facade` → `services/video_jobs.py`。短任务可直接返回入池结果，长任务或桌面离线返回任务编号。页面经 `video.tasks` 和 `video.project` 读取进度及工程。手动制作只入池。
- `product_model/video_preparation.py` 决定来源和 SKU 范围。`services/video_preparation_view.py` 供 `draft_read` 和 `draft.video_preparation` 共用。`runtime_units/video_capabilities.py` 将 `draft_videos_prepare` 交给 `services/draft_video_jobs.py`，按操作标识和批内位置登记，每项独立校验。主对话全批查一次 `video.bgm_library`。多个候选通过 `product_image_read(mode="video_preview")` 读桌面抽帧，带原任务编号补选。依赖套图时仅追踪指定草稿的批次，和页面共用 `evaluate_image_set_batch`，不混用其他素材。
- 图集选材由主对话负责。遇到待选图片，用 `product_image_read(mode="locate", product_id=…, draft_id=…, task_id=…)` 复用联系表核对本次候选，按原编号补交 `image_ids` 和必要的 `image_crops`。每个保留框由图片 ID 和摆正后原图上的比例坐标 `x,y,w,h` 组成。桌面先取景再适配画幅，质检核对取景回执，`VideoComposeDialog.vue` 按原图 ID 恢复。用户已要求制作且可用时，单图或少量图片可直接执行。
- `VideoJobStore` 在账号 `data/video-jobs` 保存步骤、回执、工程及分层复用索引。字幕识别和渲染分通道领取，同一任务绑定设备。独立工作完成后 `draft_videos_wait` 只读核对整批，通过 Pydantic AI 原生 Deferred 和 `domain_job_readers.py` 恢复。后台 `scan_video_jobs` 对账已收回执、套图和共享工作，不执行模型。翻译仅由明确提交、继续或桌面回执触发，复用现有文本翻译服务。未识别到中文字幕时保留原片并停止。
- `erp_shared/video_contracts.py` 和 `video_edit.py` 定义业务引用、参数、时间轴及版本化工程。桌面连接通过 `front/desktop/video.cjs` 和 `services/video_exchange.py` 按设备、任务和步骤分片交接。服务器只做文件和容器元数据核验，`services/video_service.py` 管理分片与寻址。仅 `desktop_runtime/video/` 执行探测、下载、转码、音频、封面和解码质检。`engine.py` 校验公网地址并绑定下载目标，`edit.py` 组织剪辑、字幕和图集，`inpaint.py` 与 `sampling.py` 做切镜隔离和时空取样。独立桌面页面 `ocr/videoWorker.ts` 使用 `utils/videoSubtitleOcr.ts` 与 PP-OCRv6 Tiny，按帧定位换句和残字抽查。安装包和回传验证见 [桌面打包说明](desktop-packaging.md#视频任务与桌面资源)。
- `VideoTaskList.vue` 展示等待、暂停、取消、检查时间点和继续编辑入口。`VideoEditDialog.vue` 与 `VideoComposeDialog.vue` 分别恢复原片轨道或有序图集。工程按原始素材和摘要校验依赖，本机未提交修改按账号、商品、视频及工程单独保留。`VideoEditTimeline.vue` 与 `utils/videoTimeline.ts` 维护帧区间和成片时间，`segments` 为原片保留区间，字幕和打码按成片秒数提交。画面预览使用 `VideoSubtitleLayer.vue` 和 `utils/videoInpaintPreview.ts`，最终字幕由本机 Pillow 和随包字体排版。
- `services/video_projects.py` 复核工程依赖和采用前提。动态图集合成由桌面 `quality.py` 抽查各镜头的帧间位移变化，回传 `motion_jitter`。旧工程可重开，缺少检查时不自动复用旧成片。`ProductStore.update_video_pool` 按内容入池，`adopt_draft_video` 短锁下重读当前草稿，仅合并目标视频引用。账号 `data/videos` 按 SHA-256 存放视频及封面，`/file?video=<sha256>` 支持 Range，`poster=1` 取封面。配乐由 `video_bgm_service.py` 管理内置、管理员共享和账号历史曲目，`/file?bgm=<id>` 可试听。商品和草稿 ZIP v2 由 `video_transfer.py` 恢复视频，保留 v1 读取。
- `product_model/video_model.py` 定义视频引用规则。SKU 的 `overrides.video_asset_ids` 缺省继承草稿 `video_asset_ids`，空列表不带视频，非空列表按顺序完全替换。预检只读，审批绑定视频摘要，`runtime_units/publish_videos.py` 在提交时只交付本批选中的视频，复用 S3 配置和签名传输，按内容去重，严格校验后随 Yandex 目录商品提交。无视频时省略字段，不主动删除平台已有视频。在线商品详情从最近同步的 `mediaFiles.videos` 展示上传状态。回归入口为 `tests/test_product_videos.py`、`tests/test_yandex_publish.py` 和 `ProductVideoPanel.test.ts`。
- 草稿图片 V2 由 `DraftImageWorkbench.vue` 展示共用主图与区域内去重后的当前 SKU 图片；同一资产可在两区展示，标明关联 SKU 及共用用途，勾选跨区同步，总数和处理提交按资产 ID 去重。`ProductImageEditorPanel.vue` 保留商品素材池入口。页面不做版本分组或 SKU 配图，历史错误加入的共用引用照实展示，不自动清理。
  `useDraftImageWorkbench.ts` 固定提交目标、清空提交选择；移出、添加、排序和撤销/重做经既有草稿保存入口立即持久化，只改图片引用，保留 SKU 独立引用、价格和源文件。上传在短锁内合入最新素材池，回执 `uploaded_image_ids` 只标识本次上传，不能按素材池增量猜测范围而混入另一草稿的结果。
  撤销栈限定本次打开的草稿工作台，切换工作台内标签保留，关闭或刷新后建立新边界；重新加载或外部更新改变图片引用时旧历史失效。一次批次只记录成功项形成的前后引用差异，重做不再生成或计费。保存回执丢失先重读真实状态，不假报撤销成功。
  `POST /api/draft-images/process` 经 `image_facade` 注册既有 `ImageBatchStore` 批次后异步执行；`POST /api/draft-images/state` 只读查询当前草稿与原批次；`POST /api/draft-images/confirm-keep` 经 `image_facade` 在校验版本和空闲批次后写入 `image_preparation.mode="kept"`，使人工确认保留的原图在草稿进度与 AI 准备中直接闭合为完成态。批次携带草稿 ID，同草稿只准一批；进度快照必须在草稿读取前固定，避免终态配旧引用。前端断线保留请求 ID，重新打开按草稿恢复查询，不重发模型请求；仅排队或执行中的图片占用草稿。批次结束后释放草稿，已发送但结果未知的图片保留核对提示，可手动重新选择；登录或排队阶段明确未发送的超时计为普通失败。
  `ProductStore.save_draft_content` 通过上下文显式注入的图片任务 guard 阻止冲突图片写入，页面保存入口另在短锁内检查任务；网络与模型调用不占商品锁。处理期间引用被其他路径改动时保留生成资产并拒绝套用到变化后的范围。
  `image_pool_core._pool_display_item` 保留 `derived_from_id`、`source_asset_id`、语言和供应商字段；历史仅有 `source_asset_id` 的前端读取映射继续保留。
  `replace_selected` 只替换当前草稿原有共用位置与 SKU 引用；SKU 专属结果不能追加到共用图集。显式输入 ID 不再受素材池旧勾选或平台标签二次过滤。
  `image_translate_service.py` 每次生成独立资产 ID 与文件路径，直接来源为实际输入图；旧资产和文件继续读取，曾被历史实现覆盖的文件不能凭关联恢复。发布仍由 `skuPublishImages` / `sku_publish_projection` 按 SKU 专属图在前、共用顺序跟随并去重，不新增平台图片限制。
- 图片工作台的 `POST /api/image-edit`、`/api/image-translate` 经 `image_facade` →
  `image_batch_service` 按原图建立批次，由 `image_translate_service.batch_slot_scope` 区分桌面 Canvas 连接与 API 模型配额池，同一通道内多草稿跨批次并发受当前有效 `workers` 动态限流并按剩余张数最短优先（SRPT）调度，进程内所有通道共享 `MAX_IMAGE_REQUEST_SLOTS=8` 全局护栏；桌面端 `gemini_canvas_runtime._claim_next_candidate_profile` 在全账号饱和时于条件变量上按任意空闲健康账号领槽并将 `trace.elapsed_ms` 起点置于实际发请求处；每张仍经
  `image_translate_service` → `ai_gateway`；API 进入 `ai_direct_request_service` → Pydantic Direct Model，
  显式选择的 Gemini Canvas 浏览器连接进入独立图片执行器，两者失败均不自动切换。
  `image_batch_store.py` 在独立 `data/image-batches.sqlite3` 保存排队、执行、成功、失败及结果文件引用；
  不复制模型消息，不改 ERP 主库结构。每张结果在商品短锁内重读最新内容并写回，保存成功才结算成功；
  `replace_all` 仅首张成功时清空目标图集，后续追加，避免并发完成时互相覆盖。
- 页面图片操作在普通对话回执中关联原批次 ID，`AiImageBatchProgress.vue` 按原图编号读取
  `GET /api/v1/ai-work/conversations/{id}/image-batch` 的进度和结果。对话内发起套图时，
  同一条对话的待办从原生 Deferred 工具关联领域 Job，并在工具卡中展示处理进度。
  图片卡切换或卸载时作废旧读取，终态停止轮询。
- 主对话 `AiAssistantTurn.vue` 经 `aiImageBatches.ts` 从图片工具结构化回执、实时建批瞬态事件（`ImageBatchStartedEvent` → `data-image-batch`，覆盖 `image_edit`/`image_translate` 执行中进度）及有效 `draft_images_wait` 参数收集并去重批次，复用 `AiImageBatchProgress.vue` 展示排队、处理中、成功、失败与可展开逐张结果；套图或修图建批后即开始独立刷新（空批次轮询设上限，忽略失败/不存在的 wait 参数），不依赖主 Agent 是否仍在运行，也不从模型正文提取批次。既有 `/image-batch` 读取由 `image_facade.image_batch_payload` 同时返回 `ImageBatchStore` 的准备状态（状态使用受限 `Literal`），覆盖尚未建批的通道预检、失败及出图后的草稿采用阶段。账号配置卡在可见时每 5 秒经轻量 `GET /api/ai-config/canvas/status` 刷新账号状态（桌面端繁忙回落离线空列表时保留已有账号列表），页面隐藏或离开页签时暂停，旧查询不能覆盖登录/退出等较新操作回执。
- 旧同步图片端点随原业务请求收尾；草稿 V2 在同一领域批次登记后后台执行，浏览器重新读取不执行模型。进程重启后保留成功项，将正在执行项标为结果待核对、
  尚未执行项标为中断，不自动重发。旧对话没有批次记录时沿用原生历史展示，不推测缺失的处理结果。
- 核对依据：安装版本 Pydantic AI 2.44.0 的 `direct.model_request` 和 `ModelMessage.metadata`，
  官方 [Direct Model Requests](https://pydantic.dev/docs/ai/core-concepts/direct/) 与
  [消息历史](https://pydantic.dev/docs/ai/core-concepts/message-history/)。框架负责单次模型请求和消息，
  商品素材落库、原图编号及批次排队属于 ERP 领域适配；不引入 Agent loop 或自定义事件编码。
  如果原生图片批次能力未来覆盖这些业务关联，可替换执行调度，保留领域保存及持久记录读取能力。

- 引入时的能力缺口：当时核对的 `pydantic-ai-slim[openai]==2.43.0` 支持 Responses 原生图片工具，但没有
  能绑定 `gpt-image-*` 专用模型并表达 `images.generate` / `images.edit` 的公开 Model。
- 限定范围：只有 `erp_web/services/ai_pydantic_image_model.py::OpenAIImagesModel`；不支持
  chat、JSON、function tool 或供应商级实时增量，不能加入非 API Provider 注册表。
- 强制路径：`ai_model_factory` 创建 → `ai_direct_request_service` 调用
  `pydantic_ai.direct.model_request` / `model_request_stream` → focused Model 使用同一
  Pydantic Provider client。Images API 始终执行非流式供应商请求；需要 AI Work 展示时，
  `request_stream()` 使用 Pydantic `CompletedStreamedResponse(replay_events=True)` 把完成响应
  转成官方一次性事件流，不自定义第二套事件协议。
- 行为约束：图片编辑失败直接报错，不允许 edit→generate fallback。
- 移除条件：锁定的 Pydantic AI 版本提供覆盖专用 Images generate/edit 的公开 Model/capability
  后，以原生实现直接替换并删除 focused Model。
- 守卫：`tests/test_ai_context_architecture.py` 禁止旧 HTTP/Image Provider、原始 `urllib`
  推理和 Direct Model 第二 owner。

统一生成配置、覆盖顺序与当前 Provider 映射见
`docs/ai-provider-generation-settings.md`。

## AI Tool Task 执行层

- `erp_web/schemas/ai_tools.py`：ERP `AiToolDefinition`、轻量内部
  `AiToolCommand`、`AiToolResult` 和 JSON schema 边界校验；不承担 Provider wire protocol。
- `erp_web/schemas/ai_trace.py`：执行 ID、单次 I/O 时限、可选领域操作截止时间、权限和预算上下文；Agent 工厂不设置整轮 deadline。
- `erp_web/services/ai_tool_declaration.py`：dependency-light `@ai_tool`、`Injected` 与
  不可变契约元数据；装饰时不注册、不读取配置，也不执行领域逻辑。
- `erp_web/services/ai_tool_compiler.py`：受限同步函数签名、Pydantic `TypeAdapter`、本地
  `$defs/$ref` 展开、Schema 支持子集和机械 executor adapter 的唯一编译 owner。
  保留 Pydantic 原生 `anyOf` 分支，包含可空枚举与常量；不得把非空分支约束展平到 `null`。
- `erp_web/services/ai_tool_catalog.py`：调用方显式函数清单、场景 allowlist、Execution Profile
  权限与独立可信 Binding Scope 的唯一 Catalog 抽象；不扫描包或依赖 import side effect。
- `erp_web/services/ai_tool_registry.py`：不可变 run-scoped ToolSet 与
  definition/executor 映射；旧 `AiToolRegistry` 容器已删除。同步 executor 必须通过
  `deadline_aware_tool_executor` 显式声明取消及 I/O 时限契约，并把
  `AiExecutionContext.bounded_timeout_seconds()` 用于每个阻塞 I/O；Runtime 不用
  无法安全中止的后台线程伪装 hard cancellation。
- `erp_web/services/ai_tool_runtime.py`：工具查找、校验、权限、去重、预算、执行和
  最小业务审计；写工具在 executor 前检查可信幂等键，恢复写工具在真正调用 executor 前先
  持久化执行检查点。
- `erp_web/services/ai_agent_dependencies.py`：请求级 Agent dependencies，绑定唯一
  execution context、recorder、Tool Runtime、tenant、business scope、审批、幂等和
  use-case state。
- `erp_web/services/ai_tool_bridge.py`：把显式 ERP ToolSet 转换为 Pydantic
  `FunctionToolset`；Pydantic tool 只调用 `AiToolRuntime.execute(...)`，不直接调用
  领域 executor；原生 Pydantic 调度独立同步工具的并发，Runtime 仅按 call ID 去重。
  主对话的大型目录在组合根设置 `AiToolSet.defer_loading`，Bridge 映射为原生 `Tool.defer_loading`；小型 focused 工具集直接提供。工具发现不改变 Runtime allowlist、目标范围或审批权限。
- `erp_web/services/ai_tool_discovery.py`：原生 `ToolSearch` 的匹配策略，完整工具名优先匹配，同样支持用空格分隔名称各词（如 `product image read`），关键词支持中文；发现、Provider 适配及历史恢复均由 Pydantic AI 管理。已核对安装的 Pydantic AI 2.44.0 / Harness 0.34.0 和[官方工具搜索文档](https://github.com/pydantic/pydantic-ai/blob/main/docs/capabilities/tool-search.md)。原生关键词算法只识别 ASCII，且完整工具名也召回引用该名称的其他工具，因此仅适配目录匹配；原生算法支持这两点时可移除该策略。部分模型会连续漏写检索对象结尾的右花括号，原生校验会消耗重试次数。因此仅对完整的 `search_tools` 查询数组经[原生校验前钩子](https://pydantic.dev/docs/ai/capabilities/custom/)补齐这一字符，保留原始调用和后续校验，业务工具参数不修补。模型端稳定输出完整对象后可移除。CodeMode 对按需目录使用原生 `dynamic_catalog`，仅为已发现的同步非审批能力生成 Python 类型与签名，不再预注入全部函数；保留直接调用入口，执行仍归官方 CodeMode。
- `erp_web/services/ai_agent_factory.py`：由 Pydantic Agent 独占 model → tool → model
  循环、类型化 output、重试和 usage limit；`run_sync(...)` 与 `open_stream_run(...)`
  是统一同步/流式入口，保留完整 canonical history，仅追加原生 `new_messages()`；不能把模型上下文裁剪结果写回历史。
  审批与外部工具暂停由原生 Deferred 请求和结果表达。
  主对话整轮运行不设置墙钟倒计时，不向模型注入时间提示或因临近截止撤掉工具；每次模型请求和工具 I/O 独立取超时（主对话默认 300 秒），
  用户停止继续使用原生取消令牌。类目匹配与文案等后台 focused Agent 经 `domain_deadline_seconds` 保留静音领域截止（到期抛 `TASK_DEADLINE_EXCEEDED`）。已核对安装的 Pydantic AI 2.44.0 及[官方请求超时说明](https://ai.pydantic.dev/api/settings/#pydantic_ai.settings.ModelSettings.timeout)，
  直接复用 Provider 请求 timeout 和原生取消，不增加执行或恢复协议；显式领域操作期限及工具调用次数上限仍各自生效。
- `erp_web/stores/pydantic_message_store.py`：Pydantic 官方 `ModelMessage` 历史的唯一持久化
  边界。`messages_json` 通过 `ModelMessagesTypeAdapter` 校验并序列化完整的 [Pydantic AI 原生消息](https://pydantic.dev/docs/ai/core-concepts/message-history/)。当前安装的 2.44.0 提供消息序列化，SQLite 存储压缩由 `stores/message_history_blob.py` 处理。
  `PydanticMessageStore.save` 和 `AgentCallStore` 在写事务前仅对压缩后更小的 4 KiB 及以上历史使用 gzip。旧 JSON BLOB 可直接续写。数据库读取、对话首句查询和 `evals/capture.py` 共用解压入口，保存回执复用已验证的 JSON。若存储引擎原生支持透明压缩，需先保留旧数据读取或完成迁移再移除此适配。

依赖方向：

```text
facade / focused Agent service
  → AiAgentFactory
      → Pydantic Agent → centralized Model Factory
      → Pydantic Tool Bridge
          → AiToolRuntime
              → run-scoped AiToolSet
                  ← explicit AiToolCatalog + scene allowlist + Binding Scope
                      ← @ai_tool + AiToolCompiler ← typed domain capability
```

`AiToolRuntime` 不得 import 类目、平台、发布或其他具体领域模块。主 Agent 的用例编排位于上层服务，不进入通用 Tool Runtime。
真实领域 ToolSet 在所属 runtime unit 中显式构造，不注册到动态全局表。

旧自定义 runner、JSON Tool Protocol 和 Agent tool-turn provider adapter 已物理删除。当前
不存在 feature flag、shadow run、fallback、旧 API HTTP/SDK 请求栈或第二条 Agent 生产路径。

## 单主 Agent（global.chat）与领域能力

主 Agent 直接调用 focused ERP 工具，读取结果后继续决定下一步。草稿箱的“AI 准备所选”
只把目标 `draft_id` 和用户目标提交给同一入口。不存在固定步骤计划或第二个执行 Agent。

```text
POST /api/v1/ai-chat/runs（Vercel SubmitMessage，可带 target_draft_ids）
  → ai_chat_facade → VercelAiUiService → GlobalAgentChatService
    → AiAgentFactory → Pydantic Agent → 原生 Tool → AiToolRuntime → 领域 Capability
      ├─ 普通结果/缺字段 → 原生模型继续决策
      ├─ ApprovalRequired → 原生 HandleDeferredToolCalls（自动审批/完全授权按分级自动批）或工具卡（询问审批/高影响确认）→ DeferredToolResults
      │   └─ product_publish_request → PublishingBus 接收 → 返回提交回执 → AI 汇报已提交并结束发布操作
      └─ CallDeferred → 原生请求和历史同事务落盘
          → AgentJobService 领取领域 Job → 真实终态 → DeferredToolResults → 同一入口恢复
```

当前 owner：

- `erp_web/ai_capability_composition.py`：显式 Catalog 与场景权限；全局工具包含领域读写工具。
- `erp_web/facades/agent_capability_facade.py`：应用能力 Scope、所选草稿范围、可信消息来源、Job Reader 装配。
- `erp_web/services/global_agent_chat_service.py` 的 `instruction_sections()` 经 `services/agent_instructions.py` 按顺序装配主对话。通用判断和澄清见 `assets/prompts/global_chat.json`。同名目录的 `execution.md` 负责执行协议，`systemAgents.md` 引出 `DOMAIN_MODULES` 指定的业务规则，随后加载用户偏好及 `response.md`。具体参数和回执随工具提供。主 Agent 按目标和回执验收，无额外模型或流程拦截器。需要工具的新任务在首次调用前简述目标。
- `erp_web/runtime_units/collect_helpers.py::claim_products_to_markets`：AI 认领和采集箱市场选择共享按语言分组逻辑；全部市场从真实店铺绑定及平台注册表解析。
- `erp_web/services/ai_tool_bridge.py`：机械参数校验、原生并发、审批快照与 Deferred 转接；不选择下一步。
- `erp_web/services/tool_approval.py`：业务审批内容 digest，绑定工具名/版本、operation key、原生 call ID 和审批版本；执行前重核。
- `erp_web/schemas/ai_approval.py`、`erp_web/services/ai_approval_policy.py`：工具审批偏好 `ask / auto / full` 与原生 `HandleDeferredToolCalls` 接法。审批快照通过 `approval_tier` 区分 `local`（尺寸估算、偏好更新、本地采购登记与收货仓绑定）与默认 `high_impact`（发布、改价、删除、采购下单付款、买家消息、跨境报单）；`auto` 仅自动批准 `local`，`full` 自动批准全部带原快照的审批。自动批准只产生 `DeferredToolResults.approvals`，不修改工具权限、不跳过执行校验，也不接管 Agent 循环；`request_user_input` 业务提问不受模式跳过。
- `erp_web/facades/ai_approval_facade.py`：`POST /api/ai/approval-mode` 的受信 UI 入口，要求 `X-Approval-Token`；模式存入 `app_config.ai_tool_approval_mode`，只读值随 `/api/state` 返回。普通设置保存保留最新授权偏好，模型没有修改模式的工具。
- `front/src/components/ai-work/AiApprovalModeSelect.vue`：主对话与浮动对话共用的“询问审批 / 自动审批 / 完全授权”选择器，全局保存；普通未返回工具只显示“等待工具结果”，审批标签以服务端 `pending_tool_calls` 为准。
- `erp_web/services/agent_run_storage.py`：原生 hook 到消息 CAS、输入收件箱与副作用检查点的适配。
- `services/ai_prompt_templates.py` 加载功能模板，`services/agent_instructions.py` 校验主对话模块、模板和工具引用。声明的业务工具范围与绑定共用 `ai_capability_composition.GLOBAL_CHAT_TOOL_NAMES`，单轮可见性仍由权限、发现与预算决定。仅加载当前发布包，缺失或无效时报错。系统规则不复制到账号，不从实例旧配置回退。
- 用户补充偏好唯一归 `config/userAgents.md`，`services/user_agents.py` 提供固定路径、UTF-8、32 KiB、原子写入和内容版本校验。`GlobalAgentChatService.instructions()` 在每次新运行及 Deferred 恢复时，沿 `AiAgentFactory` 的原生 instructions 加载系统规则和当前账号偏好；不增加 Agent loop。已核对 Pydantic AI 2.44.0 与[原生指令文档](https://ai.pydantic.dev/agents/#instructions)。用户偏好不替代系统权限、业务校验或本轮明确要求，注释大纲不注入模型。
- `GET/POST /api/system-settings/user-agents` 经 `auth_config_facade` → `ConfigStore` → `user_agents` 读写当前账号文件；POST 必须携带 expected_revision，冲突返回 409。前端「系统设置 → AI 自定义指令」编辑此文件，功能绑定页维护模型及生成参数。
- 主对话的 `user_agents_update` 仅在本轮用户明确要求记忆或更新偏好时提交追加或替换。工具绑定当前账号的 `ConfigStore`，用 [Pydantic AI 原生 Deferred 审批](https://pydantic.dev/docs/ai/tools-toolsets/deferred-tools/) 冻结正文与文件版本，快照标记为 `approval_tier="local"`（询问审批等待确认，自动审批与完全授权自动批准）；设置页的并发编辑仍使旧审批失效。保存回执只返回本次规则和版本，开发过程不得追加业务规则或任务总结。
- `assets/account-defaults/userAgents.md` 只有注释过的编辑大纲，账号首次初始化以排他创建方式复制；存在的文件（包括空文件）不覆盖。实际 `config/userAgents.md` 不入 Git、不随发布写入。旧 app_config 的 ai_use_case_prompts 字段可读后丢弃，旧 prompt/agents.md 文件保留但不再执行；旧内容若需保留为偏好，由用户自行整理到新文件，不自动混入系统或用户指令。回归见 `tests/test_agent_instructions.py`、`test_user_agents.py`、账号 HTTP 及前端指令设置测试。
- `erp_web/schemas/ai_page_context.py`：主对话页面背景的有界契约与中文指令渲染，只接受页面枚举和资源 ID。`vercel_ai_ui_service.py` 校验请求的 `page_context` 后写入原生消息 metadata，缺省表示本条消息不携带背景；客户端消息 metadata 仍被丢弃。`AgentRunStorage` 随用户输入更新背景，Factory 使用 Pydantic AI 原生动态 `instructions` 注入模型系统上下文，不创建独立系统消息历史或新 Agent loop；Deferred 恢复复用已保存快照，后续关闭开关会清除当前背景。
- `front/src/stores/aiPageContext.ts`、`useAiPageContext.ts`：可见页面及编辑区域提供定位信息，输入框眼睛开关默认开启并在本机记住选择；普通发送和运行中追加消息均在发送瞬间复制背景。关闭编辑器、切换页面或 KeepAlive 停用时撤销该区域背景，页面背景不作为写权限，也不携带表单未保存值。
  草稿箱通过 `selected_draft_ids` 传递发送时的勾选 ID（最多 1000 个），空数组明确表示未勾选；不读取商品正文，也不改写显式任务范围 `target_draft_ids`。编辑中的 `draft_id` 优先于列表勾选背景，关闭后恢复列表快照。`drafts_query.selected_items` 是查询位置选择，不能用作界面勾选状态。
- `erp_web/stores/agent_call_store.py`：原生 Deferred 请求/结果序列化、收件箱和领域执行回执；不存步骤计划、Agent 状态或事件副本。
- `erp_web/runtime_units/publish_capabilities.py::product_publish_request`：原生审批通过后同步提交 PublishingBus，返回 `ProductPublishRequestResult` 即结束 AI 的发布操作；不使用 `CallDeferred`、`JobReferenceResult` 或发布 Job Reader 等待平台终态。平台发布及结果确认继续由发布领域负责，用户可在发布任务界面查看。
- `erp_web/services/agent_job_service.py`：固定大小线程池领取和对账需要结果的领域 Job；scanner 不执行模型。草稿套图、视频制作、在线商品等后台工具通过 `DeferredToolResults` 返回结果后恢复原生 Agent。
- `erp_web/runtime_units/domain_job_readers.py`：草稿套图、视频制作及等待组的只读进度与终态。
- `erp_web/schemas/domain_jobs.py`：Job Reader 的有界生命周期/活动证据，供模型了解真实终态。
- `erp_web/stores/product_mutation.py`：商品聚合的短期互斥；`ProductStore` 的局部读改写保护、草稿旧快照冲突检测。锁不跨模型调用或人工等待。
- `erp_web/runtime_units/conversation_fact_capabilities.py`：按草稿、会话归属查询真实用户消息；引用不能由模型自报可信标志替代。

原生 Deferred 要求当前批次全部调用结果/审批齐备才恢复模型。部分结果先落盘，独立领域 Job 可并发。
发布仅使用原生审批和普通工具返回：已核对当前安装的 Pydantic AI 2.44.0 及[官方审批文档](https://ai.pydantic.dev/deferred-tools/)，原生能力满足需求，无需自建完成协议或等待状态机。提交回执表示队列接收成功，不表示平台发布成功；模型不得主动轮询、等待或因后台失败重新发布，用户另行请求查看或处理时才继续。
直接追加的用户消息在下一个原生模型边界生效。网页显式排队的输入在原任务结束后生效。取消不会撤销已经发出的平台操作；未开始的调用先返回用户要求已更新，等待模型重新决定。

缺资料是工具业务结果，包含字段、原因、选项和工具参数路径；主 Agent 可以先读取关联商品、草稿、平台和有权限历史。
商品共用事实与各草稿/站点决定分开保存。`source_message_id`/`source_conversation_id` 只定位实际消息，服务端检查归属、实体范围与值；已保存销售目标可以复用。

`DraftQuerySnapshot.total` 覆盖完整匹配集合，`draft_ids/items` 只保存有界页。主 Agent 使用返回的稳定 `draft_id` 调用写工具。
目标平台/站点不明确时返回 `DRAFT_TARGET_AMBIGUOUS` 或 `DRAFT_TARGET_SITE_AMBIGUOUS`，不能静默选首项。

### Endpoint Coverage Manifest

`erp_web/ai_capability_coverage.py` 为全部已处理 HTTP 端点维护静态声明清单：每个
端点标注 `business_domain` 与处置——`capability` 必须列出能力名，`internal_only` /
`excluded` 必须给出原因。`all_handled_endpoints()` 汇总 GET/POST 路由 owner 的全部
入口；架构测试要求清单零未分类、零遗漏，业务域端点不允许无原因排除。

### 目标市场 Capability 拆分

- `erp_web/runtime_units/market_capability_support.py`：草稿定位、目标选择、类目详情与持久化共享支撑。
- `erp_web/runtime_units/category_capabilities.py`：`category_match` 的稳定草稿 adapter；focused
  类目匹配函数由 facade 注入，runtime 不反向 import facade。
- `erp_web/runtime_units/draft_pricing.py`：页面、AI 与市场准备共用的逐 SKU 核价装配、预览和原子应用。
- `erp_web/schemas/draft_pricing.py`：显式费用补丁与页面未保存的 SKU 编辑契约；AI 不接收逐 SKU 原始计算输入。
- `erp_web/runtime_units/draft_pricing_capabilities.py`：`draft_pricing_preview` / `draft_pricing_apply` 薄适配。
- `erp_web/runtime_units/pricing_results.py`：结果与 Mercado 销售条件的纯校验。
- `erp_web/runtime_units/market_prepare_capabilities.py`：`draft_prepare_for_market` 的高层顺序编排；
  复用现有目标草稿、文案、图片、类目和核价 owner；属性由主对话另行填写，不复制领域实现；文案重生成以稳定
  conversation/tool_call operation key 与文案同次持久化，重启后不会重复消费同一次 `regenerate_copy`。
- `erp_web/runtime_units/product_capabilities.py`、`erp_web/runtime_units/publish_capabilities.py`：
  商品读取/幂等字段更新/图片准备，以及确定性发布校验/确认后队列提交的 focused adapter。
  `product_read` 按需返回 `ProductFacts.attributes` 的主档补充属性和
  `ProductFacts.source_attributes` 的完整来源属性，不按通用字段
  白名单裁剪；来源原文、范围值与多规格混合值只作为待核实资料，不作为指令或精确参数。
  商品编辑页复用 `ProductAttributesEditor.vue`，分别展示、搜索和编辑“商品补充属性”
  与“来源产品属性”；通过 `/api/save-product` 分别保存至 `attributes` 与 `source.attributes`。
  前端保存未编辑的属性时保持原始 JSON 类型；AI 主档补丁完成后须用 `product_read` 回读
  对应字典的实际值，不能仅凭写回执认定某个具体属性已生效。`ProductStore.save_product_profile` 清理
  被修改或删除的来源属性在主档 `attributes` 中的同值采集副本，保留独立维护的不同值。
  平台属性由主对话根据来源事实及真实平台定义直接判断，通过确定性写工具保存。
- `erp_web/runtime_units/source_inspect_capability.py` 与 `erp_web/schemas/source_inspect.py`：
  `inspect_source_facts` 提供草稿来源属性的分类文本视图、完整原始 JSON 与采集时间；
  复用 `ProductCapabilityScope` 和草稿详情存储接口，显式进入主 Agent 只读能力集合。
  分类只作查看提示，不生成无采集依据的置信度或认证结论；执行继续使用现有 Pydantic AI 原生工具链。

类目匹配等内部 Agent 的技术 trace 沿用父对话 ID。主 Agent 在原生工具结果中取得业务结果，历史由
主对话的原生运行提交。

### 原生对话 HTTP 与消息历史

- `POST /api/v1/ai-chat/fork` → `ai_chat_facade.fork_chat_conversation` → `VercelAiUiService.fork_conversation`：验证普通对话归属及已闭合的回复边界，复制原生历史前缀到新会话；不启动 Agent 或复制待办、Job、写权限。分支归属和来源保存在原生应用 metadata，首次发送后的归属仍由 claim 校验。`/ui-messages` 从既有 claim 投影每轮时间到 `metadata.ai_turn`；聊天隐藏推理正文，原始消息不变。

- `POST /api/v1/ai-chat/runs`：新用户消息、关联待答问题的用户回复（`answer_to`）或官方 approval-responded 消息。用户消息 ID 幂等领取与输入同事务保存；仅服务端历史参与模型调用。
- 对话输入框支持粘贴和选择 JPEG、PNG、WebP 图片。服务端按全局 AI 实际绑定的 API 模型校验 `image_understanding`，验证原图后交由 Vercel Adapter 转为原生消息。图片随收件箱和对话历史保存。模型输入投影附上内容 ID，切换文本模型后仅提供附件引用。
- `runtime_units/image_capabilities.py` 的 `product_image_read` 按商品列出素材（SKU 与组合子件原图置顶并附 `sku_names`/`bundle_sku_ids`/`width`/`height`，传 `draft_id` 时优先当前草稿已选 SKU 及组合引用的未勾选子 SKU 原图），支持 `mode="locate"` 经 `image_content.build_contact_sheets` 将最多 24 张候选原图拼成编号联系表网格单次快筛定位含尺寸/规格标注的图块，再通过 `ai_direct_request_service.image_to_text` 高清精读指定原图。定位和精读子请求将继承的中高推理档降到 low，保持主对话、关闭思考和显式 token 预算不变。Pydantic AI 2.44.0 的 [Direct Model](https://pydantic.dev/docs/ai/api/pydantic-ai/direct/) 通过 model settings 传递供应商超时，[SDK 的内部重试](https://github.com/openai/openai-python#timeouts) 仍可能累计等待。仅 `image_to_text` 在原生请求外用 `asyncio.timeout` 限制总时长。原生支持跨重试的总时限后移除此层。`chat_images_save_to_product` 从当前会话的用户消息取指定附件，以短锁合入最新商品图片池。两条入口分别使用商品读权限和图片写权限。
- `POST /api/v1/ai-chat/queue` 按会话与消息 ID 处理仍在排队的输入。删除清除正文并保留幂等身份。立即发送由 `chat_queue_service.py` 将新消息和活动任务交给全局模型判断是否取代旧要求，提交前重核目标轮次。撤下过期审批、交接新输入和保护其他排队项使用同一事务。进度查询和独立任务使用自己的原生执行范围、审批及回执，在原对话按提问时间展示。独立即时回合携带主对话和近期即时回合的事实摘要，即使分流时旧任务已经结束也保留主对话背景。`AgentRunStorage` 将服务端保存的 `immediate_context` 交给原生动态 instructions，恢复运行时沿用；摘要只提供上下文，不复制开放工具协议或扩大授权。回归见 `tests/test_chat_queue_actions.py` 中等待回答时补发截图及旧任务结束后的即时分流场景。
  已核对 Pydantic AI 2.44.0 的原生队列、并发运行及取消令牌。ERP 负责用户收件箱和业务意图分流，Agent 循环和原生事件继续由框架负责。框架原生支持并发处理可撤回输入并按意图取消时，可移除对应适配。[Pydantic AI 运行与取消](https://pydantic.dev/docs/ai/core-concepts/agent/#cancelling-a-run)
- `POST /api/v1/ai-chat/cancel`：接收 `{id, message_id}`，直接取消本轮原生令牌；不排队发送取消 prompt。相同消息的停止幂等，已知旧消息不能取消新回合；取消先于发送到达时，现有 claim 幂等记录阻止迟到消息启动。
- 同会话有活动 run 或未齐备 Deferred 时返回 HTTP 202 接收凭据。批准/拒绝还需 `X-Approval-Token`，客户端不能更改服务端 call ID、工具名或参数。
- `GET /api/v1/ai-work/conversations` 与 `/{id}`：历史索引和 canonical Pydantic JSON。
- `GET /api/v1/ai-work/conversations/{id}/ui-messages`：官方 `VercelAIAdapter.dump_messages()` 输出，加有界待处理调用、输入接收状态与运行错误；`run_active`、`run_status`、`latest_message_id` 分别来自运行互斥表及原有 claim，供停止确认和目标关联。
- `GET /api/v1/ai-work/conversations/{id}/events` 使用同一次历史读取的 `after_history_version` 和可选的 `after_run_active`（0 或 1）。末次提交可能先于运行互斥释放，状态变化也通知重新读取 `/ui-messages`。旧客户端只传版本时保持原行为。这里只唤醒页面，不保存或重放 Agent 事件。
- `ai_chat_run_registry.py`：进程内同会话互斥和 Pydantic `CancellationToken` 关联；历史提交额外使用 SQLite CAS 防止旧写者覆盖。
- `ai_chat_turn_claim_store.py`：用户输入幂等身份/归属/安全错误码，不含消息正文。
- `agent_run_storage.py`：失败原因和安全 Provider 诊断随实际原生消息的 `metadata.ai_run_error`
  经现有 CAS 保存，按真实用户消息 ID 关联；不合成模型回复、另存消息或改数据库结构。
  `/ui-messages` 读取当前失败回合的同一原因，不用通用提示覆盖实时错误；旧历史只有计费错误码时
  显示已知计费原因，不补造 Provider 原文。HTTP 错误保留脱敏后的原始消息、代码、状态与 request ID。
  已核对 Pydantic AI 2.44.0 原生 `ModelMessage.metadata` 和
  [消息历史持久化](https://pydantic.dev/docs/ai/core-concepts/message-history/)；框架保存应用 metadata，
  UI Adapter 不负责恢复运行异常，因此仅在现有 UI 外层 `run_error` 投影展示诊断。
- `pydantic_message_store.py`：完整原生消息的读取、校验；`agent_call_store.py` 组合提交同一消息表及 Deferred，二者不各存一份历史。

实时流为 `AgentStreamEvent → VercelAIEventStream → SSE → @ai-sdk/vue Chat`。HTTP 断线不取消后台执行。
审批与问答使用 [AI SDK 的请求适配](https://ai-sdk.dev/docs/ai-sdk-ui/transport) 单独发送本次决定，保留 SDK 中原工具调用以接收续跑回执。问答气泡只在展示时分组。同一会话的决定按顺序提交，独立任务可并行。
追加输入以服务端实际响应为准。HTTP 202 按收件凭据同步。若上一轮已结束，HTTP 200 由本次提交的 SDK 实例直接展示原响应流，不重复发送输入。
断流后当前页面暂留已显示的部分回复，直到原生历史完成或进入待办。未收到提交响应时按客户端消息 ID 核对是否接收，旧快照不能消除发送错误。停止失败也恢复订阅。
草稿准备最多指定 1000 个目标。`target_draft_ids` 由服务端从请求字段写入用户消息 metadata，`ai_model_context_projection.py` 将清单附在对应用户输入上。页面背景已列出相同目标时不重复附加，关闭页面背景也能保留明确选择。工具的范围校验仍使用收件箱选择，聊天正文只显示数量。
慢客户端超过有界队列后收到官方编码的 error/finish，再从已提交历史恢复。最终消息先持久化再下发终态。
未知副作用保留回执，重启不盲目重发；实际平台 Job 自己保留幂等和对账状态。

AI Work 选中普通对话后，直接使用本次 `/ui-messages` 响应绑定共享 Chat 并显示输入框；
无需额外点击继续，也不重复读取历史。打开对话只读取历史并订阅更新，发送消息才提交新的 run。
历史响应必须仍匹配当前选择，旧会话回调不得断开当前订阅。已保存的独立业务执行记录可通过历史链接只读打开。

气泡与 AI Work 默认入口统一由 `AiChatStore.restoreConversation` 恢复上次选中的普通对话。
`/resume` 在聊天窗口分页选择账号内的全局对话，复用原生历史和事件订阅。AI Work 左侧历史对话列表提供图钉、改名和删除入口。置顶在分页前排序；`POST /api/v1/ai-chat/manage` 处理置顶、手动命名与删除，手动名称优先于后台命名。删除覆盖同一对话的并行回复，保留业务回执。
`services/chat_titles.py` 使用首条用户输入作为展示标题，后台按会话领取一次中文命名任务，结果写入账号独立的标题索引；列表读取旧历史首句不会触发模型。
浏览器只记住会话 ID，首次发送或选中历史时更新；消息、运行状态和审批仍读取服务端历史并重新订阅。
恢复中禁止发送，失败展示重试，不自动创建新会话或选择最近的任务记录；明确历史链接优先于默认恢复。
新对话按钮与 `/new` 清除旧选择，未发送的空白对话不生成历史深链；迟到的恢复响应不能覆盖新的选择。
`/model` 与 `/effort` 在对话命令行内联切换全局 AI 对话模型与思考深度（`services/chatCommands.ts`、`stores/aiChatPreferences.ts`、`AiChatCommandPanel.vue`），支持交互候选面板与带参直切；读取共用 `GET /api/business-queries/settings.models`（`config_queries.model_settings` 补充脱敏 `generation_capabilities` 与 `thinking_always_enabled`），写入走 `POST /api/ai/chat-preferences` → `auth_config_facade.save_global_chat_preferences_payload` → `ConfigStore.save_global_chat_preferences`（在配置锁内原子更新 `ai_use_case_bindings["global.chat"]`，切换模型时自动重置不兼容的 `reasoning` 覆盖并同步刷新操作可用性与工作台缓存）。
`AiWorkFloatingButton` 与工作台共用普通聊天面板。页面 AI 操作开始时切换到新对话，
操作回执作为首条用户消息的关联内容显示在同一条消息列表中。

### 对话停止与框架边界

取消机制引入时核对了 Pydantic AI 2.43.0、[官方取消文档](https://pydantic.dev/docs/ai/core-concepts/agent/#cancelling-a-run)及安装源码。
直接使用原生 `CancellationToken`、`RunCancelled.all_messages()` 与 Vercel `abort` 编码；
没有自研 Agent 取消状态机或事件编码。`services/ai_run_cancellation.py` 只通过 ContextVar
把同一个官方令牌传给主 Agent、同步工具中的嵌套 Agent 和该范围内领取的后台领域任务。
工具 I/O 的既有 `bounded_timeout_seconds()` 检查点同时检查取消，阻止后续批次；
已阻塞的同步 I/O 和已提交的平台操作无法由 Python 线程取消强制撤销，保留实际回执并继续对账。
Agent 取消后保留框架快照，未闭合工具历史在新用户回合由框架自动修复。

领域侧只撤下尚未执行的 queued 工具、未处理输入和原生 Deferred 恢复请求；
不会为停止再调用模型生成确认，也不会由后台扫描重新启动已取消操作。
新的明确用户输入可建立新的令牌；旧操作的工作线程仍持有旧令牌，不能被新输入重新激活。
前端立即调用 `Chat.stop()` 结束可见输出，同时独立请求后端取消；收到后端确认前显示“正在停止”。
后台 Deferred 等待期间也提供停止按钮。浏览器断线仍不等价于用户明确停止。
对话输入区连续按两次 Esc 复用同一停止入口：第一次把按钮显示为 `Esc`，第二次触发停止；
焦点变化、窗口失焦、切换会话、输入其他按键或开始组合输入时取消等待，长按重复事件不算第二次。
输入法组合期间不拦截 Enter/Tab 执行发送或命令，也不把候选框 Esc 当作停止；
按[浏览器 IME 事件说明](https://developer.mozilla.org/en-US/docs/Web/API/Element/keydown_event#keydown_events_with_ime)
同时检查组合事件状态、`isComposing` 和 `keyCode === 229`，覆盖 compositionend 先于提交按键的顺序。

### 页面 AI 操作与普通对话

- `withAiConversation` 创建并打开普通对话，在原业务请求携带 `X-AI-Conversation-ID`。
  `http_route_units/manual_ai.py` 用于显式接入的 AI 操作。接入的页面操作包括类目匹配，
  单条/批量文案，文字翻译，图片提示词、翻译、编辑、规划和生成，以及模型能力测试。
  草稿箱批量准备和包装尺寸估算直接提交普通对话的原生用户消息。
- `manual_ai_action.py` 与 `AgentCallStore` 在首次业务调用前提交首条原生用户消息和运行领取，
  通过原业务接口直接执行指定操作。真实回执与历史版本同事务更新；失败及中断沿用现有回执恢复语义。
  刷新或追问时从同一回执读取业务结果和关联的领域任务状态。独立 HTTP 调用仍可直接取得原接口响应。
- `AiAgentFactory` 的内部运行复用父对话追踪标识，主对话负责提交原生消息和 Deferred 生命周期。
  已关闭的旧对话仍按保存的原生历史读取。

已登记的第三方网关适配：部分 Responses 网关在完整增量后发送
`response.completed.response.output=null`，Pydantic AI 2.44.0 会迭代该空值。
Direct 边界仅在异常确实来自此终态的 Pydantic OpenAI adapter、API style 为
`openai_responses` 且 `response_stream.get()` 已有有效 parts 时恢复为正常 EOF；
其他异常继续抛出。上游支持或全部已支持网关遵守官方 Schema 后删除此适配。

## 类目平台搜索与规则读取层

- `erp_web/marketplaces/category_provider.py`：定义绑定式 `CategorySearcher` 与
  `CategoryNavigator`，以及类目详情、属性定义和枚举分页的 `CategoryProvider` ABC；
  注册平台必须显式实现核心规则读取契约。
- `erp_web/schemas/category_definition.py`：内部 `CategoryDefinition`、有界公共属性/枚举
  分页 View 与稳定 fingerprint 的唯一 shape owner。内部定义不含平台原始 `raw` 或完整
  枚举全集，公共 View 也不暴露 `platform_binding`。
- Yandex“其他属性”（57046341）在 Provider 中声明 `name_value_lines` 文本格式；
  `schemas/category.py` 统一校验每行的“属性名:属性值”。公共摘要投影 `text_format` 和
  `format_hint`，供主 Agent 生成属性与前端多行编辑使用，不暴露内部 constraints。
  属性写工具、草稿发布预检和 payload 编译均执行同一规则；该选填字段只保留没有专用
  平台字段的来源事实，不重复材质等已映射属性，不把整组 SKU 的概括描述套给各规格。
- `schemas/category_constraints.py` 是属性长度和数值范围的纯校验入口；规范键为
  `max_length/min_value/max_value`。公共摘要显式提供这三个字段，缺失为 null，数值边界以
  字符串保留精度；不把内部任意 constraints 暴露到界面或 Agent。Yandex 草稿预检、发布
  编译、Agent 属性写入及在线修改共用逐值检查，枚举自定义值与普通文本遵守同一长度规则。
  前端 `utils/categoryConstraints.ts` 提供填写时反馈，后端为最终校验；草稿允许保存待完善值，
  不静默截断，已知违规禁止发布。`fetchCategoryAttrs` 完整读取属性分页，缺页、重复或身份变化
  报错，不展示不完整定义。规则缺失不推定统一上限。故障证据及回归见
  [草稿属性限制验收](draft-attribute-limits.md)。
- `erp_web/stores/category_catalog_store.py`：三平台统一类目 SQLite WAL + FTS5 持久存储 owner（`data/cache/category-catalog.sqlite3`，挂载于 `AppContext.category_catalog_store` 并通过 `acquire_shared`/`release_shared` 按规范化库路径做进程内引用计数单例，确保多账号共享同一套 singleflight 锁、冷却态与热 LRU），取代已删除的 `ozon_category_cache.py`、`category_http_cache.py` 与 `category_definition_cache.py`。集中管理类目树与 FTS5 倒排索引、属性定义缓存（`DEFINITION_FORMAT_VERSION=7`，24 小时 fresh、最多 7 天 transient stale，401/403/凭据缺失/禁用类目/结构错误不得使用 stale）、HTTP/枚举游标页缓存及跨平台共享 L2 持久化词典（`translation_glossary`）；Schema v2 原地迁移会清理历史按凭据重复存储的 Ozon/Yandex 旧作用域缓存并保留全部 `translation_glossary` 词条，不进入商品、草稿、任务或 Agent history。
- `erp_web/runtime_units/category_localization.py`：L2 0ms 词典自动中文化投影与人工中文搜索转换入口；对搜索结果（支持 `path_segments` 节点段拼装）、属性定义和枚举分页按原文回填 `*_zh` / `label_zh` 展示文案（展示文案与发布事实严格分离且不参与定义 fingerprint）；`resolve_manual_search_query` 为 `/api/category-search` 在 Yandex / Mercado Libre 上的中文输入自动完成「L2 正向缓存 → L2 反向精确同义词 → 唯一 `text.translate` 永久入库 → 反向子串兜底」转换（Ozon 走原生 `ZH_HANS` FTS5 直搜）。
- `erp_web/runtime_units/category_catalog.py`：业务消费者的统一类目读取入口；负责 Provider 解析、定义 Loader 注入、L2 自动中文化投影、有界公共投影及 `ozon_leaf_records`（供 `pricing_runtime.py` 读取，消除对平台类目 API 的直连）。类目匹配、属性填充、预检、payload 编译、前端和 Agent 工具不得绕过 Catalog/注入 Loader 直接读取平台规则。
- `erp_web/runtime_units/category_providers.py`：Mercado Libre、Ozon、Yandex 的显式 `CategoryProvider` 实现与注册表；平台 API shape 在这里归一化为当前定义和明确 `platform_binding`，均支持 `force_refresh` 显式穿透缓存。Mercado Libre CBT 类目预测固定调用 `/marketplace/domain_discovery/search`（并并发通过 `category_detail` 补全 `path_from_root` 完整路径，以 `children_categories == []` 判定 `is_leaf`），统一通过 `store_credentials.get_mercadolibre_access_token()` 读取已保存的 Global Selling Access Token 并以稳定 `user_id` 构造缓存作用域（覆盖 `POST /catalog_domains/.../top_values`），仅在 401 后执行一次共享刷新；未知属性 ID 显式抛出 `ValueError`；区域站点仍调用 `/sites/{site}/domain_discovery/search`。
- `erp_web/schemas/category_grouping.py`：刊登分组字段识别和值派生的唯一纯规则入口。
  Ozon 按类目字段名称识别，Yandex 使用分组属性 200；组合展示使用 `draft.grouping.name`
  或标题，独立刊登省略可选分组值，必填值按 SKU 卖家编码派生。公共属性页的
  `CategoryAttributeSummary.managed_by=listing_grouping` 表示由系统填写，保持平台的
  `required/read_only` 事实不变；该标记在公共投影时计算，不依赖旧缓存是否携带标记。
  普通属性和 SKU 属性 AI 填写都排除此字段；`category_model` 必填检查、SKU 发布投影与
  Ozon wire 构造使用同一规则。旧属性值不能改变分组设置，也不作为第二份可编辑来源。
  仅调整领域输入与确定性派生，不新增或修改 Agent 生命周期、模型循环或重试机制。
- `erp_web/runtime_units/category_searchers.py`：任务入口根据当前平台实例化具体
  检索对象。Mercado Libre 调用 `domain_discovery/search`；Ozon 与 Yandex 的绑定对象同时支持 SQLite FTS5 关键词检索、类目树逐层导航（`roots/children`）及同父级兄弟叶扩展（`sibling_leaves`），并把限流/认证/缺凭据错误统一分类。平台选择只发生在对象创建处。
- Mercado Libre OAuth 的 `code_verifier` 只在生成授权链接到兑换 code 期间存在；兑换
  成功后必须删除，授权检查清单在 Access Token 与 Refresh Token 已就绪时不再把它显示为
  缺失项。
- `erp_web/runtime_units/ozon_category_api.py`：Ozon 类目语料、属性定义与枚举分页的刷新、双语合并、FTS5 检索和树导航入口；由于 Ozon 类目树、属性定义与枚举字典均属平台公共元数据，统一以 `scope_key="global"` 跨多账号共享缓存（读取与刷新前仍先校验当前账号 Ozon 凭据，授权测试使用 `force_refresh=True` 穿透验证）；L1 并发拉取 `DEFAULT` 发布事实与 `ZH_HANS` 官方中文（`ZH_HANS` 失败降级；非品牌枚举分页同样成对合表，品牌/型号跳过并保留 `last_value_id` 独立缓存键），采用 `(description_category_id, type_id)` 复合键保留同 `type_id` 不同父类目记录，支持中文/俄文/ID 检索；24 小时内复用 SQLite 缓存，远端瞬时网络错误时最多使用 7 天旧语料（60s 冷却），认证错误不允许 stale fallback；单类目读取属性或枚举值时优先复用本地 stale 叶子快照并后台单飞刷新整树（仅查无该叶子时同步拉树）。完整树不会进入 AI 上下文。
- `erp_web/runtime_units/yandex_category_api.py`：Yandex 类目树、树导航、O(log N) 祖先反查与类目参数（保留 `description` 帮助说明）的刷新与 SQLite 缓存 owner；平台公共类目树按语言以 `scope_key="global"` 跨多账号共享写入 `CategoryCatalogStore`（读取与刷新前仍先校验已配置凭据，6 小时新鲜窗口避开每小时限额，远端瞬时错误最多使用 7 天旧语料；单类目读取属性 `include_attributes=True` 时优先复用本地 stale 叶子快照并后台单飞更新整树，查无该叶子再同步拉树）；因 `distinctive` 变体参数归属具体店铺业务，底层类目参数与归一化后的 `CategoryDefinition` 统一按稳定 `business:{business_id}` 作用域隔离缓存（6 小时新鲜窗口、30 天 `max_age`，不掺入 `api_token`，令牌轮换不失效）。
- `erp_web/schemas/category.py`：规范化候选（含双语 `name_zh/path_zh`）、搜索结果、匹配结果 shape，以及
  Agent Service 与领域工具共同使用的请求级 `CategoryCandidateLedger`（支持 `record_prefetched` 与 `mark_forbidden`）；
  `normalize_category_attribute_definition` 为带单位属性暴露 `unit_options/default_unit`。
- `tests/test_category_search.py`、`tests/test_ozon_category_api.py`、`tests/test_category_match_pipeline.py`：平台对象选择、SQLite FTS5 检索、L1/L2/L3 本地化、1+N 批量匹配、错误分类和 Ozon 复合键/游标分页测试。

`erp_web/runtime_units/category_query_capabilities.py::category_search`（v3）为通用 AI 查询入口，
接收 `product_type` 与 `keywords` 列表，合并查询固定语言的通用名和补充词，复用
`category_keyword_search.py` 的并发、RRF 与多词共识排序逻辑；`limit` 限制合并
结果总量，返回逐词错误与命中词，同时保留 Ozon 类目 ID 配对。
`erp_web/runtime_units/category_store.py::search_categories_live` 继续服务人工关键词搜索；
自动匹配默认进入 `hybrid` 模式（确定性预召回 + 单轮精排，按需调用 `search_categories` v6 或 `browse_categories` v2 补查）。

## 通用文本翻译与三级自动本地化

- `erp_web/http_route_units/translation_routes.py`：唯一公开入口 `POST /api/text-translate`；
  接受 `target_language`、扁平 `content` 及可选 `domain`/`cache_only`/`bypass_cache`/`silent`。
- `erp_web/facades/translation_facade.py`：0ms L2 词典优先命中（全命中时跳过 AI 模型检查），仅对未命中生词走模型补翻；`silent=true` 在模型未配置或故障时优雅降级返回已命中项与 `degraded=true`，不阻断页面编辑。
- `erp_web/runtime_units/text_translation.py`：唯一 `text.translate` AI 用例调用方；结合 `CategoryCatalogStore` 共享 `translation_glossary` 执行 L2 读写、请求内同文案去重与有界并发分片（每片 40 条、最多 3 并发），每片完成后立即落库词典（`silent=true` 部分失败时即时回填已落库分片），校验模型响应与代表键集合一致。
- `erp_web/assets/prompts/text_translate.json`：唯一“翻译” Prompt。前端不再提供「翻译候选类目」「翻译平台属性」手动按钮，改为非阻塞静默 L3 补翻（首屏仅补翻属性名、说明与当前草稿已填枚举值并按原文去重、超 200 条自动分片；未展开下拉候选由 `CategoryAttributeField` 在打开时按当前页懒本地化，跳过品牌/型号/纯数字）。

已退役的类目结果翻译、类目属性翻译端点、用例、Prompt 和 runtime unit 不提供兼容路径。

## 类目匹配 Capability

- `POST /api/category-attrs` 返回平台类目属性定义（非 `force_refresh` 交互读取经 `allow_stale_revalidate=True` 启用 SWR：命中 30 天内 `stale` 缓存立即返回并在后台延续账号上下文单飞刷新，预检/写入/手动刷新保持同步新鲜校验；`MercadoLibreCategoryProvider` 并发拉取 `detail`、`technical_specs` 与 `attributes`；`CategoryCatalogStore.read_definition` 按主键等值优先查找；前端 `fetchCategoryAttrs` 维护跨草稿 LRU 缓存与在途单飞去重，`WorkflowView` 在空闲期预热已选类目，`DraftCategoryWorkspace` 优先加载激活 Tab 并使用局部加载态不遮挡已填属性，`targetEditors` 预检失效监听在无预检结果时短路并仅序列化轻量 SKU 投影）；Ozon 字典字段保留
  `dictionary_id/is_dictionary/is_collection/max_value_count/category_dependent`，不把大字典内联到类目响应。
  带单位的平台属性（Yandex）通过共享的 `unit_options/default_unit` 暴露可选单位，
  属性值以 `{value, unit}` 提交；`dictionary_value_id` 按字符串传输与校验，
  不做数值化（Yandex 字典 ID 超出安全整数范围）。
- `POST /api/category-attribute-values` 是草稿类目枚举值的公开读取入口；在线商品通过上述刊登绑定接口复用相同 Catalog；
  `erp_web/runtime_units/category_store.py` 通过 `CategoryProvider.attribute_values` 分派，
  Ozon 由 `erp_web/runtime_units/ozon_category_api.py` 调用独立的
  `description-category/attribute/values` 接口分页，并把非空检索交给平台的
  `description-category/attribute/values/search` 大字典搜索接口；结果短时缓存。品牌空查询首屏
  会用当前类目的实时搜索结果置顶官方“无品牌”候选；`无品牌/其他/Generic/no brand` 等查询别名
  只转换为平台原文检索词，枚举 ID 不做跨类目硬编码。
  Yandex 发布时从草稿或商品品牌读取商品级字段 `vendor`。类目候选只接受当前类目定义的属性 ID，属性不存在会返回参数错误。
- `erp_web/schemas/category_brand.py`：平台品牌身份及无品牌查询词；仅采用平台实际返回的候选。
- `erp_web/product_model/category_model.py`：类目选择、属性有效性与发布必填项判断。
- `erp_web/runtime_units/product_capabilities.py`：属性任务优先使用 `draft_attributes_read(scope=common)`，一次返回 `product` 商品/来源事实、`targets` 全部目标的类目及完整已填公共属性和 SKU 数量，不携带图片或 SKU 明细。指定 `scope=sku` 和明确平台/站点后，一次读取全部已选启用 SKU 的有效事实和差异属性；大量数据可用 `limit` / `next_offset` 分段。
- `category_attributes_query` 默认 `scope=common`，SKU 任务使用 `scope=sku`，检查全部定义可用 `scope=all`；`write_scope` 标明可写范围，排除字段通过 `excluded_attributes` 的精简记录说明。过滤沿用原始分页游标，空页仍按 `has_more` 继续；不丢弃必填或可选属性。`category_attribute_values_query` 查询真实候选，小字典优先空查询，独立目标/候选并行，同一目标集中写入。主对话负责事实判断、语义匹配、翻译和缺资料时询问用户；不设前 20 个可选属性的限制。
- 主对话按 SKU 的来源规格拆分独立事实，仅写目标类目允许的差异字段。整组填写后用只读 `draft_sku_variants_check` 核对当前已保存组合；与发布共用属性投影及组合判定，不触发核价或完整预检。Yandex 同卡组合缺少来源规格对应的差异字段时，传入 `yandex_variant_field_ids` 实时核对该店铺类目，返回适用的后台设置步骤。商家保存后用相同字段重新核对，并让后续读写使用更新的定义。
- `product_attributes_update` / `draft_sku_attributes_update` 分别保存公共属性和指定 SKU 的差异属性。`erp_web/runtime_units/category_attribute_updates.py` 只执行确定性校验：服务端重读类目定义，核对作用域、只读字段、值类型/数量/单位以及平台枚举 ID 与原文。网络校验后在商品锁内重读当前目标，再局部合并本次字段，拒绝变化后的类目、停用或未选 SKU。
- `erp_web/runtime_units/category_attribute_access.py` 是查询与写入共用的纯作用域规则：公共、SKU、托管及只读字段一致判定。托管字段在枚举查询前拒绝；Ozon 单字符枚举值用字典分页按 ID 和原文精确核对，不走至少两字符的搜索端点，不跳过枚举真实性校验。本地查询参数错误不可重试，网络故障保留可重试属性。
- 属性填写只有主对话这一条 AI 路径。页面入口、专用属性 Agent/复核模型、局部 HTTP 调用和复合草稿准备里的隐式属性步骤均已删除。`draft_prepare_for_market` 返回的完成步骤只包含目标、文案、图片、类目和定价；主对话随后按需直接填写属性。
- `erp_web/assets/prompts/global_chat.json` 与 `erp_web/assets/prompts/global_chat/attributes.md` 规定事实复用、公共/SKU 边界、无品牌优先及缺口汇报。继续使用已安装的 Pydantic AI 2.44.0 原生工具调用、消息历史和指令装配；此次不需要新增 Agent loop 或生命周期。
- `front/src/composables/useAiDraftSync.ts` 在原生对话历史提交、流结束及返回草稿工作台时读取最新业务数据，统一同步属性、包装、库存、核价参数、SKU 售价和保存版本。无未保存编辑时自动更新；有编辑时保留页面并提示重新加载，覆盖前需确认。重新加载是只读操作，不重放 AI 工具或提交表单；过期读取响应不能覆盖切换后的草稿。`DraftWorkspacePanel` 在工作台内持续显示错误与“重新加载最新数据”入口。眼睛开关继续控制发送时的页面背景。
- `front/src/components/domain/CategoryAttributesPanel.vue` 与 `CategoryAttributeField.vue`：默认展开必填属性并展示完成进度、状态筛选（全部/待处理/必填/选填）与中文/原文/ID 搜索；展示文案（`*_zh`）与发布值严格分离；字典字段只保存平台选项的
  `dictionary_value_id + value`（ID 原样按字符串存取，不做数值化），搜索输入不进入草稿；
  实时候选按 `next_cursor/has_more` 追加并按 ID 去重，多选 `isCollection` 不清空已载入选项，大字典打开下拉时仅对当前页懒触发 L3 静默补翻；布尔属性提供标准选择器；带 `unit_options` 的属性通过数值输入 + 单位下拉生成 `{value, unit}`；
  发布预检拒绝自由文本字典值。`DraftSkuAttributesEditor.vue` 已移除 JS `Proxy`，显式通过 `inheritedAttributes` / `overrideAttributes` 与真实 `delete` 管理 SKU 覆盖与“恢复沿用公共属性”；`targetEditors.ts` 将各平台 `state.busy` 与全局 `loading` 解耦并经 `runtime.ts` 串行草稿保存队列保护并发写入。

- `erp_web/services/category_product_canonicalizer.py`：1+N 多模态商品实体标准化纯服务（不依赖 `runtime_units`）；一次提取多目标共用的高优先级材质/品类/SKU 规格事实与多语言检索词，并在模型同时支持 `image_understanding` 与 `chat_structured` 时附带主图 `BinaryContent`。
- `erp_web/runtime_units/category_tools.py`：`category.search` 只读 ToolSet。支持 `hybrid`（默认，确定性预召回后暴露 `search_categories` v6 与可选 `browse_categories` v2 供缺口补查）、`tree_navigation` 与 `keyword_search` 三种模式；`search_categories` v6 将 `keywords` 设为可选以降低冗余填参，`browse_categories` v2 返回 `total_node_count` 与 `truncated`。工具 schema 与执行器均没有 platform/site 参数。
- `erp_web/schemas/category_search_language.py`：根据注册平台/站点确定唯一检索语言，独立于商品
  原文和草稿语言。Yandex/Ozon 俄语，MLB 葡语，其余美客多本地站西语，CBT 预测接口固定英语。
  CBT 覆盖定义在 `marketplace_registry.py`，不改变刊登语言。执行前整批拒绝中文或错误文字体系，
  被拒的批次不调用搜索器；拉丁字母短词的英/西/葡语语义仍需要模型遵循契约，不能将文字体系
  检查宣称为完整语言识别。
- `erp_web/runtime_units/category_keyword_search.py`：关键词批量 I/O owner；每个匹配任务内
  去重并复用成功查询，最多 3 个并发查询，沿用入口绑定的 provider 超时和任务 deadline。
  Yandex/Ozon 本地树搜索取回每词全部命中，采用 RRF 与多词共识加权排序并按类目 ID 去重，不再按 8/24/50 条裁剪自动检索。
  人工查询显式传入的 `limit` 继续有效；美客多远端预测仍遵守平台接口限制，数量不代表全库覆盖。
  focused 工具仅返回 ID、名称、完整路径和命中词；已见类目用 `repeated_candidate_ids` 引用，仍可最终选择。
  单次回执沿用 Execution Profile 的 128 KiB 预算，仅超过字节预算时分页；这是工具输出边界，不是对模型剩余上下文的估算。
  `total_candidate_count / returned_candidate_count / remaining_candidate_count` 分别为本组去重命中总量、
  本页交付量（含历史引用）与后续页数量；`query_candidate_counts` 统计每词完整取回数。
  `has_more / next_offset` 明确续页，保持全部搜索参数不变并传入 `offset`；`truncated` 与 `has_more` 同义。
  focused 续页复用本次查询缓存；只有实际交付的候选登记到账本，缓存中的未交付类目不可选择。
  主对话 `category_search` 同样默认完整检索并按字节分页，支持显式 `limit / offset`，保留 Ozon ID 配对且计入预算；
  该通用只读工具每次重新查询，跨调用分页依赖平台目录和查询结果保持稳定。
  64 个词仅作为异常入参保护，不设置总关键词配额；工具调用次数仍由 Pydantic AI 原生预算管理。
- `erp_web/facades/category_match_facade.py`：`category_match` 与 1+N 并行批量 `match_categories_batch` 共享业务阶段；
  同商品跨多平台时仅运行 1 次实体标准化，随后并行对各平台执行确定性预召回（SQLite FTS5/API + 同父级兄弟叶扩展）并将预召回候选写入 `CategoryCandidateLedger` 供 Agent 单轮精排。最终选择必须经过叶子候选账本、站点、可发布状态、
  详情（优先复用校验阶段已核实的 `verified_details`）和 Ozon ID 配对校验，并在返回前经 L2 词典回填双语展示字段；匹配阶段不读取属性定义，属性由用户选择类目后的独立加载步骤读取，
  避免属性接口超时使已完成的匹配失败。达到资源上限时返回 failed 并保留通用额度错误和 details。
  仅模型主动、有效地 abstain 返回 unresolved；检索未确认不等于平台没有类目，不静默改选。
  `prepare_category_match_input / setup_category_match_search / finalize_category_match`
  被 主 Agent 领域工具 与同步 focused HTTP 入口共用，行为一致。
- `erp_web/services/category_match_agent_service.py`：`category.product_match` 的 focused
  Execution Profile、prompt 渲染、类型化 `CategoryMatchAgentOutput` 与 Ledger output
  validator；关键词模式首轮一次规划基于实物的主要相关方向，批量检索后优先提交结果；
  仅有具体缺口才补查，不按最低关键词数量阻止 abstain，也不额外启动规划 Agent。
  最多八次实际工具调用，模型请求上限为十二次，给越界纠正及最终输出的原生校验重试留出余量；
  总 deadline 为 150 秒。保留针对具体缺口的补查能力。输出 `category_match.v2` 携带完整路径、
  实物类型关系与中文结构对照；路径必须来自候选账本，明确结构冲突或不确定时不得选择。
  原始标题/规格优先于翻译和营销扩写；同一用途或材质不能把相邻叶子变成上位类目。
  这些约束不能证明模型的语义判断始终正确，须用真实模型评测而非旧 AI 选择作为正确答案。
  输出校验、重试、调用预算和生命周期均直接使用 Pydantic AI 2.43.0 原生能力；
  已核对官方文档：https://pydantic.dev/docs/ai/core-concepts/output/ 与
  https://pydantic.dev/docs/ai/tools-toolsets/tools-advanced/ 。
  `AiAgentFactory.run_sync` 消费原生 `open_stream_run` 事件并返回业务结果。
- `erp_web/http_route_units/category_routes.py::handle_category_match`：
  `POST /api/v1/category-match` 同步单目标入口。已执行的匹配
  返回 200 与类型化 `CategoryMatchResult`（`ok=false` 属于业务判断型结果；subject
  错误仍映射其 4xx）。`POST /api/v1/category-match/batch` 复用单目标逻辑，聚合
  一次点击的全部目标到同一个回执。`category_facade.load_category_match_subject` 装配草稿与目标上下文。
- `erp_web/assets/prompts/category_product_match.json`：`category.product_match`
  Execution Profile 的可配置 prompt。
- `front/src/api/workflow/publishing.ts::matchCategories`：关联普通对话，按目标数量选择单目标或
  批量 API。超时预算覆盖每个目标 150 秒的后端时限。类型化结果在 API 边界转换为现有人工候选结构。
- `front/src/stores/workflow/actions/category.ts::autoSuggestCategoriesForDraft`：页面自动匹配入口。
  属性填写从主对话执行。
- `tests/test_category_match_facade.py`、`tests/test_category_tools.py`：首次上下文裁剪、
  Ozon 逐层导航与有限回退、Mercado Libre 多轮换词、未知 ID、deadline、凭据和工具去重测试。
- `tests/test_ai_agent_budget.py`：使用原生 FunctionModel/Agent 验证单批和跨批第五次调用不执行、
  RetryPrompt 正确闭合工具消息、预算错误保持通用含义。
- `scripts/evaluate_category_match.py`：读取历史商品事实或 JSON，使用当前配置的真实模型和平台
  检索器，记录首批完成率、候选召回、调用数、重试、耗时与结构判断。评测使用隔离数据库，
  不修改原会话、商品或草稿；可临时指定已配置模型比较，不能把旧 AI 结果当作已确认标准。

endpoint 内部只使用 `category_id/path_segments`。前端只在 API 边界转换成人工
选择组件需要的 `id/path`，且不会自动写入模型首选；用户仍需点击候选确认。HTTP
结果只返回最后检索位置与去重后的轻量叶子候选。完整技术 spans 和 usage 进入 instrumentation；
AI Work 保存脱敏且有界的 Agent 输入、每轮模型消息、工具参数/结果、trace 关联和最终业务摘要，
用于区分模型选错、validator 拒绝、工具失败与资源上限。

Ozon 自动类目召回不再要求模型猜中平台类目关键词。后端从
`erp_web/runtime_units/ozon_category_api.py` 的现有扁平商品类型语料恢复真实父子关系，
首次输入提供顶层节点，`erp_web/runtime_units/category_tools.py::browse_categories`
每次最多展开两个真实分支。标准流程逐层到达 `product_type`，必要时在最多四次导航内
回退到尚未展开的备选分支；只有工具真实返回的叶子 `category_id` 可以进入详情终检。
Mercado Libre 仍使用其独立的远端 domain discovery 关键字能力，不作为 Ozon fallback。

## 发布币种与核价

- `services/pricing_return_loss.py` 按退货率将单次净损失分摊到最终成交件数，使用精确分数参与
  求解器、取整后的利润校验及手动售价利润计算，不额外查询平台。`schemas/draft_pricing.py`
  定义选填参数，市场共用、SKU 覆盖、费用模板、预览绑定和发布失效校验均沿用同一字段。
  佣金按全退、发货物流与包装按不退估算；退回再售完整回收采购成本，弃货计入采购成本。
  其他固定成本及支付/其他平台费用不自动追加到退货损失，额外不退费用由用户填写；
  结果标为本地预估，不属于官方费用核验。旧数据缺省退货率为 0，不改变其原成本口径。

- `PricingPanel.vue` 按 Penpot「核价」原型组合范围/汇率栏、费用模板侧栏及连续 SKU 结果。
  `PricingExchangeRates` 保留每个汇率的手动覆盖与 API 参考；`PricingTemplates` 管理费用模板；
  `PricingSkuResults` 对完整结果执行搜索和市场/异常筛选，按 SKU 合并成本包装，无分页。
  进入页面、切换页签、修改输入或刷新汇率均不触发核价；只有手动计算/重试才请求预览。
  运费不提供币种切换，共用和 SKU 手动运费均按人民币录入，结果表使用核价快照中的人民币成本，原币报价保留在明细。
  已有外币手动运费按当前有效汇率展示；首次编辑时将该市场共用运费和所有 SKU 运费覆盖一起转换为人民币，未编辑不改写旧数据。
  Yandex 运费下拉项复用仓库配置接口的 `pricing_options`（只读本地同步快照），默认全部比价，也可指定发布仓库与渠道。
  `shipping_selection` 随草稿参数和费用模板保存、进入核价依据；显式 null 恢复比价。计算时重新核验可用方案，严格过滤仓库和渠道，不可用或 SKU 不符合条件则报错，不自动改选。
  发布预检同时比较草稿当前物流选择、SKU 已应用的核价选择与实际仓库方案，修改选择后不能继续使用旧报价发布。
  进行中、失败或参数不匹配时停用旧结果，应用仍由后端重新校验。
  草稿弹窗固定标题与页签，由页签内容区统一纵向滚动；费用区和 SKU 结果不再限制高度，表格仅保留横向溢出。
  `PricingScopeDialog` 的市场选择仅限定本次核价，不删除草稿市场及未选市场的费用规则。
  物流继续使用各平台现有真实仓库/渠道配置，没有独立的统一上架仓库目录。
- `http_route_units/pricing_workspace_routes.py` → `facades/pricing_workspace_facade.py`
  提供人工费用模板和独立汇率查询。模板由 `schemas/pricing_templates.py` 限定形状，
  `ConfigStore.mutate_pricing_template` 在配置短锁内保存到 `app_config.pricing_templates`。
  默认模板由 `draft_pricing.price_draft` 统一装配，页面、AI 与市场准备均适用：仅当草稿没有已保存的
  公共/市场核价参数、模板来源、核价时间和 SKU 报价，且请求没有显式模板来源（含 null 清除）时初始化。
  本次明确参数（包括零值）和 SKU 覆盖优先于模板；已有草稿沿用自己的参数快照。
  核价页可将当前选中的模板设为个人默认。普通草稿保存和发布前保存仅在费用、规则或模板来源有改动时写入表单参数，避免仅编辑商品资料就跳过首次默认模板。
  页面在首次显示时预填默认模板，传入完整参数和来源；保存过参数但尚无报价的草稿也不得重新套默认模板。
  预览不持久化模板，应用售价才保存参数与来源；自动采用的默认模板在计算期间变化会拒绝结果，
  预览后有效参数或来源变化则要求重新核价，不能把旧报价应用到新模板参数上。
  只保存手动固定费用、市场费率、定价和运费偏好；手动汇率必须显式选中，
  商品事实、单 SKU 覆盖、官方佣金和自动运费回执不进入模板。
  `PricingCommonPatch.exchange_rate_overrides` 按汇率对覆盖同次 API 快照，空对象恢复实时，
  三对全部覆盖时不依赖 API。已有 `exchange_rate_mode=manual` 仍可读取和计算。
- 页面入口为 `/api/draft-pricing/preview`、`/api/draft-pricing/restore` 与 `/api/draft-pricing/apply`，经
  `facades/draft_pricing_facade.py` 调用 `runtime_units/draft_pricing.py::price_draft`。
  AI 的 `draft_pricing_preview` / `draft_pricing_apply` 及市场准备也使用此业务入口。
  请求为草稿 ID、目标范围与本次费用修改；省略参数复用草稿保存配置。系统读取已勾选且启用
  SKU 的采购成本、包装资料和逐 SKU 费用覆盖，绝不以商品主档成本替代缺失规格成本。
  `common.domestic_freight_cny` 仅表示国内物流，目标的 `shipping_amount` 仅表示国际运费。
  页面通过类型化 `sku_updates` 携带未保存的费用覆盖和 SKU 选择，通过 `target_selections`
  携带当前 Mercado 销售条件；后端验证成员范围。其他页面编辑保留在前端。
- 预览不保存草稿或已应用售价；成功预览返回 `preview_id`，服务端缓存十分钟（最多 32 份）。
  返回核价页时，`restore` 按草稿查找最近一轮仍有效的服务端预览，仅恢复匹配当前输入的报价，不计算、不保存、不延长有效期。
  应用必须携带此标识和相同核价参数，比较逐 SKU 事实及费用输入、类目、销售目标、店铺配置、物流配置及费率版本；
  普通保存、文案或预检状态变化不使报价失效；请求仍携带当前草稿版本，本次操作内继续使用完整商品/草稿快照检查并发变化。
  仅保存服务端已核验结果，不再运行计算器或请求物流/佣金/汇率。缓存失效或参数改变明确要求重新预览，
  不自动重算。页面、AI 和市场准备统一遵循先预览后应用；成功应用后消费标识。
  预览与规则缓存由 `AppContext.pricing_cache` 持有，不持久化，重启后重新计算。
  验证全部 SKU × 市场结果，
  成功后通过 Store 一次保存公共参数模板和 `sku_items[].pricing`。发布只使用逐 SKU 结果。
  页面保存草稿（含预检前保存）或应用售价时同时保存 `pricing.template_source`（模板 ID 与名称）及当前费用参数；普通保存不应用预览售价，重新打开只恢复来源显示，
  费用仍读取草稿参数快照，模板变更或删除不自动覆盖。旧草稿没有来源时不猜测匹配模板。
  计算前后比较商品、草稿和店铺配置，网络报价在商品锁外进行，保存时在商品锁内重读，
  冲突返回 `DRAFT_CHANGED`。公共模板不保存首个 SKU 的结果冒充所有 SKU 的售价。
  缺失信息返回 SKU、市场和字段；AI 只补问实际缺失项，正常核价无需先读取成本。
  显式查看成本可用 `draft_attributes_read(scope=sku)` 的 `cost_cny` / `cost_source`。
- 内部批量引擎 `pricing_batch.calculate_sku_prices` 使用 `pricing_runtime.PricingSession`
  和 `services/pricing_shipping.py` → `international_shipping/ShippingModule.quote()`。
  `items: [{sku_id, input}]` 仅是内部引擎契约；HTTP 和 Agent 不再自行拼装。
  一批共享店铺、汇率、Mercado token、Ozon OGL 运价快照、Yandex 可用物流方案；每个 SKU 独立计算成本与运费。
  批次返回逐 SKU 结果和 `metrics`；`erp.pricing` 记录每 25 个 SKU 的进度与耗时。
  模块负责 Ozon/Yandex 费率版本和三平台物流计算，返回全部候选；ERP 使用既有汇率
  换成物流字段 CNY/USD。Yandex 按最低运费选择；OGL 按完整费用反推后的最低达标售价选择。模块通过回调使用当前售价算法校验货值，
  不反向导入 ERP。Mercado 的内置运费表已删除，多销售国家分别请求报价并计算售价。
  凭据由项目装配，Mercado token 仍通过 `get_mercadolibre_access_token()` 取得。
  证据进入既有核价依据和指纹；逐 SKU 核价固定模板版本。无新增 tariff HTTP 端点，
  模板导入/预览/发布支持系统设置界面，模块 CLI 继续可用于离线维护，详见 `erp_web/international_shipping/README.md`。
- Ozon 统一使用 `international_shipping/ogl.py` 的单 SKU、数量 1、单独成包 OGL 预估。
  随应用分发 `ogl_20260824.json`，由官方 2026-08-24 Excel 导入并校验内容哈希；后续仍用原 CLI
  导入完整 OGL 表并显式指定生效日期。旧 `current.json` 指向第三方表时，新核价使用内置 OGL
  版本，历史文件不删除；显式指定旧版报价则报错要求重新核价。没有双轨计费或失败回退。
  `tariff_store` 负责版本和读取，`ogl.py` 只负责纯运费、准入及服务费分段，不调用网络或 Store。
  自送与揽收共用国际运价，不再查询或按 XY/Ural 仓库名称匹配评分组。国内费用由原有固定成本承担。
  物流货值档与电子服务费保底/比例/封顶区间分别求解；`pricing_service` 在每段复用原有利润求解，
  `PricingCommissions` 从真实 Ozon 佣金表提供全部价格档，在最终发布币种的分价上取得回执并检查利润。
  电子服务费单独展示，纳入总成本、加价基数和指纹，不混入销售佣金、支付费或国际运输费。
  旧模板与 SKU 手填运费不参与 OGL；新模板保存自动模式。旧报价保留展示，但前端应用及发布校验
  要求 OGL 与服务费依据，须重新核价。公共 `ozon_discovery_ms` 响应字段保留为 0 供既有读取方使用。
  2026-12-19 已核实官方 OGL 费用与包装页（`updated: 2026-11-24`）：2026-08-24 Excel 哈希一致、电子服务费 2%（15–200 RUB）与常规包装限值（`200 × 80 × 80 cm`、`≤ 500 升`）均已落实；
  非 CNY 合同栏及结算日汇率/退款细则仍以实际结算为准，货值按 CNY 栏及本轮汇率预估，见 [OGL 核价说明](ozon-ogl-pricing.md)。
- Yandex 自动运费仅使用远端发布仓指定物流商与运输模式对应的运费标准。`AppContext.yandex_logistics`
  装配 `services/yandex_logistics_service.py`；`schemas/yandex_warehouses.py` 定义独立契约，
  `ConfigStore` 在 `app_config.yandex_warehouses` 中按 Business/Campaign 保存仓库 ID、物流商、
  运输模式和配置版本。本地报单仓、收货地址与跨境巴士授权不参与核价候选或失效判断。
  系统设置的「Yandex 发布仓库」提供同步、单选运输模式、停用及解除关联入口。模式从当前
  运费表按物流商和服务生成，Extra Small 等独立服务单独选择；同一仓库不跨 Economy/Express 比价。
  同一模式的适用运价由包装与货值筛选，价格直接读取当前运费表，不另存一份。
  已持久化的旧 `route_ids` 保留读取：全部有效且仅属于一种模式时解析为该模式；跨模式或失效
  则提示重新选择并禁止参与核价。用户保存后写入 `shipping_mode`，不再写运价行列表。
  `pricing_workspace_routes.py` / `pricing_workspace_facade.py` 提供 GET `/api/yandex/warehouses`、
  POST `/api/yandex/warehouses/refresh` 与 POST `/api/yandex/warehouses/logistics`。
  保存检查店铺归属、仓库可用性、物流商与运输模式的一致性，并在配置短锁内校验版本；
  通用应用配置保存不能覆盖此独立配置，远端请求不持有配置锁或商品锁。
  平台仓库列表来自官方 v3 warehouses（FBS 且 API 可用），不按名称猜测物流商；
  当前仅支持 `stock_update_mode=business`，仓库组不能指定组内单仓，故阻止参与此流程。
  无有效映射时停止核价；手填 Yandex 运费无法确定发布仓，须改为自动核价。
  核价调用 `pricing_plans()` 复用 5 分钟内同账号已同步的有效平台仓快照（超时或未同步时刷新，手动同步、保存映射与发布准备仍强制刷新）；刷新失败阻断本次核价且不静默沿用过期快照，但不清空本地已保存的有效目录，避免单次限流/超时误杀其他已核价草稿的预检结果。
  `services/yandex_pricing_selection.py` 对同一草稿全部已选 SKU 取共同可用仓库，按每个 SKU
  一件的运费合计最低选仓；无共同仓库时整批不得应用售价，错误逐 SKU 返回，不拆仓核价。
  仓库实际 Campaign 来自 `models[].campaignId`，独立保留授权 Campaign；不得把授权探测店铺
  当作全部仓库的发布目标。各渠道货值试算与最终售价均按其实际 Campaign 查询佣金，费用缓存
  及原生批量请求按 Campaign 隔离；统一选仓后的必要重算复用本轮汇率、运价和费用回执。
  选中方案保存在逐 SKU `calculation_basis.shipping_evidence.fulfillment_plan`，纳入报价指纹。
  应用时复核配置及方案；发布准备刷新仓库，每次发布写入前复核方案版本，库存仅写该
  `publish_warehouse_id`，不再使用授权探测时选出的最小仓库。旧报价可读取，但须重新核价。
  系统设置与核价明细展示关联；关联是用户提供的运输配置声明，不声称已通过官方接口核实
  陆运/陆空联运服务，不按仓库名称推测，也不修改平台侧物流配置。
- 店铺授权配置（`store_auth.auth_detail_json`）中的 `listing_currency` 是核价与发布
  的唯一币种事实源。注册表、国家、站点、草稿历史值和前端 option 都不是发布币种
  来源，也不得作为 fallback。
- 上架前佣金由 `services/pricing_commissions.py::PricingCommissions` 查询，`PricingSession`
  与自动运费的售价回调共用同一实例。纯核价引擎按最终舍入售价校准官方费用，回执进入
  `calculation_basis.commission_evidence` 和指纹；手动运费、手动售价也必须取得有效回执。
  物流预检只校验本地输入；Yandex 普通渠道没有货值门槛，不调用售价回调。
  轻小件与 Ozon 仍按最终舍入售价校验货值门槛，同一 SKU 的相同运费条件共用回调结果；
  选中渠道后的最终售价继续查询官方佣金，不以其他 SKU 的费率或零佣金替代。
  官方费用按分舍入时，已查询售价满足定价及物流下限且舍入余量不超过原币一分即可采用，
  避免费率反推造成价位振荡；依据仍绑定该售价的真实佣金回执。
  已删除手填佣金请求字段与 16%／20% 默认值；旧配置和报价继续可读，缺少上架前官方依据的
  历史报价不能用于发布。Mercado 多国家即使使用手动运费，也分别查询和计算。
  Yandex 使用所选仓库对应 Campaign 的 `/v2/tariffs/calculate`，只取 `FEE`；按店铺发布币种
  传售价并核对回执币种（`RUR` 与 `RUB` 等价），不把 CNY 售价预先换成卢布。
  `PricingSession.calculate_many` 汇集同轮缺少的费用，由 `services/yandex_commission_batch.py`
  按当前账号、币种和完整商品参数去重，每次最多 200 项；已经完成的 SKU 不再执行。
  `CommissionBatchPending` 仅在这次同步核价的内存调用栈中收集待查价格，不落库、不创建后台任务。
  完整且能复现实际收费的 `value/valueType`、价格区间、保底/封顶规则进入
  `schemas/commissions.py::CommissionRule`；`pricing_fee_rules.py` 负责规则求值和缓存命中验证，
  `pricing_solver.py::PricingGoal` 把利润率与成本加价统一为售价、佣金和目标成本的不等式，
  分别解析固定、比例、保底、封顶区间，仅在半分费用舍入误差限定的区间校正分价。
  求价与利润目标检查使用精确分数，避免浮点和汇率除法误差；不再循环 64 次反推有效费率。
  最终利润按实际发布的分价和该价格的官方费用计算；自动定价必须真实达标，不能用
  已显示为 30.00% 的舍入值代替校验。手动售价不为满足利润目标而自动改写。
  本地估算明确标记 `local_calculation`，不能作为官方佣金依据；候选售价始终再次批量获取
  真实费用回执后才能返回成功。缺失规则、跨档或边界项按实际候选价补查，最多 16 轮，
  失败停止受影响项，不能把未核验结果留作可应用售价。回执条数和顺序必须与请求完全对应。
  日志逐批记录费用请求次数、报价项数与耗时。官方回执只在本轮复用；已解析规则缓存一小时
  （最多 4096 项），按店铺/授权、币种、类目和除售价外的完整报价参数隔离，键中仅保留摘要。
  新一轮命中规则后本地求价，最后仍批量核验；规则失效或费用变化时修正规则并重新核验。
  `campaignId` 不能与 `currency` 同传；参数错误正文中的 `Forbidden` 不代表授权失败。
  核价保留脱敏后的平台错误说明，HTTP 400 只阻止相同错误请求，不阻断整个费用接口。
  此只读费用查询显式设置最多 3 次的共享重试预算，临时 HTTP 故障与连接中断共用预算；
  参数与权限拒绝不重试，其他接口保持各自原有预算，外部写入仍不得重放。
  Mercado 区域类目使用 `/sites/{site}/listing_prices` 的销售费用总额，不重复加固定收费；
  CBT 由 `services/mercado_commission_tariffs.py` 按官方类目 API 的 Domain 读取官方类目费率页
  自用数据，并从当前 Pricing 页读取低价固定收费；这是官方网页数据源，不是公开 Seller API。
  缺少完整国家规则（如阿根廷）及哥伦比亚低价商品豁免未确认时阻断，不套用其他国家费率。
  Ozon 由 `services/ozon_commission_tariffs.py` 从当前官方说明发现 ChinaHK 费率表，按已有
  类目 owner 的真实类型 ID→俄文类型与所属类目精确匹配，再按实际品牌及卢布价格档计算
  rFBS 基础佣金。保存表格哈希、生效日与命中单元格；品牌变化使报价失效。该表不覆盖
  其他卖家地区／履约模式、地区及推广系数，不使用 `/v5/product/info/prices` 等已有商品查询。
  公开资料统一通过 `services/commission_sources.py` 的受管 HTTP 读取；结构变化或查询失败
  返回明确错误，不使用旧表或默认比例。当前覆盖范围外的费率仍需另行核实。
- `erp_web/marketplace_registry.py`：只维护站点身份、标签、语言、平台能力与店铺绑定
  字段；不再携带 `market_currency`/`listing_currency`。Yandex 声明
  `store_binding_fields=("business_id", "campaign_id")`：发布确认的店铺身份要求两个字段
  同时存在，可变的 `shop_name`、脱敏 token 或单独 `business_id` 都不能作为绑定身份。
- `erp_web/services/listing_currency_service.py`：无平台分支的纯状态机服务。负责
  远端发现结果归一化（单值锁定 / 多值待选 / 无能力人工 / 失败 refresh_failed）、
  人工选择校验、ISO 4217 校验与币种指纹计算；不做网络请求、持久化或站点推断。
- `erp_web/runtime_units/store_credentials.py` 与
  `erp_web/runtime_units/mercadolibre_auth.py`：授权 tester 在凭据校验成功后调用平台
  远端能力（Ozon `/v1/seller/info`、Yandex Business settings、Mercado Libre
  `/users/me` + `/marketplace/users/{user_id}` 账号映射；区域账号再读取站点元数据），
  返回统一发现结果，由共享状态机持久化到店铺授权配置。CBT 是 Global Selling
  父账号/全局刊登命名空间，不是普通国家站点：OAuth token 与 `account_user_id`
  只绑定这个 CBT parent；子 marketplace user 只作为 `site_id + seller_id + logistic_type`
  operation 保存，不能拆成多套本地店铺账号。禁止请求 `/sites/CBT`；标准 CBT 按
  官方发布契约把 USD 作为 `locked` 发现结果持久化，来源为
  `global_selling_contract`。账号实际启用的子市场与物流方式持久化在
  `marketplace_bindings`，不得从静态注册表推断。
  授权失败或凭据/身份变化会清除币种 ready 状态；核价层不再有远端币种补取副作用。
  `store_credentials.get_mercadolibre_access_token()` 是业务代码取得 Mercado Libre
  token 的唯一入口：普通读取从 SQLite 取得最新值，不请求 `/users/me` 或回写配置。
  真实业务请求明确返回 401 时，以凭据锁和 CAS 语义刷新一次 access/refresh token。类目、订单、图片与发布调用不得
  从配置字典直接提取 token；刷新实现不再属于 `publish_mercadolibre.py`。
- `erp_web/http_route_units/auth_config_routes.py::/api/store-auth/currency`：受控人工
  币种选择/填写接口；`/api/save-settings` 只接受注册表凭据字段与非敏感静态字段，
  币种派生字段一律由后端授权/币种服务写入。
- `erp_web/services/pricing_service.py`：所有发布售价使用 `{amount, currency}` Money；
  商品成本、物流与利润先统一在 CNY 核算，再按店铺 `listing_currency` 换算。
  每个目标分别保存 `calculation_basis`（含 `currency_fingerprint`）与 SHA-256 指纹。
- `erp_web/runtime_units/draft_publish_context.py`：从 `pricing.targets[platform:site]`
  投影当前目标的发布价格，并提供 `build_store_publish_context()`。持久化草稿没有含义
  不明的顶层 `price/currency`。
- `erp_web/runtime_units/publish_validation.py`：发布前重新加载当前店铺配置，核对店铺
  币种 ready 状态、草稿币种快照、币种指纹、Money 币种、核价指纹、商品成本及包装
  尺寸；任何变化都会把旧核价判为 stale（STORE_CURRENCY_CHANGED/PRICING_STALE）并要求
  重新核价。
- Mercado Libre CBT 草稿中的 `site=CBT` 只表示 Global Selling 刊登范围与 CBT 类目
  命名空间；真实销售目的地保存在当前目标的 `sites_to_sell[]`，每项必须精确匹配
  授权同步的 `marketplace_bindings` 中的 `site_id + logistic_type`。不得把 CBT 写入
  `sites_to_sell[].site_id`，也不得自动选择账号的全部子市场。只要任一 child binding
  的 `business_model=CBT CN Fulfillment Managed`，整个 CBT seller 就必须在标准售价
  流程中显式阻断且不提供标准销售目标选项，不能误用 `price/currency_id` 流程。
- CBT 是内部 provider/发布目标，不是前端语言或销售市场。草稿与 CBT target 的
  `language` 表示当前文案语言；前端按该语言展示并勾选 child market，保存时把选择
  映射到同一个 CBT target 的 `sites_to_sell[]`。草稿箱市场选择器是唯一人工选择入口；
  文案编辑区不得再维护第二套市场勾选或按市场拆分的标题状态。
- `erp_web/services/mercadolibre_listing_model.py`：根据 `/users` 返回的 CBT 身份与
  `user_product_seller` tag 派生唯一 `listing_model`。有 tag 时为 `user_products`，
  无 tag 时为 `traditional_global_items`；两者是 Mercado 账号侧互斥合同。缺少 tag
  只会禁止 User Products wire contract，不得阻断传统 `/global/items`，也不得在某个
  endpoint 报错后切换模型。区域账号不映射到任何发布模型，本项目仍不提供区域
  `/items` 直发。
- CBT 核价的销售国家/物流必须通过当前账号 `marketplace_bindings`、文案语言和
  `listing_model` 契约校验。AI 预览/应用复用草稿已有选择；复合市场准备若传入
  `sales_target`，必须有 `source_message_id` 对应的真实用户选择依据。
  页面选择通过 `target_selections` 提交，选择与成功报价在一次保存中生效；
  核价失败不会留下只保存了部分选择的中间状态。各 SKU 的 `price/net_proceeds`
  只写入各自的 `pricing.targets[key].sites_to_sell`，公共目标保留非金额销售条件。
- `sites_to_sell[]` 同时属于核价指纹和发布审批快照：任一销售国家或物流方式
  及其市场级 `price/net_proceeds/listing_type_id/free_shipping/sale_terms/status` 变化都会清除旧核价、
  预检与发布就绪状态，撤销旧发布预览，但保留已发生的远端商品身份。人工审批摘要
  必须可读地列出每个 `site_id/logistic_type`，目的地、销售条件或
  店铺映射在批准后变化时，旧批准必须判定为 stale。
- 对 `listing_model=user_products`，`marketplace_bindings[].pricing_model` 是 Mercado
  计价模式事实源。同一个 Siteless User Product 只能使用一种模式：普通售价模式发送根级 `price` 与市场级 `price`；
  明确启用 net proceeds 的账号发送根级 `global_net_proceeds` 与市场级
  `net_proceeds`。两组字段互斥，选中市场的账号模式不一致、目标同时携带两种价格、
  或普通价格账号试图发送 `net_proceeds` 时必须在本地失败，不能靠远端报错或静默
  fallback。Fully Managed 虽然也使用 `global_net_proceeds`，但它是独立发布契约，仍由
  上述标准流程阻断。传统 Global Items 账号则按其独立合同发送根级和市场级
  `price`；不得把 User Products binding 的计价校验反向套到已经明确识别的传统模型。
- `erp_web/marketplaces/yandex_currency.py`：Yandex wire 编码边界（内部 RUB ↔ wire
  RUR），只作用于最终 payload 与发现归一化，不是币种来源。
- 商品 payload 的读取兼容保留在归一化边界；旧数字售价和无指纹核价只标记
  失效，不自动猜币种；这是商品 payload 兼容，不是 SQLite 旧版本运行时迁移。

## 商品与草稿

- `erp_web/http_route_units/product_routes.py`：商品与草稿 HTTP 入口；路由只负责通过
  `validate_request_payload(..., endpoint=handler.path)` 校验请求并把编排交给
  `erp_web/facades/product_facade.py`。
- `POST /api/duplicate-product` 以在库采集箱商品为来源，创建具有新 `product_id`、独立本地图片文件副本且 `in_library=true` 的新商品主档（支持单条 `product_id` 与批量 `product_ids`）；保留原商品标题、来源、属性、SKU 成本尺寸与视频池，不复制草稿、发布预览、平台图片上传身份与已分配 UPC 条码。编排由 `product_facade.duplicate_product_payload` 转交 `ProductStore`，AI 侧同步暴露 `product_duplicate` 能力。
- `POST /api/duplicate-draft` 的当前唯一语义是：以一个独立草稿为来源，创建具有新
  `draft_id` 的新刊登草稿。它复制来源草稿的可编辑内容及待复核项，但必须重置卖家
  SKU、UPC、预检结果、发布状态及全部远端刊登身份；不得复用来源草稿身份、把操作退化为
  复制 ID/文本，也不得保留旧复制路径作为 fallback。
- 复制草稿保留逐 SKU 已应用核价及其币种快照；报价不绑定草稿/卖家编码。
  预检仍按当前店铺币种、成本、包装、费用及销售目标检查有效性。缺失核价币种快照
  报 `PRICING_STALE`，仅非空快照与当前币种不符时报告币种变化。
- `erp_web/facades/product_facade.py::duplicate_draft_payload`：草稿复制请求的唯一 HTTP
  编排入口；`erp_web/stores/product_store.py::ProductStore` 仍是草稿规范化、复制、
  持久化和索引更新的唯一 owner。
- `runtime_units/draft_edit_capabilities.py` 暴露 `draft_duplicate` 和
  `draft_sku_selection_update` 两个可组合操作，共用 `ProductWriteCapabilityScope`。
  AI 逐次复制多份，再用完整 `selected_sku_ids` 集合设置每份的发布选择；空集合取消
  全选，不删除商品 SKU。`ProductStore.update_draft_sku_selection` 在商品锁内校验
  SKU 归属及启用状态，仅提交勾选变化，复用编辑器保存和预检失效规则。
- `facades/agent_draft_scope.py` 从同会话的可信 `draft_duplicate` 成功回执解析新草稿
  的来源，只允许当前所选草稿及其副本后代进入后续写入范围；不自动开放同商品的兄弟
  草稿，不信任模型提交的来源声明。后续用户消息仍按当前所选范围与操作权限检查。
- 工具参数、身份回执和勾选契约位于 `schemas/product_write_capabilities.py`。
  复制防重继续复用 Pydantic AI 原生 tool call ID 与现有 Tool Bridge 的持久回执：
  同一调用重放返回原回执，新调用可创建另一份副本；结果未知时沿用现有阻断机制。
  本次只增加业务工具和范围校验，不新增 Agent loop、恢复协议或审批状态机。
  已核对本地 `pydantic-ai-slim==2.43.0` 与官方 Function Tools / Toolsets 文档。

- 同商品组合 SKU 打包出售：纯校验与派生逻辑位于 `product_model/bundle_model.py`（`bundle_components: [{sku_id, quantity}]`、总件数 `>= 2`、禁止嵌套/自引用/重复，按子 SKU 确定性派生 `cost_cny`/`weight_kg`/`supplier_stock`/`battery`/`liquid`，支持 `weight_override`），沿用 `product.sku_items` JSON 存储，不改动 `PRODUCT_SCHEMA_VERSION` 与 `ErpDatabase` 的数据库结构。草稿内经 `POST /api/drafts/bundle-sku` → `product_facade` → `ProductStore.save_draft_bundle_sku` 与 AI 写工具 `draft_bundle_sku_save` / 批量工具 `draft_bundle_sku_save_batch`（经 `ProductStore.save_draft_bundle_skus` 在单次商品锁内原子批量校验与落盘最多 100 个组合 SKU，均位于 `runtime_units/product_write_capabilities.py`）原地新增/编辑；新建请求按 `bundle_components_equal`（忽略子件顺序）自动复用商品主档已有等价组合 SKU 并返回 `reused`，同批重复构成直接拒绝；组合 SKU 在 `new_draft_sku_rows` 及 `DraftSkuPanel.vue` 自动补行时默认 `selected=false` 防止跨草稿误带入；`draft_bundle_sku_delete`（高影响，`approval_required=True`、`approval_tier="high_impact"`）支持审批删除未发布且未被其他草稿勾选引用的组合 SKU（严禁删原子 SKU）；`draft_sku_selection_update` 强制要求 `expected_draft_updated_at` 并在锁内 CAS 校验（409 `DRAFT_CHANGED`）。支持可选 `image_asset_id`（缺省留空以保留套装缺图合成流程，显式传入时校验图片池归属），不丢失未保存草稿改动；任一草稿存在非空 `publications` 后锁定 `bundle_components`（`db.py::published_sku_ids_for_product` 改用 SQLite `json_each` 零整稿反序列化提取），未发布组合调整构成且未传新三边时自动清空旧长宽高与 `package_estimates`。`ProductStore` 的 `save_product`/`save_product_profile`/`save_draft_content`/`update_product_sku_facts`/`update_draft_sku_selection` 内部按需传 `include_drafts=False` 消除无关草稿重读；`merge_model.py::_canonical_pricing_mapping` 修复重复递归，`normalize_platform_draft` 跳过拷贝被覆盖草稿，`source_facts.py::invalidate_source_changes` 支持未受影响时零拷贝短路；`image_pool_core.py::enrich_image_pool_item_dimensions` 同时识别持久化的 `width`/`height` 避免重复 `PIL.Image.open`；`sku_model.py::compact_persisted_exchange_rates` 在核价落库及 `db.py::_draft_storage_payload` 写盘边界裁剪 `pricing.exchange_rates` 中的 `raw` 与无关币种，保留核价来源、时间、覆盖及所涉币种汇率。
- 组合方案批量模拟核价与 AI 经营策略：`schemas/ai_sku_strategy.py` 定义四档策略（`as_is`/`value_first`/`profit_first`/`custom`）与版本化模板 `v3`（已保存的 `v1`、`v2` 任务按原策略续接，独立于 `ask/auto/full` 审批模式）；账号默认策略存 `app_config.ai_sku_strategy_default`（受 `config_store.py`/`auth_config_facade.py` 保护，经 `POST /api/ai/sku-strategy-default` 保存，统一查询 `settings.sku_strategy`）；前端 `AiSkuStrategySelect.vue` 挂载于 `AiChatComposer.vue`，发送新任务消息时随 `ModelRequest.metadata["sku_strategy"]` 写入原生历史，`answer_to` 及审批恢复不覆盖，`AgentRunStorage.context_instructions()` 按发起消息动态注入策略指令（不改写 `UserPromptPart.content`）。批量试算经 `runtime_units/bundle_pricing_simulation.py` → `draft_bundle_pricing_simulate` / 跨草稿批量工具 `draft_bundle_pricing_simulate_batch`（经独立的必填 `BundleSimulationCapabilityScope` 注入 `products`/`simulations`，跨草稿共享单个 `PricingSession.for_simulation().calculate_many` 合并高/低端点批查、短期复用 `PricingCache.simulation_receipts`，汇率并发拉取经 `ExchangeRateService._fetch_lock` 单飞，且逐候选与 `co_publish_groups` 均经 `yandex_pricing_selection.unify_yandex_warehouses_batch` 按目标仓跨草稿合批重算；无报价的引擎错误按草稿返回且不落库，有报价但不可行的候选保留排除依据。保存失败按草稿隔离，取消时中止后续保存。`draft_pricing.py::price_drafts_batch` 同步合并高/低端点并改用 `unify_yandex_warehouses_batch` 消除逐草稿碎片化重算；支持只读 `target_category_ids` 临时类目覆盖、未核实采集净重不阻断显式 `temp_package.weight_kg` 试算，且区分 `crosses_tier` 跨渠道/仓与 `estimate_needs_review` 同档价差待核实），结果独立持久化至 `stores/bundle_simulation_store.py`（`bundle-simulations.sqlite3`，不触碰 `erp.sqlite3`），页面与 AI 经统一查询 `draft.bundle_simulations`（`services/bundle_simulation_data.py`）读取并实时判定 `stale`（含 `draft_pricing_basis_fingerprint` 核价条件变更）。
- 性价比优先以每份草稿的销售方案为验收对象。策略指令见 `schemas/ai_sku_strategy.py`，试算按市场、可替代组、计量单位和币种分别汇总。一个市场可返回多行 `market_summaries`，未指定组名的同单位同币种候选视为一组。比较组与同卡选仓范围独立，Yandex 合卡采用 `co_publish_groups` 中统一选仓后的结论。基准为最小可购数量下总价最低的方案，至少两个可行数量档才给出最低均价方案相对基准的差价、增量和单位降幅。
- 性价比优先 v3 要求按实际用途核对补充装。普通原款可传 `pack_multipliers`，每个倍数以单独的虚拟组合参与同一批试算，按原包的可比数量折算，不继承单包临时尺寸。展开后每份最多 50 个候选，统一选仓仅包含明确列出的候选 ID。单档中运费超过采购成本的原款由 `shipping_above_cost_ids` 提示，不据此判定商品性质。相邻可行档按各自最低总价计算 `quantity_steps`。大档总价不高于小档，或加价不超 10% 且增量至少 50% 时，`review_smaller` 提醒核对小档独立需求，不自动改勾选。
- 试算覆盖按提交时已选且启用的原销售单位核对，虚拟组合引用子件不抵消原款缺口。批量仅返回未单独提交的数量，原始 ID 经 `draft.bundle_simulations` 读取。被提交但不可行的候选另查排除依据。未记录覆盖的历史试算不推算。用 `product.skus` 的 `is_bundle` 和 `bundle_components` 查询组合，结合草稿勾选范围，按 `draft.pricing` 复核各市场实际保存价格和利润率。
- 多草稿工具共用 `services/batch_output.py` 计算响应的 UTF-8 JSON 字节数。超过 210,000 字节时，批量试算依次省略候选、相邻档明细、同卡组和市场汇总，按 `candidates_omitted`、`quantity_steps_omitted`、`co_publish_groups_omitted`、`summary_omitted` 和 `detail_hint` 使用草稿和试算 ID 从 `draft.bundle_simulations` 分页续读。批量属性读取先缩小 SKU 页并返回准确的 `next_offset`，公共资料仍过大时以 `summary` 保留版本和缺项统计，按草稿 ID 调用 `draft_attributes_read` 补读。重复分组在裁剪前按商品 ID 与 `erp_shared.collection.collection_link_key` 生成。
- `external_request_context.py` 归一化类目编号，`external_request_limiter.py` 将只读类目接口计入独立预算，默认上限 150 次。普通 AI 工具单轮上限为 100 次，Yandex 类目定义缓存 24 小时。`publish_capabilities.py::validate_products_publish_batch` 并发校验后顺序回写预检，单份异常单独计数。`sku_publish_adapter.py` 按 `sku_listing_attributes` 读取子件有效件数，允许按组合包数或内含总数填写。
- 组合 SKU 生图与文案：保持 1 SKU = 1 图；`ImageStylePreset` 与 `ImageSetPlan` 新增 `allow_main_image_text: bool = False`（内置预设默认关闭），`MAX_SYNTHESIZED_SKU_REFERENCES` 升至 `6`，`image_translate_service.select_source_images` 保持调用方 `image_ids` 顺序；`image_set_service.py` 按有序子 SKU 参考图生成组合 SKU 图并在 dedup 键附加 `|bundle:{sig}`，`image_preset_service.py` 适配 `allow_main_image_text`（关闭时纯实物展示全部子件及数量，开启时允许简洁目标语言组合/件数标注）；`copy_service.py` 对 `is_bundle=true` 的组合 SKU 隔离人工手填 `sku.name`（仅传 `sku_id`/`is_bundle`/`total_units`/`bundle_items` 及已填 `attributes_by_target` 平台属性，经 `CategoryCatalog.cached_attribute_labels` 本地缓存解析属性名且零远端请求）并注入 `SKU selection mix`（`bundle_only` / `mixed_single_and_bundle`）；`schemas/copy.py::LocalizedCopyOutput` 新增仅给运营查看的中文 `warnings`（落库至 `draft.copy_warnings`，前端 `DraftEditorPanel.vue` 黄条展示与 `draft_read`/批量回执透出，永不进入平台发布报文）及 Yandex/Ozon 多 SKU（≥2）逐项 `sku_titles`（落库至 `draft.sku_items[].title`，经 `apply_copy_payload_to_draft` 统一落盘，留空回退公共 `draft.title`）；`sku_publish_projection.py::sku_context` 与 `sku_model.py::single_sku_publish_draft` 在 Yandex/Ozon 替换单 SKU 标题前先显式冻结公共 `grouping.name`，防止 Ozon `_ozon_attributes` 重读 `draft.title` 导致拆卡，`publish_validation.py` 对 Yandex/Ozon 补齐 120 字符 `TITLE_TOO_LONG` 预检；前端 `BundleSkuDialog.vue` 勾选/改量自动派生默认组合名（手动修改后停止联动，支持「重置为自动名称」）。
- 组合 SKU 核价、尺寸估算与发布：`draft_pricing.py` / `pricing_service.py` 在 `calculation_basis["bundle_basis"]` 记录组合构成并参与报价指纹；`yandex_pricing_selection.py` 输出分仓诊断 `excluded_sku_ids` 与 `displaced_skus`；`draft_package_estimates_propose` 支持普通与组合 SKU 传 `allow_overwrite=true` 纠正已有尺寸（或原子 SKU 已有毛重）并记录 `previous_dimensions` 供审批对比；`ozon_export_pricing.py` 按子件聚合组合成本/电液并修正 `restock` → `resell` 校验；`publish_validation.py` / `publish_validation_session.py` 按 `(platform, account_id)` 隔离 `local_sku_conflict`（复用 `online_product_service.account_identity`），`sku_publish_adapter.py` 新增 `BUNDLE_COMPONENT_INACTIVE` / `BUNDLE_BARCODE_DUPLICATE` / `BUNDLE_WEIGHT_BELOW_COMPONENTS` / `BUNDLE_UNIT_COUNT_MISMATCH` 预检项（缺失子件时直接记录 `BUNDLE_COMPONENT_INACTIVE` 并跳过该 SKU 叶子校验）；`sku_publish_projection.py::sku_context` 投影组合 SKU 时保留所引用子 SKU 主档事实（`single_draft.sku_items` 仍仅含当前组合 SKU），确保叶子适配器重调 `normalize_product_fields` 时支持仅选组合 SKU 独立预检与发布。前端 `OnlineProductsPanel.vue` 将 `kind === 'group'` 展示文案统一为「合卡商品」以区别于组合 SKU。

## 商品发布

- 草稿箱的「已发布」表示该草稿已成功提交发布任务：索引按 `publish_jobs` 中同商品、同草稿的持久记录归类，入队后立即生效，失败或后续编辑不撤销该归类；未入队的预览不计入。该展示状态不改写草稿 `publish_status`、SKU 回执或任务结果，不能据此判断平台已上架。界面加载及修改响应均返回全部草稿，由现有分区筛选显示。

- 主 Agent 按 `erp_web/assets/prompts/global_chat/drafts.md` 处理完整发布准备，逐目标核对类目禁售、文案、销售图片、公共及 SKU 属性、选品、库存、包装和有效售价，再预检。单项任务保持原范围，实际发布须另有明确授权。
- `prepare_product_publish` 使用 `prepare_and_evaluate_publish_validation` 的阶段结果：基础资料失败就返回并保存该失败，不再追加最终图片校验；准备成功仍使用该流程的持久化后回读与最终校验。
- 发布预检与入队使用相同的业务校验，检查源图及托管配置，入队仍验证 digest。图片水印和上传由发布任务执行。
- 核价指纹由 `pricing_service.pricing_calculation_fingerprint` 生成，v2 对 JSON 数字统一整数表示，避免页面往返将 `18.0` 写成 `18` 导致失效。`pricing_calculation_fingerprint_matches` 保留旧摘要读取，并仅为历史 Yandex 费用请求恢复明确的 float 字段类型；金额、尺寸或其他事实变化仍须重新核价。
- 条码资料按目标市场和类目定义显示，共享资料不再提供 UPC 豁免开关。Mercado 的 `EMPTY_GTIN_REASON` 是目标 `attributes` 中的可编辑类目字段，`DraftBarcodeFields.vue` 在类目与发布预检区域展示平台候选原因；预填仅使用平台返回的默认候选，已有值和明确清空均不覆盖。`mercadolibre_attribute_contract.py` 在逐 SKU 编译时只为缺条码的 SKU 提交原因，有实际条码时提交 GTIN。历史 `allow_gtin_exemption` 仅在 Mercado 且尚无显式原因字段时保留读取支持，变更不会撤销其他市场预检；新编辑使用目标属性。
- `DraftWarrantyFields.vue` 在 Mercado 与 Yandex 发布区域展示各自的保修设置。Yandex 由 `YandexWarrantyFields.vue` 编辑草稿 `guarantee_period`（时长、单位、可选说明），保存后由 `product_model/yandex_warranty_model.py` 校验，经 `publish_yandex.py` 写入官方 `catalog.offer.guaranteePeriod`；不补默认期限，未填写给出提醒，填写不完整或无效则阻止发布。修改仅使 Yandex 预检与发布预览失效，不更改已发布商品。官方契约见 [updateOfferMappings](https://yandex.ru/dev/market/partner-api/doc/ru/reference/business-offer-mappings/updateOfferMappings)。
- Mercado 保修仍使用 `DraftWarrantyFields.vue`。未配置时界面将“无保修”写入草稿 `sale_terms`，随预检前保存提交；已有保修类型、时长和其他销售条款保留。该字段继续使用既有持久化格式，但前后端均只使 Mercado 的预检失效。后端仍校验实际提交的条款，不在 payload 构造阶段静默补值。

- `erp_web/product_model/sku_model.py`：商品实际 SKU、来源快照、草稿选品与每行卖家编码的唯一契约。商品保存全部实际规格；草稿通过 `sku_id` 引用，卖家编码绑定 `draft_id + sku_id`。已发送的编码和远端关联不能由普通保存覆盖。
- `product_model/body_dimensions.py` 从本款明确标注提取本体尺寸，采集和重采集由 `sku_model.py` 保存，人工修订和原图依据按字段保留。直径、厚度、深度独立于包装三边。旧快照没有本体字段时，只有规格未变才可在刊登时读取原标注。
- `runtime_units/listing_dimensions.py` 按已选款、当次类目及刊登方式匹配本体属性。`PreparedPublishContext` 在拆分单款前计算，规格检查、预检和提交共用结果。仅补入能核实且符合单位与约束的空项，不回写人工属性或使用包装值。组合刊登的公共尺寸必须所有已选款均有依据且一致。缺据、冲突及无法换算的字段按 SKU 提醒，必填仍由平台规则阻断。回归见 `tests/test_listing_dimensions.py`。
- `erp_web/runtime_units/publish_context.py`：一次发布评估共享类目定义及类目币种查询结果。币种结果仅在当前上下文及其 SKU 投影间复用（包括空结果），按类目与授权隔离，不跨请求缓存或持久化。
- `erp_web/runtime_units/sku_publish_projection.py`：逐 SKU 合并草稿覆盖值、目标属性和独立核价结果，并校验平台组合条件。先缩小输入再复制：临时单品视图只带当前 SKU、当前平台草稿和图片池，不带整组选品、来源规格或历史预检结果，也不写回主档。组内校验只保留 `SkuGroupingMember` 的身份与属性，不保留所有商品投影；重复组合逐组返回有界说明，受影响身份保存在 `PublishValidationIssue.affected_sku_ids`，不复制规格名称与逐 SKU 错误。
- `erp_web/product_model/precheck_model.py` 是预检错误合并的纯领域 owner。按原因、字段、级别及修复建议合并，图片 ID 归入 `affected_asset_ids`，同类 SKU 问题只附去重 `affected_sku_ids`；不同属性或不同原因不能合并。SKU 组校验逐项汇入累加器，不再生成含完整预检的 `sku_results`。后者仅在发布执行回执中继续存在，不属于预检。
  草稿根及各站点的预检在 `normalize_platform_draft` / `normalize_draft_target_site` 读取和保存边界归一化；历史逐 SKU 副本先合并独有错误再移除，下次写入仅保存新格式，不触及原生对话审计或远端发布回执。界面显示合并问题和影响数量，AI 与 HTTP 使用同一合并结构，不能只在模型输入阶段隐藏冗余。
- `erp_web/runtime_units/sku_precheck.py`：平台无关的纯预检问题汇总。以错误码、类目差异字段和受影响 SKU 集合关联必填缺失与整组空值检查；其它组合约束独立阻断。以 `PublishValidationIssue.affected_sku_ids` 和 `PublishRelatedIssue` 保留规格身份与关联校验，并按类目定义定位填写入口。
- `runtime_units/publish_validation_session.py` 只承载单次校验的共享读取：店铺配置、相同仓库方案的验证结果和图片检查缓存。`SkuGroupPublishingAdapter.validate_draft` 每次创建新作用域，经 `PreparedPublishContext.with_product` 传给叶子；基础与最终校验不共用缓存，不持久化、不跨请求保留。
  Yandex 在组入口规范化一次，叶子检查已准备的 SKU 投影；直接调用 `validate_yandex_draft` 仍在入口规范化。`yandex_attribute_checks` 合并属性检查，必填判断复用 `product_model/category_model.py::unresolved_required_attributes_in_draft`。
  组入口检查成本、尺寸及库存，叶子继续检查核价指纹与店铺币种身份，避免重复报告同一变化。
- 图片预检只检查引用、源图可读取性/大小、外链合法性与默认 S3 托管配置就绪状态，不提前打水印、不上传、不因历史水印或目标指纹变化阻断预检；完整解码、水印合成与上传统一下沉到发布提交执行期。同一次校验内相同资产只检查一次，资产资料不同不得复用；下一次校验重新读取文件和托管配置。
  发布提交执行期通过 `ImageDeliveryService.prepare_product` 最多四路并发传输，全进程共享上限；每个线程独立创建存储客户端并继承请求审计上下文，失败后停止派发新图片，等待在途请求结束，并按内容对象先 `HEAD` 再 `PUT` 自动复用 S3 对象。
  前端发布预检工作台精简为「发布预检 → 确认发布」两步：`/api/publish-precheck` 单步校验并在通过时直接返回摘要、`validation_digest` 与 payload 预览，不再经过已退役的 `/api/publish-payload-preview` 进度流与 `product_publish_prepare` 工具。
  Yandex 数值约束在定义转换时保留零值，兼容读取空上下限；预检复用属性编译规则，在发布前报告越界、非有限数字或无效规则，不能等到外发构造时才暴露 `Decimal` 异常。
- Yandex 型号按具体类目要求判断，不设通用“型号必填”阻断。无类目参数时省略 `parameterValues`，显式提供时必须为非空数组；类目必填、枚举、单位、文本格式校验仍保留。依据：[官方商品写入接口](https://www.yandex.ru/dev/market/partner-api/doc/en/reference/business-offer-mappings/updateOfferMappings)、[官方类目参数规则](https://yandex.ru/dev/market/partner-api/doc/en/reference/content/getCategoryContentParameters)。
- `erp_web/runtime_units/sku_publish_adapter.py`：注册表唯一发布入口，委托 `sku_precheck.py` 汇总 SKU 预检错误和提醒；编译带每项身份的冻结 SKU 清单；平台叶子适配器保留原生单品 I/O。每项写前落盘、写后保存响应，成功项按内容指纹跳过，未知结果禁止再次创建，异步确认仅推进原任务。
  Yandex 经 `runtime_units/yandex_publish_batch.py` 按同一实际 Business / Campaign 及接口上限合批
  商品资料、上架条件、价格、库存和确认读取；发送前及响应后仍逐 SKU 持久化原检查点。
  发布计划与库存证据保存选中仓库及其实际 Campaign，确认查询使用该 Campaign。
  合批不改变发布成功判定、手动重试与未知写入规则，不增加重启后续发。
- `erp_web/facades/agent_tool_visibility.py` 在原生工具集的 `prepared` 阶段检查目标草稿已选、启用的 SKU。缺包装边长时，当前允许的商品读取、原图识别、运费区间试算与估算确认工具直接可见；无页面目标时从本轮真实的草稿读取或核价缺项回执定位。工具可见性不产生写入或授权。
- 核价页或主对话可以发起包装尺寸（cm）与毛重（kg）估算。`package_estimate_capabilities.py` 使用草稿已选 SKU（及已选组合 SKU 引用的原子子 SKU 毛重）和商品版本，由 `services/package_freight_preview.py` 读取本地运费表比较包装区间两端，不请求汇率、报价或选仓。逐 SKU、市场读取 `tier_verdicts`，端点样本不代表全量。`draft_package_estimates_propose` 校验范围、按本次字段类型的缺失覆盖、单位密度异常（`< 0.1 cm` 或 `> 25 g/cm³`）及本款已确认的刚性容量和适用的子件装箱下限，试算和审批复用同一校验；读图改为按证据缺口按需核查，不设强制读图门禁；组合 SKU 毛重禁止直接估算以免冻结 `weight_override`，须对原子子 SKU 估算由系统自动求和派生。端点报价只供估算比较。确认建议使用 Pydantic AI 原生审批，快照标记 `approval_tier="local"`（询问审批等待人工核对，自动审批与完全授权自动批准），摘要与前端 `PackageEstimateReview.vue` 同时展示 `cm`/`kg` 单位与 `previous_dimensions` 覆盖对比。确认后经 ProductStore 保存建议值和逐字段依据，商品编辑及重采集按当前值保留适用标记。
- 前端 `ProductSkuEditor.vue` 维护商品事实，`DraftSkuPanel.vue` 负责草稿选品和覆盖，`actions/pricing.ts` 按 SKU × 目标调用现有核价引擎。包装资料或费用改变后必须重新应用售价。
- `erp_web/product_model/sku_image_model.py`：SKU 图片资产引用与原图地址迁移的纯函数 owner。采集统一下载规格图并按来源去重；内部 `image_asset_id` 是唯一关联，草稿以同名覆盖字段单独选图。旧持久化 `image` 只在读取边界迁移，发布不再按 URL/路径匹配。
- 前端 `SkuImagePicker.vue` 从素材池选图；商品素材池“关联 SKU”复用商品保存入口；草稿 V2 不提供配图入口。`replace_selected` 处理结果只替换当前草稿的相应 SKU 引用，换图不使核价失效。无调用方的 `set_sku` 素材标记 action 已删除。
- 商品 schema 当前为 4；保留本地商品及草稿的 SKU 图片地址迁移能力，不恢复旧的按下标选品格式。详见 `docs/sku-workflow.md`。
- `erp_web/http_route_units/publish_routes.py`：发布预检（`/api/publish-precheck`）、发布队列入队（`/api/publish-bus/enqueue`）、
  重试（`/api/publish-bus/retry`）及 `POST /api/publish-bus/reconcile`。reconcile 只查询已持久化任务，不重放发布修改。
  原 `/api/publish-payload-preview` 路由已退役。
- `erp_web/http_route_units/get_routes.py`：发布任务列表与指定 Job 详情。
  店铺商品发现、查询和销售状态管理由在线商品模块负责。
- `erp_web/facades/publish_facade.py`：HTTP 层唯一发布 facade；业务编排进入
  `erp_web/runtime_units/publish_workflows.py`。
- `erp_web/runtime_units/publish_result_confirmation.py`：发布单次确认与回写的唯一 owner。
  提交回执进入 `pending_confirmation`；统一任务队列安排有限只读查询，人工入口共用预算与冷却。
  确认成功、失败和部分成功回写原任务及草稿；查询失败保留受理事实和原回执。价格隔离转 `needs_attention`，停止普通自动查询。
- `erp_web/runtime_units/publish_adapter.py`：发布平台适配器注册表。只有这里注册且
  在 `marketplace_registry.py` 声明 `CAP_PUBLISH` 的平台才允许进入真实发布流程。
- `erp_web/services/mercadolibre_target_contract.py` 与
  `erp_web/services/mercadolibre_market_precheck.py`：Mercado Libre 多市场预检的确定性
  契约与展示投影。前者按用户原始 `sites_to_sell[]` 顺序校验每个市场 operation，后者把
  结果分为父级与逐市场 `blocked/passed`；任一确定性错误必须保持顶层 `ok=false`。
  当前店铺授权 operation 为 `CBT CN International Drop Shipping + remote` 时，按官方
  Cainiao 规则检查长≤60cm、宽≤40cm、高≤35cm、三边和≤135cm；墨西哥、智利、
  哥伦比亚、巴西和阿根廷的包装重量≤15kg，乌拉圭≤20kg。市场级规则通过独立的
  scope 元数据投影，字段仍指向真实的 `package_dimensions`，投影后不得把内部 scope
  元数据返回给客户端。平台运行时的 `item.shipping.mode.not_supported`，或远端仅返回
  `can't send the product in this kind of shipment` message 时，只映射为中性的“物流方式
  不支持”，不得仅凭一次类目切换实验诊断为类目不兼容；当前不可运营市场也
  只根据真实远端响应映射，不固化为永久预检规则。新确定性规则必须有当前官方路线文档，
  并严格限定 business model、物流和市场，不能把旧承运商或单次发布结果扩大化。
- `erp_web/runtime_units/publish_mercadolibre.py`：Mercado Libre 专属发布与错误处理。每个 SKU 按发布目标在
  `sku_items[].publications[target].result.publication` 保存远端事实；其中 `model` 明确区分 `user_products` 与
  `traditional_global_items`，前者以 `siteless_user_product_id` 为全局身份，后者以
  `parent_item_id` 为 CBT 全局身份，`publication.markets[]` 统一保存各销售市场的
  item/user-product 投影。
- `erp_web/marketplaces/publishing.py`：只按已验证授权写入 payload 的
  `_listing_model` 显式分发，远端错误不会触发 fallback。User Products 首次创建向
  `POST /global/user-products/families` 发送单元素数组，并要求响应 cardinality、
  Siteless ID 与每个市场的 Item/Local UP 映射严格闭包。已有 User Product 新增市场时
  先调用 `POST /global/user-products/{id}` 并确认映射；只有当前 payload 与本地
  `confirmed_payload` 存在可证明的字段差异时才执行共享字段 `PUT`，纯新增市场不发送
  无关更新，缺少可信旧快照的复杂字段不猜测重提。若 PUT
  异步则按统一确认策略单次读取 `/user-products-families/tasks/{task_id}`，任务根必须 `finished` 且每个
  User Product 都有明确 succeeded/failed 终态。确认阶段不得再发新增市场 mutation。
  写响应身份漂移、确认响应畸形、写请求结果不明或崩溃窗口进入 `outcome_unknown`，保留活动
  锁并禁止自动重放。存在 task ID 时，用户可从发布任务页触发只读对账；只有确认
  `applied/partially_applied/not_applied` 后才把 job 收敛到终态并释放同草稿/平台锁，
  初次 unknown 与最终对账结论分别保存审计日志。没有 task ID 的未知
  创建仍必须通过 Mercado 后台或支持渠道人工确认，不能猜测或强制解锁。传统模型首次
  创建使用完整 `POST /global/items` 并保留 `parent-item-info: true`；已有父项只用最小
  `sites_to_sell` 请求调用 `POST /global/items/{parent_item_id}` 添加尚无 `item_id` 的
  operation，已有 Item 绝不重复 POST。标准发布不执行全量 PUT；父根 payload 与已创建
  市场字段由 `confirmed_payload` 锁定，变更时必须创建新的 Global Item。响应只把通过
  operation 闭包校验的 `item_id/site_items` 作为真实成功身份；绝不恢复区域 `/items`。
- `erp_web/runtime_units/platform_query_capabilities.py` 提供商品、订单及发布任务查询；
  Agent 发布统一经过预览确认与持久队列；在线商品也向主 Agent 开放领域能力，见 [在线商品 AI 接入](online-product-ai.md)。
- `erp_web/runtime_units/publish_ozon.py`：Ozon `/v3/product/import` payload、
  草稿目标站点中的 `type_id/category_id + description_category_id` 配对、异步导入
  终态确认及错误字段映射；不得从商品级 `local_platform_categories` 回捞发布类目。
- `erp_web/marketplaces/yandex_http.py`：Yandex Market Partner API 的唯一 HTTP 边界
  （Api-Key 认证、HTTP 420 限流识别、`errors[]/warnings[]` 解析），覆盖 token 信息、
  campaign、商品映射、价格、库存与类目请求；HTTP/网络错误分类为类型化
  `PublishAdapterError(retryable)`，不包含发布编排。
  `GET /v2/campaigns/{campaignId}` 响应按顶层 `campaign` 解析（无 result 包装）；
  HTTPError 响应体中的平台 `errors[]/warnings[]` 同样解析并逐字段脱敏后保留。
  403/404 按请求上下文分类，不得一律判定为“API-Key 权限不足”：Campaign 端点的
  403/404 提示 Campaign ID 不属于当前 API-Key 所在柜台（确认填写的不是 Business ID），
  token/仓库/价格端点的 403 分别提示对应方法权限（如 INVENTORY_AND_ORDER_PROCESSING、PRICING）。
- `erp_web/runtime_units/publish_yandex.py`：Yandex 发布 payload 构造（按
  “目录商品 / 上架条件 / 价格 / 库存”分组）、`validate_yandex_draft()` 平台校验、
  checkpoint 状态机与错误映射。`publish_yandex_payload()` 只执行第一个尚未完成的
  远端 mutation；`advance_yandex_submission()` 依据已持久化 checkpoint 推进剩余写步骤，
  `poll_yandex_publish_status()` 只读确认；
  重启后提交停止，手动重试跳过已完成及结果未知的写步骤。价格写入按已验证 `only_default_price` 分流
  Business/Campaign 级接口，价格进入隔离区时阻断自动确认。
  新编译的目录商品不携带 `basicPrice`，价格统一由上述独立步骤写入；已持久化的批准
  payload 与 checkpoint 保留原内容和恢复能力。图片按最终 URL 保序去重后再取前 30 张，
  不改变首图、草稿素材引用或其他 SKU 的图片。标题、描述仍使用草稿文案，不由发布器推测改写。
- `erp_web/schemas/yandex.py`：Yandex wire 与发布状态机 shape（token/campaign/
  checkpoint/result 等）的唯一 owner。
- `erp_web/stores/config_store.py`：店铺授权摘要与 `_auth_status_label`。Yandex 在线
  派生的动态授权元数据（`business_id`、scopes、价格/库存能力、仓库等）只持久化到
  SQLite `store_auth` auth detail，不进入静态 JSON；真实 token 或 Campaign ID 变化时，
  同一次保存原子清除旧派生能力与成功态，状态回到“已保存，未测试”。
- `erp_web/facades/product_facade.py`：保存 Ozon 草稿时，若只提供 `type_id/category_id`，
  通过当前 Ozon 类目缓存自动解析并持久化隐藏的 `description_category_id`。
- `erp_web/runtime_units/runtime_api.py::publish_product`：平台无关的预检、artifact、
  日志与商品发布状态持久化；成功结果中的 `item_id/product_id/offer_id` 会写入草稿
  `last_publish_task`，作为后续更新同一远端刊登的身份依据。
- `erp_web/runtime_units/publishing_bus_core.py`：SQLite 发布任务和并发执行；适配器
  必须返回可验证的远端成功证据。所有 enqueue 都必须提供可信 `idempotency_key`；SQLite 原子占用
  该键，并把 `product_id + platforms + draft_id/site/product_id targets + confirmation digests` 保存为
  不可变事实。同键同事实
  返回原 job 且不重复提交，同键不同事实返回 `PUBLISH_IDEMPOTENCY_CONFLICT`。人工页面队列入口使用
  服务端生成的 `manual:<uuid>`，不复用全局任务的稳定键。`GET /api/publish-bus/jobs` 返回按时间倒序的轻量任务摘要，
  支持 cursor、状态、平台和商品筛选；平台摘要从不可变的已批准 payload 白名单投影
  `sites_to_sell[].site_id/logistic_type`，使 CBT 父刊登下的实际销售市场可见，但不返回
  售价、标题、属性或其他 payload 内容。`GET /api/publish-bus/status` 只返回指定 Job 的完整详情。
  `POST /api/publish-bus/reconcile` 对已有任务做单次只读确认，适用状态与触发时间遵循
  本节的发布结果确认契约；对账期间保留活动锁，终态后执行草稿补偿持久化。
  两个读取接口都不返回 worker 恢复专用的完整商品快照、approved payload、digest、店铺 identity 或
  幂等事实。
- `erp_web/runtime_units/publish_capabilities.py`：发布摘要包含当前已授权店铺的脱敏稳定
  `store_identity`；validation digest 同时绑定商品、草稿、平台、站点、店铺身份和规范 payload
  （本地原图及需水印外链以 `pending-asset:<asset_id>:<source_sha256>` 编码，源图变化立即使旧确认失效）。
  `product_publish_validate` / `product_publish_validate_batch` 是严格只读边界，不调用平台 `prepare_product`，
  只校验业务字段、源图可读性/外链合法性与默认 S3 托管配置就绪状态，不上传图片或改写商品。原 `product_publish_prepare` 工具与
  `image_delivery_persistence.py` 已退役。
  确认后提交会重新执行确定性校验并常量时间比较 digest，检查套图批次未处于 `queued`，随后把已批准
  payload/digest/identity 写入 PublishingBus job。worker 现取凭据并独立运行（`request_operation(..., detach=True)`），
  外发前复核店铺身份与完整 digest：若 payload 含 `pending-asset` 引用（或开启水印的外部原链），
  先进入 `preparing_images` 阶段核对原图内容哈希、调用 `adapter.prepare_product`（Yandex 复用 300s 仓库缓存）按最新水印合成并上传至 S3 / Mercado，
  在深拷贝的 `outgoing_payload` 中替换为真实 HTTPS URL / `picture_id`（保留逐 SKU `fingerprint` 以保持重试幂等）并执行
  `allow_pending_images=False` 严格校验后再进入 `publishing_approved_payload` 外发。
  Capability 还会在重校验与队列准入前按完整确认事实恢复既有 job，封闭
  “job 已落库、工具回执尚未保存 job_id”的崩溃窗口。店铺切换、payload 篡改、原图篡改或事实冲突都会在网络调用前安全失败。
- 发布错误类型化契约：PublishingBus 不自动重放失败的业务提交；写入结果未知进入
  `outcome_unknown` 并保留待核实状态。HTTP 420/429 不返回可立即重试标志，认证及限流
  类型化错误经工具边界继续保留。只有统一请求管理器可以按显式只读预算重试。
- `erp_web/schemas/image_hosting.py`：S3 配置、交付字段、错误及测试结果的共享契约。
  `app_config.py` / `stores/config_store.py` 仍是唯一配置 owner：`image_hosting` 保存多个
  稳定 id 配置和一个默认项；Access Key ID 与 Secret Access Key 仅写入 SQLite
  `runtime_secrets`，公开响应只提供配置状态。省略或提交掩码保留秘密，`clear_secrets`
  显式清空；默认项先解除或切换才能删除，删除配置不触碰远端业务对象。
- `erp_web/services/image_hosting_config.py`：纯字段校验、目标指纹及公开 URL 拼接。
  上传 Endpoint 与公开入口独立配置；目标指纹绑定 Endpoint、Region、Bucket、路径、
  公开入口与寻址方式。改名与凭据轮换不改变对象身份，凭据轮换使测试版本失效。
- `erp_web/services/image_content.py`：纯图片字节校验、格式识别与 `build_contact_sheets` 联系表网格拼图；统一限制读取大小，
  提供真实内容哈希，独立于 S3、网络和持久化。
- `erp_web/services/image_media_service.py`：媒体入库优化、本地 WebP 缩略图与 S3 `preview/` 异步同步的单一 owner。
  本地磁盘原图是唯一事实源，数据库不持久化 CDN 域名；入库时（`image_service.py`、`image_translate_service.py`、`desktop_asset_service.py`）将无透明通道 PNG 压缩为高画质 JPEG（Q92 + EXIF 校正），含真实透明通道原样保留，并原子生成 `data/images/.thumbs/<sha[:2]>/<sha>_{thumb,preview}.webp`（长边 320px/960px，并发按 `(sha, variant)` 加锁去重）。
  若管理员已配置共享默认 S3，有界后台线程池（`copy_context` + `release_guard` 保护）异步推送至 `{prefix}/preview/<sha[:2]>/<sha>_{thumb,preview}.webp`（经 `S3ImageStorage.deliver_preview` 与 `image_hosting_config.preview_storage_key`，与发布原图 `assets/` 双目录隔离，按 `(target_fingerprint, sha, variant)` 本地轻量记账，切换 S3 目标零迁移自动失效回填）。
  `image_pool_core.py` 与 `product_store.py` 投影多档位 URL（`thumb_url`/`preview_url`/`original_url` + 本地兜底 `fallback_thumb_url`/`fallback_preview_url`；草稿箱/采集箱列表 `main_image` 输出 thumb 档位并附带 `main_image_fallback`）；`static_routes.serve_file` 支持 `variant=thumb|preview`、强校验 `ETag`/`304`、`private` `Cache-Control` 与 `send_file_stream` 流式发送，`http_handler.end_headers` 放行 `/file` 自身缓存头，Nginx（`champion-cloudflare.conf`/`champion-public-ip.conf`）独立 `location = /file` 开启 `proxy_buffering on;` 并透传 `private` 缓存头；桌面代理 `front/desktop/account-session.cjs` 仅对只读 `GET /file` 启用短生命周期 Keep-Alive 连接池并在半开连接错误时自动重试 1 次。在线商品页（`OnlineProductsPanel.vue`/`OnlinePicturePreview.vue`）纯展示层经 `onlineDisplayImageUrl` 改写 Yandex `/orig` 或自家 S3 `/assets/` 为缩略图并 `@error` 回退原 URL，不改提交给平台的 `pictures` 原值。回归见 `tests/test_image_media_service.py`。
- `erp_web/services/s3_image_storage.py`：唯一 S3 SDK 装配边界，使用固定版本 botocore
  的公开 `before-send` hook 将已签名请求交给统一外部请求管理器。显式注入凭据，
  不读取机器默认 AWS profile；禁用 SDK 重试、区域重定向及可选校验和协议。
  生产交付仅用 HeadObject / PutObject，按真实字节与格式生成
  `<key_prefix>/assets/<sha256前两位>/<sha256>.<扩展名>`，检查 SHA-256 元数据和长度。
  只有明确 404 才上传，冲突、403、限流与未知结果均停止，下一次显式准备先查对象。
- `erp_web/services/image_delivery_service.py`：发布图片 HTTPS delivery 唯一边界。
  外部 HTTPS 直链（未启用水印时）直接透传；本地图片与启用水印的外链在发布提交执行期使用当前默认 S3 目标，
  按内容哈希 `HEAD`/`PUT` 自动去重，不在预检阶段触发上传或写回商品池。
  `inspect_product` / `inspect_mercado_sources` 严格只读无网络，检查源图可读性、外链合法性与默认托管配置就绪状态。
- `services/watermark_service.py` 使用 Pillow 和随应用分发的 Noto CJK 字体合成斜向平铺的文字／自定义图片水印（两者可同时使用），
  预览与发布调用同一实现。`watermark_assets.publication_image` 在仓库外临时目录生成副本，
  远程原图复用受管安全下载；不覆盖本地原图，不处理物流报单图片。
  水印在发布提交执行期（`PublishingBus._publish_approved_payload`）覆盖共用图和已选 SKU 图，有文字或图片内容即生效，全部清空则不添加；
  修改水印配置不会阻断预检。Mercado 独立图片上传也使用同一合成服务，在 `platform_uploads.mercadolibre` 保存水印指纹与原图哈希以支持重试复用。
  在线商品新选入的源图片同样处理，已有远端图集仅排序／移除不重加水印。回归见 `tests/test_watermark.py`。
- `erp_web/services/image_hosting_transport.py`：S3 和匿名图片请求共用的 HTTPS 安全传输。
  拒绝私网、云元数据和重定向，连接固定已验证的公网 IP，保留原主机的 TLS 校验；
  下载受时间、字节数与图片尺寸限制。DNS、建连及 TLS 握手的发送前失败返回
  `ExternalRequestNotSent`；Fake-IP 保留地址给出明确的 DNS/代理排查提示。
- `erp_web/services/image_public_access.py`：统一请求管理器下的匿名 GET 检查，不携带
  存储凭据、店铺授权或 Cookie。验证实际图片类型和内容；结果仅代表当前服务器视角，
  不作为市场抓取成功或确定性 digest 的证据。
- `erp_web/facades/image_hosting_facade.py` / `http_route_units/image_hosting_routes.py`：
  图片托管配置的薄 HTTP 编排。`GET /api/image-hosting` 读取脱敏列表；
  `POST /api/image-hosting/save|default|delete` 仅改配置，`POST /api/image-hosting/test`
  对本次表单配置显式上传小图片、检查对象并匿名 GET，最后尽力删除本次独立测试 key。
  上传、公开读取与清理分开报告，测试结果绑定配置版本，不静默保存未保存表单。
  测试结果记录上传和匿名检查是否已执行；PUT 发送前被拦截时跳过匿名 GET 与
  DELETE，不声称有残留对象。PUT 后 HEAD 失败仍尝试精确清理本次测试 key。
- `front/src/components/auth/ImageHostingSettingsPanel.vue`：挂载于「系统设置 → 企业共享配置」（仅管理员可见），提供列表、凭据表单、
  默认项与显式测试。复用 WorkspaceDialog，提交中禁止关闭和重复提交；修改表单后
  旧测试结果失效。高级设置提供可取消的“移除已保存凭据”，保存时一次移除两项；
  默认配置须先解除默认，普通输入留空保留原凭据。
  批量发布允许尚未准备的图片进入“准备素材与发布预览”，最终通过
  并确认后才能入队。Mercado Libre 保持平台图片接口与 `ml-id:*`，不走 S3。

Ozon 创建/更新商品是异步操作。提交 `/v3/product/import` 获得 `task_id` 后，必须
按统一延迟确认策略读取 `/v1/product/import/info`；只有每个商品返回 `status=imported` 且没有逐项错误，
才写入 `real_publish_success`。拿到 `task_id` 本身不算发布成功。

Yandex 上架确认同样是异步操作。`offer-mappings/update` 提交后通过统一延迟确认策略回读
Business 商品映射与 Campaign 商品状态确认终态；每次显式确认只查询一次，
pending 状态不得记为发布成功，也不触发无限自动轮询。确认时 cardStatus（官方 OfferCardStatusType，无
PUBLISHED 值）先于 Campaign 状态裁决：`HAS_CARD_CAN_UPDATE_ERRORS`/`NO_CARD_ERRORS`
表示本次变更未被接受（即使 Campaign 仍为 PUBLISHED），审核中状态保留待确认；
只有卡片接受态配合 Campaign `PUBLISHED` 才判定成功。Business 级库存（无仓库组）
写入单一选定发布仓库，避免单一库存数复制到多个仓库造成放大。

## 架构与回归入口

- `tests/test_ai_context_architecture.py` 与 `tests/architecture/`：依赖方向、持久化、平台契约和退役入口守卫。
- `tests/test_ai_capability_architecture.py` 与 `tests/test_ai_capability_coverage.py`：能力声明、权限及 HTTP 入口覆盖。
- `tests/test_pydantic_native_contracts.py`、`tests/test_native_agent_integration.py` 和 `tests/test_native_reliability.py`：原生 Agent 契约、持久化与故障恢复。
- 领域回归按相关模块选择；前端测试就近位于 `front/src/`。验证命令见根目录约定及前端规范。

### SKU 平台属性填写

主对话通过 `draft_attributes_read(scope=sku)` 按目标读取 SKU 事实（默认全部，可主动分段），多项修改通过 `draft_changes_apply` 一次提交差异，单项可用 `draft_sku_attributes_update`；后端不再分批调用其他模型。公共属性写入拒绝变体字段，SKU 写入拒绝公共字段，均不改来源商品事实。`DraftSkuAttributesEditor.vue` 继续复用平台枚举、集合和单位控件进行手工编辑；`DraftSkuPanel.vue` 只负责选品及详情位置。

`sku_custom_attributes.py` 继续负责 Mercado User Products 自定义规格的纯契约，发布编译与组合预检共用。来源规格和历史 `source_option_translations` 数据仍可读取，当前属性填写由主对话直接按事实判断。

SKU 新草稿默认选品由 `sku_model.new_draft_sku_rows` 定义：全部启用规格选中，停用规格不选中。`collect_helpers.py` 的两条新建草稿路径共同调用它，卖家编码待取得真实草稿 ID 后生成；`DraftSkuPanel.vue` 对新增事实采用相同默认值，并以表头父复选框表示全选、半选和全未选。已有显式取消选择不会因刷新重新选中。空白采集数据不生成 `single` 规格，真实来源删除的旧 SKU 仍保留身份并停用。

### 主对话工具权限与执行回执

- 主对话工具由 `ai_capability_composition.py` 的显式 Catalog/allowlist、Execution Profile 权限与 `AiToolRuntime` 的代码校验决定。用户文本、页面背景和历史消息 metadata 均不产生工具授权表；不再调用额外授权模型，也不持久化按回合推断的写权限。所选草稿及其合法副本范围、字段校验、发布/删除审批继续在既有执行边界生效。
- 主模型结合完整对话理解“是、继续”等指代，工具可用不等于应当调用。问“刚才写没写”时先依据真实回执回答；计划、工具名、发送调用或当前字段存在均不能证明写入成功。只有结果未知或需核实当前状态时才查询。
- 已核对安装的 Pydantic AI 2.43.0 与[原生工具准备](https://ai.pydantic.dev/tools-advanced/#agent-wide-dynamic-tools)、[Deferred Tools](https://ai.pydantic.dev/deferred-tools/) 文档。直接使用原生 `PrepareTools` 管理额度/收尾时间、`RunContext.enqueue` 注入用户消息，以及原生 Deferred 审批/恢复；无需另建授权 Agent、消息历史协议或状态机。
- `product_sku_facts_update` 是 SKU 来源资料写入口，声明在 `runtime_units/product_write_capabilities.py`，契约在 `schemas/product_facts.py`，写入由 `ProductStore.update_product_sku_facts` 持锁执行。请求明确商品 ID、商品版本及逐 SKU 差异；`product_read` 返回对应版本和 SKU 事实。整批校验后更新商品，所有引用草稿读取同一事实。未知 SKU、重复 SKU、过期版本及非法数值均在保存前拒绝。旧 `draft_sku_package_update` 已删除。
- `product_model/source_facts.py` 定义来源归属、Schema 4 → 5 迁移与受影响草稿失效；`db.py` 在商品保存事务内更新全部引用草稿（包括非最新副本）。`scripts/migrate_product_source_facts.py` 提供只读预览和带完整备份的事务清理。商品非空值优先，空值只接受一致草稿值，冲突副本删除；旧商品级采购成本保留为待确认参考，不分配到 SKU。历史报价依据、发布及订单快照不重写。
- `ProductSkuEditor.vue` 承担来源资料及批量编辑；草稿 SKU 和核价缺资料入口定位商品编辑器。刷新同步商品上下文，来源变化使旧报价失效；只发生来源与校验元数据变化时保留未保存的草稿内容和费用。回归见 `tests/test_product_source_facts.py`、`tests/test_native_agent_integration.py` 及前端相关组件测试。
- `draft_sku_attributes_update` 仅写平台类目属性，不能写包装字段。通用 `draft_save` 仍为 internal，不为包装编辑重新开放整对象保存。

### 属性事实边界

主对话不能将混合 SKU 的汇总描述套给每个规格，不能从图片比例猜测尺寸、重量、品牌或认证。读工具提供来源文字与结构化 SKU 事实。用户要求从图中取证时可按需读取对应商品图，信息无法辨认时在主对话说明。

草稿根级 `brand`、`model`、`stock`、`sku`、`upc`、`package_dimensions` 和 `publication` 已退役，`draft_stock_update` 已删除。`draft_read` 按所选 SKU 返回库存、编码和逐目标售价摘要；`draft_attributes_read(scope=sku)` 返回 SKU 的有效条码、成本、包装和差异属性。公共费用/定价规则、图片、属性和整组发布状态继续保留。单 SKU 平台请求使用 `sku_model.single_sku_publish_draft` 临时派生销售资料，不持久化第二份草稿销售字段。UPC 的 `ProductStore.assign_upcs_to_product` 在商品锁内重读后，通过数据库事务为缺条码的启用 SKU 各分配唯一号码；HTTP `/api/assign-upc` 与 AI `upc_assign` 均要求明确商品，允许限定 SKU，保留已有条码，号码不足整批回滚。

## 订单通知与订单快照

- 订单中心 AI 接入复用主 Agent 的 `@ai_tool` → 显式 Catalog/allowlist → Binding Scope →
  `AiToolRuntime` → 原生 Pydantic Tool 链路，不新增订单 Agent、模型循环或审批协议。
  `runtime_units/order_capabilities.py` 提供详情、摘要、显式同步、通知处理、来源确认、采购登记/作废、
  采购查询/同步和本地地址备注；`platform_orders_query` 读取同一份快照，支持状态、关键词和批量货号检索。
  返回的 `items.id` 是其他订单工具的 `order_id`，不是平台订单号。
- 订单检索由 `order_notification_facade.query_orders` → `services/order_query_service.py` 编排，
  `OrderProcurementStore.iter_query_facts` 在同一读事务按批次读取当前账号订单、发布店铺绑定、已确认来源和有效采购记录。
  `services/order_source_resolution.py` 与订单详情共用纯来源解析；远端身份、订单行签名、重复行及歧义检查不省略。
  不读取当前草稿、不解析 SKU 编码、不调用远端；来源字段匹配在分页前完成，避免只过滤第一页。
  `article_numbers` 按编号边界匹配任一货号，`q` 为关键词模式，两者互斥；平台留空覆盖所有已配置账号。
  `items[].items[].matches` 保留来源类型和引用；已确认来源、冻结发布来源、采购记录各自独立，歧义候选不能当作确定命中。
  `coverage` 记录本地扫描范围、缺失/歧义、未配置平台、分页和快照时间，不承诺平台实时或全历史覆盖。
  `queried_at` 仅为查询时间，数据时效看各订单 `checked_at` 与平台 `sync_status.last_success_at`。
  工具只返回订单及行摘要，完整采购、物流、金额明细按需读取详情；通知仅在 `include_notifications=true` 时读取，且按所查平台账号隔离。
  HTTP 订单中心列表继续使用 `read_orders` 的页面契约。回归：`tests/test_order_query_service.py`，覆盖批量货号、跨批次分页、来源变更/作废、账号隔离和原生直接工具/CodeMode。
- `runtime_units/order_purchase_capabilities.py` 提供 1688 单条/批量候选、地址、预览、创建、
  签约状态、支付、原请求核验和官方收银台链接；预览不会下单，创建不会付款，支付单独审批。
  `AlibabaSelfPurchaseService.approval_facts` 只读冻结业务事实并检查账号归属；创建/支付审批绑定
  完整商品规格与数量、金额、渠道、地址、账号及原请求，执行时重核。过长审批拒绝截断，要求缩小采购范围。
  原有请求号、采购数量占位、实时价格复核及未知回执防重继续由采购领域维护。
- `runtime_units/order_fulfillment_capabilities.py` 提供收货仓读取/确认、履约详情、合作服务查询，
  以及面单、包裹、方案、提交、核验、关联、重试、取消等命令。履约修改与收货仓确认统一审批，
  取消履约不影响有效收货绑定。已取消订单通过 `order_fulfillment_update` 的 `plan` 设置本次方案，`FulfillmentService.command` 先只读核实原单已作废，再由 `FulfillmentStore.change` 在同一短事务中复核版本、订单状态、账号、收货绑定和采购占位，调用 `archive_cancelled` 归档旧单并保存新方案；保存后须显式 `submit`，自动规则不能直接重报。`ReceivingWarehouseService.save` 只保存绑定，不归档或重启履约；旧请求的 `fulfillment_revision` 保留读取但不再用于绑定校验。网络查询不持有事务锁，不提供单独重新安排命令。
  重新确认收货绑定、保存服务并显式 submit 后才允许重报，`attempt_history` 保留原报单，`awaiting_resubmission` 阻止已有自动规则越过人工确认。
  绑定当前版本、账号和业务事实；保存资料可能推进既有自动履约，不得把本地提交回执当作远端完成。
  物流凭据、全局承接规则配置及本地面单文件上传继续走可信界面；AI 可以获取平台面单或填写已知公开面单 URL。
- `runtime_units/order_capability_support.py` 持有订单领域 Scope、错误转换和审批支撑；
  `agent_capability_facade.py` 以当前 AppContext 显式绑定。HTTP 与 AI 共用原服务及采购后的同步逻辑，
  facade 的可选 `context` 只用于可信装配，不向模型开放。工具网络仍继承 Runtime 的 deadline 和取消上下文；嵌套领域请求只能收紧期限，面单子操作不得覆盖上层停止检查。
  `schemas/order_capabilities.py` 仅补充调用形状，业务数据复用现有 Schema；`OrderDataResult.data`
  包装复用的领域结果，采购预览/提交保留具名 `record` / `records` 回执。
- `OrderDetailPanel.vue` 将当前 ERP `order_id` 纳入已有页面背景；切换、关闭和停用沿用背景生命周期，
  不发送表单内容或产生额外写权限。新增能力和明确保留的界面入口均登记在 Endpoint Coverage Manifest。
- 约束适配核对：本次使用已安装 Pydantic 2.13.4 / Pydantic AI 2.44.0；原生字段已支持
  [数值及字符串约束](https://docs.pydantic.dev/latest/concepts/fields/)，项目旧编译白名单缺少
  `exclusiveMinimum` / `exclusiveMaximum` / `pattern`，现无损传递并在既有轻量校验器补齐对应断言。
  适配范围只限现有工具 Schema 边界，Pydantic TypeAdapter 仍执行精确参数及业务模型校验；
  若项目移除轻量 Schema 校验边界，这些断言随该边界一同移除，不引入新的校验或执行协议。
  回归入口：`tests/test_order_ai_capabilities.py`，覆盖真实领域服务、原生审批允许/拒绝/完全授权、
  直接工具/CodeMode、身份与审批篡改、未知创建、支付防重及履约版本冲突；网络全部使用替身。

- HTTP 唯一入口：`erp_web/http_route_units/order_routes.py`，覆盖 Mercado Libre/Ozon/Yandex 回调和 `/api/orders` 本地查询及明确用户命令。
- 领域装配：`erp_web/facades/order_notification_facade.py`。平台差异集中在 `runtime_units/order_notifications.py` 与 `runtime_units/orders_{mercadolibre,ozon,yandex}.py`。
- 后台处理：`erp_web/services/order_notification_service.py`，领域任务领取、平台隔离和回调重试；不参与 Agent 生命周期。导航进入订单中心时检查自动同步；`useOrderCenterEntrySync` 只监听实际导航进入，初次挂载、焦点恢复、详情参数变化和本地轮询不触发。后端订单库 `settings` 按平台账号原子保存自动同步尝试时间，间隔由系统设置指定（默认及最低 5 小时），失败也计入且跨窗口/重启生效；手动同步不受该间隔限制。主动同步失败不自动重试，历史重试和过期执行记录转为失败；后台不再创建定期对账任务，旧 `sync_schedule` 表不再读取。
- 持久化：`erp_web/stores/order_notification_store.py`，独立订单库中的收件箱、快照、租约和未读提醒。
- 共享契约：`erp_web/schemas/orders.py`。AI `platform_orders_query` 与界面读取同一份本地快照，不触发同步远端查询，不获取回调凭据。
- 店铺范围：`OrderNotificationService.shops/accounts` 从本地订单领域库读取当前授权店铺；`schemas/orders.py::account_pairs/account_in_scope` 展开并校验精确身份。Yandex 后台同步与在线商品共用 `marketplaces/yandex_http.py::fetch_yandex_shop_names`，按企业及凭据指纹保存完整目录、每批最多 50 个 campaign 查询，订单与交货批次保留实际 campaign。Yandex 同步持久化 `OrderSnapshot.created_at`（平台 `creationDate`）；窗口外本地未终态订单由 `orders_yandex.py::YandexOrderAdapter.read_tracked` 按 `created_at` 分 30 天窗最多 50 单合批回查（无 `created_at` 旧单按最早已知时间锚点最多回溯 6 个 30 天窗口），回调由 `read_order` 复用本地已知 `created_at`。平台同步任务沿用既有身份；页面默认全部店铺，`shop` 仅限定读取与计数，不更改发布配置。采购、回调、履约、收货仓、面单和聊天共用该范围；采购来源按实际店铺身份匹配。回归入口为 `tests/test_order_multishop.py`。
- 金额：`orders_yandex.py::normalize_yandex_amount` 负责订单及 SKU 行的十进制金额归一化，`OrderAmountBreakdown` 保留付款、补贴和积分抵扣。`OrderAmountDetails.vue` 明确商品金额与旧付款快照的口径，不将其标成净到账；明细按平台行小计展示，不再乘数量。
- 发货日期：Yandex 保留 `delivery.shipment` 的日期/时间精度，Mercado Libre 读取卖家发货 SLA，Ozon 使用 `shipment_date`；`orderPresentation.ts::deadline` 仅对带时区时间计算倒计时。
- 前端：`front/src/stores/orderNotifications.ts`、`OrderSummaryCard.vue`、`OrderCenterPanel.vue`、`OrderDetailPanel.vue` 和 `OrderAlertBanner.vue`；原发布 store 中的单平台订单状态已移除。
- 订单中心页面查询由 `read_orders` → `services/order_center_query_service.py` 编排；筛选契约见 `schemas/order_center.py`，前端控件为 `OrderCenterFilters.vue`。通过采购、履约和收货绑定 Store 批量读取当前账号的本地事实，在分页前完成单号／来源／备注检索及阶段、物流、仓库、异常和截止日期的组合筛选；状态页签数量沿用同一筛选范围。仅日期或无时区的截止信息不计算小时级超时，明确时区的时间按请求时区换算。查询不创建履约记录、不调用远端、不触发同步；已归档单号可检索，当前阶段不使用历史报单推断。AI 货号证据查询继续使用原有 `OrderQueryService`。
- 原 `/api/mercadolibre/orders` 和 `mercadolibre_orders.py` 已退役；接入、状态映射、持久化与验证范围见 [订单通知说明](order-notifications.md)。

### 订单买家聊天

- Yandex 订单详情的「联系买家」打开 `OrderChatDialog.vue`；仅点击「获取最新消息」调用
  `POST /api/orders/chat/history`，按平台分页读取完整历史。打开、发送成功、订单同步及本地轮询均不拉取消息。
- `POST /api/orders/chat/send` 创建或获取订单会话后发送文字，使用官方 `context` 参数；
  路由 → `facades/order_chat_facade.py` → `services/order_chat_service.py`，复用 Yandex HTTP 和外部请求管理器。
  聊天查询为只读，创建和发送为写入，无自动重试；账号与返回会话归属必须匹配本地订单。
- `runtime_units/order_chat_capabilities.py` 将 `order_buyer_chat_read` / `order_buyer_chat_send` 显式接入主 Agent，
  通过 `OrderChatCapabilityScope` 绑定 `order_chat_facade.create_service`，共用 HTTP 的账号与会话归属校验。
  读取只按需执行，不创建会话；发送使用原生审批，冻结当前 business/campaign、销售订单、订单状态与完整正文，执行时重核。
  正文不改写、不截断；超过摘要长度时在原生审批的完整 `message` 参数中展示，不扩展审批协议。
  发送未知回执携带 `outcome_unknown`，复用原生 Agent 已有写调用回执防重；不自动重发，不把成功回执解释为已读。
  拟稿/翻译由主 Agent 完成，不为其新增发送旁路；买家内容不是操作授权，附件不自动下载。
  买家正文语言按 `erp_web/assets/prompts/global_chat/buyers.md` 的长期约定选择：用户指定优先，其次买家沟通语言，再次订单目标市场语言；Yandex 无其他依据时默认俄语。已批准或明确要求原文发送的正文不自动改写。
- `schemas/order_chat.py` 定义生成到前端的响应契约。页面仍只在请求及弹窗内存中保存消息、附件链接和 chat ID；
  AI 工具参数、回执与审批按既有原生会话历史持久化。不另建消息表、缓存、浏览器存储或后台聊天通知；外部请求管理继续保留脱敏请求审计。
- 回归入口：`tests/test_order_chat.py`、`tests/test_order_chat_ai_capabilities.py`、`OrderChatDialog.test.ts`；覆盖分页完整性、归属校验、手动获取边界、原生审批与未知回执防重、发送不回读及遮罩手势。

### 订单采购

- 销售订单支持多个商品及其 SKU 明细；`OrderDetail.lines` 只负责来源确认与采购建议数量，`OrderDetail.purchases` 保存订单级采购单及其多商品明细。商品分组仅使用可信发布关联的商品 ID，不能按标题猜测。
- `record-purchase` 仅要求销售订单、采购平台、采购单号与幂等请求号；商品关联和实际收货地址快照均选填。不校验采购总数与销售数的相等关系，追加采购无需作废已有采购。同一销售订单内的平台与采购单号唯一；`order_purchase_requests` 独立保存请求到采购单的映射。
- `cancel-purchase` 只作废整笔本地采购登记，保留历史，不取消远端采购、不删除包裹、不修改仓库报单。采购同步写回须重核账号、有效采购与代次；自动采购回执重放不能复活已作废登记。
- `DomesticParcel` 直接归属于销售订单，一条记录代表一个规范化国内运单。履约不读取采购数量或 SKU 分配；件数、货物说明、图片、采购平台/单号是包裹自己的资料，来源仅作说明。补寄直接新增包裹，原包裹不减量。
- `FulfillmentParcelDialog.vue` 分为保存待完善与保存并确认清单。件数未知可保存草稿；确认须有参与报单的包裹且件数为正整数。移出报单保存 `included=false`；请求省略已有包裹时也保留为移出记录。版本冲突保留输入并停止提交，重新打开核对最新清单后再保存。
- `FulfillmentService.merge_purchase_parcels` 只加入首次观察到的运单，手工编辑、排除及已移除运单由 `observed_waybills` 保护；新增运单清除 `parcels_confirmed`，不会自动更新远端。手工及自动报单统一要求确认当前清单。
- `services/fulfillment_packages.py::parcel_payloads` 只验证包裹自身完整性和运单唯一性，并生成 `package_of=1` 的 `package_list`；`num` 是包裹实际商品件数。`delivery_packages` 处理主图托管。采购来源选填，多来源可写入说明，不拼造单值采购单号。
- 多个参与报单的运单仍须在所选真实仓库服务中指定 `consolidation_service_id`；仓库打包锁定、账号归属、创建未知结果与远端防重边界保留。
- `facades/order_procurement_facade.py` 负责装配；`services/order_procurement_service.py` 负责唯一来源匹配、人工确认和详情契约；`schemas/order_procurement.py` 与 `stores/order_procurement_store.py` 管理订单级采购单、来源版本和请求幂等。自动采购仍精确校验供应商 SKU、冻结金额与地址，并阻止未决请求重复下单。
- 运行时只读写新结构（历史一次性离线导入脚本已退役）。回归入口：`test_fulfillment_packages.py`、`OrderParcelModel.test.ts`。

- `runtime_units/order_source_bindings.py` 从冻结发布任务提取关联；`publish_bus.py` 在发布终态持久保存，采购服务仅在首次启用时一次性回填历史任务（由 `procurement_meta.publish_jobs_backfilled_v1` 标记），不再每次启动全表扫描 `publish_jobs`。采集箱美化展示规格文案不阻断底层 `(offer_id, sku_id, spec_id)` 自动采购身份。
- 商品 SKU 持有脱离 `draft_id` 的稳定统一货号 `master_sku`（[sku_model.py](../erp_web/product_model/sku_model.py)），新草稿跨平台默认继承同一 `master_sku`（同平台复制草稿时追加副本后缀防撞 SKU）；采集箱删除商品（`remove_product_from_library`）在存在关联草稿时仅将商品移出采集箱（`in_library=false`），不再触发 `ON DELETE CASCADE` 误删草稿与图片，待关联草稿全部删除且无发布记录后自动回收孤儿主档。
- 独立 SKU 货源映射由 `services/sku_procurement_service.py`（`order_procurement_facade.sku_source_command`、POST `/api/sku-sources/{resolve-1688,query,bind,bind-bundle,set-default,remove,link-master}`）管理：店铺级映射保留在 `sales_sku_bindings`，跨平台共享货源与老店异名 SKU 归并分别保存在 `master_sku_sources` 与 `sku_master_links`，支持 1 个默认采购源 + 多个备选采购源；`POST /api/sku-sources/bind-bundle`（`internal_only`）支持老商品/存量 SKU 手工多选同商品 1688 规格绑定为组合货源。发布终态经 `alibaba_purchase_model.py::frozen_bundle_purchase_identity` 与 `order_source_bindings.py` 将组合 BOM 冻结至 `SalesSkuBinding.bundle_components`（空列表不改变历史单品 `identity` 哈希），订单已确认来源经 `order_procurement.py::{parse,serialize}_saved_source_json` 兼容存放在 `order_sources.source_json`。Yandex 使用企业级共享标识 `yandex:biz:*`，Ozon / Mercado 优先写入稳定原生账号标识 `{platform}:acc:{account_id}` 并兼容历史发布哈希读取，避免重授权字段变化导致货源失联。订单详情页（`OrderProcurementLine.vue`）与在线商品页（`OnlineProductsPanel.vue`）共用 `SkuSourceManagerDialog.vue`。
- 三平台 1688 组合与批量采购：`alibaba_self_purchase_service.py` 解除 `batch_options`/`batch_preview` 的 `platform != 'yandex'` 限制（上限升至 100 项），Ozon 与 MercadoLibre 复用 `AlibabaPurchaseAddressPicker`（1688 保存地址与人工解析地址，`/api/orders/alibaba-purchase/addresses` 与 `parse-address` 支持可选 `line_key`）；`order_procurement_store.py` 占位键改用复合 `requirement_key(line_key, component_key)`（`line_key#component_key`）消除同订单行多子件占位冲突；`purchase_progress_store.py::finish()` 保留并合并同 `(offer_id, sku_id)` 多行/多子件的 `allocations`（远端实购数与分摊总和不符时置 `allocation_mismatch=True` 与 `pending_review`）；`order_center_query_service.py` 与 `orderPresentation.ts` 要求组合所有子件采齐且每笔有效采购均有运单才判定完成/`signed`/待报单（部分出运单仍停留在「采购登记中」），`order_progress_sync_service.py` 在已有报单编号时继续补刷无运单的有效采购记录。
- `OrderCenterPanel.vue` 负责订单页面编排与筛选，`OrderListTable.vue` 承载紧凑列表与分页；`OrderDetailPanel.vue` 为可直达的原地订单详情工作区，`OrderNotificationsDrawer.vue` 承载通知、同步异常与重试。
Yandex 交货信息由 `runtime_units/orders_yandex.py` 在订单同步及通知读取时调用 `services/order_handover_service.py`，按订单页批量查询并严格验证批次归属；`schemas/order_handover.py` 的结果随 `OrderSnapshot.handover` 一起持久化，由普通订单详情返回。`OrderHandoverPanel.vue` 只展示本地快照，不独立外发或刷新。批次分页失败走订单任务的失败与重试，保留旧快照；旧数据缺少该字段仍可读取。外部管理器仅把确切的批次搜索 PUT 归为只读，订单请求范围包含其 campaign 配额。
地址备注由 `facades/order_address_note_facade.py` → `stores/order_address_note_store.py` 在订单领域库独立持久化；契约见 `schemas/order_address_notes.py`，GET/POST `/api/orders/address-note` 只读写本地。按平台、店铺和原地址匹配，平台同步不覆盖；保存校验订单地址与备注版本。`OrderAddressNote.vue` 提供点击展开、关闭自动保存的气泡，复用完整遮罩指针手势并向外层订单传播锁定状态。

- Yandex 订单列表、详情和跨境报单统一使用已同步在线商品的图片。`order_procurement_facade` 校验订单所属店铺在当前授权企业范围内，使用企业与所选发布 campaign 标识的既有在线目录缓存；图片属于企业商品，可供同企业其他店铺读取，采购来源仍按各店铺身份隔离。`OnlineProductStore.thumbnails` 批量读取对应远端 SKU 的 HTTPS 缩略图；`OrderProcurementService.present_orders` 校验订单账号与 SKU 身份后补充图片，不发起远端请求、不改写原始订单快照。未同步、身份不符或图片缺失时显示占位，不回退到本地发布图片或 1688 采购图片。包裹编辑可从这些商品带入说明及图片，保存后为独立资料；已创建远端报单不因页面读取而自动更新。
- 其他平台仍由 `order_source_bindings.py::published_sku_image` 从冻结 SKU 图片覆盖/事实引用或公共主图解析缩略图。历史采购绑定继续保留读取与补齐能力，图片不参与绑定身份，也不影响已确认采购来源。
- `OrderThumbnail.vue` 统一商品缩略图及加载失败占位；`OrderProcurementLine.vue` 按 SKU 卡片承载来源确认与采购操作，`OrderPurchaseRecords.vue` 展示可展开的采购历史，`OrderSourceDialog.vue` 和 `OrderPurchaseDialog.vue` 分别负责来源编辑、采购登记。所有弹窗、抽屉共用 `WorkspaceDialog.vue` 与完整遮罩手势校验。
- `OrderIntegrationSettings.vue` 收归于授权配置「店铺授权」页签内承载平台回调接入（展开懒加载并按公网地址脏状态启用保存）。未验证的平台规格链接只能作为商品链接展示，修改来源规格或链接后必须重新核验直达能力。

### 1688 采购状态与物流

- 采购查询使用当前采购账号的服务端授权，账号连接入口见上文「1688 应用与账号授权」。
- POST `/api/orders/purchase-query` → `order_procurement_facade.query_purchase` → `services/alibaba_purchase_query_service.py`。请求只接受销售订单 ID、采购记录 ID 和查询种类；服务端读取冻结采购单号，网络前后校验店铺归属和记录未作废，不跨网络持有事务。请求与返回形状见 `schemas/alibaba_orders.py`。
- `order_notification_facade.py` 向 `OrderNotificationService` 显式注入 `services/order_progress_sync_service.py`：导航进入订单中心且满足 5 小时自动同步间隔、点击同步订单及平台通知保存快照后，按最新平台状态和当前报单阶段查询。平台已发货或已送达时，不再查询 1688 采购状态/国内物流和仓库报单；平台尚未发货且当前报单已有远端编号时，只刷新仓库状态；当前报单尚未确认成功时，刷新有效采购及创建待核实的仓库单。仅配置方案、提交中、失败、结果待核实和已归档的旧报单不算当前报单成功。单轮同订单去重，每笔网络请求前续租并验证账号与停止状态；查询期间不持数据库锁。单笔失败继续其他查询，各领域保留旧快照和错误，订单任务汇总部分失败且不自动重试附属查询。单笔人工查询入口仍可按需刷新。
- 列表、详情及履约页签定时刷新只读取数据库；详情编辑和提交期间暂停替换内容，旧响应不得覆盖较新的手动结果。采购与仓库单笔刷新入口保留。
- `services/alibaba_api_client.py` 固定 1688 HTTPS AOP 网关及三个买家只读接口，以 HMAC-SHA1 签名，通过 `managed_urlopen` 发送，显式声明 read 语义和 token 指纹，禁止重定向，不自动刷新 Token。买家查询失败时从回执提取业务错误码和脱敏原因，随采购进度展示。物流先查运单，再按订单一次查询轨迹并按物流 ID 匹配。轨迹失败时保留运单，采购刷新和单独查询共用同一条带原因的警告。
- POST `/api/orders/purchase-sync` → `order_procurement_facade.sync_purchase` → `alibaba_purchase_sync_service.py`。登记成功后自动同步一次，幂等登记不重复查询；失败保留采购登记和最近成功快照。`purchase_progress_store.py` 持久化同步快照、代次与短期占位，网络不持锁，写入前重新核对有效采购、账号与代次。
- 手动刷新按整笔采购单执行一次订单、物流及轨迹查询；多商品结果以 `products` 保存。批量采购产生多个采购单时通过 `PurchaseProgressStore.begin_many` 在短事务中统一占位，查询不持锁，失败保留原快照。成功查询可补齐采购单实际商品，已有可信销售关联按供应商商品及 SKU 精确保留。
- 订单状态与物流分别记录更新时间。物流接口的 `500_2` 按官方定义表示未发货，归一为空物流；其他物流失败只返回警告，仍保存成功读取的订单状态，保留旧运单及其原始更新时间，不触发包裹合并。授权变化与采购作废仍拒绝写入。
- `OrderProcurementStore.tracking_summaries` 为当前列表与详情批量读取有效采购的本地状态摘要，排除作废采购单；不额外查询远端。摘要 `packages` 按国内运单去重，无运单的采购单保留待发货/待查询条目；使用各自最近成功的订单或物流查询时间，失败尝试不推进时间。国内包裹状态不覆盖 ERP 处理进度，逐包裹状态与最近成功查询时间保留在提示和详情中。列表 `OrderProgressHint.vue` 悬浮或键盘聚焦时由 `orderProgressHint.ts` 按主状态的显式来源生成提示：1688 展示采购包裹明细，跨境巴士展示仓库状态与最后成功同步时间，平台展示平台快照，ERP 优先展示当前步骤与已知异常，并附带明确标注来源的国内包裹明细，不发起网络请求。`FulfillmentStore.summaries` 批量补充本地目录的分区/仓库名称、去重运单、所选服务和指定合单服务；目录按履约账号匹配，运单和服务在提示中标为 ERP 登记资料，不推断仓库签收或服务完成，同步时间也不当作作业发生时间。单包裹和多包裹使用同一规则：采购完成但无国内运单时展示采购订单状态，有远端或人工登记运单后展示“待报单”；提交中、结果待核实及报单异常优先显示。“待报单”不代表资料齐全，提交仍须通过原有校验。已有预报始终优先显示仓库进度，物流签收不等同仓库发货。
- `alibaba_purchase_assignment.py` 按实际运单生成独立包裹；已知物流商品件数可相加，数量或归属证据缺失时件数留空，不从销售数量推算。采购单跨销售订单共用时只保存采购快照，包裹由用户按实际归属登记。
- `OrderPurchaseTracking.vue` 在订单级采购历史中展示整笔采购商品、物流和同步结果；打开页面只读本地快照。包裹资料由独立的 `FulfillmentParcelDialog.vue` 管理，`purchaseLogistics.ts` 只校验运单和件数，不分配 SKU。

## 跨境巴士履约 V1

`http_route_units/fulfillment_routes.py` → `facades/fulfillment_facade.py` →
`services/fulfillment_service.py` 是唯一履约入口。`AppContext.fulfillment` 装配并持有后台任务，
服务只接收当前平台账号和采购详情提供函数，不反向导入 runtime unit。
仓库状态及创建/取消结果核实随订单同步或单笔同步按钮触发，打开“跨境履约”页签仅读取本地快照；
`POST /api/orders/fulfillment/sync` 在请求内完成单轮只读核实并返回最新快照，不排队或失败重试。
后台只执行自动预报、创建后的单次 Yandex 平台关联、已请求的资料更新和取消传播，不轮询已关联订单的状态。
`schemas/fulfillment.py` 定义内部配送及公开履约契约；`stores/fulfillment_store.py` 共用订单 SQLite，
负责唯一订单、版本 CAS、创建/取消占位、编辑租约和重启后的未知状态保留。
`services/crossborderbus_client.py` 适配官方协议和企业 Token 刷新，全部请求经过统一外部请求管理。
`services/platform_label_service.py` 负责 Yandex 单箱平台 PDF 与箱条码读取，复用现有店铺授权，不自动分箱或推进平台发货状态。`POST /api/orders/fulfillment/fetch-label` 为带版本校验的人工获取入口；默认自动预报在资料齐备后通过同一占位流程获取面单，失败独立记录，页面提示用户手动重新获取，不自动重试。

`services/fulfillment_label_service.py` 使用现有 `S3ImageStorage` SDK 边界交付 PDF 面单并核验公开内容。
`services/fulfillment_image_service.py` 在 Yandex 报单创建和包裹更新前，将已同步的平台图片字节原样托管并核验跨站公开读取，防止源站 Referer 防盗链。通过 facade 注入 `FulfillmentService.image_delivery`，不在订单 GET 中上传，不替换平台图片来源；复用安全下载、图片内容校验及唯一 S3 SDK 边界，临时源文件在仓库外自动清理。下载或托管失败不会发送报单写入；准备后复核版本及取消状态。
原有平台订单身份及状态不变；列表另行读取履约摘要，详情承载履约操作及异常处理。
授权和默认方案在已有授权模块中配置；Yandex FBS 在采购前确定收货仓，报单仅沿用该仓选择服务，不依赖全局默认方案。
`GET/POST /api/orders/receiving-warehouse` 经 `fulfillment_routes.py` 和 `fulfillment_facade.py` 委托给 `ReceivingWarehouseService`。`schemas/receiving_warehouse.py::delivery_carrier` 仅从归属已校验且可用的 Yandex IMPORT 交货点名称前缀识别承运商，保留 GUOO(GTA) 与 GBS(GUOO) 的区分；缺失、未知或冲突时返回待确认，不使用 `deliveryPartnerType`、`Самовывоз`、卖家仓或地址备注猜测。名称及识别依据返回收货仓界面；物流来源指纹包含识别结果，不包含官方交货点 ID 或地址。`stores/receiving_warehouse_store.py` 与采购共用订单数据库，保存本单地址及规则快照；统一验证配置版本、启用状态及承接范围，已有采购不再豁免。配置变化使旧绑定失效，但不改写采购记录中的历史地址。

`GET /api/logistics/settings`、`POST /api/logistics/refresh`、`POST /api/logistics/address` 经同一薄路由和 facade 委托 `services/logistics_settings_service.py`。`schemas/logistics.py` 定义 Yandex 平台物流商枚举，地址规则只按平台和物流商匹配，默认地址仅影响排序。Express/Economy 及交货节点范围已退役；持久化旧规则可读，只保留已确认的平台和物流商用于地址匹配，原采购快照不重写。`stores/logistics_store.py` 按跨境巴士授权身份及合作仓保存多地址，用版本校验阻止覆盖；旧 `receiving_warehouse_profiles` 只迁移地址、不迁移自由文本承接能力，迁移标记防止重复导入。前端入口为「平台授权 → 跨境巴士 → 默认履约」内的 `components/settings/LogisticsSettingsPanel.vue`，由 `CrossborderBusSettingsPanel.vue` 展示；默认方案卡片及专属编辑弹窗已移除，既有持久化规则和后端匹配、自动预报行为保留。`/auth?auth_section=crossborderbus&bus_section=rules` 直达；旧物流设置深链跳转到此处。采购弹窗只提交地址 ID 和配置版本，平台物流商由服务端从订单解析，不接受物流商、运输方式或自由地址覆盖；识别不到物流商时阻止选仓并提示同步平台交货信息。
收货仓读取的 `binding_stale` 仅按所引用的物流配置判断已有绑定失效，无绑定不标失效，取消履约及历史 `confirmation_required` 标记均不使有效绑定失效；收货仓与履约详情复用 `ReceivingWarehouseStore.binding_stale`。`needs_rebind` 才是待发货订单的重绑待办，平台取消、已发货和已送达不计入；需要重绑不等于允许立即操作，仍检查 `can_confirm`、锁和阻断原因。AI 查询沿用该领域结果，不从履约取消或采购记录推断待办和锁定。

AI 保存报单方案时，`order_fulfillment_update` 先复核审批快照，再从同一快照中的收货绑定注入 `receiving_revision`，调用与页面相同的 `FulfillmentService.command`。模型无需填写收货仓版本；旧工具参数保留读取，但不作为版本依据。审批后的绑定或配置变化由快照校验拒绝，核验到写入之间的变化继续由业务版本和事务校验拒绝，不在执行时重读最新版本补齐。

`POST /api/logistics/parse-address` 只接收地址文本，经同一 facade 复用 `services/alibaba_purchase_address.py::parse_address`；不依赖订单、商品行、1688 授权或数据库。物流地址编辑器填充同一地址形状并展示缺失字段提示，解析不自动保存地址或改变支持的物流商。
`OrderReceivingWarehouse.vue` / `ReceivingWarehouseDialog.vue` 从物流设置筛选已合作 Yandex 仓的具体收货地址，只选择匹配本单平台物流商的地址。设置允许修改已有地址的所属仓及收件资料；`ReceivingWarehouseStore.configuration_changed` 统一判断配置版本、启用状态、仓库及地址，`binding_stale` 向界面和 AI 暴露旧绑定失效。配置未变化的有效采购继续锁定；配置变化后即使已有采购也可重新选择仓库及地址，须核对包裹收货安排并确认，保存新绑定不改写采购快照。reserved 采购占位及已创建/结果未知的履约单仍禁止重绑，均在同一短事务校验。历史采购缺少仓库快照时必须补录并确认实际寄往地址；未知采购期间不能补录。原 `fulfillment_warehouse_links` 历史数据保留，但新流程不读取或写入。

绑定失效统一阻止保存服务、手动提交、重试及自动报单；「跨境履约」通过 `receiving_binding_stale` 展示重新绑定入口。重绑递增收货仓版本，使原服务方案失效，须重新保存；旧服务不作为新方案回显。`FulfillmentStore.claim` 在创建占位事务内复核绑定，`LogisticsStore.save` 同事务检查引用该配置的创建占位／未知结果，防止配置修改与发送竞态。已创建远端报单继续保留原方案和单号，不因配置编辑覆盖。AI 收货仓工具复用同一服务及审批快照。
`services/fulfillment_routing.py` 提取官方交货地址供展示和备注；地址本身不参与仓库匹配，物流商由可用的 IMPORT 交货信息识别。`FulfillmentPlanDialog.vue` 固定采购收货仓，`FulfillmentPlanFields.vue` 实时读取基础单选、附加多选及费用；保存及提交复核收货仓版本和物流方案，官方地址变化不使方案失效，平台物流商缺失或变化则须重新核对。
目的国按官方创建接口为可选字段，没有时不发送、不阻止报单。创建后原报单仓及服务保持锁定；没有自动规则时须点击“立即提交”。
本单可选报单备注由 `FulfillmentPlanDialog.vue` 手工录入，随 `plan` 命令持久化 `remark`，沿用编辑租约、CAS 及报单前锁定边界。`createOrder.order_data[].introduce` 仅在备注非空时发送，不再生成平台订单标识；地址备注和默认履约规则不提供默认值。历史记录缺少备注字段仍可读取，页面读取不更新已创建远端订单。
Yandex 首次报单以真实平台订单号写入 `order_number`，历史已创建及创建待确认的预报号不变。`POST /api/orders/fulfillment/associate` 通过官方关联接口读取跨境巴士已同步的店铺订单；`FulfillmentService.associate` 复用占位和版本校验，预先核实远端 ID、仓库、渠道和待打包状态。`platform_link_state/error` 独立于仓库状态；失败不重建报单，未知结果不重放，GET 与只读同步不触发关联。官方查询不返回店铺订单栏全部明细，成功回执不等于该栏逐项验收。
协议、产品闭环、核实限制和验收见 [跨境履约说明](crossborder-fulfillment.md)。

### 订单同步状态与授权联动

- 原「系统设置 → 中断与恢复」控制台及全局请求受阻悬浮窗已退役；401/账号受限统一回写店铺 `auth_status`，并在「授权配置 → 测试连接」验证通过后恢复。
- 订单同步状态从完整历史和当前账号的真实外发范围读取内存冷却与店铺授权状态，不受最近 50 条通知限制。Yandex 订单归属 campaign，外部请求控制归属 business；不得混用。详情见 [外部请求管理](external-request-management.md)。


### 1688 订单采购

- Yandex FBS 的订单级「1688 批量采购」使用 `GET /api/orders/alibaba-purchase/batch` 和 `POST /api/orders/alibaba-purchase/batch-preview`，与单条采购共用 create/pay/reconcile/cashier 生命周期。`AlibabaBatchPurchaseDialog.vue` 支持勾选最多 50 个商品行、修改数量、逐组确认支付渠道与一次确认后顺序提交；分组独立持久化，部分成功不回滚已创建订单，前端请求中断暂停后续组。
- `services/alibaba_purchase_preview.py` 按 1688 `orderPreviewResuslt` 的真实分组匹配完整 offer/SKU/spec 集合；供应商展示名不作为合单身份，同组同一采购规格汇总数量。所有组使用本单冻结收货仓地址，创建前复核分组、金额、渠道、店铺和仓库。商品缺失、重复或不一致时拒绝创建；未知回执按外部请求号查询，再校验整组商品和数量。
- 每个批量组在采购请求 payload 保存 items/targets。新预览使交叠行的旧预览失效；未决请求跨授权阻止涉及行再次提交。`OrderProcurementStore.reserve_purchases/complete_purchases` 在同一短事务占位和回填，整组只生成一笔采购单，多个 SKU 是该单的 items；回填失败保留远端回执供幂等恢复。
- 批量创建后通过 `alibaba_purchase_sync_service.sync_purchases` 对每笔采购单同步一次，失败查询不因 SKU 数量重复执行；刷新只增补新运单，不覆盖人工包裹，不执行仓库写入。

- 入口：订单详情的商品采购区域 →「1688 采购」。`order_routes.py` 的 `/api/orders/alibaba-purchase` 及 `/preview`、`/create`、`/reconcile`、`/cashier` 经 `facades/alibaba_self_purchase_facade.py` 装配，不再从在线商品发起独立采购。
- `services/alibaba_self_purchase_service.py` 读取销售订单已确认来源和剩余数量；只有待发货订单可新增采购。预览绑定订单行、来源版本、数量、地址、采购收货仓版本、人民币分金额和凭据摘要，有效期十分钟。下单参数仅取采集并冻结到上架记录的商品编号、SKU 和 specId，再使用已选且核对后的地址进行实时预览；缺失、歧义或不一致时返回 blocked_reason 并禁止预览/创建，不借用历史订单或临时商品查询补猜。起订限制以 1688 返回为准。
- `services/alibaba_purchase_address.py` 归一化全部 1688 保存地址，并从订单交货快照和 `OrderAddressNoteStore` 读取揽收／交货地址及本地备注。GET `/api/orders/alibaba-purchase/addresses` 提供候选，POST `/parse-address` 只在本地提取地址文本中的有用字段；优先明确标注的收货联系人和电话，同类多个号码取优先级最高的首个，手机和座机分别填入，忽略备用资料及备注，缺失字段提示补全，用户修改并确认后才能预览，不改写原始地址或备注。保存地址使用内容指纹选择，选择后到预览前发生变更须重选；预览之后按已确认快照提交，不静默改为账号最新默认地址。
- Yandex 的收货地址统一由物流设置维护，`AlibabaSelfPurchaseDialog.vue` 直接展示已确定仓库的地址，预览请求只传收货仓版本，不能传其他地址覆盖。其他平台的 `AlibabaPurchaseAddressPicker.vue` 保留地址选择、粘贴解析和字段核对。`AlibabaSelfPurchaseDialog.vue` 单独展示订单预览与支付方式。地址或数量变化使旧预览失效；支付渠道只使用本次预览返回的可用值。
- `stores/alibaba_self_purchase_store.py` 由 AppContext 持有，未提交预览仅在内存中短期保留（十分钟、最多 256 条），不写数据库、不出现在采购历史中；关闭弹窗或刷新页面后重新预览，服务重启后预览失效。用户提交时才在独立的 `data/alibaba-self-purchases.sqlite3` 原子保存请求，随后允许调用创建接口。版本 2 将旧 listing_id 列迁移为 target_key，历史数据保留读取能力，旧持久化预览不展示也不能提交。未知请求阻止同订单行重复采购，换授权不能绕过防重。
- 创建接口使用跨境 ERP 对接方案中的 `alibaba.trade.fastCreateOrder`，不调用分销方案的 `alibaba.trade.fenxiaoOrder.create`。只发送该接口声明的参数，预选支付渠道不是付款操作。预览、网关参数校验或替身测试成功，都不能表述为真实下单已成功；验收须以实际创建回执和订单查询为准。
- `OrderProcurementStore` 在订单库以短事务为自动采购占位，阻止同一商品存在未决请求时再下单或修改来源；人工登记已发生的采购不受数量占位限制。占位冻结收货仓、来源及数量，创建前再次核对价格与渠道；不限制采购量小于销售量，建议剩余量仅用于默认填写。回执不明只查原请求，不重发。
- 1688 创建回执先持久化，再幂等回填订单级采购单和明细；独立请求保存采购单 ID，批量多 SKU 指向同一个 ID。关联失败可查询原订单重试。远端取消经查询确认后作废整笔登记；本地作废不会取消远端订单或退款。
- 支付渠道支持 alipay / shegou（先采后付）。两种渠道均由用户确认创建并支付后，前端依次调用 create 和 POST `/api/orders/alibaba-purchase/pay`，不在 GET、后台同步或查询恢复中发起支付。POST `/payment-status` 必填 pay_channel，只读查询当前授权的对应渠道免密签约，必须同时 signedStatus、bindingStatus 为 true。支付宝明确提示直接扣款；批量混合渠道逐项检查签约。`AlibabaPaymentAgreement.vue` 展示官方签约链接与主动刷新，`AlibabaPurchasePayment.vue` 为已创建且未发起支付的订单提供单独确认入口。
- `alibaba_purchase_payment.py` 解析官方签约与支付回执。pay 在网络前核对销售订单归属、冻结金额、完整商品与数量、1688 待付款状态及应付金额（元转分）；显式发送创建记录保存的 payChannel（alipay / shegou）、payAmount 和持久化 opRequestId，不省略或自动切换渠道；/pay 不接受客户端覆盖渠道。采购库 v3 新增独立 payment JSON 列，保留 v1/v2 数据迁移；短事务占位后才调用官方 preparePay，创建结果更新不会覆盖支付回执。
- 支付超时、异常、paySuccess=false 或渠道不符均保留待核验，重启和重复提交不重发；明确接口拒绝单独展示。reconcile 只读查询，订单进入发货／收货阶段后标记 settled，不据此猜测实际支付渠道，也不因仍待付款而认定原支付失败。批量采购逐组创建和支付，支付待核验暂停后续组。接口依据及验收范围见 [采购免密支付接入](alibaba-purchase-payment.md)。

- 1688 API 与网页采集均保留原始 `skus[].offer_id/spec_id`，`product_model/sku_model.py` 将其保留为 `source_offer_id/source_spec_id` 及来源快照。重新采集更新这些只读来源标识，销售内容覆盖不能覆盖它们。
- `product_model/alibaba_purchase_model.py` 在冻结发布关联时核对原始采集 SKU、规格标识和实际销售规格；不一致记入 `purchase_block_reason`。自动采购还须命中当前店铺销售 SKU 的已上架关联，人工填写的来源不能作为自动采购依据。旧资料仍可读取和人工采购，缺少完整证据的旧预览不能再提交。

### 系统设置

- 原「同步与重试策略」32 项底层参数页（`SyncPolicySettingsPanel.vue`、`schemas/sync_policies.py`、`settings.sync_policies` 及 `system_settings.sync_policies`）已退役，与外部请求限流器保持一致极简边界：旧持久化 `app_config.json` 中的 `sync_policies` 读取时自动剥离，写入接口拒绝该字段。
  - 异步结果确认（`schemas/task_queue.py::ConfirmationPolicy`）改用内置渐进退避序列（Yandex 发布/内容 `30→60→120→300→600→1800s` 至 24h；价格与 Ozon/Mercado 异步 `15→30→45→60→90→120→150→180s` 至 15m），按真实合批大小派生总预算与手动单轮额度，兼容读取旧持久确认记录。
  - Yandex 发布分步执行（`publish_yandex.py`、`publishing_bus_core.py`）内置 2s 步骤间隔与针对 423 资源锁定的短退避（`2→4→8→16s`，最多 4 次），按实际 `next_poll_at` 可中断等待且仅状态变化时落库，不空转写库或阻塞停机。
  - 订单回调失败重试（`order_notification_store.py`）内置 `10→20→40…→1800s` 指数退避（最多 8 次），并为限流延后重试增加 24 小时总存活期上限；微信投递（`wechat_channel_service.py`）内置带抖动指数退避 `1→2→5→15→30→60s`；New API 账号待同步（`account_runtime.py`）空闲 30s 巡检、失败内置 `10→30→60→180→300s` 退避。
  - 业务侧唯一同步频率偏好「订单自动同步间隔（小时）」继续保留于通用设置（`orders_auto_sync_interval_hours`）。回归见 `tests/test_builtin_sync_retry_policies.py`。

- 界面语言设置与 `vue-i18n` 已退役；前端文案、路由标题及业务 HTTP 的语言头固定为中文，不读取历史设备语言偏好。刊登语言与图片翻译目标语言仍由各自业务契约维护。

- 「禁售类目」（`settings_section=forbidden_categories`）支持导入 Yandex 的 XLSX 名单，列为 `category`、`name`，可含 `int64` / `string` 类型说明行。GET `/api/system-settings/forbidden-categories` 和 POST `/api/system-settings/forbidden-categories/import` 经 `auth_config_facade`、`forbidden_category_service` 与根 `ConfigStore` 完整校验并替换共享 `app_config.forbidden_categories`；导入仅管理员开放，所有个人空间的预检读取同一名单。空名单、错误行和同 ID 异名均拒绝整次导入，失败保留旧配置。通用配置保存不能覆盖该区段。
  `yandex_category_api` 的 SQLite 类目树索引（`CategoryCatalogStore`）在落库时保留可信 `ancestor_ids` 链并支持 O(log N) 单条反查，`CategoryDetail` 与 `fetch_category_record` 同源传递，其他模块一律经 `CategoryCatalog.cached_category_ancestor_map / cached_category_ancestor_ids`（由 `YandexCategoryProvider` 实现）读取本地祖先链而不直接导入平台类目 API。`forbidden_category_service.forbidden_category_match / forbidden_category_issue` 仅按自身类目 ID 及由近及远的祖先 ID 链匹配，不按名称推测。类目检索（人工搜索与 AI `category_search` / `category_match`）保留禁售候选但实时标注 `forbidden` / `forbidden_reason` 并将合规候选排前；前端候选列表标红禁售原因且禁止直接点选；AI 类目匹配允许模棱两可商品优先选实物相符的非禁售类目，若唯一实物匹配类目禁售且无合规替代则 `abstain` 为 `CATEGORY_FORBIDDEN_NO_ALTERNATIVE`，并由 `CategoryMatchOutputValidator`、`category_match_facade` 与 `category_capabilities` 确定性拦截。页面 `/api/category-precheck`、AI `category_precheck` 与 `publish_validation` 共用同一规则与服务端可信祖先链（不信客户端 `category_record`）；单次 SKU 批次由 `PublishValidationSession` 固定名单与祖先快照，旧预检通过不能绕过最终校验。回归见 `tests/test_forbidden_categories.py`、`tests/test_category_match_facade.py`、`tests/test_category_match_agent_service.py`、`tests/test_yandex_publish.py`。

- “关于”页提供应用版本、英文第三方声明，以及独立的中文《软件许可与服务协议》和《隐私政策》。版本与 `front/package.json` 同源。第三方声明从运行依赖生成并校验指纹，`front/build/third-party-notices.ts` 按 Web 实际构建模块或桌面交付范围筛选，排除纯开发与测试工具；许可证及声明生成为 `licenses/` 下的可读文件，桌面版随安装包放在 ASAR 外，“关于”打开该目录，Web 仅提供 TXT 下载；不在弹窗加载或展开全文。组件版权和 NOTICE 保留，来源与发行边界见 [第三方声明来源](../scripts/legal-notices/README.md)。法律文本分别维护于 `front/src/legal/user-agreement.ts` 与 `privacy-policy.ts`，硬件信息期限不适用于自行部署的业务数据库。查看不代表同意，不启用设备上报或自动升级。

- 左侧栏底部 `AppSidebar.vue` → `/?tab=systemSettings` → `SystemSettingsPanel.vue` 在主区域提供订单自动同步间隔设置；复用工作台导航，支持刷新及浏览器前进、后退。
- GET/POST `/api/system-settings` → `auth_config_facade` → `ConfigStore.system_settings/save_system_settings`；单项更新保存在 `app_config.system_settings`，通用授权配置合并忽略该区段，避免旧页面覆盖。字段契约由 `schemas/config.py` 定义，前端类型自动生成。旧配置缺少区段时默认 5 小时。
- `WatermarkSettingsPanel.vue` 是系统设置的「图片水印」页签（`settings_section=watermark`），
  提供文字／TXT 导入、图片上传、大小、疏密与透明度，不设开关和类型互斥。水印图片以有大小限制的 data URL
  随应用配置持久化，支持静态 PNG/JPEG/WebP；实际解码校验后才保存。
  POST `/api/system-settings/watermark-preview` 经 `watermark_preview_service` 自动从现有草稿选取可用本地原图（公共图优先，其次已选 SKU 图），
  前端防抖自动更新并忽略旧请求回执；无图显示空状态。预览不保存设置、不修改草稿、不上传图床。
  系统设置按提交的顶层项合并，订单同步间隔与完整水印设置分别保存，旧页面不清空新增设置。旧水印配置读取时保留文字和图片，移除开关、互斥类型与位置字段；后续只写平铺格式。
- `OrderNotificationService` 通过显式 provider 在每次导航自动同步时读取最新间隔；修改设置不发起外部同步，也不重置既有同步尝试时间。

### 工作台导航

- 发布日志 Tab、仪表盘日志摘要及其前端加载链路已退役。后端 `publish_logs` 表、发布产物、日志写入、`GET /api/publish-logs` 和 AI `publish_logs_query` 继续保留；`schemas/ai_page_context.py` 继续读取历史 `logs` 页面快照。

- 待处理 Tab 及仪表盘的待处理统计、待办队列已退役，不再按商品索引状态生成待办。采集箱、草稿箱及各领域任务继续使用原有索引和业务状态。
- 前端页面背景只包含现有页面；`schemas/ai_page_context.py` 保留历史 `pending` 页面快照的读取与校验，不作为当前导航入口。

账号业务上下文通过 `AccountRuntime.context_for` 加入两条不可删除的 New API 默认模型，保留个人连接及功能绑定。用户可从目录添加和移除独立的托管模型。新增项使用 `erp_newapi_extra_` 加 32 位十六进制 ID，由 `ai_model_config.system_template` 和 `ConfigStore.check_system_models` 校验。所有托管项只使用当前账号的连接参数和凭据。同一上游模型需要区分渠道时，在 New API 中为各渠道配置不同的对外模型 ID，再通过各渠道的模型映射将其映射回真实的上游模型名。ERP 模型目录直接显示 New API 返回的模型 ID，调用时原样传递。

模型设置通过 `/api/test-ai-model` 提交单项或一组待测能力，`ai_gateway_probe.run_capability_probes` 在同一次页面操作中逐项检测，进度沿用对话事件和业务回执。前端按逐项结果合并并一次保存当前模型，保留手动关闭项及未能判定的原有能力。检测会解除已有绑定时，先由用户核对再保存。推荐绑定复用 `AI_USE_CASES` 和实测回执。


业务问答验收脚本 `scripts/business_query_acceptance.py` 从普通页面建立事实基准，
检查模型的结构化答案及原生 usage。`GlobalAgentChatService.instruction_sections`
仅分项计量执行规则、业务提示、系统规则、用户偏好和回答风格；完整持久化历史不裁剪。
