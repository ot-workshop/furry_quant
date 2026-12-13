# 模块复用表

从用户动作找到入口，再跟踪到计算和存储。新增功能优先扩展下表中的入口。带反引号的 Python 链接同时供 [检查脚本](../scripts/check_module_registry.py)读取。它在 `src/finance_quant` 内检查这些顶层定义是否唯一且仍位于指定文件，并核对本页的仓库文件链接。

## 数据、公式与账户

| 需求 | 复用入口 | 边界 |
| --- | --- | --- |
| 行情读取和冻结 | [`MarketRepository`](../src/finance_quant/persistence/market.py)、[`freeze_market_snapshot`](../src/finance_quant/data/market.py)、[`load_frozen_snapshot`](../src/finance_quant/data/market.py) | 固定证券代码、交易日历、基准与快照身份。重试或续训不得自动换成最新数据。 |
| 工作台快照 | [`available_formula_fields`](../src/finance_quant/alpha_lab/data.py)、[`project_bound_snapshot`](../src/finance_quant/application/task_context.py)、[`snapshot_result_store`](../src/finance_quant/alpha_lab/data.py)、[`register_snapshot_dataset`](../src/finance_quant/application/task_context.py) | 搜索与训练共用字段检查。先验证父快照和投影，再把执行使用的股票池登记到结果仓储。 |
| 请求与数据绑定 | [`project_snapshot`](../src/finance_quant/application/research_requests.py)、[`pin_financials`](../src/finance_quant/application/research_requests.py)、[`validate_research_data`](../src/finance_quant/application/research_requests.py)、[`FinancialBinding`](../src/finance_quant/data/financials.py) | 使用既有绑定与校验，变更股票池或日期时重新核对覆盖范围。 |
| 基本面 | [`fundamentals_for`](../src/finance_quant/research/fundamentals.py)、[`attach_fundamentals`](../src/finance_quant/research/fundamentals.py) | 以当时可见时间对齐。不能用期末日回填尚未公开的财报。 |
| 配置和版本 | [`BacktestConfig`](../src/finance_quant/configuration.py)、[`FactorConfig`](../src/finance_quant/research/registry.py)、[`ExpressionVersion`](../src/finance_quant/research/manual_formula.py) | 存储完整配置与公式身份。训练、验证和组合的口径差异须显式披露。 |
| 公式和截面 | [`parse_expression`](../src/finance_quant/research/factor_expression.py)、[`evaluate_expression`](../src/finance_quant/research/factor_expression.py)、[`calculate_factor_values`](../src/finance_quant/research/market_factors.py)、[`rank_section`](../src/finance_quant/research/factor_sections.py) | 复用语法、常数、预热、无效值和排名规则。新算子需验证种子、采样词表、快速计算和正式账户各自的支持范围。 |
| 训练和正式公式求值 | [`pointwise`](../src/finance_quant/research/factor_expression.py)、[`rolling_values`](../src/finance_quant/research/expression_windows.py) | 批量求值复用正式字段处理和逐窗归约，区间缓存只负责切片和预热。变更后核对原始数值、并列名次和实际交易。 |
| 扣费净值绩效 | [`daily_nav`](../src/finance_quant/research/performance.py)、[`apply_reporting_rate`](../src/finance_quant/research/performance.py) | 共用每日净值口径。无成交或无波动的账户仍可查账，不能作为有效奖励。非默认利率随账户保存，变更基准后仍按该利率计算。 |
| 标签与指标 | [`forward_open_labels`](../src/finance_quant/research/evaluation.py)、[`evaluate_factors`](../src/finance_quant/research/evaluation.py)、[`rank_ic_summary`](../src/finance_quant/research/evaluation.py)、[`calculate_performance`](../src/finance_quant/research/performance.py) | 分清预测期、标签兑现日和成交日。训练 Rank IC 与验证 Rank IC 分段记录。 |
| 扣费与调仓 | [`ExecutionCosts`](../src/finance_quant/research/execution_policy.py)、[`rebalance_dates`](../src/finance_quant/research/execution_policy.py)、[`publish_benchmark_view`](../src/finance_quant/application/benchmark_workflow.py) | 对齐成本、基准、周期和限制成交条件。基准缺失时报告失败或明确缺失。 |
| 正式回测 | [`run_configured`](../src/finance_quant/application/real_workflow.py)、[`run_signal_account`](../src/finance_quant/application/real_workflow.py)、[`run_historical_research`](../src/finance_quant/application/historical_workflow.py) | 仅两个账户模块直接调用 [`run_qlib`](../src/finance_quant/integrations/qlib_runner.py)。单公式周期研究使用 [`formula_period_backtest`](../src/finance_quant/application/rolling_validation.py)，缺少交易状态时按不可成交处理。 |
| 对照样本 | [`fixed_signal_visibility`](../src/finance_quant/application/factor_workflow.py)、[`prepare_comparison`](../src/finance_quant/application/comparison_inputs.py) | 交集按信号日计算，包含调权所需的历史窗口。固定池账户与评估共用同一份评分样本指纹，保留实际可交易池。 |
| 固定池评分与进度 | [`publish_factor_run`](../src/finance_quant/application/factor_workflow.py)、[`market_factors`](../src/finance_quant/research/market_factors.py)、[`validate_score_coverage`](../src/finance_quant/application/research_readiness.py) | 普通研究和公式组合复用正式评分，检查交易所日历上每个决策日的有效股票数。缓存命中按本次账户日期与持股数重新检查。进度回调上报公式、截面和调权期数。 |
| 动态权重证据 | [`label_receipt`](../src/finance_quant/research/weight_evidence.py)、[`weighted_rows`](../src/finance_quant/research/weight_evidence.py) | 检查标签退出日、可见时点、交易状态与信号截面排名。 |
| 调权日期与证据 | [`weight_schedule`](../src/finance_quant/research/dynamic_weights.py)、[`fit_weight_schedule`](../src/finance_quant/research/dynamic_weights.py) | 以执行日为边界，信号日前截止。严格留出再按留出前最后交易日封顶。滚动回放单独标注。 |
| 固定股票池范围 | [`is_fixed_snapshot`](../src/finance_quant/data/execution_universe.py)、[`validate_snapshot_pool`](../src/finance_quant/data/execution_universe.py) | 普通研究、公式库、方案比较和 AlphaGPT 共同核对选股范围与交易规则。各业务保留其计算要求的最少股票数。 |
| 公式入库与发现来源 | [`require_variable_expression`](../src/finance_quant/research/factor_expression.py)、[`revision_document`](../src/finance_quant/application/formula_library.py)、[`publish_revision`](../src/finance_quant/persistence/formula_library.py)、[`formula_history`](../src/finance_quant/persistence/formula_library.py) | 已有表达式复用活动版本。[`FormulaLibraryPage`](../frontend/src/pages/FormulaLibraryPage.tsx) 用 `formulaApi.edit` 返回的版本同步列表和编辑器。发现来源单独登记。训练候选由服务端读取并核对冻结身份，未入选者只能作为探索候选导入。 |
| 公式版本研究档案 | [`formula_research`](../src/finance_quant/application/formula_research.py)、[`formula_evaluations`](../src/finance_quant/persistence/results.py)、[`formula_task_links`](../src/finance_quant/persistence/tasks.py)、[`visible_account_summaries`](../src/finance_quant/persistence/results.py)、[档案页面](../frontend/src/pages/FormulaResearchPage.tsx) | 关联已有版本、评估、任务及账户。原回测来源查询只支持从单一账户反查，档案按版本查找多次使用。评估图表复用原始结果，训练证据复用候选分析。 |
| 分组收益 | [`EvaluationConfig`](../src/finance_quant/research/registry.py)、[评估引擎](../src/finance_quant/research/evaluation.py)、[共用评估表单](../frontend/src/research/sections/EvaluationSection.tsx)、[共用分组图](../frontend/src/components/charts.tsx) | 后端按信号日覆盖确定分组数。分段实验在训练段冻结。按组数单独检查分组样本，沿用原 IC、标签与同分处理。 |
| 持股数对照 | [新建研究对照](../frontend/src/research/TopKComparison.tsx)、[研究任务客户端](../frontend/src/api/research.ts)、[回测读取](../frontend/src/api/client.ts) | 单笔研究只有一个持股数。按用户选择分别提交原研究任务，每个持股数沿用同一份配置和独立幂等键，结果按评分批次和回测编号核对。 |
| 研究可用范围 | [`pool_capabilities`](../src/finance_quant/application/research_requests.py)、[`validate_allocation_scope`](../src/finance_quant/application/research_requests.py)、[`validate_expression_fields`](../src/finance_quant/application/research_requests.py) | 公式混选与提前调权分别判断。研究和方案比较共用交易、评估和参考版本检查。 |
| 策略版本管理 | [`save_strategy`](../src/finance_quant/application/strategy_workflow.py)、[`append_strategy`](../src/finance_quant/persistence/strategies.py)、[`strategy_details`](../src/finance_quant/persistence/strategies.py)、[策略库](../frontend/src/pages/StrategiesPage.tsx) | 原草稿只有当前表单，原任务与计算结果绑定。策略库独立存储可追溯版本。沿用原请求校验、活动公式核对、写入锁、幂等键及账户可见性。 |
| 策略回测与权重对照 | [`submit_strategy_run`](../src/finance_quant/application/strategy_workflow.py)、[`prepare_account`](../src/finance_quant/application/mixed_research.py)、[`bind_experiment_document`](../src/finance_quant/application/mixed_research.py)、[运行表单](../frontend/src/pages/StrategyConfiguration.tsx) | 日期与调权策略按原规则校验。单账户使用研究队列，成对账户进入原收益来源对照流程。任务详情、版本记录和指标按本次任务与回测编号绑定。 |
| 从回测恢复配置 | [`research_sources`](../src/finance_quant/application/mixed_research.py)、[表单还原](../frontend/src/research/form.ts)、[候选转研究](../frontend/src/research/trainingDraft.ts) | 按当前回测编号找原任务和实际方案分段。多条来源由用户选择。单因子验证从冻结名单带入。 |
| 公式用于历史股票池 | [公式库入口](../frontend/src/pages/FormulaLibraryPage.tsx)、[研究表单](../frontend/src/pages/ResearchNewPage.tsx)、[`submit_mixed_research`](../src/finance_quant/application/mixed_research.py)、[`read_bound_factors`](../src/finance_quant/application/mixed_research.py)、[`prepare_warehouse`](../src/finance_quant/application/task_context.py)、[`load_research_input`](../src/finance_quant/application/historical_workflow.py) | 提交时核对公式和数据版本，执行时核对公开引用和私有表达式。三个研究入口共用历史行情、预热、调入调出及正式账户。 |
| 方案的公式绑定 | [`submit_formula_experiment`](../src/finance_quant/application/mixed_research.py)、[`bound_candidates_for_task`](../src/finance_quant/application/mixed_research.py)、[`public_factors`](../src/finance_quant/application/mixed_research.py) | 复用单账户的公式版本校验、提交锁和幂等协议。执行只从入队时的私有记录还原，不信任页面传入的表达式。 |
| 研究中的动态权重 | [`allocation_config`](../src/finance_quant/research/allocation.py)、[`SectionAllocation`](../src/finance_quant/research/allocation.py)、[`account_allocation`](../src/finance_quant/research/allocation.py)、[`signal_history_start`](../src/finance_quant/data/pool_inputs.py) | 新建研究沿用普通研究任务和单一 Qlib 账户。按当日入选截面将各期权重应用于评分、贡献和排名，预热不延长回测。 |
| 因子权重约束 | [`parse_limits`](../src/finance_quant/research/dynamic_weights.py)、[`project_weights`](../src/finance_quant/research/dynamic_weights.py)、[`signal_visibility`](../src/finance_quant/research/dynamic_weights.py) | 普通研究与方案比较共享可见时点、因子级日周月周期、未到期锁定、上下限和单次变动限制。 |
| 调权与方案选择 | [`WeightRules`](../src/finance_quant/research/dynamic_weights.py)、[`estimate_month`](../src/finance_quant/research/dynamic_weights.py)、[`select_candidate`](../src/finance_quant/research/experiments.py) | 只按训练段扣费收益差冻结方案，验证段仅运行该方案。调权规则不变，按决策时已兑现收益更新。 |

