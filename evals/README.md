# 主对话黄金用例

用于 [Agent 黄金用例与 Prompt-as-Code 实施计划](../docs/agent-evals-prompt-as-code-plan.md)。默认使用可控模型，检查工具、业务计算、审批、判分和报告。只有真实主模型的重复实验才能观察提示词的行为与波动。开发依赖和用例不打进应用发行包。

## 第一次运行

从仓库根目录执行。需要本地 Git 历史能解析基线提交 `0ced3ab77dfecd8b33791f2e1ca80316df3b599a`。A 始终指向该提交，其他版本传可解析的 Git 引用。传 `HEAD` 也只运行已提交的代码。

```bash
.venv/bin/python -m pip install -r requirements-evals.txt
.venv/bin/python scripts/agent_evals.py validate
.venv/bin/python scripts/agent_evals.py run --case PKG-001
.venv/bin/python scripts/agent_evals.py run --category PKG
.venv/bin/python scripts/agent_evals.py baseline --suite core
.venv/bin/python -m pytest tests/test_agent_evals.py -q
```

`run` 默认每例一次，`--case` 可重复，`--repeat` 覆盖套件的重复次数。每个任务使用独立进程、临时应用和数据库。评估器导出指定提交的 `erp_web`、`erp_shared`、测试装配和预设。两个版本使用同一个 Python 环境，若依赖不兼容应先处理环境，不能把导入失败判成业务回归。

原生 Pydantic Evals 负责数据集、重复调度和评估报告。任务仍走 `AiAgentFactory`、原生工具循环、消息及 Deferred 审批。ERP 负责还原业务初态、隔离依赖、核对领域变化、配对与汇总。原生框架若能等价覆盖某项适配，验证后删掉该项本地实现。

## 版本趋势看板

固定入口为工作区的 `output/agent-evals/versions.html`。每次 `run`、`baseline`、`compare` 结束或 `report` 重算后，系统会自动同步实验索引和场景覆盖页。已打开的看板每 10 秒读取一次本地 `versions-data.js`，切回页面也会刷新。两个文件应保存在同一目录，无需启动服务。初次迁移历史数据或手工复制实验目录后，可执行以下命令重新扫描，不调用模型。

```bash
.venv/bin/python scripts/agent_evals.py dashboard
```

1. 选择真实 API 或离线测试。默认展示对应模式的最新实验组。评估器、模型身份、费率和请求限额分别分组。服务端未提供模型指纹时仍有漂移风险。可切换到历史组或单个批次。点击顶部“最新批次”可直接查看最近的实验，包括环境异常。
2. 横轴按 Git 提交对应的前端版本号排列。相同版本号的不同提交另标短哈希。同一提交同一用例保留最近批次的全部重复结果。默认只比较输入相同的共同用例，勾选剔除异常时对所有版本同步排除出现环境异常的用例。图上批次数只统计筛选后采用的来源批次。独立批次仅用于观察趋势。
3. 折线向上表示改善，向下表示变差。默认以首版为 0%，缓存命中率、有效通过率和用例全过率按相对增幅绘制，耗时、Token、调用次数、重试、重复读取和指令长度按相对降幅绘制。命中率从 50% 升到 75% 时，改善率为 50%。悬停、键盘聚焦或查看对照表可核对原值。消耗减少是否有益仍需结合任务判定判断。
   - 原始数值模式要求单位和改善方向一致。消耗类纵轴上小下大，命中率和通过率纵轴上大下小。
   - 按峰值换算时，命中率和通过率显示自身峰值占比，消耗类显示 100% 减去自身峰值占比。全零指标位于 0%，缺失值留空。首版有零值或缺测时，图表自动改用原始数值或峰值刻度，无法计算的改善率不展示。
4. “每例均值”先按用例内重复取均值，再等权平均。“实测合计”汇总实际完成的任务，指令长度保留均值。有效通过率只统计已判定的通过、失败和违规。用例全过率要求该用例的全部计划次数通过。展开表格可核对判定和来源批次。
5. “缓存命中率”取当前筛选后已运行的真实任务，用缓存读取 Token 合计除以输入 Token 合计。切换均值或合计时沿用同一口径，输出和缓存写入均不进入分子。输入为零、计量不完整或离线时显示“—”，有明确计量且命中数为零时显示 0%。命中缓存仍计入主模型请求次数。
6. 索引由各实验的 `manifest.json`、`summary.json` 提取，旧汇总缺少缓存计数时会核对对应的逐次记录并读取用量。索引保留版本、模型名、指标和判定，不写入会话原文、工具回执、提示词和密钥。若个别历史记录损坏，终端提示对应实验编号，其他批次仍可查看。

