# 本地月度因子权重试验

用同一份冻结的 12 股合成固定池、价格基准和账户设置运行等权、静态及月度动态三组。20 日动量按高值优先，10 日波动按低值优先。三组使用同一截面资格、百分位排名和 Qlib TopK 换出规则。每组只开一次账户，第二个月承接前月末的持仓和现金。合成行情刻意设置了不同的相关性区段，结果只用于核对计算与执行。

## 网页冻结样例

在实例的应用环境下运行以下命令，把内置样例登记到该实例的数据根目录。

```sh
python -m finance_quant.application.monthly_weights_sample
```

在「新建研究」选择「月度动态权重（合成试验）」。样例固定使用 2025-02-05 至 2025-03-31 的 39 个交易日和 12 只合成股票。任务中心可打开回测结果，查看实际月度权重、共同有效训练日、决策与封存时间、换月截面、费用和换手。JSON 下载另含完整封存计划、逐日实际信号和每月账户结转记录。

## 权重与时点

- 每月首个开市日 `E` 开盘应用新权重。信号日 `B` 是 `E` 的前一开市日。该月决策截止为 `B` 的前一开市日上海时间 18:00。126 个开市日窗口以该截止日为最后一格。
- 两个测试月整体留出，从首个测试信号日 `B₁` 开始。两个权重共用首月实际封存时刻作为训练证据上限，恰好在上海时间 18:00 可用的证据纳入，之后到达的证据两月均排除。两次训练均限制退出在留出开始前。每个月还独立执行自身的退出隔离，退出落在当月 `B` 的前一开市日或之后均排除。第二个月窗口仍向前滚动，留出区间保留日期格，训练样本由此减少。
- 历史和测试信号都要求完整的因子值、已知的信号日交易状态，以及当日 18:00 已可用的收盘与复权证据。动量核对 `T` 和 `T−20`，波动核对 `T−10` 至 `T`。一周期标签使用 `T+1` 入场、`T+2` 退出的复权开盘收益，成熟时刻取退出日 15:00 与两端开盘及复权证据中最晚的一项。刚好在有效截止的证据可用。封存训练回执对当时未知和事后才到的证据统一标记为证据未可用。事后诊断仍区分缺证据、晚到、已知停牌和缺价。未知的执行日交易状态保留估值并禁止撮合。
- 每天仅在同一批至少 8 股上计算两个方向调整后的 Spearman Rank IC，平秩取平均。任何一个因子或标签的截面为常量时，该日没有共同有效 IC。对共同有效日等权平均，取两项均值的正部归一，再与静态权重 `4/7、3/7` 各取一半。动量限制在 30%–70%，波动取剩余。共同有效日少于 60 或正部合计为零时，整月使用静态权重并写明原因。ICIR 使用样本标准差，标准差不大于 `1e-12` 时为空。
- 评价标签在执行后按冻结快照末日 18:00 汇总。它们不参与测试信号资格、排序或撮合。换月 TopK 用同一信号截面分别套用上一权重和新权重，平分时按证券代码排序。其成员差异独立于因原持仓、换出约束和交易状态产生的真实模拟委托与成交。

## 复算

在仓库根目录运行。示例创建一份新的本地目录，需要锁定的 Python 依赖。固定快照、可用时间和配置都由合成夹具生成。

```sh
uv sync --locked --extra dev
uv run --locked python -m tests.support.monthly_weights_fixture ./monthly-demo
uv run --locked python -m finance_quant.monthly_weights \
  --data-root ./monthly-demo/data --runs-dir ./monthly-demo/runs \
  plan --config ./monthly-demo/monthly-weights-plan.json

# 将 <PLAN_ID> 替换为上一步返回的完整 plan_id。
uv run --locked python -m finance_quant.monthly_weights \
  --data-root ./monthly-demo/data --runs-dir ./monthly-demo/runs run <PLAN_ID>
uv run --locked python -m finance_quant.monthly_weights \
  --data-root ./monthly-demo/data --runs-dir ./monthly-demo/runs \
  replay <PLAN_ID> --output ./monthly-demo/replay

uv run --locked pytest -q tests/test_monthly_weights.py
```

可在新目录用 `--scenario holdout-perturbation`、`--scenario mature-perturbation` 和 `--scenario fallback` 重新生成对照。留出扰动应保持两月权重和训练样本，已成熟标签的扰动应改变至少一个月的权重。全回退时，动态组与静态组的逐日信号、净值、持仓、成交和费用均相等。

计划写入 `<runs-dir>/.monthly-weights/<PLAN_ID>/plan.json`，保存市场物理摘要、可用时间原件摘要、代码与依赖锁、各月时点、逐股训练样本、每日共同样本与 IC、权重、测试信号摘要及换月 TopK。`result.json` 保存实际输入 Qlib 的逐日权重与得分、委托、成交、持仓、现金及净值。月度指标使用首日之前的账户锚点，因此首日的成交和费用计入当月。月度回撤按本月锚点重算峰值，超额为净策略收益减基准收益，换手为该月交易日的 Qlib 平均换手。

回放验证冻结输入、原始结果摘要和重新运行的完整结果，然后写入新目录。篡改后的计划、行情、可用时间或结果会停止回放，并在原运行根目录的 `.monthly-weights/failures/` 留下失败回执。