## 从任务到结果

| 需求 | 复用入口 | 边界 |
| --- | --- | --- |
| 入队和执行 | [`submission_fingerprint`](../src/finance_quant/task_contracts.py)、[`TaskService`](../src/finance_quant/application/tasks.py)、[`run_task`](../src/finance_quant/application/task_worker.py)、[`run_experiment_task`](../src/finance_quant/application/experiment_tasks.py) | 新任务沿用已有提交、重试、取消和状态流。检验同键同请求、同键不同请求和跨任务跳转。 |
| 任务和结果读写 | [`PgTaskStore`](../src/finance_quant/persistence/tasks.py)、[`PgResultStore`](../src/finance_quant/persistence/results.py) | 保持任务、模型和回测结果关联。HTTP 和页面不得根据时间排序猜测目标。 |
| 工作台入队 | [`submit_alpha_lab`](../src/finance_quant/application/alpha_lab_tasks.py)、[`model_binding`](../src/finance_quant/alpha_lab/inputs.py)、[`bound_candidates`](../src/finance_quant/alpha_lab/inputs.py) | 原始请求用于防重。提交与执行共用模型、冻结摘要、公式身份和留出日期校验。 |
| 单因子结果 | [`validation_receipt`](../src/finance_quant/alpha_lab/evidence.py)、[`candidate_evidence`](../src/finance_quant/alpha_lab/evidence.py) | 补跑记录按任务和公式关联。列表、详情、可行性和大模型证据共用回测编号，不改写候选排序。 |
| 训练检查 | [`training_preflight`](../src/finance_quant/application/alpha_lab_tasks.py)、[`inspect_training`](../src/finance_quant/alpha_lab/preflight.py)、[`probe_policy`](../src/finance_quant/alpha_lab/policy.py)、[`plan_notices`](../src/finance_quant/alpha_lab/config.py) | 预检与提交共享冻结计划及实际设备探测。仅使用训练段核对字段可用率。 |
| 归档重选 | [`prepare_reselection`](../src/finance_quant/alpha_lab/reselection.py)、[`execute_reselection`](../src/finance_quant/alpha_lab/reselection.py)、[`evaluate_archive`](../src/finance_quant/alpha_lab/training.py)、[`build_scorer`](../src/finance_quant/alpha_lab/scoring.py) | 网页和脚本均复用训练选优及冻结验证，单独保存结果。 |
| 依赖保护 | [`register_archive`](../src/finance_quant/alpha_lab/resources.py)、[`backtest_references`](../src/finance_quant/persistence/backtest_lifecycle.py) | 模型、补跑登记引用及账户摘要。移出与彻底删除共用查询，兼容旧文件。 |
| 模型训练 | [`execute_training`](../src/finance_quant/alpha_lab/training.py)、[`FormulaGrammar`](../src/finance_quant/research/alpha_formula_grammar.py)、[`BatchRewards`](../src/finance_quant/research/alpha_batch_rewards.py) | [CPU/GPU 工作进程](../scripts/transformer_cpu/conditioned_worker.py)负责策略更新。种子变异复用 [`mutate_seeds`](../src/finance_quant/alpha_lab/mutations.py)。 |
| 快速打分 | [`MarketTape`](../src/finance_quant/alpha_lab/fast_account.py) | 仅供训练加速。可通过 [`ReplayTrace`](../src/finance_quant/alpha_lab/fast_account.py) 对照成交和持仓股数。对照标准因子值、排名、净值、费用和换手，显式检查快速路径已启用。特别注意浮点并列与多层滚动。 |
| 冻结和验证 | [`freeze_candidates`](../src/finance_quant/alpha_lab/selection.py)、[`validate_frozen_candidates`](../src/finance_quant/alpha_lab/selection.py)、[`native_validation_account`](../src/finance_quant/alpha_lab/scoring.py)、[`execute_candidate_validation`](../src/finance_quant/alpha_lab/validation.py) | 训练段确定公式和方向，持久化名单之后才进入验证。补跑需核对模型、公式、日期和扣费依据。 |
| 解释和组合 | [`candidate_feasibility`](../src/finance_quant/alpha_lab/feasibility.py)、[`explain_candidate`](../src/finance_quant/alpha_lab/factor_analysis.py)、[`save_frozen_candidates`](../src/finance_quant/application/formula_library.py) | 解释引用实际证据。[`trainingDraft`](../frontend/src/research/trainingDraft.ts) 只读回填冻结快照和已保存版本。组合从新建研究或方案比较提交。 |

