# 日线与基本面 AlphaGPT 工作台

入口是 `/factor-research`。训练、候选和组合共用任务数据库。上游模型固定到 `imbue-bit/AlphaGPT@d851f2221dcaf4d53a707344f68ae6801e3e5af5`。原有公式研究和模型任务保留原路径，工作台也可进入历史任务。

默认训练使用 GPU、每批 1,024 条公式、400 次 REINFORCE 与 LoRD 更新。日线与基本面上下文和价量公式统一使用冻结行情及财务版本。新建训练使用含数字常数的词表，旧检查点续训沿用原词表。候选在整个训练段按扣费后账户选优并经 Qlib 复核，之后冻结名单。验证段只测试冻结的公式，失败保留原位。快速训练撮合只用于已有校准范围，其他成交规则调用原生回测。调权比较固定、按月和按周方案，标签必须在各次决策截止前兑现。

新建训练默认从每条有效公式的训练奖励扣除 `0.10 × 日均成交换手率`，可在奖励设置中修改 `reward.turnover_penalty`，填 `0` 关闭。续训沿用检查点的系数，旧计划缺少该字段时按 `0` 读取。

有历史实验账本时可直接导入。先将对应行情与财务快照放进受管的 data 目录，再执行以下命令。附带 `--data` 会计算入池公式缺失的 Rank IC 诊断。

```powershell
$env:PYTHONPATH = "src"
python scripts/import_conditioned_alpha.py --training <experiment-root> --portfolios <portfolio-root> --runs <storage-runs-root> --data <storage-data-root>
```

检查点、候选 SQLite 和已完成组合账本位于 `<storage-runs-root>/alpha-lab`。实验历史文件保存在各自的源目录，可在其他本地工作台实例再次导入。CPU 和 CUDA 执行解释器使用项目既有的 `FINANCE_QUANT_ALPHA_MODEL_PYTHON` 与 `FINANCE_QUANT_ALPHA_CUDA_PYTHON`。

已有候选归档可直接重选。重选结果保存到独立归档，其中的 `selection-freeze.json` 记录训练段口径、公式顺序和 Qlib 复核结果。使用与本地 API 相同的环境文件来发布验证回测。

```powershell
$env:PYTHONPATH = "src"
python scripts/reselect_conditioned_alpha.py <source-model-id> --id <new-archive-id> --env-file <local-env-file>
```

## 大模型分析

在候选页点开公式即可查看「回测可行性」。服务在冻结的验证区间核验数据覆盖、截面信号和窗口扰动，并从归档的单因子 Qlib 委托和成交记录评估成交。缺少证据的分项显示「待核验」。点击「分析这条因子」后，模型收到公式、指标、评分细则和核验报告，用于解释扣分与后续验证步骤。

公式详情的「补跑单因子 Qlib 回测」复用原模型的验证日期、冻结股票池与扣费规则。已入池公式支持勾选批量补跑。任务完成后，公式详情会刷新回测图、委托、成交和可行性评分。

把 `FORMULA_DRAFT_URL`、`FORMULA_DRAFT_MODEL`、`FORMULA_DRAFT_API_KEY` 放进 API 启动时通过 `--env-file` 加载的本地文件，重启 API 生效。这个配置也供「文字转因子」使用。配置示例用 `.env.development.example`，真实 Key 放在忽略提交的本地环境文件里。模型请求只在点击分析时发送。
