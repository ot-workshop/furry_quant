# 日频因子库

因子公式、参数、方向、输入字段和缺失规则集中登记在 `src/finance_quant/research/factor_library.py`。配置校验、计算、网页选项和结果明细读取同一份定义；Qlib 负责组合执行和 IC 计算。

## 指标口径

`P` 为按各股票首日归一的累计复权收盘价，`r` 为复权日收益。窗口按交易所交易日推进，停牌不压缩日历。波动率按 252 个交易日年化，标准差使用样本标准差。

| 名称 / 配置名 | 默认参数 | 原始值 | 评分方向 |
| --- | --- | --- | --- |
| 动量 `momentum` | `window=20, skip=0` | `P[t-skip] / P[t-window] - 1` | 高 |
| 盈利收益率 `value` | 无窗口，`missing_policy=zero` | 信号日可得的 TTM 归母净利润 / 当日总市值 | 高 |
| 波动率 `volatility` | `window=10` | 窗口收益标准差 × `√252` | 低 |
| 账面价值收益率 `book_to_price` | 无窗口 | `1 / 正PB` | 高 |
| 小市值 `size` | 无窗口 | `-ln(总市值/CNY)` | 高 |
| 短期反转 `reversal` | `window=21, skip=1` | `-(P[t-skip] / P[t-window] - 1)` | 高 |
| 中期动量 `medium_momentum` | `window=126, skip=21` | `P[t-skip] / P[t-window] - 1` | 高 |
| 下行波动率 `downside_volatility` | `window=20` | 负收益标准差 × `√252` | 低 |
| 滚动最大回撤 `max_drawdown` | `window=60` | `min(P / cummax(P) - 1)` | 高 |
| 成交额异动 `amount_anomaly` | `window=20, baseline_window=60` | 近期均额 / 此前非重叠基准均额 | 高 |

动量窗口是总跨度。`126/21` 使用 `t-126` 至 `t-21` 的收益。下行波动率至少需要两个负收益观察。成交额异动要求两个窗口各有至少 80% 的正成交额日期，且当日有成交。

`window` 和 `baseline_window` 接受 2–252 的整数，`skip` 接受 0 至 `window-1`。盈利收益率、PB、市值不接受窗口。

盈利收益率保留负数和零：亏损公司以负 E/P 参与排名，零利润的原始值为 0。利润与市值统一使用元，不从空 PE 推断是否亏损。TTM 只使用信号日15:00已经可用的报告，市值遵循当日估值的可用时间；信号供下一交易日开盘使用。财报和市值的完整历史修订时点仍未认证。

在因子行选择缺失处理方式：`zero`（默认）对真正缺失记0分，`neutral` 记50分，`exclude` 剔除股票。前两项填补的是百分位评分，原始值仍为空，其他因子权重不放大。0分会惩罚数据缺失，50分表示中性；两种方式均可能改变行业暴露。没有任何真实因子值的股票不参与排名，停牌、预热与股票池约束仍适用。

“因子评分 → 个股明细”可以查看 TTM 归母净利润、当日市值、报告期、报告可用时间与实际填补情况。单因子 IC、分组收益和因子相关性只使用真实值；综合分的诊断包含所选填补规则。缺失处理、财务版本和计算版本进入结果标识，旧结果按原始值与原公式保留，不自动重算。

## 基本面因子

`roe_ttm`、`roa_ttm`、`gross_margin_ttm`、`asset_turnover_ttm`、`debt_to_assets`、`accruals_ttm`、`profit_growth_ttm`、`revenue_growth_ttm` 来自三张财务报表，口径为 TTM 或时点存量，详见 [financial-data.md](financial-data.md)。

- 不接收窗口参数，方向与公式见因子定义。
- 除允许缺失评分的盈利收益率、毛利率外，需要研究数据集绑定财务数据版本；其他财务因子缺少数据时不可选。
- 毛利率采用TTM营业收入与营业成本的匹配口径；银行、保险、证券、多元金融报表不适用，固定记50分。真正缺失默认记0分，网页可切换为记50分或剔除；原始值仍为空。
- 毛利率不适用状态按当时可用报表类型，或固定版本的信号日历史行业判断，不用当前行业回填。个股计算明细展示类型、收入、成本及TTM组成报告；填补值不进入单因子IC及相关性。
- 行业差异大，建议与行业中性化一起使用；中性化可选申万一级/二级/三级行业（默认一级）。