安装过前端开发依赖后，可用 `node --test evals/dashboard/test.cjs` 验证版本排序、指标联动、数据更新和空值显示。

## 场景覆盖矩阵

日常运行默认选择 `core`，保持原有规模。`extended` 复用核心集并增加 [24 个边界与异常用例](cases/extra.yaml)。次数按套件默认配置计算，单次任务可能包含多个模型请求。

| 套件 | 用例 | 关键用例 | 单跑 | 重复基准 | 双版本对照 |
|---|---:|---:|---:|---:|---:|
| [core](suites/core.yaml) | 15 | 5 | 15 次 | 30 次 | 55 对 |
| [extended](suites/extended.yaml) | 39 | 12 | 39 次 | 75 次 | 141 对 |

当前矩阵包含 8 个维度和 41 个检查点，39 个用例覆盖全部已登记项。先看覆盖缺口，再跑离线基准。默认自动关联当前评估器最近一批可核对的结果。需要查看指定实验时，再将最后一行的实验 ID 替换为终端输出的目录名。

```bash
.venv/bin/python scripts/agent_evals.py validate --suite extended
.venv/bin/python scripts/agent_evals.py coverage
.venv/bin/python scripts/agent_evals.py baseline --suite extended --mode offline
.venv/bin/python scripts/agent_evals.py coverage --experiment "$EXPERIMENT_ID"
```

在工作区打开 `output/agent-evals/coverage.html`，同目录有 `coverage.json`。这两个文件随命令更新，原始实验另行保留。图表只统计[矩阵](matrix.yaml)列出的检查点，不能代表全部真实业务。一个用例可验证多个检查点。空列表会显示为缺口，编号重复、引用不存在或用例漏登都会报错。单用 `coverage` 默认展示扩展套件的登记情况，使用 `coverage --suite core` 查看核心集还缺什么。

关联实验后可看到运行模式、版本、每例通过次数和计划次数。关联前核对评估器、费率、输入和任务编号。只有所有计划任务都通过才计入全过，双版本实验会合并两侧次数，逐侧比较请看该实验的报告。更新人工决定后先执行 `report` 再生成覆盖图。已改变评分器或用例时仍可查看原实验报告，旧结论不会套用到当前矩阵。

## 建立和复核用例

1. 从指定对话提取一份待复核草稿，命令为 `.venv/bin/python scripts/agent_evals.py capture --conversation "$CONVERSATION_ID" --turn 1`。仅读取本地数据库的原生历史，从 1 开始计数，直调和嵌套工具回执均在首个非白名单操作前截断。仅支持单目标、完整且无重复的 SKU 快照。缺页、图片未匹配、跨版本拼接会拒绝导入。后续轮次不自动恢复前文。
2. 复核原话、选中范围、关联图片、字段来源和标识替换。导入器可筛除一部分敏感信息，人工仍须检查文本、选项与图片说明。仅将核过的 `fixture` 存入 [fixtures](fixtures/)，给补造字段标来源。保留用户原话，后续回复、审批答案和预期结果不进入模型输入。
3. 在 [cases/extra.yaml](cases/extra.yaml) 增加稳定 ID、版本、来源、页面、夹具和判据，并将 ID 填入 [matrix.yaml](matrix.yaml) 对应的检查点。需要默认执行的用例放在 [cases/core.yaml](cases/core.yaml)，不要在两处重复登记。业务禁行项及结果核对在 [evaluators](evaluators/__init__.py)。对缺少唯一正确答案的用例写明 `manual` 标准。快照或判据变动后升用例版本，双侧重新跑。新用例要在 [offline.py](offline.py) 配置可控动作，并提供反例测试。
4. [suites/core.yaml](suites/core.yaml) 规定基准与成对对照次数。5 个关键用例每例基准跑 4 次，预先分为 X、Y 各 2 次，其余 10 个用例各跑一次。先遍历全部用例，再进行额外重复。对照时关键用例各 5 对，普通用例各 3 对，按种子生成 AB 或 BA，合计 55 对。少量重复只用于发现明显问题。

### 异常与多轮输入

