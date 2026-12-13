# 前端结构与接口

前端位于 `frontend/`（React 19 + TypeScript + Ant Design 6 + ECharts）。开发时 Vite 运行在 5173 端口并把 `/api` 代理到 `127.0.0.1:8000`；构建产物由 FastAPI 托管。

## 页面与路由

| 路由 | 页面 | 说明 |
| --- | --- | --- |
| `/` | 工作台 | 数据集、进行中任务、最近回测 |
| `/research/new?from=<task>&market=<dataset>` | 新建研究 | 固定池、沪深300历史成分及动态条件池；右侧摘要与校验；`from`载入历史任务，`market`选择对应覆盖版本 |
| `/tasks?focus=<task>&view=<view>&page=<page>` | 任务中心 | 按状态筛选、每页 20 条，3 秒自动刷新，支持单独定位历史任务 |
| `/backtests`、`/backtests/<id>/<tab>` | 回测 | 列表 → 详情（概览、股票池筛选、持仓、成交、费用与调仓、行业暴露、执行记录、参数与口径） |
| `/factors?run=&date=&instrument=&tab=` | 因子评分 | 横截面排名、个股详情、行业、批次信息；选择状态都在 URL 中 |
| `/evaluations`、`/evaluations/<id>` | 因子评估 | IC 汇总、滚动时序、相关性热图、分组收益、覆盖、方法 |
| `/experiments`、`/experiments/new`、`/experiments/<id>` | 方案比较 | 列表、新建、详情 |
| `/data?tab=` | 数据管理 | 统一更新、备份与恢复、研究数据集、行情下载（含沪深300历史成分）、财务数据、行业数据、数据库 |

所有页面状态（选中的回测、标签页、评分日期、股票）都体现在 URL 中，可直接分享或刷新。

## 任务失败原因与退出码

任务中心与工作台的任务行在失败或中断时直接显示原因，不展开也能读到：

- 有原因时显示 `原因：{阶段} · {结论} · 退出码 {n}`，例如 `原因：回测阶段 · 被系统强制终止 · 退出码 -9`。长原因默认折行截断，可点“查看完整原因”展开全文。
- 没有记录原因时显示 `原因：未记录原因`，不推断、不用其它状态顶替。
- 退出码按事实翻译：`-9` / `137` → 被系统强制终止；只有容器 cgroup 的 `oom_kill` 计数证明本次发生 OOM 时才写“因内存不足被系统终止”。`-15` / `143` → 被要求停止（中断，不写“被强杀”）。其它非零码 → 异常退出，保留真实码值并提示查看任务日志。
- 阶段词与回测流程一致：准备数据 / 计算因子 / 回测 / 因子评估 / 方案比较 / 下载数据；阶段未知时不写阶段。
- 工作台的紧凑任务表不可展开，同样在行内显示 `原因：…`。
- 展开详情仍显示完整的“失败原因：…/已中断：…”与失败位置；原因只描述事实，不把超时、长区间或因子数量写成已确认的根因。

## 设计约定

- 颜色只来自 `src/app/theme.tsx`：AntD 组件用设计令牌，自定义样式用 AntD CSS 变量，图表用 `useChartPalette()`；涨跌色由用户的“红涨绿跌 / 绿涨红跌”设置决定。因此深色模式不需要逐处覆盖。
- 只使用 AntD 控件（不使用原生 `select`/`input type=date`）。
- 加载、错误、空状态统一使用 `components/ui.tsx` 的 `Resource`、`EmptyState`、`ErrorState`。
- 口径说明与已知限制默认折叠在“口径与限制”中，不铺满页面。
- 后台刷新保留已有数据（`useApiResource` 的 stale-while-revalidate），不会闪烁清空。

## 手机端的列表与表格

宽度小于 768px（`(max-width: 767px)`）视为窄屏。窄屏下：

