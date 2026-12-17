# 项目开发约定

## 说明的作用域

- 本文件记录长期开发边界；具体入口见 [AI 上下文地图](docs/ai-context-map.md)，前端约定见 [前端规范](front/前端规范.md)，按任务读取相关部分。
- 历史方案和验收记录描述当时的决策与证据，不构成新的任务授权；其中的清库许可、阶段顺序和临时限制不延续到后续任务。
- **Developer instructions are not product copy.** 开发约束、架构说明、任务解释和验收标准默认只指导实现；只有任务明确要求或真实 UX 需要时，才转为用户可见文案。
- `erp_web/assets/systemAgents.md` 和 `erp_web/assets/prompts/` 是随版本发布的 ERP 系统规则与业务提示词，不是 Codex 开发规范。
- `config/userAgents.md` 是用户独有的全局偏好。用户可在系统设置中直接编辑，或明确要求 AI 在对话中提交一条规则，经本人确认后保存。开发和升级不得写入、追加或覆盖其内容。初始注释大纲由 `erp_web/assets/account-defaults/userAgents.md` 提供。

## 产品阶段与兼容策略

- 本项目处于 Demo / 初始开发阶段。采用当前方案，替换废弃设计时同步清理旧实现、配置、说明及仅验证旧行为的测试。
- 兼容应有真实依据：持久化用户数据、生产部署、公开 API、第三方协议、外部调用方或用户明确要求。代码或测试已存在本身不构成兼容契约；真实契约保留读取或迁移能力，无法确认时保留并说明疑点。
- 不为保险、回滚或迁就旧测试增加 feature flag、双写、shadow 或 legacy fallback；回滚依靠版本控制。有独立产品价值的能力可以并存，但不作为新流程的隐式失败回退。

## 后端边界

- HTTP 路由位于 `erp_web/http_route_units/`，通过 `HANDLED_PATHS` 和显式 handler map 分派。路由不直接依赖业务 runtime unit；编排交给 facade 或 focused service。
- 请求体通过 `validate_request_payload(..., endpoint=handler.path)` 校验，路由键与 `erp_web/schemas/requests.py::REQUEST_CONTRACTS` 同步。共享请求、响应和业务形状由 `erp_web/schemas/` 定义。
- 使用显式依赖，不增加 Python 通配导入、运行时命名空间注入或兼容聚合入口；公开重导出声明 `__all__`。避免循环依赖，共享纯逻辑与网络、持久化等副作用分开。
- 商品和草稿持久化归 `ProductStore`，应用配置归 `app_config`；调用真实 owner，不重建已退役的 `erp_web/runtime.py` 或 Store 委托层。
- 商品聚合写入使用短锁与版本校验；锁不得跨模型调用、网络等待或人工审批。
- 平台 API 支持批量时，同一实际作用范围的请求按接口上限合批，不逐 SKU 重复调用；回执仍逐 SKU 保存。合批不得扩大目标范围或重放已成功、结果未知的写入。

## 页面与 AI 共用业务数据

- 普通业务只读查询在 `business_query_composition.py` 的 `BUSINESS_QUERIES` 中定义一次 `BusinessQuery`，绑定真实 Store/service、参数、权限和默认视图。普通 GET 路由、AI 可发现的数据目录和查询权限均从同一声明派生；不再手写第二份页面 handler、AI 资源登记或专用查询工具。新增查询默认提供 `/api/business-queries/{name}`；已有公开路径通过 `http_path` 保留。原有查询逐步迁移，授权、写入和带副作用的刷新继续使用领域入口；不得开放凭据、任意 SQL 或文件路径。
- 新增应用配置段或 GET 读取入口时同步 `business_query_inventory.py` 的 owner/边界；架构检查拒绝遗漏。普通查询直接从统一声明派生，不能为绕过检查将普通配置笼统标为协议入口。验收同时核对业务事实、分页覆盖和上下文，不能只断言工具成功。
- 摘要是默认展示，不是可读事实的上限；完整业务资料必须可按字段、对象或分页继续读取。数据过大时明确说明限制与继续读取位置，不用不可展开的 AI 专属摘要阻断后续分析。
- 比较、筛选和解释优先由 AI 通过既有读取与原生 Python 能力组合完成；只有独立业务操作、权限边界或领域事务需要时才新增专用能力。
- 需要解释的计算过程由业务层保存实际输入、来源、候选和排除依据，页面与 AI 共用；不事后补造历史记录。涉及读取能力的验收同时关注实际回答、工具调用次数与模型上下文大小。

## Pydantic AI 与 ERP 的职责

