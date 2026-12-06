"""The machine-readable transaction risk spec - the single source of truth.

This JSON document is what a team actually receives from the fraud-risk
product owner in a sprint: prose requirements, but with explicit boundaries.
VerifyPerk treats it as authoritative. Every generated case and every oracle
expectation is *derived from this file*, never re-typed by hand - which is
what keeps the "oracle bug" class (test and engine agreeing on the same wrong
threshold) out of the loop.

Semantics, fixed and implemented by ``interpreter.py``:

* A **rule** fires when *all* its conditions are true (AND).
* A **condition** is a list of predicates, any one of which may match (OR).
  Each predicate is ``<field> <op> <value>`` with ``op`` in
  ``>= > <= < == !=``.
* Amounts are normalised to USD before threshold comparison
  (``amount * FX_TO_USD[currency]``), because the threshold tables are quoted
  in USD. Both the oracle and the engine must do this; the engine owns its own
  copy of the rate table, as it would call a treasury service in production.
* Every rule is evaluated; the decision is the **worst** severity of the rules
  that fired (ALLOW < REVIEW < BLOCK). No rule fired => ALLOW.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

SEVERITY_ORDER = ("ALLOW", "REVIEW", "BLOCK")

DOMAIN: dict[str, dict[str, Any]] = {
    "amount": {"kind": "number", "min": 0.01, "max": 50_000, "step": 0.01},
    "currency": {"kind": "set", "values": ["USD", "EUR", "GBP", "INR"]},
    "channel": {"kind": "set", "values": ["POS", "ECOM", "ATM", "TRANSFER", "UPI"]},
    "merchant_category": {
        "kind": "set",
        "values": [
            "GAMBLING", "CRYPTO", "TRAVEL", "GROCERY", "ELECTRONICS",
            "GIFT_CNTRY", "APPAREL", "ENTERTAINMENT",
        ],
    },
    "country": {"kind": "set", "values": ["US", "DE", "GB", "IN", "BR", "NG", "RU"]},
    "customer_tier": {"kind": "set", "values": ["STANDARD", "SILVER", "GOLD", "VIP"]},
    "account_age_days": {"kind": "int", "min": 0, "max": 3650},
    "txn_count_24h": {"kind": "int", "min": 0, "max": 60},
    "amount_sum_24h": {"kind": "number", "min": 0, "max": 100_000, "step": 0.01},
    "hour_of_day": {"kind": "int", "min": 0, "max": 23},
    "is_new_payee": {"kind": "bool"},
    "device_trusted": {"kind": "bool"},
    "is_cross_border": {"kind": "bool"},
}


@dataclass(frozen=True)
class Predicate:
    field: str
    op: str
    value: Any

    def matches(self, txn) -> bool:
        actual = getattr(txn, self.field)
        if self.op == "==":
            return actual == self.value
        if self.op == "!=":
            return actual != self.value
        try:
            left, right = float(actual), float(self.value)
        except (TypeError, ValueError):
            return False
        if self.op == ">=":
            return left >= right
        if self.op == ">":
            return left > right
        if self.op == "<=":
            return left <= right
        if self.op == "<":
            return left < right
        raise ValueError(f"unknown operator {self.op!r}")


@dataclass(frozen=True)
class Condition:
    """An OR-group of predicates; the condition holds if any predicate holds."""

    predicates: tuple[Predicate, ...]

    def matches(self, txn) -> bool:
        return any(p.matches(txn) for p in self.predicates)


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    conditions: tuple[Condition, ...]
    source: str

    def matches(self, txn) -> bool:
        return all(c.matches(txn) for c in self.conditions)


@dataclass(frozen=True)
class Spec:
    version: str
    description: str
    rules: tuple[Rule, ...]
    fx_to_usd: dict[str, float]

    def normalise(self, txn):
        """Return the txn with amount fields converted to USD.

        Thresholds in the spec are quoted in USD. Production would call
        treasury for the rate; here the spec carries the reference rates and
        the engine keeps its own copy, so a stale rate is a detectable defect.
        """
        rate = self.fx_to_usd[txn.currency]
        if rate == 1.0:
            return txn
        return replace(txn, amount=round(txn.amount * rate, 2),
                       amount_sum_24h=round(txn.amount_sum_24h * rate, 2))

    def fired_rules(self, txn) -> list[str]:
        """Rule ids that fire, in spec order (spec order = audit order)."""
        return [r.id for r in self.rules if r.matches(txn)]

    def rule(self, rule_id: str) -> Rule:
        for r in self.rules:
            if r.id == rule_id:
                return r
        raise KeyError(rule_id)


def _parse_predicate(raw: dict) -> Predicate:
    return Predicate(raw["field"], raw["op"], raw["value"])


def _parse_condition(raw: dict) -> Condition:
    preds = [_parse_predicate(raw)]
    for alt in raw.get("or", []):
        preds.append(_parse_predicate(alt))
    return Condition(tuple(preds))


def _parse_rule(raw: dict) -> Rule:
    return Rule(
        raw["id"],
        raw["severity"],
        tuple(_parse_condition(c) for c in raw["conditions"]),
        raw["source"],
    )


def load_spec(path: str | Path) -> Spec:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Spec(
        data["version"],
        data.get("description", ""),
        tuple(_parse_rule(r) for r in data["rules"]),
        dict(data["fx_to_usd"]),
    )


def severity_of(rule: Rule) -> str:
    return rule.severity
