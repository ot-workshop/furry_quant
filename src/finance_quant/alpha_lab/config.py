"""Versioned settings shared by the trainer and the workbench."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finance_quant.configuration import BacktestConfig
from finance_quant.research.allocation import allocation_config
from finance_quant.research.performance import RISK_FREE_RATE

RESELECT = "conditioned_alpha_reselect"
TRAIN = "conditioned_alpha_training"
PORTFOLIO = "conditioned_alpha_portfolio"
VALIDATION = "conditioned_alpha_validation"
UPSTREAM = "imbue-bit/AlphaGPT@d851f2221dcaf4d53a707344f68ae6801e3e5af5"
PROFILE = "imbue-daily-financial-v1"
PRICE = ("open", "high", "low", "close", "volume", "amount", "adjusted_close")
FINANCIAL = ("total_mv", "ttm_net_profit", "roe_ttm", "roa_ttm")
Goal = Literal["sharpe", "volatility", "drawdown"]
GOALS: tuple[Goal, ...] = ("sharpe", "volatility", "drawdown")
REWARDS = (*GOALS, "net", "annual", "rank_ic", "log_payoff", "turnover")
DEFAULT_TURNOVER_PENALTY = 0.10


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Layer(Settings):
    heads: int = Field(4, ge=1)
    neurons: int = Field(128, ge=1)
    loops: int = Field(3, ge=1)
    dropout: float = Field(0.1, ge=0, lt=1)


class Architecture(Settings):
    width: int = Field(64, ge=2)
    outputs: int = Field(3, ge=1)
    layers: list[Layer] = Field(default_factory=lambda: [Layer(), Layer()], min_length=1)

    @model_validator(mode="after")
    def compatible(self):
        if any(self.width % layer.heads for layer in self.layers):
            raise ValueError("模型宽度须能被每层注意力头数整除")
        return self


class Training(Settings):
    vocabulary: Literal["legacy", "constants-v1"] = "legacy"
    device: Literal["cpu", "cuda"] = "cuda"
    batch_size: int = Field(1024, ge=2)
    updates: int = Field(400, ge=1)
    microbatch: int = Field(512, ge=1)
    seed: int = Field(20261201, ge=0, lt=2**32)
    learning_rate: float = Field(0.001, gt=0)
    weight_decay: float = Field(0.01, ge=0)
    lord_rate: float = Field(0.001, gt=0)
    lord_iterations: int = Field(5, ge=1)
    temperature: float = Field(1, gt=0)
    max_tokens: int = Field(12, ge=2, le=64)
    lookback: int = Field(20, ge=2)
    context_tokens: int = Field(4, ge=1)
    anchors: int = Field(20, ge=1)
    episode_sessions: int = Field(242, ge=2)

    @model_validator(mode="after")
    def context(self):
        if self.lookback % self.context_tokens:
            raise ValueError("上下文窗口须能按 token 数整分")
        return self


class Reward(Settings):
    weights: dict[str, float] = Field(default_factory=lambda: {goal: 1.0 for goal in GOALS})
    complexity: float = Field(0.05, ge=0)
    turnover_penalty: float = Field(0.0, ge=0)
    entropy: float = Field(0.01, ge=0)
    risk_free_rate: float = Field(RISK_FREE_RATE, ge=0, lt=1)

    @model_validator(mode="after")
    def active(self):
        if (
            set(self.weights) - set(REWARDS)
            or any(v < 0 for v in self.weights.values())
            or not any(self.weights.values())
        ):
            raise ValueError("至少启用一个奖励指标，权重须为非负数")
        return self


class Selection(Settings):
    picks: dict[Goal, int] = Field(default_factory=lambda: dict.fromkeys(GOALS, 3))
    coverage: float = Field(0.8, gt=0, le=1)
    valid_days: float = Field(0.95, gt=0, le=1)
    max_correlation: float = Field(0.95, gt=0, le=1)
    minimum_invested: float = Field(0, ge=0, le=1)
    minimum_net: float | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if any(type(n) is not int or n < 0 for n in self.picks.values()) or sum(self.picks.values()) < 2:
            raise ValueError("组合至少选择两个因子，每组数量须为非负整数")
        return self


class Periods(Settings):
    train: tuple[date, date]
    validation: tuple[date, date]
    holdout: tuple[date, date]

    @model_validator(mode="after")
    def ordered(self):
        flattened = (*self.train, *self.validation, *self.holdout)
        if any(a >= b for a, b in zip(flattened, flattened[1:], strict=False)):
            raise ValueError("训练、验证、留出期须依次排列且互不重叠")
        return self


class Data(Settings):
    snapshot_id: str = Field(min_length=1)
    financial_version: str | None = None
    codes: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=lambda: [*PRICE, *FINANCIAL], min_length=2)

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.fields)) != len(self.fields) or len(set(self.codes)) != len(self.codes):
            raise ValueError("股票和字段须去重")
        return self


class Backtest(Settings):
    initial_cash: float = BacktestConfig.initial_cash
    topk: int = 5
    n_drop: int = BacktestConfig.n_drop
    risk_degree: float = BacktestConfig.risk_degree
    open_cost: float = BacktestConfig.open_cost
    close_cost: float = BacktestConfig.close_cost
    min_cost: float = BacktestConfig.min_cost
    rebalance_frequency: Literal["daily", "weekly", "monthly"] = "daily"
    cost_mode: Literal["legacy", "itemized"] = "legacy"
    commission_rate: float = BacktestConfig.commission_rate
    tax_mode: Literal["historical", "fixed"] = "historical"
    stamp_tax_rate: float = BacktestConfig.stamp_tax_rate
    transfer_fee_rate: float = BacktestConfig.transfer_fee_rate
    impact_cost: float = BacktestConfig.impact_cost
    benchmark: str | None = None

    def configured(self, start, end):
        return BacktestConfig(start=str(start), end=str(end), **self.model_dump())


class Plan(Settings):
    name: str = Field("日线＋基本面 · 三目标联合", min_length=1, max_length=100)
    data: Data
    periods: Periods
    architecture: Architecture = Field(default_factory=Architecture)
    training: Training = Field(default_factory=Training)
    reward: Reward = Field(default_factory=Reward)
    selection: Selection = Field(default_factory=Selection)
    backtest: Backtest = Field(default_factory=Backtest)
    parent: str | None = None
    seeds: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def accounting(self):
        self.backtest.configured(*self.periods.train)
        return self


class Portfolio(Settings):
    model_id: str
    candidate_ids: list[str] = Field(min_length=2)
    backtest: Backtest
    dates: tuple[date, date]
    weight_start: date | None = None
    holding_sessions: int = Field(default=1, ge=1, le=252, strict=True)
    evidence_policy: Literal["pre_holdout", "rolling"] = "pre_holdout"
    variants: list[Literal["fixed", "daily", "monthly", "weekly"]] = Field(
        default_factory=lambda: ["fixed", "monthly", "weekly"], min_length=1
    )
    limits: dict[str, dict] = Field(default_factory=dict)
    rules: dict[str, float | int] = Field(default_factory=dict)
    weights: dict[str, float] = Field(default_factory=dict)

    def allocation_policy(self, static):
        # Preserve the legacy AlphaLab default cap for existing requests.
        return allocation_config(
            {
                "rules": {"maximum_weight": None, **self.rules},
                "limits": self.limits,
                "holding_sessions": self.holding_sessions,
            },
            static,
            self.dates[0].isoformat(),
            self.dates[1].isoformat(),
        )

    @model_validator(mode="after")
    def valid(self):
        if self.dates[0] >= self.dates[1] or len(set(self.candidate_ids)) != len(self.candidate_ids):
            raise ValueError("组合日期或候选列表无效")
        if self.weight_start is not None and self.weight_start > self.dates[0]:
            raise ValueError("调权历史起点须早于或等于回测开始")
        if len(set(self.variants)) != len(self.variants):
            raise ValueError("调权方式须去重")
        if self.weights and (
            set(self.weights) != set(self.candidate_ids)
            or any(v < 0 for v in self.weights.values())
            or abs(sum(self.weights.values()) - 1) > 1e-8
        ):
            raise ValueError("初始权重须覆盖所有因子，合计为 100%")
        static = self.weights or dict.fromkeys(self.candidate_ids, 1 / len(self.candidate_ids))
        self.allocation_policy(static)
        if any("frequency" in entry for entry in self.limits.values()) and len(set(self.variants) - {"fixed"}) != 1:
            raise ValueError("逐因子周期只适用于一个动态方案，可同时勾选固定权重")
        self.backtest.configured(*self.dates)
        return self


class CandidateValidation(Settings):
    candidate_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_candidates(self):
        if len(set(self.candidate_ids)) != len(self.candidate_ids):
            raise ValueError("补跑公式须去重")
        return self


class Reselection(Settings):
    selection: Selection | None = None


def plan_notices(plan: Plan) -> list[str]:
    """Keep legacy plans reproducible while explaining independent controls."""
    notices = []
    reward, selection = plan.reward, plan.selection
    for goal, name in zip(GOALS, ("夏普", "低波动", "低回撤"), strict=True):
        quota = selection.picks.get(goal, 0)
        if quota and not reward.weights.get(goal):
            notices.append(f"{name}奖励权重为零，仍会按训练段{name}排名选取最多 {quota} 条。")
        if not quota and reward.weights.get(goal):
            notices.append(f"{name}参与训练奖励，但没有独立入选名额。")
    if reward.weights.get("turnover") and reward.turnover_penalty:
        notices.append("批内换手权重和换手率惩罚同时生效，账户仍会单独扣除交易费用。")
    if selection.picks.get("volatility") or selection.picks.get("drawdown"):
        if not selection.minimum_invested:
            notices.append("未设平均股票仓位下限，低仓位公式可能因波动或回撤较小入选。")
        if selection.minimum_net is None or selection.minimum_net < 0:
            notices.append("当前门槛允许训练段扣费净收益为负的公式入选。")
    return notices
