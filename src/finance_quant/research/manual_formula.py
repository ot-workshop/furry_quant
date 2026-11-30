"""Immutable versions of the formulas supported by the local workflow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from finance_quant.checksums import canonical_json_sha256
from finance_quant.research.factor_expression import OPERATION_VERSION, Expression, parse_expression

MANUAL_FORMULA = "manual_formula"
PRICE_RETURN_VERSION = "price-return-v1"


@dataclass(frozen=True)
class FormulaVersion:
    window: int

    def __post_init__(self) -> None:
        if type(self.window) is not int or not 2 <= self.window <= 252:
            raise ValueError("Formula window must be an integer from 2 through 252")

    @classmethod
    def from_input(cls, document: Any) -> FormulaVersion:
        if not isinstance(document, dict) or set(document) != {"operator", "window"}:
            raise ValueError("Formula requires exactly the operator and window fields")
        if document["operator"] != "price_return":
            raise ValueError("Unsupported formula operator")
        return cls(document["window"])

    @classmethod
    def from_record(cls, document: Any) -> FormulaVersion:
        if not isinstance(document, dict):
            raise ValueError("Invalid formula version record")
        version = cls.from_input({key: document.get(key) for key in ("operator", "window")})
        if type(document.get("schema_version")) is not int or document != version.as_dict():
            raise ValueError("Formula version, evaluator or checksum mismatch")
        return version

    def _content(self) -> dict[str, Any]:
        return {
            "family": MANUAL_FORMULA,
            "schema_version": 1,
            "operation_version": PRICE_RETURN_VERSION,
            "operator": "price_return",
            "window": self.window,
        }

    @property
    def id(self) -> str:
        return "formula-" + canonical_json_sha256(self._content())

    def as_dict(self) -> dict[str, Any]:
        content = self._content()
        return {**content, "sha256": canonical_json_sha256(content)}


@dataclass(frozen=True)
class ExpressionVersion:
    expression: Expression

    @classmethod
    def from_input(cls, document: dict[str, Any]) -> ExpressionVersion:
        if set(document) != {"operator", "expression"} or document["operator"] != "expression":
            raise ValueError("An expression formula requires exactly operator and expression")
        return cls(parse_expression(document["expression"]))

    def _content(self) -> dict[str, Any]:
        return {
            "family": MANUAL_FORMULA,
            "schema_version": 2,
            "operation_version": OPERATION_VERSION,
            "operator": "expression",
            "expression": self.expression.as_list(),
        }

    @property
    def id(self) -> str:
        return "formula-" + canonical_json_sha256(self._content())

    def as_dict(self) -> dict[str, Any]:
        content = self._content()
        return {**content, "sha256": canonical_json_sha256(content)}


ManualVersion = FormulaVersion | ExpressionVersion


def parse_formula(document: Any) -> ManualVersion:
    if isinstance(document, dict) and document.get("operator") == "expression":
        return ExpressionVersion.from_input(document)
    return FormulaVersion.from_input(document)


def read_formula_version(document: Any) -> ManualVersion:
    if not isinstance(document, dict) or document.get("operator") != "expression":
        return FormulaVersion.from_record(document)
    if document.get("operation_version") != OPERATION_VERSION:
        raise ValueError("Unsupported expression operation version")
    version = ExpressionVersion(parse_expression(document.get("expression")))
    if canonical_json_sha256(document) != canonical_json_sha256(version.as_dict()):
        raise ValueError("Expression version or checksum mismatch")
    return version