## 配置

每个因子实例拥有独立参数、方向和权重。同一因子可以配置多个不同窗口，但实例 `id` 必须唯一：

```json
{
  "factors": [
    {"name": "momentum", "id": "fast", "weight": 0.3, "window": 20},
    {"name": "momentum", "id": "slow", "weight": 0.3, "window": 60, "skip": 5},
    {"name": "value", "weight": 0.2, "missing_policy": "zero"},
    {"name": "amount_anomaly", "weight": 0.2, "window": 20, "baseline_window": 60}
  ]
}
```

启用实例的权重必须为正且总和为 1。网页按百分数输入，JSON 使用小数。同一研究最多启用 20 个实例。

## 横截面评分

1. 计算每个因子的原始值。
2. 要求严格处理的因子有效，且股票至少有一个真实因子值；盈利收益率和毛利率允许按配置保留真正缺失项，毛利率行业不适用项单独处理。
3. 按配置方向计算平均秩百分位。
4. 盈利收益率和毛利率真正缺失时，按配置填补评分或剔除，毛利率行业不适用固定记50分；开启行业中性化时先对真实值处理，再赋分。
5. 百分位乘权重得到分项贡献，贡献之和为综合分。

至少两只股票符合条件才发布评分。原始缺失值保留为空，不自动删除因子或重新分配权重。结果保存全股票池、可评分数量、各因子的真实有效/缺失/填补数量、原始值和排除原因。除盈利收益率外的因子继续采用严格缺失规则。

## 网页公式入口

从工作台侧栏的「因子构建」进入「公式库」，点「手写公式」开始编辑表达式。校验通过后，可选受管固定快照试算。点「保存公式」才会创建版本。已保存的公式和指定版本仍可用原有的 `/formulas/<id>?revision=N` 链接打开。

「中文转公式」会在你点「生成草稿」后把研究想法发给已配置的模型。核对表达式、行情依赖、窗口、预热与方向，再用「使用此草稿」把表达式放入同一个编辑器。推理未配置或状态读取暂时失败时，可以切到手写，或请管理员配置后点「重新检查配置」。在两个新建入口间切换时保留原描述、公式名称和表达式。应用草稿、校验和试算都无需保存。

「自动生成候选」首档使用服务器登记的合成样例。样例包含 4 只股票和 40 个合成交易日，两个验证折共分配 12 个名额，Worker 串行执行且限时 60 秒。样例缺失时，页面会显示原因，管理员准备数据后可刷新。提交后可以从任务中心回到同一次搜索，比较两折的共同有效日数和平均 Rank IC，并查看留出结果与排除原因。搜索结果只能说明该合成样例，真实行情不在此入口的支持范围内。

成功封存且有可比较结果时，选择符合条件的候选试算。试算使用同一行情快照，显示最近五个交易日的数值，真实 0 和缺值分别显示。显式命名并保存后，公式库才新增一个版本，保留「合成样例」及原搜索、试算和预算来源。

## 本地手动公式

在仓库根目录执行 `uv sync --locked` 后，可以从 JSON 登记固定股票池的价格收益率。公式只接受下面两个字段，`window` 为 2–252 的整数。计算使用复权收盘价 `P[t] / P[t-window] - 1`，沿用动量的交易日日历、缺失剔除及排序。回测使用信号日后下一交易日的开盘价。

```json
{"operator": "price_return", "window": 2}
```

```sh
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs register ./formula.json
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs run --data-root ./storage/data --config ./manual-research.json --formula-id FORMULA_ID
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs replay --data-root ./storage/data --evaluation-id EVALUATION_ID --output ./replayed-v1
```

把前一个命令输出的 ID 填入下一步。配置示例中的日期和股票须与所选行情一致，并为信号日留出窗口和下一交易日。