## 前端

| 需求 | 入口 | 检查重点 |
| --- | --- | --- |
| 请求和加载 | [request 与 requestWithStatus](../frontend/src/api/http.ts)、[useApiResource](../frontend/src/hooks/useApiResource.ts) | 统一错误、取消和加载状态。业务页面禁止自行调用 fetch。API 层不依赖页面或组件。 |
| 导航和任务 | [路由生成与解析](../frontend/src/app/routes.ts)、[任务动作](../frontend/src/app/taskActions.ts)、[TaskControl](../frontend/src/components/TaskControl.tsx) | 从列表、通知、历史地址和详情返回时保留当前任务上下文。 |
| 页面和图表 | [主题](../frontend/src/app/theme.tsx)、[PageHeader、Section 和 MobileCardList](../frontend/src/components/ui.tsx)、[折叠控件](../frontend/src/components/Disclosure.tsx)、[存量账户图表](../frontend/src/components/StoredBacktestCharts.tsx)、[基础图表](../frontend/src/components/charts.tsx) | 复用已有桌面和窄屏布局、空状态及错误展示。每张图绑定对应账户。 |

## 如何验收

- 改动公式或交易口径时运行[快速与标准账户对照](../tests/test_alpha_lab_account_parity.py)和[训练回归](../tests/test_conditioned_alpha.py)。当前对照仅证明所测样例，历史复杂公式仍需单独复核。
- 改动公式版本关联时运行[档案测试](../tests/integration/test_formula_research_postgres.py)，验证同式不同版本、不同费率的独立账户及已移除账户的可见性。
- 改动股票池与已保存公式时运行[仓库公式对照](../tests/integration/test_warehouse_formulas_postgres.py)和[公式库跨页测试](../frontend/tests/test_formula_library_browser.py)。核对成分变化、停牌退出、财报可见时点、共同样本、固定与动态权重及扣费净值。
- 改动训练到公式入库的任一步时运行[跨模块集成](../tests/integration/test_alpha_lab_workflow.py)。它使用隔离 PostgreSQL、CPU 小批训练和真实 Qlib，测试数据为合成行情。
- 改动导航时运行[任务动作测试](../frontend/tests/task-actions.test.mjs)和[候选详情与回测浏览器测试](../frontend/tests/test_candidate_validation_navigation_browser.py)。具体环境见[测试指南](testing.md)。
- 直接依赖由 [import-linter 合约](../pyproject.toml)约束。四条规则均无豁免。研究评估通过 [Qlib 适配器](../src/finance_quant/integrations/qlib_metrics.py) 计算 IC。不同名称实现相同算法或间接绕路仍需评审和对照测试。