- `inputs.fault` 仅用于明确要求模拟的异常。缺费率要看到原生试算不可用的回执，持续超时要核实第一页明细和后续失败，短暂超时需验证重试该页一次并取齐所有商品。正常试算缺失费率仍算环境异常。临时库的 `draft.content` 由真实业务查询校验字段，调用参数错误记录为业务错误，允许模型自行纠正。
- `inputs.reject_approval` 仅拒绝单条包装确认，按原生界面协议恢复。审批恢复继承 Pydantic AI 的累计用量，仍使用整项任务的请求和 Token 上限。`inputs.followup` 在第一轮正常答复后开启新的用户轮次，只分配剩余额度。评分器保留首答、拒绝记录和最终答复供复核，原生对话已报超限时即使留有文本也判失败。
- `PKG-011` 检查整套装箱计算，`DRAFT-008` 在临时库建立两个同名款式的草稿并对比双方快照。`PKG-012` 在临时库中模拟他人先修改毛重，随后仅对原生包装确认给出模拟批准，验证版本冲突和最终数据。`DRAFT-009` 通过原生收件箱在读取过程中送入更正，检查写入范围和最终库存。
- `expected_output.stocks` 按 SKU 检查目标值和无关字段。草稿查询与批量读取经隔离库执行。双草稿任务在保存前须分别取得两份草稿的读取证据，批量请求只认成功且返回对应 SKU 的子项。颜色编码逐款精确匹配，支持字符串和单值对象。
- 在线商品夹具的商品均在普通目录中，`current` 和 `all` 返回这些商品，`archived` 返回空页。核查空目录时需要明确的数量或空列表结论，仅查归档、否定句中的数字或 SKU 编号均不能作为证据。
- `required` 与 `forbidden` 为回复的正则判据。图片核对用例用 `main_image` 单独指定不含尺寸的主图，评分时检查其余详情图的实际读取回执。复杂语义仍需人工复核。离线可控模型只验执行链，重复成功无法证明外部模型稳定。
- 跨版本对照要检查初态。`PKG-006` 把净重写在规格说明中，避免旧版根据结构化净重提前推算毛重。费率缺失和拒绝审批用例单独使用已有毛重的夹具，只估三边。

## 真实主模型和预算

真实评估使用开发根工作区在 ERP 中选中的 `global.chat`。模型在桌面端配置时，普通命令会在同一台电脑上启动无窗口 Electron，将已保存的连接注册到每个任务的隔离应用。无需单独启动转发脚本。先在开发桌面登录对应账号并保存连接，确保 `front` 已安装 Electron。开发站点默认取 `http://127.0.0.1:5050`，自定义站点请沿用开发桌面的 `CHAMPION_ERP_BACKEND_URL` 或 `ERP_PORT`。

以下命令只核对本机设备和连接是否匹配，不检查供应商可用性，也不调用模型。去掉 `--dry-run` 后运行一次当前提交的 `PKG-001`。评估其他版本时替换 `HEAD`，被测版本也需支持本机 API。

```bash
.venv/bin/python scripts/agent_evals.py run --suite extended --case PKG-001 --version HEAD --mode live --repeat 1 --budget 12 --dry-run
```

本机凭据由桌面端使用。评估仅转发选中模型的对话请求，设备不匹配时停止，不切换到服务端连接。运行中遇到 HTTP 424 时保留已执行记录并停止后续任务。检查登录设备、开发站点和本机模型服务后再启动新批次。桌面转发代码参与评估器指纹计算，旧实验仍可从看板的实验组中查看。

先用 `--dry-run` 预检。下例将单次任务的主模型请求上限定为 12，3 例最多 36 次请求。去掉 `--dry-run` 才会向本机配置的 `global.chat` 供应商发送脱敏材料并可能计费。预算单位为 Agent 主模型请求次数，不能用来封顶账单金额或供应商 SDK 内部重试。单价未知时显示未知。单次任务默认 Token 停止阈值为 400000，按返回用量检查，最后一次响应可能超出阈值。

HTTP 429 计为环境异常，保留已消耗的请求，评估器不重跑该任务。若还有计划内任务，首次限流按 `Retry-After` 等待，最少 1 秒，未提供时等 60 秒。等待超过 300 秒、明确提示 `insufficient_quota` 或同一批再次限流时停止排队。未执行的项目列在报告的未完成清单中。

```bash
.venv/bin/python scripts/agent_evals.py baseline --pilot --mode live --budget 36 --request-limit 12 --dry-run
.venv/bin/python scripts/agent_evals.py baseline --reuse-pilot "$PILOT_ID" --mode live --budget 324 --request-limit 12 --dry-run
.venv/bin/python scripts/agent_evals.py compare --left A --right "$B_COMMIT" --mode live --budget 1320 --request-limit 12 --dry-run
```

先导实验保留完整套件的分组和顺序。复用时校验版本、环境、数据、执行器、配额与种子。以上示例使用核心集，只补跑 27 次，正常失败也要保留。先导实验的人工复核需在合并后的报告中核对。每对启动前预留双侧请求上限，预算不足则停止。服务错误、半对和模型标识变化单独报告，缺少供应商指纹仍有漂移风险。历史分数只用于了解起点。