- **列表页改两行卡片**，不用表格列排版：第一行为标题与状态徽标，第二行为元信息行（时间、耗时、规模等），卡片底部可选一行标签（标签与可点击区域分开，避免误触）。适用于工作台的“最近任务/最近回测”、回测列表、因子评估列表、方案比较列表、任务中心；卡片实现见 `components/ui.tsx` 的 `MobileCardList`。
- **宽明细表仍在组件内横向滚动**并显示溢出提示（`TableScroll`），保留完整因子名、日期与金额；页面整体不得出现横向滚动，判定方式是 `document.documentElement.scrollWidth == window.innerWidth`（允许 ±1px 取整误差），不用“看起来没问题”。
- **长标签折叠**：因子名等过长时折叠为 `+N 个因子`，可展开；因子评分页窄屏额外显示批次摘要。
- **分页与筛选**：切换筛选条件回到第 1 页；后台刷新与任务增删不会重置当前页（仅当前页超出总页数时回退）；改变窗口宽度不重置页码。空态给出具体原因与下一步，不写成“暂无数据”。

窄屏验收至少覆盖 320 与 390 两个宽度、五条路由（`/`、`/backtests`、`/evaluations`、`/tasks`、`/factors`），并同时确认卡片内容完整可读、没有被裁切或逐字竖排。

## 主要接口

结果（只读）：

- `GET /api/v1/overview`、`GET /api/v1/data-status`（研究数据集与数据库概况）
- `GET /api/v1/factor-runs`、`/factor-runs/{id}/scores`、`/factor-runs/{id}/industries`、`/factor-runs/{id}/tables/{name}`
- `GET /api/v1/instruments?run_id=`、`/instruments/{code}/factor-history?scheme=&run_id=`
- `GET /api/v1/backtests`、`/backtests/{id}`、`/equity`、`/positions`、`/trades`、`/industries`、`/execution-events`、`/download`
- `GET /api/v1/evaluations`、`/evaluations/{id}`、`/labels/{h}`、`/report`、`/download`
- `GET /api/v1/experiments`、`/experiments/{id}`、`/report`、`/download`

任务与数据（POST 需本机来源、JSON 请求体；提交任务需 `Idempotency-Key`）：

- `GET /api/v1/research/options`、`GET /api/v1/research/tasks`、`GET /api/v1/research/tasks/{id}`
- `POST /api/v1/research/tasks`（研究）、`POST /api/v1/research/experiments`（方案比较）、`POST /api/v1/research/tasks/{id}/cancel`
- `GET /api/v1/research/market-download`、`POST .../preview`、`POST .../start`、`POST .../pause`
- `GET /api/v1/research/financial-download`、`POST .../preview`、`POST .../start`、`POST .../pause`
- `GET /api/v1/research/industry-download`、`POST .../preview`、`POST .../start`、`POST .../pause`
- `GET /api/v1/research/data-updates`、`POST .../preview`、`POST .../start`、`POST .../pause`、`POST .../schedule`
- `GET /api/v1/research/backups`、`POST /api/v1/research/backups`（创建、校验、恢复至独立空环境）

错误统一返回 `{"detail": "..."}`，前端原样展示。结果不存在时返回 404，前端不会用自造数据替代。

## 测试

在仓库根目录执行 `npm --prefix frontend test`，或进入 `frontend/` 执行 `npm test`。它运行表单规则的纯函数测试，以及在 jsdom 中挂载应用、模拟接口的交互测试；不替代真实浏览器、worker 和 PostgreSQL 的端到端验收。完整步骤与清理要求见[测试指南](testing.md)。

### UI 改动必须给行为断言

尺寸与宽度指标（页面不横溢、无逐字竖排、卡片高度、`documentWidth == viewport`）只能当**附条件**：它们拦不住交互退化——行首展开箭头消失、点行空白处不能展开时，页面宽度依旧正常。因此每次 UI 改动至少附下列五项，缺项不合并：

1. **交互仍在**：改动前能完成的操作，改动后仍能完成（行展开、行点击、日期切换、排序、翻页），每项给“改前能 / 改后能”的实测，不以“代码里有这个按钮”代替。“改前”以本次改动前最近一次正式发布版本为准；若旧版本无法直接运行，就用该版本代码在隔离环境复现，并在 PR 验收记录里写明实际对照版本和复现方式。操作要用真实命中测试派发（如 `elementFromPoint` + 浏览器事件），不用 `el.click()` 绕过；断言断“切换次数与终态”（点箭头一次只切换一次、点行内链接不触发切换），不断“页面上有这个元素”；
2. **键盘可达**：Tab 能聚焦、Enter/Space 能触发，`aria-expanded` / `aria-controls` 与真实状态一致；
3. **状态可见**：展开态、失败态、空态、加载态各一张实拍；加载态不得与“无数据”长得一样（否则用户无法判断该等还是去补数据）；
4. **审批按行为复现**：评审者自己点一次看结果，不以“元素存在”或静态截图下结论；
5. **桌面三档**：桌面改动给 1440/1366/1024 三档证据；手机端只要求不回归。