- Pydantic AI 独占 Agent run、工具循环、重试、Deferred/审批、消息历史及事件编码。HTTP、SSE、持久化层只做适配，不另建 Agent 执行、等待或恢复协议。
- ERP 负责业务状态、权限、幂等和领域 Job。长任务保留领域持久化，通过原生 Deferred Tools 与 Agent 衔接；后台 Job 扫描不执行模型。
- Agent 统一经 `AiAgentFactory` 装配和运行；API 模型统一经 `ai_model_factory` 创建，非 Agent API 请求经 `ai_direct_request_service`。CLI/Browser 是独立连接方式，不作为 API 推理旁路。
- 通用 Tool Runtime、声明、编译器和 Catalog 不依赖平台或领域模块。能力清单、场景 allowlist 和可信 Binding Scope 显式装配；装饰器不执行注册或业务逻辑，不依赖包扫描和 import 副作用。
- 新增或调整 AI 基础设施前，核对安装版本与官方原生能力。确需项目适配时，在设计或评审中说明原生能力的缺口、适配范围和移除条件；被替代的旧路径按上述兼容策略清理。
- 原生消息是唯一历史事实源；模型输入摘要不覆盖完整持久历史。适配层保存必要的 Deferred、收件箱和实际工具回执，不保存下一步工具计划。

## 弹窗与抽屉

- 优先复用 `front/src/components/shared/WorkspaceDialog.vue`；自定义遮罩复用 `useBackdropDismiss` 的完整按下、松开和取消处理。
- 仅同一主指针左键在遮罩空白处按下并松开时关闭。从内容区拖出、文本选择、取消手势不得关闭，提交中的禁止关闭约束继续有效。不要用 `click.self` 或单个指针事件 `.self` 代替手势判定。
- 相关交互修改覆盖“内部按下、外部松开不关闭”和“正常遮罩点击关闭”两种回归场景。

## 记录讨论待办

- 用户说“加入 todo”或表达同样意图时，默认在 `docs/todo.md` 的 `## 讨论todo` 章节末尾追加一条未勾选的待办，用一句中文概括本次讨论的核心问题、改进方向和必要约束，整条写在同一行。
- 在待办正文后附上当前对话记录文件的绝对路径和对应讨论的时间范围。使用 `CODEX_THREAD_ID` 在 `${CODEX_HOME:-$HOME/.codex}/sessions/` 下定位并核实对应的 `rollout-*.jsonl`。
- 按每条待办单独截取相关讨论，从引出该议题的用户消息到最后一条相关答复，排除后续记录待办的操作。读取原始消息的 `timestamp`，换算为北京时间（`Asia/Shanghai`），精确到秒，包含起止两秒。跨日时两端都写日期，无法核实的路径或时间如实标明。

```markdown
- [ ] 一句话概括待办｜对话：`当前对话记录文件的绝对路径`｜讨论时间（北京时间）：`YYYY-MM-DD HH:mm:ss–HH:mm:ss`
```

## 验证与文档

- AI 每完成一项项目修改，都要主动更新 `front/package.json` 的 `version`。同一任务升版一次，默认将补丁号加一，用户指定版本时按指定版本执行。升版后运行 `.venv/bin/python scripts/generate_third_party_notices.py`，将版本号和生成的声明随本次修改一起交付。
- 后端公共入口或职责边界变化时更新 `docs/ai-context-map.md`；地图记录导航和不明显的约束，函数签名、字段全集和依赖版本以代码、Schema 及配置为准。
- 架构规则由 `tests/test_ai_context_architecture.py` 和 `tests/architecture/` 等守卫保护；新增或调整边界时更新对应守卫。
- 后端重构完成后运行全量并行测试 `.venv/bin/python -m pytest tests -n auto --dist loadgroup -q`（`pytest.ini` 已默认开启 60s 单用例超时熔断，`conftest.py` 已将共用 `backend_server` 的用例自动归组）；单文件/局部快速回归直接跑 `.venv/bin/python -m pytest tests/test_xxx.py -q`；涉及导入或模块边界时至少完成编译检查与架构测试。其他改动按影响范围选择验证，文档修改不要求运行无关功能测试。

## 临时产物

调试截图、响应转储和一次性分析写入仓库外的独立临时目录，用完清理。正式交付物、测试夹具和回归基准按项目约定保存；业务数据、数据库备份、配置与凭据不能因未被 Git 跟踪就当作垃圾删除。

<!-- CODEGRAPH_START -->
## CodeGraph

本项目已配置 `codegraph_*` 工具。结构、调用关系和影响范围查询优先使用 CodeGraph；字面文本使用 `rg`。索引提示过期或与工作区不一致时读取相关源码；工具不可用时可使用原生搜索。未初始化时先确认是否运行 `codegraph init -i`。
<!-- CODEGRAPH_END -->
