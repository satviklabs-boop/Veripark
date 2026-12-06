"""Core value objects shared by the engine, generator and runner."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

#: Decision severities, lowest to highest.
SEVERITY_RANK = {"ALLOW": 0, "REVIEW": 1, "BLOCK": 2}

#: Every transaction field, in a stable order (used for canonical keys,
#: JSON output and delta-debugging order).
FIELDS = (
    "amount",
    "currency",
    "channel",
    "merchant_category",
    "country",
    "customer_tier",
    "account_age_days",
    "txn_count_24h",
    "amount_sum_24h",
    "hour_of_day",
    "is_new_payee",
    "device_trusted",
    "is_cross_border",
)


@dataclass(frozen=True)
class Txn:
    """A single card/account transaction submitted to the risk engine."""

    amount: float
    currency: str
    channel: str
    merchant_category: str
    country: str
    customer_tier: str
    account_age_days: int
    txn_count_24h: int
    amount_sum_24h: float
    hour_of_day: int
    is_new_payee: bool
    device_trusted: bool
    is_cross_border: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def key(self) -> tuple:
        """Canonical, hashable identity of the input (used for de-duplication)."""
        return tuple(getattr(self, f) for f in FIELDS)


@dataclass(frozen=True)
class Outcome:
    """What the engine decided, and every rule that fired."""

    decision: str
    triggered: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "triggered": list(self.triggered)}

    def signature(self) -> str:
        return f"{self.decision}|{','.join(self.triggered)}"


def worst_decision(decisions: list[str]) -> str:
    if not decisions:
        return "ALLOW"
    return max(decisions, key=lambda d: SEVERITY_RANK[d])


def diff_outcomes(expected: Outcome, actual: Outcome) -> dict[str, Any]:
    """Human-readable difference between two outcomes."""
    expected_rules = set(expected.triggered)
    actual_rules = set(actual.triggered)
    return {
        "decision_expected": expected.decision,
        "decision_actual": actual.decision,
        "missing_rules": sorted(expected_rules - actual_rules),
        "extra_rules": sorted(actual_rules - expected_rules),
        "decision_changed": expected.decision != actual.decision,
    }


def is_failure(expected: Outcome, actual: Outcome) -> bool:
    """A test fails on either a decision change or a rule-set change.

    Rule-set equality matters: a downstream fraud analyst acts on *which*
    rule fired, not only on the final decision.
    """
    return (
        expected.decision != actual.decision
        or tuple(expected.triggered) != tuple(actual.triggered)
    )
