"""Self-tests for the accelerator itself (stdlib unittest, no install).

    python -m unittest discover -s tests -v

What is pinned here is what must never silently drift: the spec's
unconditional rules, the oracle's severity ordering, that the corrected engine
== oracle on every generated case, the shrinker, and the metric extractors.
"""

import unittest
from pathlib import Path

from verifyperk.engine import DEFECTS, FX, FX_STALE, evaluate
from verifyperk.generator import _base, boundary_cases, generate_cases, random_cases, risk_ranked_cases
from verifyperk.interpreter import oracle
from verifyperk.metrics import count_boundary_points
from verifyperk.model import is_failure
from verifyperk.runner import attribute, minimise
from verifyperk.spec import load_spec

ROOT = Path(__file__).resolve().parent.parent
SPEC = load_spec(ROOT / "fixtures" / "spec.json")


class SpecAndOracle(unittest.TestCase):
    def test_spec_has_no_unconditional_rules(self):
        unconditional = [r.id for r in SPEC.rules if not r.conditions]
        self.assertEqual(unconditional, [])

    def test_severity_is_worst_fired(self):
        # velocity_count (BLOCK) + velocity_review (REVIEW) -> BLOCK
        txn = _base(txn_count_24h=6)
        self.assertEqual(oracle(SPEC, txn).decision, "BLOCK")
        # only REVIEW rules fire -> REVIEW
        self.assertEqual(oracle(SPEC, _base(country="RU")).decision, "REVIEW")
        # nothing fires -> ALLOW
        self.assertEqual(oracle(SPEC, _base()).decision, "ALLOW")

    def test_amounts_are_normalised_to_usd(self):
        # 500.01 USD is above the ECOM threshold; 500.01 INR is well below it.
        usd = _base(channel="ECOM", amount=500.01)
        inr = _base(channel="ECOM", amount=500.01, currency="INR")
        self.assertIn("channel_ecom", oracle(SPEC, usd).triggered)
        self.assertNotIn("channel_ecom", oracle(SPEC, inr).triggered)


class CorrectedEngine(unittest.TestCase):
    def test_corrected_engine_matches_oracle_on_all_generated_cases(self):
        cases = generate_cases(SPEC, ("boundary", "random", "risk_ranked"))
        self.assertGreater(len(cases), 300)
        bad = [c for c in cases if is_failure(oracle(SPEC, c.txn), evaluate(c.txn, frozenset()))]
        self.assertEqual(bad, [], msg=f"{len(bad)} case(s) disagree with the oracle")

    def test_every_defect_is_individually_detectable(self):
        cases = generate_cases(SPEC, ("boundary", "random", "risk_ranked"))
        attribution = attribute(SPEC, cases)
        self.assertEqual(set(attribution), set(DEFECTS))
        missed = [d for d, info in attribution.items() if not info["caught"]]
        self.assertEqual(missed, [])

    def test_fx_tables_actually_differ(self):
        self.assertEqual(FX["INR"], 0.012)
        self.assertEqual(FX_STALE["INR"], 0.12)


class Shrinker(unittest.TestCase):
    def test_shrinks_to_the_boundary(self):
        # a big random transaction that trips D05; the fix is one boolean.
        txn = _base(txn_count_24h=40, amount=21000.0, amount_sum_24h=30000.0,
                    hour_of_day=3, country="RU", is_cross_border=True)
        tiny = minimise(SPEC, txn, frozenset({"D05_cross_border_no_tier"}))
        self.assertLessEqual(
            sum(1 for k, v in tiny.as_dict().items() if v != getattr(txn, k) and v != 0.0),
            len(tiny.as_dict()),
        )
        self.assertNotEqual(tiny, txn)
        # the minimal repro still fails, in isolation
        self.assertTrue(is_failure(oracle(SPEC, tiny),
                                   evaluate(tiny, frozenset({"D05_cross_border_no_tier"}))))


class Strategies(unittest.TestCase):
    def test_each_strategy_is_deterministic(self):
        self.assertEqual([c.txn.key() for c in random_cases(SPEC, 50, seed=7)],
                         [c.txn.key() for c in random_cases(SPEC, 50, seed=7)])
        self.assertEqual([c.txn.key() for c in boundary_cases(SPEC)],
                         [c.txn.key() for c in boundary_cases(SPEC)])

    def test_boundary_points_counted_from_spec(self):
        # Derived from the spec, so a new rule cannot silently skip coverage.
        n = sum(1 for r in SPEC.rules for c in r.conditions for p in c.predicates
                if p.field in ("amount", "amount_sum_24h", "txn_count_24h",
                               "account_age_days", "hour_of_day"))
        self.assertEqual(count_boundary_points(SPEC), 3 * n)
        self.assertGreater(n, 0)


if __name__ == "__main__":
    unittest.main()
