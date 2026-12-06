"""Reference interpreter: the oracle.

This is *not* the system under test. It is the smallest program that
implements ``spec.py``'s semantics over the spec JSON. Keeping it boring is
deliberate: the oracle is reviewed by a human once, whereas generated
expectations are reviewed by nobody, so the oracle must be the thing that is
simplest to trust.

Note what it does NOT do: it never reads ``engine.py``. The production engine
is hand-written decisioning code with its own threshold tables, FX cache and
tier gating; the oracle is a data-driven fold over the spec. They can only
agree if both match the spec - which is exactly the property we want to test.
"""

from __future__ import annotations

from .model import Outcome, Txn
from .spec import SEVERITY_ORDER, Spec


def oracle(spec: Spec, txn: Txn) -> Outcome:
    normalised = spec.normalise(txn)
    fired = tuple(spec.fired_rules(normalised))
    decision = "ALLOW"
    for rule in spec.rules:
        if rule.id in fired and SEVERITY_ORDER.index(rule.severity) > SEVERITY_ORDER.index(decision):
            decision = rule.severity
    return Outcome(decision, fired)
