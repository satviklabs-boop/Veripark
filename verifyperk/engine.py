"""The system under test: the production risk engine.

Deliberately written the way real decisioning code looks - hand-coded
thresholds, a local FX cache, per-rule functions with their own tier maps -
and NOT as a fold over the spec. That divergence is what makes the oracle
worth having.

It ships with a set of *planted defects* (see ``DEFECTS``). The defects are
the realistic ones that review misses: off-by-one boundaries, an inverted
comparison, a missed OR-branch, tier gating forgotten on one of two rules, and
a stale FX rate. ``evaluate(txn, defects=())`` gives the corrected engine, so
the same code can be the "after" of a bug-fix story.

Each defect is independent and is exercised by at least one well-formed input,
which is what makes the mutation/defect-coverage metric in ``metrics.py``
meaningful rather than a made-up number.
"""

from __future__ import annotations

from .model import Outcome, Txn
from .spec import SEVERITY_ORDER

#: Every planted defect. Names are stable and are used in the report.
DEFECTS = {
    "D01_velocity_count_off_by_one",   # >= 5 instead of > 5
    "D02_high_value_band_strict",      # (10000, 25000) instead of (10000, 25000]
    "D03_night_window_inverted",       # 00:00-05:59 instead of 22:00-23:59
    "D04_untrusted_device_no_tier",    # blocks every tier
    "D05_cross_border_no_tier",        # blocks every tier
    "D06_inr_fx_stale",                # INR rate 0.12 instead of 0.012
    "D07_foreign_large_inclusive",     # >= 5000 instead of > 5000
    "D08_gift_country_strict",         # > 1000 instead of >= 1000
    "D09_high_risk_missing_ru",        # RU branch dropped
    "D10_auto_allow_over_broad",       # <= 200 and extra OR branches dropped
    "D11_ecom_inclusive",              # >= 500 instead of > 500
    "D12_new_account_inclusive",       # <= 30 instead of < 30
    "D13_velocity_review_strict",      # > 4 instead of >= 4
}

# Local FX cache. D06 makes the INR entry stale.
FX = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "INR": 0.012}
FX_STALE = dict(FX, INR=0.12)

STANDARD_ONLY_TIERS = {"STANDARD"}


def _to_usd(amount: float, currency: str, defects) -> float:
    table = FX_STALE if "D06_inr_fx_stale" in defects else FX
    return round(amount * table[currency], 2)


def _fire(txn: Txn, usd_amount: float, usd_sum: float, defects) -> list[str]:
    fired: list[str] = []

    # 1. velocity_count
    limit = 5
    if (txn.txn_count_24h >= limit) if "D01_velocity_count_off_by_one" in defects \
            else (txn.txn_count_24h > limit):
        fired.append("velocity_count")

    # 2. velocity_amount
    if usd_sum > 20000:
        fired.append("velocity_amount")

    # 3. high_value_band
    if "D02_high_value_band_strict" in defects:
        if 10000 < usd_amount < 25000:
            fired.append("high_value_band")
    else:
        if 10000 < usd_amount <= 25000:
            fired.append("high_value_band")

    # 4. block_threshold
    if usd_amount > 25000:
        fired.append("block_threshold")

    # 5. channel_ecom
    if txn.channel == "ECOM":
        if (usd_amount >= 500) if "D11_ecom_inclusive" in defects else (usd_amount > 500):
            fired.append("channel_ecom")

    # 6. velocity_review
    if (txn.txn_count_24h > 4) if "D13_velocity_review_strict" in defects \
            else (txn.txn_count_24h >= 4):
        fired.append("velocity_review")

    # 7. new_account
    if (txn.account_age_days <= 30) if "D12_new_account_inclusive" in defects \
            else (txn.account_age_days < 30):
        fired.append("new_account")

    # 8. night_hours
    if "D03_night_window_inverted" in defects:
        night = 0 <= txn.hour_of_day <= 5
    else:
        night = 22 <= txn.hour_of_day <= 23
    if night:
        fired.append("night_hours")

    # 9. high_risk_review
    risky_countries = {"NG"} if "D09_high_risk_missing_ru" in defects else {"NG", "RU"}
    if txn.country in risky_countries:
        fired.append("high_risk_review")

    # 10. new_payee
    if txn.is_new_payee:
        fired.append("new_payee")

    # 11. untrusted_device (STANDARD only)
    tier_ok = True
    if "D04_untrusted_device_no_tier" not in defects:
        tier_ok = txn.customer_tier in STANDARD_ONLY_TIERS
    if not txn.device_trusted and tier_ok:
        fired.append("untrusted_device")

    # 12. cross_border (STANDARD only)
    tier_ok = True
    if "D05_cross_border_no_tier" not in defects:
        tier_ok = txn.customer_tier in STANDARD_ONLY_TIERS
    if txn.is_cross_border and tier_ok:
        fired.append("cross_border")

    # 13. merchant_gift_country
    if txn.merchant_category == "GIFT_CNTRY":
        if (usd_amount > 1000) if "D08_gift_country_strict" in defects else (usd_amount >= 1000):
            fired.append("merchant_gift_country")

    # 14. foreign_large
    if txn.is_cross_border:
        if (usd_amount >= 5000) if "D07_foreign_large_inclusive" in defects else (usd_amount > 5000):
            fired.append("foreign_large")

    # 15. low_risk_auto_allow
    if "D10_auto_allow_over_broad" in defects:
        if usd_amount <= 200 and txn.device_trusted:
            fired.append("low_risk_auto_allow")
    else:
        signal = (
            txn.device_trusted
            or txn.customer_tier in ("VIP", "GOLD")
            or txn.is_new_payee is False
            or txn.country == "US"
        )
        if usd_amount < 200 and signal:
            fired.append("low_risk_auto_allow")

    return fired


SEVERITY = {
    "velocity_count": "BLOCK",
    "velocity_amount": "BLOCK",
    "high_value_band": "REVIEW",
    "block_threshold": "BLOCK",
    "channel_ecom": "BLOCK",
    "velocity_review": "REVIEW",
    "new_account": "REVIEW",
    "night_hours": "REVIEW",
    "high_risk_review": "REVIEW",
    "new_payee": "REVIEW",
    "untrusted_device": "BLOCK",
    "cross_border": "BLOCK",
    "merchant_gift_country": "BLOCK",
    "foreign_large": "REVIEW",
    "low_risk_auto_allow": "ALLOW",
}


def evaluate(txn: Txn, defects: frozenset[str] | set[str] = frozenset(DEFECTS)) -> Outcome:
    """Run the engine. Pass ``defects=()`` to get the corrected behaviour."""
    defects = frozenset(defects)
    usd_amount = _to_usd(txn.amount, txn.currency, defects)
    usd_sum = _to_usd(txn.amount_sum_24h, txn.currency, defects)
    fired = _fire(txn, usd_amount, usd_sum, defects)

    decision = "ALLOW"
    for rule_id in fired:
        sev = SEVERITY[rule_id]
        if SEVERITY_ORDER.index(sev) > SEVERITY_ORDER.index(decision):
            decision = sev
    return Outcome(decision, tuple(fired))
