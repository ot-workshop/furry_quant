"""Versioned point-in-time PE and price/volume stock screens."""

from collections import Counter
from datetime import date, datetime, time
from math import isfinite
from numbers import Real
from zoneinfo import ZoneInfo

import pandas as pd

from finance_quant.application.research_requests import MAX_CODES, _fields, lookup_snapshot_meta, snapshot_registry
from finance_quant.data.market import freeze_market_snapshot, load_frozen_snapshot
from finance_quant.data.pe_observations import aware_timestamp, pe_date_column, pe_observation_reason, timestamp
from finance_quant.data.snapshot_sources import snapshot_source_metadata
from finance_quant.data.symbols import to_qlib
from finance_quant.research.factor_expression import MAX_WINDOW
from finance_quant.task_contracts import TaskConflict

SCREEN = "pe_screen"
RULE_VERSION = "pe-volume-price-v1"
SAMPLE_ID = "fq117-synthetic-market-financials"
PRICE_BASES = ("adjusted_close", "close")
SHANGHAI = ZoneInfo("Asia/Shanghai")
REQUIRED = {"instrument", "date", "close", "volume", "is_suspended", "pe_ttm"}


def screen_conditions(document):
    _fields(document, ("version", "pe_limit", "price_basis", "sessions"), label="筛选条件")
    limit, basis, sessions = (document[name] for name in ("pe_limit", "price_basis", "sessions"))
    if document["version"] != RULE_VERSION:
        raise ValueError("筛选规则版本已变化，请重新生成草稿")
    try:
        if type(limit) not in (int, float) or not 0 < limit or not isfinite(limit):
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("PE 上限须为大于 0 的有限数字") from None
    if basis not in PRICE_BASES:
        raise ValueError("请选择复权或原始收盘价")
    if type(sessions) is not int or not 1 <= sessions <= MAX_WINDOW:
        raise ValueError(f"比较窗口须为 1 至 {MAX_WINDOW} 个开市日")
    return {
        "version": RULE_VERSION,
        "pe_limit": float(limit),
        "price_basis": basis,
        "sessions": sessions,
    }


def _cutoff(day):
    return datetime.combine(day, time(18), SHANGHAI)


def _day(value):
    if not isinstance(value, str):
        raise ValueError("请选择快照覆盖内的信号日")
    try:
        day = date.fromisoformat(value)
        if value == day.isoformat():
            return day
    except ValueError:
        pass
    raise ValueError("信号日须为 YYYY-MM-DD")


def _open_days(calendar, manifest):
    dates = calendar.loc[
        calendar.is_open & calendar.date.between(pd.Timestamp(manifest["start"]), pd.Timestamp(manifest["end"])),
        "date",
    ]
    return tuple(stamp.date() for stamp in pd.DatetimeIndex(dates).unique().sort_values())


def _adjustment_source(market, manifest):
    if "adjustment_available_at" in market and market["adjustment_available_at"].notna().any():
        return "observed_timestamp"
    # This fixed generator supplies contemporaneous, constant adjustment factors.
    # Do not infer availability from a real archive or from a nonconstant synthetic series.
    if (
        manifest.get("is_synthetic") is True
        and manifest.get("source") == "synthetic-market-and-company-financials"
        and manifest.get("fixture_provenance", {}).get("market_input_source") == "synthetic_gbm"
    ):
        return "synthetic_session"
    return None


def _unavailable(market, manifest, basis):
    missing = REQUIRED - set(market.columns)
    if missing:
        return f"快照缺少筛选字段：{'、'.join(sorted(missing))}"
    day_column = pe_date_column(market)
    if (
        day_column not in market
        or "pe_ttm_available_at" not in market
        or not market[day_column].notna().any()
        or not market["pe_ttm_available_at"].notna().any()
    ):
        return "快照没有可核实的逐股 PE 对应日或可用时间"
    if basis == "adjusted_close" and ("adj_factor" not in market or not _adjustment_source(market, manifest)):
        return "快照没有可核实的复权因子时点，请选择原始收盘价或更换快照"
    return None


def screen_options(data_root):
    options = []
    today = datetime.now(SHANGHAI)
    for identifier, (market, _, calendar, manifest) in snapshot_registry(data_root).items():
        if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
            continue
        try:
            _, _, digest = lookup_snapshot_meta(data_root, identifier)
        except ValueError:
            continue
        days = [day.isoformat() for day in _open_days(calendar, manifest) if _cutoff(day) <= today]
        names = (
            market.drop_duplicates("instrument").set_index("instrument")["name"].dropna().to_dict()
            if {"instrument", "name"}.issubset(market.columns)
            else {}
        )
        reasons = {basis: _unavailable(market, manifest, basis) for basis in PRICE_BASES}
        codes = sorted(manifest["codes"])
        if len(days) <= 1 or not codes:
            reasons = dict.fromkeys(PRICE_BASES, "快照没有足够的完整开市日或股票")
        options.append(
            {
                "id": identifier,
                "name": manifest.get("name") or identifier,
                "manifest_sha256": digest,
                **snapshot_source_metadata(manifest),
                "trading_dates": days,
                "codes": [{"code": code, "name": names.get(to_qlib(code)) or code} for code in codes],
                "unavailable": reasons,
            }
        )
    options.sort(key=lambda option: option["id"] != SAMPLE_ID)
    return {"snapshots": options, "max_codes": MAX_CODES, "max_sessions": MAX_WINDOW}


