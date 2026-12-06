"""The pre-tool baseline: a hand-written suite, written the way it usually is.

This is the honest "before" for the evidence table. Ten scenarios, one per
rule, written by a person reading the spec and picking an example that makes
the rule fire. That is what a busy engineer actually writes under sprint
pressure - and it is why the suite passes while the engine is wrong.

``BUGS_KNOWN`` is the set of defects the baseline is *supposed* to catch: it
tests every rule by name, so it should at least notice when a rule is missing
or mis-scoped. The run reports which of those it actually distinguishes.

The suite is deliberately NOT generated: it is data here, typed out, with a
hand-derived expectation per scenario (the decision only - as is normal when a
person is in a hurry).
"""

from __future__ import annotations

from verifyperk.engine import evaluate
from verifyperk.generator import _base
from verifyperk.model import Outcome, Txn

#: name, transaction, hand-derived expected decision
BASELINE: list[tuple[str, Txn, str]] = [
    ("velocity_count",
     _base(txn_count_24h=9, amount_sum_24h=900.0), "BLOCK"),
    ("velocity_amount",
     _base(txn_count_24h=1, amount=300.0, amount_sum_24h=45000.0), "BLOCK"),
    ("high_value_band",
     _base(amount=15000.0, amount_sum_24h=15000.0), "REVIEW"),
    ("block_threshold",
     _base(amount=40000.0, amount_sum_24h=40000.0), "BLOCK"),
    ("channel_ecom",
     _base(channel="ECOM", amount=1200.0), "BLOCK"),
    ("velocity_review",
     _base(txn_count_24h=4, amount_sum_24h=200.0), "REVIEW"),
    ("new_account",
     _base(account_age_days=5), "REVIEW"),
    ("night_hours",
     _base(hour_of_day=23), "REVIEW"),
    ("high_risk_review",
     _base(country="NG"), "REVIEW"),
    ("untrusted_device",
     _base(device_trusted=False, customer_tier="STANDARD"), "BLOCK"),
    ("cross_border",
     _base(is_cross_border=True, customer_tier="STANDARD"), "BLOCK"),
    ("merchant_gift_country",
     _base(merchant_category="GIFT_CNTRY", amount=2500.0), "BLOCK"),
    ("low_risk_auto_allow",
     _base(amount=50.0), "ALLOW"),
]

#: The defects this suite is *expected* to distinguish. In reality a hand
#: suite only ever tests the happy path of each rule, so the boundary defects
#: survive - which is the point of the comparison.
BUGS_KNOWN = {
    "D01_velocity_count_off_by_one",
    "D02_high_value_band_strict",
    "D03_night_window_inverted",
    "D04_untrusted_device_no_tier",
    "D05_cross_border_no_tier",
    "D06_inr_fx_stale",
    "D07_foreign_large_inclusive",
    "D08_gift_country_strict",
    "D09_high_risk_missing_ru",
    "D10_auto_allow_over_broad",
    "D11_ecom_inclusive",
    "D12_new_account_inclusive",
    "D13_velocity_review_strict",
}


def run_baseline(defects=frozenset()) -> dict[str, Outcome]:
    """Run each scenario; return name -> actual outcome."""
    return {name: evaluate(txn, defects) for name, txn, _ in BASELINE}


def baseline_failures(defects=frozenset()) -> list[str]:
    """Scenarios whose decision differs from the hand-derived expectation.

    Note: the hand-written suite asserts only the *decision*. It cannot notice
    that a rule fired which should not have, so an under/over-triggering rule
    whose severity is masked by another rule passes.
    """
    actual = run_baseline(defects)
    return [name for name, _, decision in BASELINE if actual[name].decision != decision]