```json
{
  "data": {
    "root": "./storage/data/research/downloads/three-stock-batch",
    "start": "2025-01-02",
    "end": "2025-01-10",
    "codes": ["600000.SH", "000001.SZ", "600519.SH"]
  },
  "backtest": {"start": "2025-01-08", "end": "2025-01-10", "topk": 1},
  "evaluation": {"horizons": [1], "groups": 3, "min_cross_section": 3}
}
```

`data.root` 相对配置文件解析，可以指向已发布批次或其具体行情叶。命令把公式设为唯一因子，权重为 1。数据使用受管固定池、随行情叶保存的基准和交易日历。适用范围为本地离线研究，含回测和上述区间的因子评估。

内容相同的公式返回同一个完整 SHA-256 标识；调整窗口后登记新版本。原评估在来源中保存规范公式、运算版本、行情叶相对路径、清单及三个文件的摘要、股票池与运行参数。重放从指定评估恢复原设置，校验原公式记录、计算代码、依赖锁、Python 版本及冻结文件，然后在新目录实际重算评分、回测与评估。保留原运行目录、所选行情叶以及生成结果时的仓库版本和锁文件，便于以后重放。失败退出码为 1，原运行目录的 `formula_failures` 下有失败阶段和错误码。

### 本地滚动验证

先登记两个不同窗口的公式，然后依次固定计划、运行和重放。把命令中的 `ROLLING_ID` 替换为固定计划输出的 ID。

```sh
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs rolling-plan --data-root ./storage/data --plan ./rolling.json
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs rolling-run --data-root ./storage/data --rolling-id ROLLING_ID
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs rolling-trials --rolling-id ROLLING_ID
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs rolling-replay --data-root ./storage/data --rolling-id ROLLING_ID --output ./replayed-rolling
```

`rolling.json` 包含以下字段。

- `research` 使用上节的研究配置。回测起止日期覆盖两折测试的实际入场日，交易参数由两折共用。评估固定为一日持有、三组及每天至少三股，省略 `evaluation` 即采用该设置。
- `formula_ids` 是两个已登记的完整公式 ID。
- `trial_budget` 是验证名额上限，省略时为 4。每个公式版本在每一折占一个名额，未入选、无分数或失败也计入。`rolling-plan` 按折序和公式 ID 升序冻结四个名额。预算不足时命令退出，并在 `formula_failures` 回执中记录所需和可用数量。
- `folds` 是两个对象，每个对象含 `train`、`validation`、`test` 三个字段。每个字段写成 `["起始信号日", "结束信号日"]`，两端均纳入。使用冻结交易日历的日期，分别保持两折对应区段等长，并按时间排列两折互不重叠的测试段。
- `report_cutoff` 是带时区偏移的 ISO 8601 时间，供测试标签判断是否可得，例如 `"2025-03-07T18:00:00+08:00"`。
- `evidence` 指向数据根目录下的可得时刻 JSON。该文件包含 `schema_version: 1`、行情清单的 `data_version` 和 `market_sha256`（`market.parquet` 的 SHA-256）、`certification`（`synthetic` 或 `unverified`）及 `rows`。每行记录 `date`、`instrument`（如 `SH600000`）、`open_available_at` 和 `adjustment_available_at`。后两个字段使用带时区偏移的时刻，未知时填 `null`。该证据仅表示计划采用的可得时间，结果保留未认证状态。

信号日 T 对应 T+1 复权开盘入场、T+2 复权开盘退出。标签在退出日北京时间 15:00 和两端行情、复权证据均已可得时成熟。训练和验证以后一段之前一交易日 18:00 截止，依次排除退出落入后段、退出落在紧邻后段的交易日，以及截止时尚不可得的标签。决策记录中，迟到和缺证据统一记为截至决策未证实。已有回测链对成交所需行情执行原有校验。

训练段记录覆盖和缺失。验证段在两候选都能评分的共同股日上比较 Rank IC，两候选都有效的每日至少有三只股票，且至少有两日。以每日 Rank IC 均值选赢家，同分按公式 ID 升序。两折的候选状态和逐股筛选证据都封存后，才逐折测试入选公式。样本不足的折记录原因。