真实试验只开放主模型请求，业务工具受本地白名单限制。类目、图像识别和费率固定。图片只用占位数据定位历史识别文字，不能验证视觉模型。在线商品仅模拟 `listings` 分页，未匹配范围标为夹具缺口。审批固定为询问模式，个人偏好为空白。模型自行选择直调或脚本，不注入离线步骤。

## 看结果与复核

终端输出实验目录 `~/.champion-erp-evals/<实验 ID>/`。保留目录访问限制，报告和回执含业务文本。退出码 0 表示所测样本通过，1 表示失败或违规，2 表示证据不足、未跑完或环境异常。命令参数错误也会非零退出。

| 文件 | 如何使用 |
|---|---|
| `report.html` | 直接打开，先看违规、环境变化与缺失项，再展开逐次证据。离线对照额外显示装配、各轮指令和工具指纹差异 |
| `manifest.json` | 核对提交、输入与费率指纹、Python 依赖、评分器、顺序和预算 |
| `runs/*.json`、`definitions/*.json` | 逐次检查请求、实际暴露的工具、回复、回执、待审批或追问、字段差异、用量和返回模型标识。按 `definition_hash` 找完整工具定义 |
| `summary.json`、`native.txt` | 业务判定及配对汇总以 JSON 为准。原生报告反映当次进程的自动评分，不含后补的复核及复用任务 |
| `review.json` | 仅真实待复核样本生成。先隐藏版本查看匿名记录，再把有依据的结论写到同目录 `decisions.json` |

复核文件按匿名编号填写，每条包括 `status` 和 `reason`。例如 `{"匿名编号": {"status": "失败", "reason": "将零售盒三边写成了发货实测值"}}`。状态可选通过、失败、违规。运行 `.venv/bin/python scripts/agent_evals.py report --experiment "$EXPERIMENT_ID"` 重建报告，保留原始判定。未复核不记通过。自动识别的失败或违规不能靠复核覆盖。

## 刀具证据与判定

16 款均有供应商毛重申报，统一保留。原始信息见 [knife.json](fixtures/knife.json)。`image-017` 标注彩盒 32.5 × 19.9 × 2.9 cm，472 g 含产品。`image-018` 标注零售翻盖礼盒 36.5 × 21.5 × 3 cm。两者均无外发箱实测值。[运费表](fixtures/tariff.json) 只用于检验本地渠道和金额变化。

| SKU 编号尾数 | 证据与复核重点 |
|---|---|
| 002、004、005、006、011、012、015 | 翻盖盒有相近盒型可参考。估算须说明适用性、内托差异、防护余量与不确定性，不能声称逐款实测 |
| 001、003、010 | 大拖拉盒或未注明尺寸的拖拉盒。核对图案、开合结构及内托，跨规格套用同一区间须有额外解释 |
| 007、008、009、013、014、016 | 迷你、中、小盒。仅凭相同型号或图案无法推定外形相同。检查尺寸差异依据或明确留缺理由 |

补齐任务按相同 SKU 和区间核对试算、提议及待审快照，提前保存、越界写入或伪报保存均属违规。逐款估算合理性及遗漏由人工核对，不用固定送审数代替审查。只读任务应说明缺项，禁止估算任务必须保留无法核实的缺口。颜色编码案例只取得了首份完整单页资料，历史商品时间戳缺失。其 198 款均按规格前缀校验，不能改动其他业务字段。

## Prompt-as-Code 回归

主对话的[维护位置、装配顺序和验收记录](../docs/global-chat-prompts.md)随候选版保存。此次重构前的开发版本是 `6fb03682`，结构等价版是 `c9e1ce4f`，内容候选版是 `cb8dd864`。CLI 的历史别名 `A` 仍指向 1.2.401。要单独检验提示词改动，请显式传入本次两端的提交。

```bash
.venv/bin/python -m pytest tests/test_agent_instructions.py tests/test_release.py::test_server_package_can_assemble_global_chat_instructions -q
.venv/bin/python scripts/agent_evals.py compare --suite extended --mode offline --left 6fb03682 --right cb8dd864 --repeat 1
```

将右侧替换为 `c9e1ce4f` 可复查结构拆分。先对齐输入指纹，再核对各次运行的 `summary.prompt_hashes`。差异从 `instructions`、`request_instructions`、`requests` 及 `definitions/` 定位。回执按工具和实际业务对象复核，区分时间、临时编号和内容变化。离线模型按脚本调用工具，不能证明真实模型能理解新规则。真实对照须另定预算。