## 财务状态与旧结果兼容

`GET /api/v1/evaluations/{id}` 与 `/evaluations/{id}/download` 在响应中按冻结定义和绑定证据校正 `metadata.temporal_audit.items` 的 `financials` 项；不写回存档，不修改 `factors`、IC、分组收益或运行 ID。评估列表、Markdown 报告、分析、选优和标签读取不应用此投影。

`components/audit.tsx` 的标签为：`not_used` → 未使用、`missing_binding` → 未绑定、`unknown` → 无法判断、`unverified` → 未认证。财务依赖来自冻结入选因子的 `requires_financials` 定义，不能用“允许缺失评分后能否启动”替代。只在请求中出现的版本不是实际使用证据；旧字段空值或格式异常不能被解释成有效版本。面向用户的完整说明见[财务数据](financial-data.md#研究绑定)。


## 滚动诊断接口

`GET /api/v1/evaluations/{id}/analysis` 从已保存的评估记录计算，只读且兼容已有结果。

| 参数 | 说明 |
| --- | --- |
| `horizon` | 已保存的收益持有期，必填 |
| `factor` | 因子实例键，默认 `composite` |
| `window` | 回看信号交易日数，2–2520，默认 60 |
| `min_periods` | 最少有效日期，2 至 window，默认等于 window |
| `start` / `end` | 展示与相关性汇总的信号日期范围；滚动计算保留范围之前的记录 |
| `first` / `second` | 查看历史相关性的因子对 |

`series` 提供每日 IC/Rank IC、滚动均值、未年化 IR、有效数与 `available_on`。后者为窗口内已使用收益标签的最晚退出日，不能把这些统计作为信号日已知信息。缺失交易日保留在窗口内，标准差为零和样本不足返回 null。相关性 `cells` 提供平均相关、平均绝对相关及有效日期数；不对缺失单元格填零。

### 任务与回测的对应关系

- `GET /api/v1/research/tasks?view=all&offset=0&limit=20` 先筛选后分页。`total` 是当前筛选的总条数，`counts` 分别统计 all、active、succeeded、paused、failed。已暂停指返回了本次模型的中断训练。未传 view 时保留原有响应结构。
- 联合训练使用 `/factor-research/training/{task}`，历史分折训练使用 `/factor-research/models/{task}`。失败训练的「复用配置」只加载原任务参数，用户确认提交后才创建新任务。
- 补跑记录使用 `/factor-research/candidates/{model}?validation={task}`，加上 `candidate={formula}` 打开该批的指定公式。回测、委托和成交均取自该次任务的 validation_runs。没有补跑任务的原始训练回测用 run 参数，并核对其模型与公式来源。
- 组合回测使用 `/factor-research/portfolios/{model}?run={task}`。任务未完成时按请求中的 model_id 定位，结果中的模型和任务必须与链接一致。
- 浏览器历史记录保存来源任务位置与展开状态。直接打开模型链接时只读指定对象，不自动选择其他任务。

### AlphaGPT 候选验证

「Transformer 训练与模型」用 `/api/v1/formulas/alpha-models` 单独提交、列出并读取模型任务。每个训练任务按持有周期和折保存真实权重、优化器和随机数状态，任务结果公开版本和摘要。续训校验父模型的词表、版本和日期边界，生成新的版本。旧搜索任务仍可按原路径查看。

模型详情通过 `/api/v1/formulas/alpha-models/{id}/candidate-scores` 读取逐候选训练 Rank IC。旧任务从冻结的训练行情、财务和可用时点复算。勾选公式会把原模型和折内候选编号作为 `model_seeds` 带入因子研究。服务端从训练记录解析表达式并冻结分折种子，核对持有周期、计算字段和验证起点。

「因子研究」从公式库、文字草稿或手写录入种子。草稿请求可以传递所选计算字段，服务端按这些字段校验公式。候选从种子表达式树做窗口和算子替换、方向反转及组合，也可选择已保存的 Transformer 生成候选。加载生成不做梯度更新。候选沿用训练期计算、验证选优和 Qlib 回测。模型所用的标签截止早于相应验证起点，研究可用字段必须涵盖所选模型词表。

AlphaGPT 的行情数据集可选择「新建研究」使用的已发布 A 股固定股票池。搜索冻结行情和所选股票，留出执行直接调用普通固定池研究的 `run_configured`，沿用 Qlib 撮合、交易费用、持仓和绩效产物。真实历史行情的计划以 `certification=unverified` 保留可用时点状态。标签按交易日 18:00 估计当日行情可用，继续遵守训练与验证的边界和隔离规则。页面和报告保留历史时点未认证的标记。历史动态成分池与全市场动态筛选未纳入此入口。

Transformer 每折以固定随机种子初始化，默认每批抽 1024 条公式并更新 400 次。模型用成熟训练标签的平均 Rank IC 为公式打分，每批减去该批的奖励均值后更新一次。重复抽样会复用同折训练奖励。每折训练完成后，验证候选包括用户种子和训练奖励最好的模型公式。验证候选数与训练抽样数分别配置，留出期仅评估验证选出的公式。

Transformer 搜索页可从现有公式库加入已保存的公式，也可将推理服务生成并审核的草稿加入种子。用户也可直接粘贴表达式。种子的字段必须在本次研究已选的计算字段内。任务冻结所提交的表达式，后续公式库修订不会改变该任务的输入。

训练时，每条种子作为可组合的子公式加入词表，并在本折训练窗口用正式公式求值器计算分数。种子的训练 Rank IC 决定该 token 的采样先验，验证与留出成绩不参与该先验。折次结果的 `training.seeds` 记录训练分数及使用该种子的采样次数。含种子的生成公式展开后与其他公式一起验证。

`GET /api/v1/formulas/alpha-search/options` 中的 `transformer` 提供设备可用性、批量训练默认值和范围。请求通过 `device` 指定 `cpu` 或 `cuda`，通过 `training` 指定 `batch_size` 与 `updates_per_fold`。设备和训练设置在入队时冻结，Worker 会核对运行环境。用户选 GPU 时，CUDA 不可用会返回明确错误。结果中每折的 `training` 记录实际抽样数、更新次数、耗时、模型参数和梯度设备以及峰值 CUDA 显存。

本地默认查找 `scripts/transformer_cpu/.venv` 与 `scripts/transformer_cuda/.venv`。也可为 API 和 Worker 设置 `FINANCE_QUANT_ALPHA_MODEL_PYTHON` 与 `FINANCE_QUANT_ALPHA_CUDA_PYTHON`，分别指向 PyTorch 2.7.1+cpu 和 2.7.1+cu128 的独立 Python 环境。Windows 可用 `nvidia-smi` 检查驱动，再用 CUDA 环境的 Python 检查 `torch.cuda.is_available()`。Docker 可构建 `application-cuda` 目标并使用 `docker-compose.cuda.yaml` 覆盖文件，API 与 Worker 都需要可见的 NVIDIA GPU。

候选的 `model_evidence` 记录 token、来源批次及训练奖励。旧版单条更新结果仍可显示此前记录的 `feedback` 和权重摘要。

每个完成验证计算的候选在 `validation_individual` 保存独立样本统计。达到有效 Rank IC 日期门槛且平均 Rank IC 大于 0 的候选进入共同样本验证。折次的 `validation` 保存同一批股票日及共同有效日期上的统计，按平均 Rank IC 降序选优，同分按公式 ID 升序。若共同样本不足或平均 Rank IC 均不大于 0，该折没有入选公式。候选的 `reason` 记录排除原因，`can_preview` 表示它是否通过共同验证。

### 因子证据体检

`GET /api/v1/evaluations/{id}/evidence` 从已保存评估产物及关联冻结因子批次只读计算，不修改结果文件或计算指纹。

| 参数 | 说明 |
| --- | --- |
| `horizon` | 已保存的收益持有期（1–252），必填 |
| `factor` | 因子实例键，默认 `composite` |
| `start` / `end` | 可选信号日期筛选范围（`YYYY-MM-DD`） |
| `cutoff` | 成熟截止日（`YYYY-MM-DD`）；评估结果缺少 `metadata.end` 时必填 |
| `lag` | Bartlett 滞后阶数（0–251），默认 `horizon - 1` |

返回状态（`ready` / `no_valid_observations` / `insufficient_observations` / `undefined_variance` / `missing_frozen_calendar` / `no_signal_dates`）、`counts`（含 `paired_observations` 逐日最小/最大与全区间合计）、`rank_ic`（仅 `ready` 时给出 `se`/`ci_low`/`ci_high`/`variance`）、`label_coverage`（标明为信号区间内按原评估截止日统计，部分日或原因明细不全时抑制排除小计）、`raw_availability`（按字段及预期组成因子逐日独立判断是否覆盖筛选区间全部信号日，含 `matched_signal_dates`/`total_signal_dates` 及综合分 `component_imputations`）、`common_sample`（仅在政策为 `signal_date_common_v1` 且携带 12/64 位十六进制指纹时标记已冻结共同样本，其余策略或空对象保持未知）及 `financials`（映射校正后的 `temporal_audit` 财务绑定状态）。缺失冻结日历、未保存字段或部分日期匹配均保留 `null` / 未知，不回填为 0。


### 因子组合筛选

- `GET /api/v1/evaluations/{id}/selection`：参数为 `horizon`、`cutoff`、`factor_count`、`min_ic`、`min_ir`、`max_correlation`、`min_dates` 与可选 `start`。返回预筛阶段统计、候选原因、组合、不可行时的最大数量和不可变来源引用。
- `GET /api/v1/evaluations/{id}/selection/draft`：上述参数加 `selection_id`，返回可编辑的分段比较草稿和来源版本。没有足够后续行情返回 422。
- 实验请求可携带 `factor_selection`，仅接受 `evaluation_id`、`selection_id` 和筛选参数。服务端重新核验来源、窗口、等权权重、股票池、行业设置和所有比较日期；不信任客户端传来的推荐结果。
- 这两个 GET 不发布结果、不下载数据。任务执行前再次核对来源摘要，完成后在实验元数据和报告中保存筛选证据。


### 收益来源对照

使用相同的 `POST /api/v1/research/experiments` 队列入口。`plan.comparison` 包含 `baseline_id` 和 `sample_mode`（`common` 或 `independent`），此时 `plan.periods` 只有 `analysis: {start, end}`。各候选额外接受 `neutralization`；所有方案仍共用行情、财务、行业版本、股票池规则和交易参数。普通三段比较的请求与结果结构不变，不能把MILP选优来源混入历史收益对照。

结果仍位于 `/api/v1/experiments/{id}`，元数据 `validation_kind=return_comparison`，`selection=null`。`rows` 按 `candidate_id/sample` 记录各次独立回测，`comparisons` 保存独立样本收益差、共同样本收益差和两者差额，`sample_days` 保存逐日基础池、各候选可评分数及共同样本数。共同样本完整股票可通过相应 `factor_run_id` 的评分接口按日查询。共同样本的来源摘要进入回测与结果标识；旧文件不覆写。报告与JSON导出继续使用实验结果的既有下载入口。

### 多年度仓库方案比较

分段比较与收益来源对照均可使用全市场或历史指数仓库所覆盖的连续交易日，不再设置固定的日数、股票数、方案计算量或文件体积额度。起止仍须为已发布交易日，且行情须覆盖所有因子及股票池筛选所需的预热期。有显式代码时，会核对所选代码的行情覆盖。

Worker 在准备阶段验证提交所选的仓库清单摘要、交易日历与参考资料。已有绑定的排队任务继续使用提交时的版本。相同幂等键与请求返回原任务，同键改参数返回 409。

在项目 Python 环境中运行 `python scripts/generate_multiyear_comparison.py --output <新目录>`，可生成20只股票、2023–2025年合成行情、按公告时点可用的三张财务报表，以及分段比较和收益来源对照的请求 JSON。样例使用工作日历与合成基准，供回测链路联调。

### 因子覆盖查询

`gross_margin_ttm` 的 `missing_policy=zero|neutral|exclude` 仅控制真正缺失，行业不适用固定赋50分。覆盖查询可传已选 `industry_version`，不传时不会借用后续新增的历史行业。响应分别返回 `available`（原始有效）、`not_applicable` 和 `unavailable`（真实缺失或交易/历史限制），三者之和为 `total`。不适用本身不触发黄色缺失图标。评分覆盖额外保存 `not_applicable/not_applicable_scored`；个股 `factor_details` 保存 `status`、`reason_label`、`company_type`、`revenue_ttm`、`operating_cost_ttm` 和 `components`（组成报告期、系数、类型、收入成本和可用时间）。不适用及缺失的原始值均为 null，依靠状态区分；其填补值不进入单因子评估。

`POST /api/v1/research/factor-coverage` 为只读核验。请求包含股票池 `data`、回测首日 `start`、单因子 `factor`（名称及窗口参数，不传权重），可选 `financial_version` 固定财务版本。返回首个信号日、数据版本、独立可评分/不可评分数量、互斥主因统计、少量股票示例及口径说明。结果不代表全区间覆盖，也不计入其他因子或行业中性化的进一步限制。该接口不创建任务、下载或发布数据。

盈利收益率 `factor.name=value` 接受 `missing_policy=zero|neutral|exclude`，默认 `zero`，研究、方案比较和覆盖查询使用同一字段。返回 `breakdown` 中的正数、零、负数数量；`available/unavailable` 表示真实值及交易条件的覆盖，不把填补评分计入真实有效数。评分响应的 `coverage.factors.<key>` 保存 `positive/zero/negative/imputed/missing_policy`；每只股票的 `factor_details.<key>` 保存TTM利润、市值、报告期、可用时间和 `imputed`。原始缺失值返回 null，零利润返回数值0。

## 新建研究的权重设置

固定权重和动态权重共用同一研究表单、提交接口、任务详情、因子评估与回测详情。固定权重省略 `allocation`。动态权重以实例 ID 保存上下限和周期，保存的公式同时固定版本。有相同名称的多个窗口时，不可用行号或名称替代实例 ID。普通研究只生成一个 Qlib 账户。AlphaGPT 组合页可显式选择多个账户比较。

- 未筛选固定池支持 `allocation.weight_start` 提前积累权重，`holdout_start` 可早于账户首日。其他股票池保留回测区间内的设置。AlphaGPT 组合设置同名的 `weight_start`，严格留出采用模型原留出边界。两处复用收益标签持有期控件，`holding_sessions` 缺省为 1 个交易日。
- 普通研究与已保存公式混选在提交时检查参数、版本、字段和预热。后台以实际截面检查有效股票数，失败显示具体日期与覆盖情况，不提交账户。
- 统一周期和逐项覆盖均仅支持日、周、月。股票调仓单独选择。周期首个交易日为生效日，节假日按交易所日历处理。
- 未到期的因子保持原值。可调因子不足两个时不调整。初始权重合计 100%，每项在上下限内。留出起点可选，设置后不再引入留出期的收益标签。
- 图表及明细由同一份已发布账户的 `allocation.periods` 提供，列出证据截止、共同有效天数、样本不足及每个因子的实际权重。研究级权重与证券仓位分开显示。
- 旧 `weight_mode` 任务和结果链接保持可读，已提交的幂等请求可查询原任务。禁止新建旧式三组对照和绑定样例的月度任务，不提供复用按钮。新建研究的动态权重可以回填至收益来源对照，自动添加同因子、同初始权重、同中性化设置的固定对照。

## 方案比较的权重与公式

- 两类比较均使用 `plan.candidates[].allocation` 保存动态权重，固定方案省略该字段。可比较因子和初始权重相同、调权规则不同的方案。界面复用 `WeightMode`、`AllocationSection` 和 `buildRequest`。详情注明固定或动态权重，并按分段链接到各自的账户。
- 分段比较将测试首日作为留出起点，仅在决策时点已经兑现的收益可用于调权。测试段不吸收新的测试期收益。来自因子筛选的 MILP 推荐项保持原等权，其他候选可自定义。
- 收益来源对照允许滚动回放或指定留出边界。共同样本延伸至估计窗口，预热不计入收益。每日有效交集在因子排名前应用。
- 普通研究、分段比较和收益来源对照均允许在未筛选的受管固定池混选已保存公式。请求只提交 ID、版本号、可选公式标识及权重。服务端绑定具体版本。过期版本须重新选择。历史成分池及动态筛选仍仅使用内置因子。
- 股票选择以当前快照的覆盖范围为准。兼容字段 `limits.max_codes` 表示当前列表的最大股票数，不能据此向其他快照添加股票。