`rolling-trials` 在计划空闲时可查看四个名额和当前状态，包括已评分待共同选优、入选、未入选、样本不足、失败、执行中断和未执行。用原 ID 重新运行时，已落盘的分数及失败记录继续保留，只计算尚未开始的名额。若某折有失败或中断的候选，该折没有完整共同样本，跳过赢家测试。

结果在 `runs/experiments/ROLLING_ID/`，包含 `plan.json`、候选检查点、`trials.json`、`selection.json` 和 `result.json`，测试工件引用指向评分、回测及使用报告截止时点的评估。保留原行情叶、证据文件、公式仓库、计划和运行环境。重放沿用已封存的失败和中断记录，在临时目录复算其余候选及赢家测试，核对候选、选优和结果摘要后发布完整工件。已有旧版结果可按原入口读取，重放仍使用其冻结的代码和依赖。

### 固定预算模板搜索

下面的命令生成四只合成股票、40 个交易日、两折验证及可得时刻证据。它固定计划、运行搜索，再到新目录复算并核对结果。请使用一个尚未创建的目录。

```sh
uv run --locked python scripts/replay_template_search.py ./template-search-example
```

在自己的合成行情上，使用 `template-plan` 代替 `rolling-plan`。沿用滚动验证的其余字段，把 `formula_ids` 换成有序的 `templates` 数组，例如 `[{"template":"momentum","window":2},{"template":"low_volatility","window":3}]`，并显式提供 `trial_budget`。可用模板为 `momentum`（收盘价相对滞后收盘价的收益）、`mean_reversion`（滚动收盘均价相对当前收盘价的偏离）和 `low_volatility`（日收益滚动样本波动率的负值），每个模板支持 2 和 3 两个窗口。行情清单和可得时刻证据均须声明为合成数据。计划假设合成收盘和停牌状态在每个交易日 18:00（北京时间）已经可知。标签继续使用独立的开盘和复权证据。

```sh
uv run --locked python -m finance_quant.manual_formula --runs-dir ./runs template-plan --data-root ./storage/data --plan ./storage/data/plan.json
```

首个出现的公式版本按请求顺序登记，每折各占一个名额。重复项及目录外的模板或窗口保留逐项拒绝理由。预算不足时退出，回执包含所需名额和枚举记录。预算充足时，同一计划 ID 可接续未开始的名额，无须重新枚举。使用 `rolling-trials` 查看各折名额、入选与未入选、失败、中断及未执行的原因。

每天按池内有效表达式值计算百分位。训练和验证行须具有成熟标签及所有候选的分数才进入共同样本，缺失的股日保留排除原因。选优沿用滚动验证的每日 Rank IC 均值、最少样本和同分规则。各折的选优记录全部封存后，`rolling-run` 才调用 A 股撮合测试每折赢家。`rolling-replay` 用相同计划重算，核对候选检查点、选择及赢家结果。

示例中的 `data/` 包含冻结行情叶、原始计划请求和证据。候选检查点及其摘要位于 `runs/experiments/ROLLING_ID/`。示例外层的 `timings.json` 按候选、赢家和共享工作记录各阶段的独占墙钟时间，以纳秒为单位。计时使用新的运行目录，涵盖数据准备、含滚动窗口的表达式计算、截面评分、选优、原生撮合和文件写入。结果摘要只绑定可复算的数值和记录。

### 单进程与多进程基准

在自有测试机上使用上述合成样例。第一条命令会生成一份新的串行参考，第二条复用这份冻结输入运行三轮 1、2、4 进程对照，并另行验证异常后接续。两个输出目录都需为新目录。可通过 `--workers 1 2` 只测机器支持的档位。

```sh
uv run --locked python scripts/replay_template_search.py ./template-search-example
uv run --locked python scripts/benchmark_template_processes.py ./template-search-example/data ./template-processes --reference ./template-search-example/runs --repeats 3 --check-recovery
```

每轮轮换档位顺序，各次测量从新 Python 进程和新工作目录开始。进程按完整候选计算各日截面，或按完整回测执行各日撮合。协调进程按冻结的名额记录结果，并等全部选择封存后才分派赢家回测。每轮核对候选检查点、共同样本与选优摘要，以及赢家评分、成交、持仓、净值和评估摘要。

