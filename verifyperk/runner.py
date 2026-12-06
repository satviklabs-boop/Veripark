"""Execution, failure minimisation and defect attribution.

The runner is deliberately thin: it asks the *oracle* what the answer should
be, asks the *engine* what it actually did, and records the difference. It
never looks at the engine's internals, so it stays valid when the engine is
rewritten (which, in a bank, it will be).

Two things make the output usable by a human under time pressure:

``minimise``
    Delta-debugging-style shrinking: repeatedly move each field towards a
    neutral base value while the failure persists. The result is the smallest
    reproduction - usually 2-4 non-default fields - which is what an engineer
    needs to file a ticket. Shrinking is bounded so a pathological case cannot
    hang the run.

``attribute``
    For each planted defect, run every generated case through the engine with
    *only that defect enabled* and compare with the corrected engine. The
    cases that differ are the ones that catch it; grouping by ``origin`` says
    which generator found it. This is the evidence table's source.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

from .engine import DEFECTS, evaluate
from .interpreter import oracle
from .model import FIELDS, Outcome, Txn, diff_outcomes, is_failure
from .spec import DOMAIN, Spec

NEUTRAL: dict = {
    "amount": 100.0,
    "currency": "USD",
    "channel": "POS",
    "merchant_category": "GROCERY",
    "country": "US",
    "customer_tier": "SILVER",
    "account_age_days": 400,
    "txn_count_24h": 2,
    "amount_sum_24h": 100.0,
    "hour_of_day": 12,
    "is_new_payee": False,
    "device_trusted": True,
    "is_cross_border": False,
}


@dataclass
class Failure:
    case_id: str
    origin: str
    txn: Txn
    expected: Outcome
    actual: Outcome
    minimal: Txn | None = None

    def as_dict(self) -> dict:
        diff = diff_outcomes(self.expected, self.actual)
        minimal = self.minimal or self.txn
        return {
            "case_id": self.case_id,
            "origin": self.origin,
            "expected": self.expected.as_dict(),
            "actual": self.actual.as_dict(),
            **diff,
            "minimal_repro": minimal.as_dict(),
            "minimal_fields_changed": changed_fields(minimal),
        }

    def minimal_diff(self, spec: Spec, defects) -> dict:
        """The diff *at the minimal reproduction*, which is what an engineer
        actually has to reason about. Falls back to the full diff if the case
        was not shrunk."""
        if self.minimal is None or self.minimal == self.txn:
            return diff_outcomes(self.expected, self.actual)
        return diff_outcomes(oracle(spec, self.minimal), evaluate(self.minimal, defects))

    def signature(self, spec: Spec, defects) -> str:
        """Failure signature at the smallest reproduction, so cases that are
        the same defect collapsed into one row.
        """
        d = self.minimal_diff(spec, defects)
        missing = ",".join(d["missing_rules"]) or "-"
        extra = ",".join(d["extra_rules"]) or "-"
        return (f"{d['decision_expected']} -> {d['decision_actual']} | "
                f"missing={missing} extra={extra}")


def changed_fields(txn: Txn) -> dict:
    return {f: getattr(txn, f) for f in FIELDS if getattr(txn, f) != NEUTRAL[f]}


@dataclass
class RunResult:
    cases: int
    failures: list[Failure]
    by_origin: dict[str, Counter] = field(default_factory=dict)

    @property
    def passed(self) -> int:
        return self.cases - len(self.failures)


def _fails(spec: Spec, txn: Txn, defects) -> bool:
    return is_failure(oracle(spec, txn), evaluate(txn, defects))


def minimise(spec: Spec, txn: Txn, defects) -> Txn:
    """Shrink a failing transaction to the fewest non-neutral fields."""
    best = txn
    changed = True
    rounds = 0
    while changed and rounds < 6:
        changed = False
        rounds += 1
        for f in FIELDS:
            if getattr(best, f) == NEUTRAL[f]:
                continue
            candidate = replace(best, **{f: NEUTRAL[f]})
            if _fails(spec, candidate, defects):
                best = candidate
                changed = True
    return best


def run_suite(spec: Spec, cases, defects=frozenset(DEFECTS), shrink: bool = True) -> RunResult:
    failures: list[Failure] = []
    by_origin: dict[str, Counter] = defaultdict(Counter)
    for case in cases:
        expected = oracle(spec, case.txn)
        actual = evaluate(case.txn, defects)
        by_origin[case.origin]["total"] += 1
        if is_failure(expected, actual):
            by_origin[case.origin]["failed"] += 1
            failures.append(Failure(
                case.id, case.origin, case.txn, expected, actual,
                minimise(spec, case.txn, defects) if shrink else None,
            ))
        else:
            by_origin[case.origin]["passed"] += 1
    return RunResult(len(cases), failures, {k: dict(v) for k, v in by_origin.items()})


def attribute(spec: Spec, cases) -> dict[str, dict]:
    """For each planted defect, which cases detect it, from which strategy, and
    the smallest reproduction of that defect *in isolation*.

    Isolation matters: with all 13 defects active, one input often trips
    several of them at once, so the failure list cannot tell you which input is
    the sharpest test of, say, the FX rate. Running the engine with exactly one
    defect enabled does.
    """
    report: dict[str, dict] = {}
    for defect in sorted(DEFECTS):
        catchers = []
        origins = Counter()
        one = frozenset({defect})
        first_txn = None
        for case in cases:
            if is_failure(evaluate(case.txn, frozenset()), evaluate(case.txn, one)):
                catchers.append(case.id)
                origins[case.origin] += 1
                if first_txn is None:
                    first_txn = case.txn
        minimal = minimise(spec, first_txn, one) if first_txn is not None else None
        diff = (diff_outcomes(oracle(spec, minimal), evaluate(minimal, one))
                if minimal is not None else {})
        report[defect] = {
            "caught": bool(catchers),
            "case_count": len(catchers),
            "origins": dict(origins),
            "example_cases": catchers[:3],
            "minimal_repro": changed_fields(minimal) if minimal is not None else {},
            "expected": oracle(spec, minimal).as_dict() if minimal is not None else {},
            "actual": evaluate(minimal, one).as_dict() if minimal is not None else {},
            "missing_rules": diff.get("missing_rules", []),
            "extra_rules": diff.get("extra_rules", []),
        }
    return report


def first_catcher_cases(spec: Spec, cases) -> dict[str, str]:
    """Map each defect to the first case that detects it (for the report)."""
    out: dict[str, str] = {}
    for defect in sorted(DEFECTS):
        for case in cases:
            if is_failure(evaluate(case.txn, frozenset()),
                          evaluate(case.txn, frozenset({defect}))):
                out[defect] = case.id
                break
    return out
