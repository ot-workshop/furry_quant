"""Strict plans and validation-only selection for retrospective split experiments."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from finance_quant.data.snapshot_sources import UNKNOWN_SOURCE
from finance_quant.research.allocation import allocation_config
from finance_quant.research.comparison import ComparisonSettings, comparison_markdown
from finance_quant.research.neutralization import NeutralizationConfig, parse_neutralization
from finance_quant.research.registry import FactorConfig, FactorSpec

PERIODS = ("development", "validation", "test")
SELECTION_METRIC = "validation_excess_return"
VALUATION_SOURCE_LIMITATION = "BaoStock 回退仅覆盖行情与复权；估值仍来自 Tushare，未独立核验估值披露时点。"


def split_source_limitations(limitations: list[str], source: dict) -> list[str]:
    if not source.get("is_synthetic") and source.get("source") != UNKNOWN_SOURCE:
        return limitations
    return ["估值披露时点未独立核验。" if text == VALUATION_SOURCE_LIMITATION else text for text in limitations]


def _object(value, fields: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"{label}须且仅须包含字段：{'、'.join(sorted(fields))}")
    return value


def _name(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise ValueError(f"{label}须为1至80个字符")
    if any(ord(char) < 32 for char in value) or "|" in value:
        raise ValueError(f"{label}包含不支持的字符")
    return value.strip()


def _date(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("实验日期须为YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError("实验日期无效") from None


@dataclass(frozen=True)
class Period:
    name: str
    start: str
    end: str


@dataclass(frozen=True)
class Candidate:
    id: str
    name: str
    factors: FactorConfig
    neutralization: NeutralizationConfig | None = None
    allocation: dict | None = None

    def period_allocation(self, period):
        """Only the test account applies the split cutoff. Earlier accounts end before it."""
        if not self.allocation:
            return None
        return {k: v for k, v in self.allocation.items() if k != "holdout_start" or v <= period.end}

    def as_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "factors": self.factors.as_list(),
            **({"allocation": self.allocation} if self.allocation else {}),
            **({"neutralization": self.neutralization.as_dict()} if self.neutralization is not None else {}),
        }


@dataclass(frozen=True)
class ExperimentPlan:
    name: str
    periods: tuple[Period, ...]
    candidates: tuple[Candidate, ...]
    comparison: ComparisonSettings | None = None

    @classmethod
    def from_dict(cls, document: dict, *, bound_factors: dict[str, FactorConfig] | None = None) -> ExperimentPlan:
        has_comparison = "comparison" in document
        _object(
            document,
            {"name", "periods", "candidates", "selection_metric"} | ({"comparison"} if has_comparison else set()),
            "Experiment plan",
        )
        comparison = (
            ComparisonSettings(**_object(document["comparison"], {"baseline_id", "sample_mode"}, "收益来源对照"))
            if has_comparison
            else None
        )
        name = _name(document["name"], "Plan name")
        if document["selection_metric"] != ("none" if comparison else SELECTION_METRIC):
            raise ValueError(f"选择指标只能为{SELECTION_METRIC}")
        period_names = ("analysis",) if comparison else PERIODS
        periods_obj = _object(document["periods"], set(period_names), "Periods")
        periods = []
        for key in period_names:
            obj = _object(periods_obj[key], {"start", "end"}, key)
            period = Period(key, _date(obj["start"]), _date(obj["end"]))
            if period.start > period.end or (periods and period.start <= periods[-1].end):
                raise ValueError("开发、验证、测试区间须按时间先后排列且互不重叠")
            periods.append(period)
        candidate_list = document["candidates"]
        if not isinstance(candidate_list, list) or not 2 <= len(candidate_list) <= 8:
            raise ValueError("候选方案须为2至8个")
        candidates = []
        for item in candidate_list:
            _object(
                item,
                {"id", "name", "factors"}
                | ({"allocation"} if isinstance(item, dict) and "allocation" in item else set())
                | ({"neutralization"} if comparison and isinstance(item, dict) and "neutralization" in item else set()),
                "Candidate",
            )
            identifier = item["id"]
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", identifier):
                raise ValueError("候选方案编号只能使用小写字母、数字、连字符或下划线，并以字母开头")
            if not isinstance(item["factors"], list):
                raise ValueError("候选方案的因子须为列表")
            if bound_factors is not None and identifier in bound_factors:
                factors = bound_factors[identifier]
            else:
                specs = []
                for spec in item["factors"]:
                    if (
                        not isinstance(spec, dict)
                        or not {"name", "weight"}.issubset(spec)
                        or set(spec) - {"name", "weight", "window", "skip", "baseline_window", "id", "missing_policy"}
                    ):
                        raise ValueError("因子字段仅支持名称、权重与可选窗口参数")
                    specs.append(FactorSpec(**spec))
                factors = FactorConfig(tuple(specs))
            policy = None
            if "allocation" in item:
                policy = allocation_config(item["allocation"], factors.weights, periods[0].start, periods[-1].end)
                if not comparison:
                    if "holdout_start" in policy and policy["holdout_start"] != periods[-1].start:
                        raise ValueError("分段比较的留出起点必须与测试段起点一致")
                    policy["holdout_start"] = periods[-1].start
            candidates.append(
                Candidate(
                    identifier,
                    _name(item["name"], "Candidate name"),
                    factors,
                    parse_neutralization(item["neutralization"]) if "neutralization" in item else None,
                    policy,
                )
            )
        if len({item.id for item in candidates}) != len(candidates):
            raise ValueError("候选方案编号不能重复")
        if len(
            {
                (
                    item.factors.scheme,
                    json.dumps(item.allocation, sort_keys=True),
                    json.dumps(item.neutralization.as_dict(), sort_keys=True) if item.neutralization else None,
                )
                for item in candidates
            }
        ) != len(candidates):
            raise ValueError("候选方案的因子配置不能完全相同")
        if bound_factors and not bound_factors.keys() <= {item.id for item in candidates}:
            raise ValueError("已绑定公式与候选方案不一致")
        if comparison and comparison.baseline_id not in {item.id for item in candidates}:
            raise ValueError("基准方案不存在")
        return cls(name, tuple(periods), tuple(sorted(candidates, key=lambda item: item.id)), comparison)

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "selection_metric": "none" if self.comparison else SELECTION_METRIC,
            "periods": {p.name: {"start": p.start, "end": p.end} for p in self.periods},
            "candidates": [c.as_dict() for c in self.candidates],
            **({"comparison": self.comparison.as_dict()} if self.comparison else {}),
        }


def load_experiment_plan(path: Path) -> ExperimentPlan:
    def unique(pairs):
        document = {}
        for key, value in pairs:
            if key in document:
                raise ValueError("实验计划包含重复字段")
            document[key] = value
        return document

    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("无法读取实验计划 JSON") from None
    return ExperimentPlan.from_dict(document)


def select_candidate(rows: list[dict], candidate_ids: list[str]) -> dict:
    """No test or development rows enter selection, including missing-data checks."""
    if len(candidate_ids) < 2 or len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("选择至少需要两个不同的候选方案")
    validation = [row for row in rows if row["period"] == "validation"]
    if len(validation) != len(candidate_ids) or sorted(row["candidate_id"] for row in validation) != sorted(
        candidate_ids
    ):
        raise ValueError("每个候选方案须恰好有一个验证区间结果")
    ranking = []
    for row in validation:
        # Derive from actual net cumulative returns; do not trust a precomputed score.
        total, benchmark = row["metrics"]["total_return"], row["metrics"]["benchmark_return"]
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (total, benchmark)
        ):
            raise ValueError("验证区间收益须为有限数值")
        score = total - benchmark
        if not math.isfinite(score):
            raise ValueError("验证区间得分须为有限数值")
        ranking.append({"candidate_id": row["candidate_id"], "score": score})
    ranking.sort(key=lambda item: (-item["score"], item["candidate_id"]))
    return {
        "candidate_id": ranking[0]["candidate_id"],
        "score": ranking[0]["score"],
        "metric": SELECTION_METRIC,
        "ranking": ranking,
        "tie_break": "candidate_id_ascending",
    }


def _coverage_range(low: int, high: int) -> str:
    return "0 只" if low == high == 0 else f"{low}–{high} 只"


def experiment_markdown(result: dict) -> str:
    if result["metadata"].get("validation_kind") == "return_comparison":
        return comparison_markdown(result)
    """A portable record; separate accounts and prior data exposure stay explicit."""
    names = {c["id"]: c["name"] for c in result["plan"]["candidates"]}
    periods = {"development": "开发", "validation": "验证", "test": "测试"}
    source_label = result["metadata"].get("source_label") if result["shared_parameters"].get("universe") else None
    lines = [
        f"# {result['metadata']['name']}",
        "",
        f"实验：`{result['metadata']['id']}`",
        f"数据：`{result['metadata']['data_version']}`",
        *([f"行情来源：{source_label}"] if source_label else []),
        "",
        "## 区间与选择规则",
        "",
    ]
    for key, period in result["plan"]["periods"].items():
        lines.append(f"- {periods[key]}：{period['start']} 至 {period['end']}")
    screened = result["metadata"].get("factor_selection")
    if screened:
        lines += [
            "",
            "## 因子组合筛选来源",
            "",
            f"来源评估：`{screened['evaluation_id']}`；摘要：`{screened['source_sha256']}`。",
            f"算法：`{screened['algorithm']}`；推荐截止日：{screened['parameters']['cutoff']}。",
            "比较区间全部晚于推荐截止日；推荐组合等权，实际组合 IC 在各段重新计算。",
            "```json",
            json.dumps(screened, ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    selection = result["selection"]
    lines += [
        "",
        "规则：按验证区间累计净收益减基准累计收益从高到低选择；同分按候选 ID 升序。",
        f"锁定方案：{names[selection['candidate_id']]}（{selection['candidate_id']}）；锁定时间 {selection['locked_at']}。",
        "开发区间仅供观察；测试区间只运行锁定方案。每段重置资金与持仓，不能拼接净值。",
        "",
        "## 共用配置",
        "",
        "```json",
        json.dumps(result["shared_parameters"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 候选因子",
        "",
    ]
    for candidate in result["plan"]["candidates"]:
        if candidate.get("allocation"):
            lines.append(f"- {candidate['name']} 动态权重 `{json.dumps(candidate['allocation'], ensure_ascii=False)}`")
        lines.append(
            f"- {candidate['name']}（{candidate['id']}）：`{json.dumps(candidate['factors'], ensure_ascii=False)}`"
        )
    lines += [
        "",
        "## 各段结果",
        "",
        "| 方案 | 区间 | 交易日 | 净收益 | 基准收益 | 收益差 | 最大回撤 | 费用 | "
        "逐日股票池范围 | 逐日有效评分范围 | 有评分的决策日 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in result["rows"]:
        m = row["metrics"]
        coverage = row.get("coverage")
        pool = f"{len(result['shared_parameters']['codes'])} 只"
        scores = days = "未记录"
        if coverage is not None:
            pool = _coverage_range(coverage["min_pool"], coverage["max_pool"])
            scores = _coverage_range(coverage["min_scored"], coverage["max_scored"])
            days = f"{coverage['scored_days']}/{coverage['signal_days']}"
        lines.append(
            f"| {names[row['candidate_id']]} | {periods[row['period']]} | {row['trading_days']} | "
            f"{m['total_return']:.2%} | {m['benchmark_return']:.2%} | {m['excess_return']:.2%} | "
            f"{m['max_drawdown']:.2%} | {m['total_cost_amount']:.2f} | {pool} | {scores} | {days} |"
        )
    lines += ["", "## 可追溯结果", ""]
    for row in result["rows"]:
        lines.append(
            f"- {names[row['candidate_id']]} / {periods[row['period']]}：回测 `{row['backtest_run_id']}`；"
            f"因子 `{row['factor_run_id']}`；诊断 `{row['evaluation_run_id']}`。"
        )
    lines += ["", "## 已知限制", "", *[f"- {item}" for item in result["limitations"]], ""]
    return "\n".join(lines)
