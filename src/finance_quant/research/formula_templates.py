"""The bounded catalog and enumeration order for local synthetic template searches."""

from finance_quant.research.manual_formula import ExpressionVersion

TEMPLATES = {
    "momentum": "close / lag(close, {window}) - 1",
    "mean_reversion": "rolling_mean(close, {window}) / close - 1",
    "low_volatility": "-rolling_std(close / lag(close, 1) - 1, {window})",
}
WINDOWS = (2, 3)
MAX_CANDIDATES = len(TEMPLATES) * len(WINDOWS)
SEARCH_RULES = {
    "catalog_version": 1,
    "candidate_order": "request_order_first_occurrence",
    "budget": "one_slot_per_unique_formula_per_fold",
    "common_sample": "mature_labels_and_scores_from_every_reserved_candidate",
    "signal_availability": "synthetic_session_close_and_suspension_known_at_18:00_Asia/Shanghai",
    "score": "daily_percentile_higher_is_better",
}


def enumerate_templates(requests) -> tuple[list[dict], dict[str, ExpressionVersion]]:
    """Freeze the request order and explain exclusions before reserving any slots."""
    if not isinstance(requests, list) or not 1 <= len(requests) <= 2 * MAX_CANDIDATES:
        raise ValueError("Expected a bounded list of template and window requests")
    entries = []
    versions = {}
    for index, request in enumerate(requests, 1):
        if not isinstance(request, dict) or set(request) != {"template", "window"}:
            raise ValueError("Each candidate requires a template name and integer window")
        name, window = request["template"], request["window"]
        if not isinstance(name, str) or len(name) > 40 or type(window) is not int:
            raise ValueError("Invalid template name or window")
        entry = {"position": index, **request, "formula_id": None}
        if name not in TEMPLATES or window not in WINDOWS:
            reason = "template_not_allowlisted" if name not in TEMPLATES else "window_not_allowlisted"
        else:
            version = ExpressionVersion.from_input(
                {"operator": "expression", "expression": TEMPLATES[name].format(window=window)}
            )
            entry["formula_id"] = version.id
            reason = "duplicate_formula" if version.id in versions else None
            versions.setdefault(version.id, version)
        entries.append({**entry, "status": "accepted" if reason is None else "rejected", "reason": reason})
    return entries, versions
