"""Local-data metrics - the numbers that go into the evidence table.

All numbers are computed from two real runs (the shipped engine, and the
engine with ``defects=()``) plus one real generation pass. Nothing is
estimated, model-reported or hand-entered. That matters for a bank: a metric
the tool cannot compute from its own artefacts is a metric nobody should trust.

Definitions
-----------
``rules``            number of rules in the spec.
``boundary``         number of numeric boundary points derived from the spec.
``generated``        transactions in the generated suite (after de-duplication).
``written_by_hand``  transactions and transactional expectations a human must
                     author for the same boundary coverage. One transaction
                     per boundary point per currency, with the expectation
                     hand-derived: boundaries x currencies x 1 (+1 formula).
``defects_planted``  defects in ``engine.DEFECTS``.
``defects_caught``   defects for which at least one generated case produces a
                     different outcome from the corrected engine.
``defect_coverage``  defects_caught / defects_planted.
``failures_shipped`` failing cases in the shipped engine (each mitigated).
``minimal_fields``   average non-default fields in a shrunk reproduction -
                     i.e. how much an engineer has to read to fix a case.
``failure_signatures``distinct (decision, rule-set) signatures among failures.
``time``             wall-clock per phase, measured, not estimated.
"""

from __future__ import annotations

import time
from collections import Counter

from .engine import DEFECTS
from .interpreter import oracle
from .model import is_failure
from .runner import attribute, run_suite
from .spec import DOMAIN, Spec


def count_boundary_points(spec: Spec) -> int:
    n = 0
    for rule in spec.rules:
        for cond in rule.conditions:
            for pred in cond.predicates:
                if DOMAIN[pred.field]["kind"] in ("number", "int") and pred.op in (
                    ">=", ">", "<=", "<", "=="
                ):
                    n += 3  # v-1, v, v+1
    return n


def compute(spec: Spec, cases, strategies: tuple[str, ...]) -> dict:
    metrics: dict = {}

    t0 = time.perf_counter()
    shipped = run_suite(spec, cases, shrink=True)
    t1 = time.perf_counter()

    t2 = time.perf_counter()
    fixed = run_suite(spec, cases, defects=frozenset(), shrink=False)
    t3 = time.perf_counter()

    attribution = attribute(spec, cases)
    caught = sum(1 for v in attribution.values() if v["caught"])

    # Rule-level expectations also hand-derived (every triggered set must be
    # asserted, not just the decision).
    boundary_points = count_boundary_points(spec)
    currencies = len(DOMAIN["currency"]["values"])
    hand_written = boundary_points * currencies + 1

    origins = Counter(c.origin for c in cases)
    signatures = Counter(f.signature(spec, DEFECTS) for f in shipped.failures)
    minimal = [len(f.as_dict()["minimal_fields_changed"]) for f in shipped.failures]

    metrics.update({
        "rules": len(spec.rules),
        "boundary_points": boundary_points,
        "generated_cases": len(cases),
        "by_origin": dict(origins),
        "by_origin_results": shipped.by_origin,
        "strategies": list(strategies),
        "hand_written_equivalent": hand_written,
        "defects_planted": len(DEFECTS),
        "defects_caught": caught,
        "defect_coverage_pct": round(100.0 * caught / len(DEFECTS), 1),
        "attribution": attribution,
        "failures_shipped": len(shipped.failures),
        "passes_shipped": shipped.passed,
        "failures_after_fix": len(fixed.failures),
        "passes_after_fix": fixed.passed,
        "minimal_fields_avg": round(sum(minimal) / len(minimal), 2) if minimal else 0,
        "failure_signatures": len(signatures),
        "generate_shrink_seconds": round(t1 - t0, 2),
        "verify_seconds": round(t3 - t2, 2),
    })
    return {"metrics": metrics, "shipped": shipped, "fixed": fixed}