`summary.json` 给出每档中位耗时、候选吞吐和采样峰值。各次 `measurement.json` 保留窗口内墙钟时间、包含 Python 启动的端到端时间，以及数据准备、滚动因子、截面评分、撮合和落盘的分段记录。各进程的分段耗时可以重叠，合计用于解释工作量。内存峰值按进程树的工作集求和，临时磁盘按各回测工作目录和临时目录中的文件大小采样。异常复验保留原名额和已经写入的检查点，接续未执行的名额。

若测量过程中断，可对该轮的 `runs` 目录用原计划 ID 执行 `rolling-trials` 查看记录，再用 `rolling-run` 接续。采集新一轮性能数据时使用新目录。

### 离线 Transformer 对照

这个本地实验复用固定的四股、40 日合成样例与串行撮合。两组共享 12 个白名单版本，每折各有六次提议和 30 秒搜索时段。固定模板组使用预定顺序，覆盖三个模板、两个窗口和两个方向。Transformer 组逐步以合法 token 掩码生成模板、窗口和方向。独立 CPU 模型进程按训练段已成熟标签的 Rank IC 更新，重复或拒绝占用一次提议。

验证阶段在各组完成计算的候选之间按共同样本选优。两组两折的候选账本、选优和模型权重封存后，才用相同的持仓、撮合和费用设置评估留出。固定模板组和模型组分别记录实际完成量、重复、拒绝、失败与预算截止。原六个模板的已归档结果可单独核对。

本实验沿用滚动验证的逐折时间边界。后一折的窗口可以预热于该折截止前已发布的历史行情，包括前一折信号区间内的历史条目。模型奖励使用本折训练段已经成熟的标签，留出诊断和撮合结果都在最终封存后生成。

在试验固定提交上，用同一版 Python 3.12.11 和 LF 文件检出。先准备独立 PyTorch CPU 环境，下载完成后即可离线运行。将 `EVIDENCE` 换为解包后的证据目录，`MODEL_PYTHON` 指向独立环境的 Python。在 Windows 下该解释器默认位于 `scripts/transformer_cpu/.venv/Scripts/python.exe`，Linux 下位于 `scripts/transformer_cpu/.venv/bin/python`。

```sh
uv sync --project scripts/transformer_cpu --locked
uv run --locked --offline python scripts/compare_transformer_search.py EVIDENCE/data EVIDENCE/reference ./transformer-search --model-python MODEL_PYTHON
uv run --locked --offline python scripts/compare_transformer_search.py EVIDENCE/data EVIDENCE/reference ./transformer-replay --model-python MODEL_PYTHON --replay-reference ./transformer-search/report.json
```

输出包括冻结输入和规则的 `recipe.json`、逐次提议记录、共同样本行、封存权重和 `sealed.json`、测试结果 `report.json`，以及独立的分段墙钟和峰值内存记录 `timings.json`。使用新目录重跑时，复算断言核对账本、选优、模型权重和扣费后留出结果。不同机器的时间和资源采样独立测量。

合法 token 约束和按分数加权的策略梯度参考了 [AlphaGPT](https://github.com/imbue-bit/AlphaGPT/tree/d851f2221dcaf4d53a707344f68ae6801e3e5af5)。

## 时间边界

- 因子只读取信号日及此前数据。
- 收盘后可用的 T 日信号最早用于下一交易日开盘。
- 未来收益只用于因子评估，不进入评分。
- 输入日历缺失或重复时拒绝计算，不把后续行移动到错误日期。
- 估值字段保存观察日期和可用时间；显式晚于信号时点的值拒绝使用。
- 供应商 PE、PB 和市值的完整历史修订时刻无法证明时，结果不会标记为严格 PIT 认证。

数据版本、股票池、因子实例、参数、权重和因子代码共同决定评分结果标识。修改资金、交易费率或回测区间可以复用评分；修改股票池或因子配置会生成新评分。

## 扩展因子

新增因子需要同时提供：

- 因子库定义和参数约束。
- 纯历史输入的计算器。
- 缺失和异常值规则。
- 最小预热跨度。
- 时间边界与未来数据扰动测试。
- 网页显示名称、公式和字段说明。

网页不提供任意 Python 代码执行入口。