def _screen_plan(frozen, conditions, day, codes):
    market, _, calendar, manifest = frozen.inputs
    if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
        raise ValueError("筛选仅使用受管固定股票池")
    if not set(codes).issubset(manifest["codes"]):
        raise ValueError("股票超出所选快照范围，请重新选择")
    unavailable = _unavailable(market, manifest, conditions["price_basis"])
    if unavailable:
        raise ValueError(unavailable)
    days = _open_days(calendar, manifest)
    if day not in days:
        raise ValueError("信号日不在快照覆盖的开市日内")
    index = days.index(day)
    if index < conditions["sessions"]:
        raise ValueError("信号日前的完整开市日不足，请缩短窗口或选择较晚日期")
    prior = days[index - conditions["sessions"]]
    return {
        "conditions": conditions,
        "signal_day": day.isoformat(),
        "comparison_day": prior.isoformat(),
        "cutoff": _cutoff(day).isoformat(),
        "comparison_cutoff": _cutoff(prior).isoformat(),
        "codes": sorted(codes, key=to_qlib),
        "adjustment_source": (
            _adjustment_source(market, manifest) if conditions["price_basis"] == "adjusted_close" else None
        ),
        **snapshot_source_metadata(manifest),
    }


def submit_screen(connection, service, document, key):
    _fields(document, ("conditions", "snapshot_id", "manifest_sha256", "signal_day", "codes"), label="筛选提交")
    conditions = screen_conditions(document["conditions"])
    day = _day(document["signal_day"])
    codes, identifier = document["codes"], document["snapshot_id"]
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 100:
        raise ValueError("请选择受管行情快照")
    if (
        not isinstance(codes, list)
        or not 1 <= len(codes) <= MAX_CODES
        or not all(isinstance(code, str) for code in codes)
        or len(set(codes)) != len(codes)
    ):
        raise ValueError(f"请选择 1 至 {MAX_CODES} 只不同股票")
    for code in codes:
        to_qlib(code)
    request = {
        "name": "PE 与量价筛选",
        "formula_action": SCREEN,
        "parameters": {**document, "conditions": conditions, "codes": sorted(codes, key=to_qlib)},
    }
    store = service.store
    with connection.begin():
        retry = store.find_research_replay(request, key, connection=connection)
    if retry is not None:
        return retry
    relative, _, digest = lookup_snapshot_meta(service.data_root, identifier)
    if document["manifest_sha256"] != digest:
        raise TaskConflict("快照版本已变化，请刷新列表并重新确认")
    if _cutoff(day) > datetime.now(SHANGHAI):
        raise ValueError("信号日尚未到北京时间 18:00，请选择已完整的日期")
    frozen = freeze_market_snapshot(service.data_root, relative)
    if frozen.manifest_sha256 != digest or frozen.inputs[3]["id"] != identifier:
        raise TaskConflict("快照版本已变化，请刷新列表并重新确认")
    plan = _screen_plan(frozen, conditions, day, codes)
    execution = {"mode": SCREEN, **frozen.binding(), "screen": plan}
    with connection.begin():
        return store.create(request, execution, key, connection=connection)


def retry_screen(connection, service, identifier, document, key):
    _fields(document, (), label="筛选重试")
    store = service.store
    with connection.begin():
        task = store.get(identifier, private=True, connection=connection)
        if task["request"].get("formula_action") != SCREEN:
            raise FileNotFoundError("筛选任务不存在")
        if task["status"] not in {"failed", "interrupted", "cancelled"}:
            raise TaskConflict("只可重试已失败、中断或取消的筛选")
        request = {**task["request"], "retry_of": identifier}
        return store.create(request, task["execution"], key, connection=connection)


def _number(value):
    return float(value) if isinstance(value, Real) and not isinstance(value, bool) and isfinite(value) else None


def _positive(value):
    return value is not None and value > 0


def _observed(row, basis, adjustment_source, cutoff):
    if row is None:
        return None
    close, volume = _number(row["close"]), _number(row["volume"])
    available = aware_timestamp(row.get("adjustment_available_at"))
    factor = _number(row.get("adj_factor"))
    price = close
    if basis == "adjusted_close":
        if _positive(close) and _positive(factor):
            price = _number(close * factor)
        else:
            price = None
        if adjustment_source == "synthetic_session" and factor == 1:
            available = pd.Timestamp(cutoff).replace(hour=15)
    return {
        "close": close,
        "volume": volume,
        "price": price,
        "adj_factor": factor,
        "adjustment_available_at": available.isoformat() if available is not None else None,
        "is_suspended": bool(row["is_suspended"]) if pd.notna(row["is_suspended"]) else None,
    }


