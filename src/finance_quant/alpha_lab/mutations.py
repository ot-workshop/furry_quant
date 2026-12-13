"""Propose structural variants for explicit seed selection, without using market returns."""

from finance_quant.alpha_lab.data import version_for
from finance_quant.research.factor_expression import WINDOW_MINIMUM, parse_expression, require_variable_expression


def _mutations(tree, partner, operator):
    if operator == "replace_window" and tree[0] in WINDOW_MINIMUM:
        for window in (5, 10, 20):
            if window != tree[2]:
                yield [tree[0], tree[1], window]
    if operator == "replace_operator" and tree[0] in {"rolling_mean", "rolling_min", "rolling_max"}:
        for name in ("rolling_mean", "rolling_min", "rolling_max"):
            if name != tree[0]:
                yield [name, *tree[1:]]
    if operator in ("replace_window", "replace_operator"):
        for index, branch in enumerate(tree[1:], 1):
            if isinstance(branch, list):
                for replacement in _mutations(branch, None, operator):
                    yield [*tree[:index], replacement, *tree[index + 1 :]]
    if operator == "negate":
        yield ["neg", tree]
    if operator == "combine" and partner is not None:
        yield ["mul", tree, parse_expression(partner["expression"]).as_list()]
    if operator == "smooth_parent":
        for window in (5, 10, 20):
            yield ["rolling_mean", tree, window]


def mutate_seeds(expressions, fields):
    parents = [version_for(expression, fields) for expression in expressions]
    for parent in parents:
        require_variable_expression(parent.expression)
    seen = {v.id for v in parents}
    proposals = []
    for i, parent in enumerate(parents):
        partner = {"expression": expressions[(i + 1) % len(parents)]} if len(parents) > 1 else None
        for operator in ("replace_window", "replace_operator", "negate", "combine", "smooth_parent"):
            for child in _mutations(parent.expression.as_list(), partner, operator):
                try:
                    version = version_for(child, fields)
                    require_variable_expression(version.expression)
                except ValueError:
                    continue
                if version.id not in seen:
                    seen.add(version.id)
                    proposals.append({"expression": child, "operator": operator, "parent": i})
    return proposals
