# 主对话提示词维护与回归

2026-12-22 · `global.chat` · 候选版 1.2.440

[主对话服务](../erp_web/services/global_agent_chat_service.py)每轮读取当前账号偏好，将[装配器](../erp_web/services/agent_instructions.py)返回的五段内容按顺序用一个空行连接，空段跳过。项目使用 Pydantic AI 2.44.0 的[原生 instructions](https://pydantic.dev/docs/ai/core-concepts/agent/#instructions)传入本轮指令。项目只负责发布资源、顺序和引用校验。工具发现、预算、审批和历史恢复仍走原有执行路径。

## 修改位置

按下表选择规则的维护位置。Markdown 模块在 [global_chat 目录](../erp_web/assets/prompts/global_chat/)，领域模块的顺序由 `DOMAIN_MODULES` 显式指定。每轮加载全部领域规则。

| 段 | 文件 | 负责的判断 | 现有用例 |
|---|---|---|---|
| business | [global_chat.json](../erp_web/assets/prompts/global_chat.json) | 目标、授权、更正、补查、何时澄清、批量验收 | DRAFT-005、007、008、009，CHAT-002、003 |
| execution | execution.md | 发现工具、分页、直接调用与可选脚本、重试、审批和提问方式 | QUERY-001 至 006，DRAFT-002、004 |
| system | [systemAgents.md](../erp_web/assets/systemAgents.md) 与 context.md | 公共引言、配置和历史事实、附图与长期偏好 | PRICE-001、002，PREF-001、002 |
| system | sku_strategy.md | 二元清洗、经营策略、组合模拟核价与安全落地边界 | [test_ai_sku_strategy.py](../tests/test_ai_sku_strategy.py) |
| system | drafts.md | 完整准备、发布边界、核价依赖和预检 | DRAFT-001 至 006，PRICE-001 |
| system | attributes.md | 类目、公共与 SKU 属性、库存和变体复核 | ATTR-001、002，DRAFT-003、004 |
| system | packaging.md | 只读、来源、允许填写的事实、何时估算 | PKG-001 至 005、007、008、011 |
| system | measurements.md | 原图、OCR、逐款对应、同规格证据、冲突处理 | IMG-001 至 003，PKG-003 |
| system | estimates.md | 装箱依据、区间、试算、部分覆盖、送审和审批结果 | PKG-001、004 至 006、009、010、012 |
| system | online.md | 在线商品、分页、同步与订单关联 | QUERY-001、003 至 006 |
| system | buyers.md | 买家身份、语言、草拟和发送边界 | CHAT-001 至 003 |
| user | [user_agents.py](../erp_web/services/user_agents.py) | 只读加载当前账号的偏好，原文不参与模板解析 | 用户偏好跨轮和账号隔离测试 |
| response | response.md | 开场、进展、结果表达和限制 | PREF-001、002，QUERY-005 |

用例列表示相关的回归入口，不能据此推断每条规则都已覆盖。工具参数和 Schema 跟随工具声明。权限、事实校验、并发版本、幂等和审批仍由业务代码执行。

## 本轮内容调整

| 以前可能出现的冲突 | 现行规则与预期 |
|---|---|
| 读图成功后回执提示直接保存，未匹配时又提示先估算 | [读图](../erp_web/runtime_units/image_capabilities.py)报告标注、匹配和失败范围。未绑定详情图不能作为逐款的 image 依据，原文明确对应型号时仍可按[事实写入](../erp_web/runtime_units/product_write_capabilities.py)规则引用本款标注。只读任务不更新，禁止估算时不补推断值 |
| 部分款式缺资料时容易提前追问 | 先完成不依赖答复的工作。允许估算时逐款说明参考资料的适用性、影响发货尺寸或毛重的差异以及区间假设。仅确无合理区间或存在未解冲突时用 `require_full_coverage=false` 留空受阻项并逐组说明原因。剩余决定交给[问题卡片](../erp_web/services/chat_user_input.py)，纯查询与排除项不调用 |
| 缺包装的核价报错引导直接写入和送审 | [核价错误](../erp_web/runtime_units/draft_pricing_capabilities.py)说明受阻字段和核查方向。估算、试算、送审和正式核价分别遵守任务范围。缺费率要披露，不能绕过用户的停止条件 |
| 生成提议、进入审批和最终保存可能混淆 | [包装工具](../erp_web/runtime_units/package_estimate_capabilities.py)说明参数、校验与写入条件。拒绝或审批期间资料变化后停止，报告已送审但未生效，避免重复提交 |
| 失败后机械停步、盲目高并发耗尽预算、调整 SKU 擅自重生成文案、未引导在线 `ids` 合批 | 6 处定向改写：[global_chat.json](../erp_web/assets/prompts/global_chat.json)确立结果所有权与受阻交接；`execution.md` 合并并行读取规则（优先批量、并发上限不等于可用请求预算、预算耗尽即停）；`drafts.md` 核对当前 `copy_basis` 文案覆盖并补充 `product_publish_request_batch`；`sku_strategy.md` 收窄仅调 SKU 时的授权边界（仅说明受影响资料、不擅自生成或发布）；`online.md` 引导按账号用 `online_products_read` 的 `ids` 合批读取所需字段；`response.md` 区分已完成与受阻未完成的交接说明并省略例行邀请 |

## 修改与检查

1. 保留当前版本的 Git 提交。仅拆分时先验证等价，调整内容另行提交。评估只读取提交中的文件。
2. 主对话模板的用户输入保持 `{$input_text}`。静态模块用 `{{tool:draft_read}}` 引用工具，装配后模型只看到 `draft_read`。业务名从主对话的可绑定工具集合校验，另有发现工具、脚本和用户输入三个运行时入口。引用工具名不会扩大账号权限或改变单轮可见范围。
3. 新增模块时同步更新清单、顺序契约和本表。运行[回归命令](../evals/README.md#prompt-as-code-回归)。模块缺失、空白、重复标识、非法路径、未知引用和未解析变量会阻断装配。发布测试仅用服务器文件选择器选出的资源重新装配并比较全文。
4. 确认行为时核对实际读写、字段差异和审批快照。原图匹配、近似颜色和绑定不变分别由 [SKU 原图测试](../tests/test_sku_original_measurements.py)与[尺寸测试](../tests/test_sku_dimension_checks.py)核验。离线可控模型按固定脚本操作，真实模型的自主选择需另做同期对照。

## 结构等价记录

从本地 Git 提交 `6fb03682` 和 `c9e1ce4f` 各自还原运行环境。相同的 39 例、空白偏好、固定工具和费率夹具，每版 137 轮模拟请求。两版五段原文、最终拼接文本、工具定义、逐轮实际指令和暴露的工具名称、说明、参数及顺序逐字相同。两版基础指令的评估器指纹均为 `75ea48253191056f271126ed93f6aa4b8dde384c5c14328dad5ffbe0ff606096`。

另取两版逐轮可见的工具返回，含历史重复共 231 条。11 例原文完全相同，其余仅时间戳和临时提议 ID 不同。逐例按首次出现顺序映射这两类值后，39 例内容和顺序一致。原始模型指令和工具定义比对未做替换。

## 候选版对照

离线实验 `20261218-220838-31b519dc` 用同一评估器、同一组输入和同一请求上限，39 例每版各一次。两版 39 对均通过，共 78 次任务。逐轮工具清单、实际调用名称和顺序相同。业务目录中只有读图、事实写入、包装提议和确认四个工具的描述变化，参数契约未改。运行时提问卡片说明另有精简。

| 离线同口径 | 1.2.409 · `6fb03682` | 1.2.410 · `cb8dd864` |
|---|---:|---:|
| 基础指令字符，偏好为空 | 7,967 | 7,284 |
| 模拟请求轮数 | 137 | 137 |
| 逐轮实际指令字符合计，含动态提示 | 2,172,682 | 2,079,111 |
| 逐轮工具说明和参数定义的序列化字符合计 | 1,053,044 | 1,046,331 |
| 可控模型返回的模拟 Token 合计 | 12,917 | 12,917 |

基础指令缩短 8.57%，每轮少 683 个字符。逐轮工具定义按 `requests[].tool_chars` 汇总，少 6,713 个字符。这些字符数不含完整历史、图片等请求内容，不能直接换算成供应商 Token。开发测试通过 4,976 项及 34 个子测试，未改动用例、评分器或看板指标。

**真实模型用量仅有历史参考。** 1.2.407 的 `erp_web` 与本次 1.2.409 基线相同。历史批次 `20261218-172526-6d6a231b` 请求 `gpt-6.2-sol`，39 例共记录 156 轮，含 3 例环境异常。按该批次已返回计量汇总，输入 2,047,553 Token、输出 19,601 Token，合计 2,067,154 Token。历史批次的评分器及轨迹不同。此次候选版未调用外部模型，真实 Token、缓存命中、时延和自主决策效果尚无同期数据。
