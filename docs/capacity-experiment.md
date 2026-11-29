# 本地三档资金容量试验

试验在同一份合成 A 股固定池上运行三次原有 Qlib 回测。三个档位只改初始资金。报告保留实际成交额、原模型扣费、同一冻结价格基准下的净超额、逐标的交易日参与率和数据覆盖。

## 复跑

在仓库根目录使用锁定依赖和 Python 3.12。以下命令以 PowerShell 为例，使用一个尚不存在的本地目录。

```powershell
uv sync --locked --extra dev --python 3.12
$sample = 'capacity-sample'
uv run --locked python tests/support/capacity_fixture.py $sample
$plan = uv run --locked python -m finance_quant.capacity --data-root "$sample/data" --runs-dir "$sample/runs" plan --config "$sample/capacity-plan.json" | ConvertFrom-Json
$id = $plan.capacity_id
uv run --locked python -m finance_quant.capacity --data-root "$sample/data" --runs-dir "$sample/runs" run $id
uv run --locked python -m finance_quant.capacity --data-root "$sample/data" --runs-dir "$sample/runs" replay $id --output "$sample/replay"
```

合成样本的资金为 10 万、100 万和 1,000 万元。请求里的 `research` 沿用普通固定池配置，`data.root` 相对于 `--data-root`。初始资金只通过 `initial_cash_tiers` 提交，三档须为不同且递增的正数。首次运行使用创建计划时的代码、依赖锁和 Python 版本。不接受外部基准覆盖或外部财务、行业引用。

结果目录的 `.capacity/<id>/plan.json` 固定策略、原始行情、基准、交易日历、评分 ID 和历史评分摘要。每档完成后写 `tier-1.json`、`tier-2.json` 或 `tier-3.json`，包含档位输入摘要。失败档写异常类型及原因，后续档仍执行。部分失败或全部失败时命令返回 1，并保留汇总 `result.json`。计划、版本或快照校验失败会留下 `.capacity/failures/` 回执。已有逐档回执的输出目录可供取证，中断后如需重跑请用新的运行目录重建计划并核对原计划 ID。

容量回执全部位于 `.capacity/`，方案比较读取自己的目录。成功档引用 `backtests/<backtest_run_id>/result.json` 中的普通回测结果和文件摘要。回放要求输出目录尚不存在，重新执行并核对三档摘要。文件本身含创建时间，跨目录复算比较的是成交、订单、净值、持仓、费用、净超额及参与率等稳定数据。原始结果可继续按原 ID 读取。

## 计算口径

- 逐笔用成交股数和成交价核对实际成交金额，再取 `trades[].value` 的绝对值按同一标的和执行日求和。未成交委托留在普通回测的订单中。费用使用账户实际扣费及分项汇总，净超额为费后策略总收益减去冻结价格基准总收益。
- 固定池开盘撮合使用上一开市日的评分。逐笔所在的标的执行日须能与冻结评分的日期和可用时点对上。分母取冻结交易日历中截至该信号日的最近 20 个开市日。每个合格观察必须含原始 `amount`（单位元）、来源及带时区的可用时间，且在信号日北京时间 18:00 或此前可用。20 个观察全部合格才计算均值。
- 报告分别记缺报价、缺金额、来源或金额无效、可用时间未知、超时及无证据的零额。合成快照在 `research/capacity/` 下携带显式全天停牌证据，冻结加载会验证此前收盘价、复权因子和零成交量。验证通过的零额计入覆盖和均值。分母缺失或为零时，参与率记为 `null`，并保留覆盖及原因。执行日收盘成交额不进入该日开盘参与率。参与率用于历史压力诊断，成交和成本继续由原模型计算。
- 合成快照保留复权因子变更和缺数记录。实际持仓可按回测 ID 检查。行业暴露按估值日可用的历史行业映射汇总，市值暴露使用当时可用的市值，波动暴露使用当时可用的历史复权收益。三者都以实际持仓权重计并披露覆盖。本次只记录口径。

## 验收样本

`tests/support/capacity_fixture.py` 支持 `--scenario future-amount`、`--scenario missing-quote` 与 `--scenario historical-amount`。分别在不同目录生成，并执行上面的计划与运行命令。比较相同档位的首个执行日，执行日及以后成交额改动应保留该日分母，删去历史报价应显示覆盖缺口，改动可用历史金额应改变分母。后续执行日只使用各自信号日之前已经可用的历史。

`uv run --locked pytest -q tests/test_capacity_experiment.py` 验证三档回放、部分档位失败、缺报价与零金额、可用时间边界、以及快照被改动后拒绝回放并保留旧 ID。另可用 `--scenario confirmed-zero`、`--scenario all-zero` 和 `--scenario unproven-zero` 复跑零额边界。全零情景先建仓，持仓股票全天停牌 20 个开市日，恢复交易后卖出并记录日均成交额 0 元。