def _reasons(current, previous, pe, observed, available, plan):
    if current is None or previous is None:
        return ["missing_session"]
    if current["is_suspended"] is True or previous["is_suspended"] is True:
        return ["suspended_session"]
    if any(
        row["is_suspended"] is None or not _positive(row["price"]) or not _positive(row["volume"])
        for row in (current, previous)
    ):
        return ["missing_or_invalid_price_volume"]
    conditions = plan["conditions"]
    if conditions["price_basis"] == "adjusted_close":
        for row, cutoff in ((current, plan["cutoff"]), (previous, plan["comparison_cutoff"])):
            known = aware_timestamp(row["adjustment_available_at"])
            if known is None:
                return ["unverified_adjustment_time"]
            if known > pd.Timestamp(cutoff):
                return ["late_adjustment"]
    reason = pe_observation_reason(pe, observed, available, _day(plan["signal_day"]), pd.Timestamp(plan["cutoff"]))
    if reason:
        return [reason]
    return [
        reason
        for failed, reason in (
            (pe >= conditions["pe_limit"], "pe_at_or_above_limit"),
            (current["price"] <= previous["price"], "price_not_up"),
            (current["volume"] <= previous["volume"], "volume_not_up"),
        )
        if failed
    ]


MARKET_REASONS = {
    "missing_session",
    "suspended_session",
    "missing_or_invalid_price_volume",
    "unverified_adjustment_time",
    "late_adjustment",
}
PE_REASONS = {"missing_pe", "nonpositive_pe", "unverified_pe_time", "pe_not_for_signal_day", "late_pe"}


def _screen_rows(market, plan):
    signal, prior = (pd.Timestamp(plan[key]) for key in ("signal_day", "comparison_day"))
    instruments = {to_qlib(code) for code in plan["codes"]}
    relevant = market.loc[market.date.isin((signal, prior)) & market.instrument.isin(instruments)]
    if relevant.duplicated(["instrument", "date"]).any():
        raise ValueError("快照在比较日含有重复股日，无法确认筛选输入")
    pairs = {(row["instrument"], row["date"]): row for row in relevant.to_dict("records")}
    date_column = pe_date_column(market)
    basis = plan["conditions"]["price_basis"]
    rows = []
    for code in plan["codes"]:
        instrument = to_qlib(code)
        today = pairs.get((instrument, signal))
        before = pairs.get((instrument, prior))
        current = _observed(today, basis, plan["adjustment_source"], plan["cutoff"])
        previous = _observed(before, basis, plan["adjustment_source"], plan["comparison_cutoff"])
        pe = _number(today.get("pe_ttm")) if today is not None else None
        observed = timestamp(today.get(date_column)) if today is not None else None
        available = aware_timestamp(today.get("pe_ttm_available_at")) if today is not None else None
        reasons = _reasons(current, previous, pe, observed, available, plan)
        rows.append(
            {
                "instrument": instrument,
                "code": code,
                "name": name if isinstance(name := (today or before or {}).get("name"), str) and name else code,
                "pe_ttm": pe,
                "pe_asof": observed.isoformat() if observed is not None else None,
                "pe_available_at": available.isoformat() if available is not None else None,
                "current": current,
                "previous": previous,
                "matched": not reasons,
                "reasons": reasons,
            }
        )
    return rows


def execute_screen(context, execution):
    context.stage("prepare", "核对冻结行情和比较日期", 0)
    frozen = load_frozen_snapshot(context.data_root, execution)
    saved = execution["screen"]
    plan = _screen_plan(frozen, screen_conditions(saved["conditions"]), _day(saved["signal_day"]), saved["codes"])
    if saved != plan:
        raise ValueError("冻结筛选条件与行情日历或数据来源不一致")
    context.stage("factors", "逐股核对 PE、价格和成交量", 1)
    rows = _screen_rows(frozen.inputs[0], plan)
    reasons = Counter(reason for row in rows for reason in row["reasons"])
    context.stage("publish", "保存命中名单和逐股依据", 3)
    return {
        "pe_screen": {
            **plan,
            "data_version": execution["data_version"],
            "manifest_sha256": execution["manifest_sha256"],
            "files": execution["files"],
            "matches": [row["instrument"] for row in rows if row["matched"]],
            "comparable": sum(not (MARKET_REASONS | PE_REASONS).intersection(row["reasons"]) for row in rows),
            "reason_counts": dict(sorted(reasons.items())),
            "rows": rows,
        }
    }
