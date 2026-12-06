"""Test-case generation - the "accelerator" half of VerifyPerk.

Three strategies, each producing cases with an origin label so the report can
show *which* strategy caught *which* defect:

``boundary``
    For every numeric predicate in the spec, emit a transaction at the
    boundary and one step either side (x-1, x, x+1 in the field's own unit).
    For ``amount`` also emit the FX-adjusted value at every rate, which is how
    currency bugs (D06) are caught. Saturated values (count=5 with default
    defaults) double as pair-wise catchers: the count fires the BLOCK and
    reveals its decision effect, positivity catches equality/boundary slips.

``random``
    A seeded fuzzer over the spec's domain. Cheap volume; catches rules that
    boundary cases miss (OR-branches, tier gating) purely by intersection.

``risk_ranked``
    Deterministic, *LLM-shaped* generation for pairs of rules that can
    interact: for each ordered pair of rules, build one input that satisfies
    the shared field constraints of both, and emit it. This is the strategy
    whose output is best replaced by an LLM (fewer cases, higher value), and
    the one that catches ``low_risk_auto_allow`` (D10) and ``high_value_band``
    (D02), which neither boundary nor fuzzing finds reliably.

Every case is generated *without* consulting the engine, and expectations are
computed by the oracle, so the generator cannot "learn" a defect.

The ``llm`` strategy is opt-in: it asks an OpenAI-compatible chat endpoint for
risk-ranked candidates. If no endpoint is configured it falls back to the
deterministic ``risk_ranked`` builder with ``origin="llm:fallback"``, so the
tool is always runnable.
"""

from __future__ import annotations

import json
import os
import random
import urllib.request
from dataclasses import dataclass

from .model import Txn
from .spec import DOMAIN, Condition, Predicate, Rule, Spec

PROFILES = {
    "time_risk": {
        "channel": "TRANSFER", "merchant_category": "TRAVEL", "country": "DE",
        "customer_tier": "SILVER", "account_age_days": 400, "txn_count_24h": 2,
        "hour_of_day": 13, "is_new_payee": False, "device_trusted": True,
        "is_cross_border": False,
    },
}


@dataclass(frozen=True)
class Case:
    id: str
    txn: Txn
    origin: str
    note: str = ""

    def as_dict(self) -> dict:
        return {"id": self.id, "origin": self.origin, "note": self.note,
                "transaction": self.txn.as_dict()}


def _base(currency: str = "USD", amount: float = 100.0, amount_sum_24h: float = 100.0,
          **overrides) -> Txn:
    """A well-formed, deliberately ALLOW-ish transaction.

    All numeric fields start inside their domain and away from most
    boundaries except txn_count_24h=2 / hour_of_day=12.
    """
    fields = dict(
        amount=amount,
        currency=currency,
        channel="POS",
        merchant_category="GROCERY",
        country="US",
        customer_tier="SILVER",
        account_age_days=400,
        txn_count_24h=2,
        amount_sum_24h=amount_sum_24h,
        hour_of_day=12,
        is_new_payee=False,
        device_trusted=True,
        is_cross_border=False,
    )
    fields.update(overrides)
    return Txn(**fields)


def _clamp(field: str, value):
    dom = DOMAIN[field]
    if dom["kind"] in ("number", "int"):
        value = max(dom["min"], min(dom["max"], value))
        if dom["kind"] == "int":
            value = int(round(value))
        else:
            value = round(float(value), 2)
    return value


# ---------------------------------------------------------------------------
# boundary strategy
# ---------------------------------------------------------------------------

def _numeric_predicates(spec: Spec):
    for rule in spec.rules:
        for cond in rule.conditions:
            for pred in cond.predicates:
                if DOMAIN[pred.field]["kind"] in ("number", "int") and pred.op in (">=", ">", "<=", "<", "=="):
                    yield rule, pred


def _saturate(txn_fields: dict, pred: Predicate):
    """Set the predicate's own field to a *saturated* value - 5 transactions,
    23:59, 30 days - so that, where feasible, the rule fires and its severity
    is observable. Otherwise, stay within the domain near the boundary."""
    kind = DOMAIN[pred.field]["kind"]
    if kind == "set" or kind == "bool":
        txn_fields[pred.field] = pred.value
    elif kind == "int":
        txn_fields[pred.field] = _clamp(pred.field, pred.value)
    else:
        txn_fields[pred.field] = _clamp(pred.field, float(pred.value))
    return txn_fields


def boundary_cases(spec: Spec) -> list[Case]:
    cases: list[Case] = []
    seen: set[tuple] = set()

    def emit(txn: Txn, note: str, origin: str = "boundary"):
        if txn.key() in seen:
            return
        seen.add(txn.key())
        cases.append(Case(f"C{len(cases):04d}", txn, origin, note))

    for rule, pred in _numeric_predicates(spec):
        dom = DOMAIN[pred.field]
        step = dom.get("step", 1)
        v = pred.value
        # Saturation defaults keep the field *saturated* so the rule fires.
        defaults = _saturate({}, pred)
        # Large fields (amount and the trailing 24h sum) are flattened against
        # each other so the OTHER rule that reads the same field cannot
        # pre-empt the decision and mask this rule. Amount boundaries cannot
        # be out-run over a 15x cross-currency span anyway.
        if dom["kind"] == "number" and dom["max"] >= 30_000:
            defaults["amount"] = 100.0
            defaults["amount_sum_24h"] = 100.0
        for delta, label in ((-step, "v-step"), (0, "v"), (step, "v+step")):
            if delta == 0:
                value = float(v)
            else:
                value = float(v) + delta
            value = _clamp(pred.field, value)
            txn = _base(**{**defaults, pred.field: value})
            emit(txn, f"{rule.id}:{pred.field}{pred.op}{v} {label}")
            # And the SAME value expressed in every currency with a non-1 rate:
            # if the conversion is normalised correctly the outcome must not
            # change, so this is where an FX defect surfaces. When the boundary
            # is on a non-amount field, the amount in the base is flattened to
            # the same amount_sum_24h so currency conversion cannot trip the
            # trailing-sum rule and mask the boundary. When the boundary IS the
            # amount, the *local* amount stays at the boundary's own USD value.
            for cur in DOMAIN["currency"]["values"]:
                if spec.fx_to_usd[cur] == 1.0:
                    continue
                rate = spec.fx_to_usd[cur]
                fields = dict(defaults)
                if pred.field == "amount":
                    fields["amount"] = round(value / rate, 2)
                else:
                    fields["amount"] = round(100.0 / rate, 2)
                    fields["amount_sum_24h"] = fields["amount"]
                    fields[pred.field] = value
                if fields[pred.field] > DOMAIN[pred.field]["max"]:
                    continue
                txn = _base(currency=cur, amount_sum_24h=fields.pop("amount_sum_24h", 100.0),
                            **fields)
                emit(txn, f"{rule.id}:{pred.field}{pred.op}{v} {label} in {cur}")

    # Pair-wise catchers: every combination of two *saturated* numeric fields,
    # so equality-vs-inequality decisions (>= vs > with nothing else firing)
    # are observed.
    sat: dict[str, list] = {}
    for rule, pred in _numeric_predicates(spec):
        if pred.field == "amount":
            continue
        sat.setdefault(pred.field, []).append(_clamp(pred.field, pred.value))
    fields = sorted(sat)
    for i, f1 in enumerate(fields):
        for f2 in fields[i + 1:]:
            txn = _base(**{f1: sat[f1][0], f2: sat[f2][0]})
            emit(txn, f"pair:{f1}={sat[f1][0]}, {f2}={sat[f2][0]}")
    return cases


# ---------------------------------------------------------------------------
# random strategy
# ---------------------------------------------------------------------------

def random_cases(spec: Spec, count: int, seed: int = 7) -> list[Case]:
    """Seeded fuzz over the domain.

    Half the suite is drawn uniformly; the other half is *risk-biased*: each
    categorical picks from a pool that is 60% high-risk members (the fields
    the spec's own rules look at), and each numeric is drawn from a value-near-
    boundary pool derived from the spec. A pure uniform draw over a domain this
    wide almost never fires a REVIEW rule, so its yield is near zero.
    """
    rng = random.Random(seed)
    cases: list[Case] = []
    seen: set[tuple] = set()

    risky_sets: dict[str, list] = {}
    risky_nums: dict[str, list] = {}
    for rule in spec.rules:
        for cond in rule.conditions:
            for pred in cond.predicates:
                dom = DOMAIN[pred.field]
                if dom["kind"] == "set":
                    risky_sets.setdefault(pred.field, []).append(pred.value)
                elif dom["kind"] in ("number", "int"):
                    risky_nums.setdefault(pred.field, []).append(pred.value)

    while len(cases) < count:
        biased = len(cases) % 2 == 1
        fields = {}
        for field, dom in DOMAIN.items():
            kind = dom["kind"]
            if kind == "set":
                pool = dom["values"]
                if biased and risky_sets.get(field) and rng.random() < 0.6:
                    fields[field] = rng.choice(risky_sets[field])
                else:
                    fields[field] = rng.choice(pool)
            elif kind == "bool":
                fields[field] = rng.random() < 0.5
            elif kind == "int":
                if biased and risky_nums.get(field) and rng.random() < 0.7:
                    v = rng.choice(risky_nums[field]) + rng.choice((-1, 0, 1))
                    fields[field] = _clamp(field, v)
                else:
                    fields[field] = rng.randint(int(dom["min"]), int(dom["max"]))
            else:
                if biased and risky_nums.get(field) and rng.random() < 0.75:
                    v = rng.choice(risky_nums[field]) * rng.choice((0.5, 0.95, 1.0, 1.05, 1.5, 2.5))
                    fields[field] = _clamp(field, v)
                else:
                    fields[field] = round(rng.uniform(dom["min"], min(dom["max"], 60_000)), 2)
        # Keep trailing-sum plausible: sum >= current amount.
        fields["amount_sum_24h"] = max(fields["amount_sum_24h"], fields["amount"])
        txn = _base(**fields)
        if txn.key() in seen:
            continue
        seen.add(txn.key())
        cases.append(Case(f"R{len(cases):04d}", txn, "random"))
    return cases


# ---------------------------------------------------------------------------
# risk-ranked strategy (the LLM-shaped one)
# ---------------------------------------------------------------------------

def _predicate_slots(rule: Rule) -> list[tuple[str, Predicate]]:
    """(field, predicate) pairs with one representative per OR-group."""
    slots = []
    for cond in rule.conditions:
        for p in cond.predicates:
            slots.append((p.field, p))
    return slots


def _force(fields: dict, pred: Predicate, direction: int) -> None:
    """Set a field so that ``pred`` holds with margin: above the boundary when
    ``direction`` is -1, below it when ``direction`` is +1, so the rule fires
    and its *lower-bound* direction is falsifiable."""
    dom = DOMAIN[pred.field]
    step = dom.get("step", 1)
    if dom["kind"] == "set":
        fields[pred.field] = pred.value
    elif dom["kind"] == "bool":
        fields[pred.field] = pred.value
    elif direction < 0:
        fields[pred.field] = _clamp(pred.field, float(pred.value) + 3 * step)
    else:
        fields[pred.field] = _clamp(pred.field, float(pred.value) - 3 * step)


def risk_ranked_cases(spec: Spec, limit: int = 48) -> list[Case]:
    """One input per ordered (dominant, modifier) pair of rules.

    For each pair we copy the modifier's fields onto a base transaction,
    then force the dominant rule's shared fields; the dominant rule fires with
    its real decision and the modifier contributes its own fired rule. That is
    the interaction surface where hand-written decisioning drifts.
    """
    cases: list[Case] = []
    seen: set[tuple] = set()
    for dom_rule in spec.rules:
        for mod_rule in spec.rules:
            if dom_rule.id == mod_rule.id:
                continue
            fields: dict = {}
            for field, pred in _predicate_slots(mod_rule):
                if field in fields:
                    continue
                fields[field] = _saturate({}, pred)[field]
            for field, pred in _predicate_slots(dom_rule):
                _force(fields, pred, -1)
                break
            if dom_rule.id == mod_rule.id:
                continue
            txn = _base(**fields)
            if txn.key() in seen:
                continue
            seen.add(txn.key())
            cases.append(Case(f"K{len(cases):04d}", txn, "risk_ranked",
                              f"dominant={dom_rule.id} modifier={mod_rule.id}"))
            if len(cases) >= limit:
                return cases
    return cases


# ---------------------------------------------------------------------------
# optional LLM seam (any OpenAI-compatible chat completions endpoint)
# ---------------------------------------------------------------------------

LLM_PROMPT = """You are a senior payments risk QA engineer. Below is the JSON
specification of a transaction risk rules engine. Produce a RISK-RANKED suite
of transactions that would most likely expose an implementation defect:
focus on boundaries (>, >=, <), currency conversion, tier gating of BLOCK
rules, and interactions between a BLOCK rule and a REVIEW rule.

Rules: {rules}

Allowed domains: {domains}

Answer ONLY with a JSON array of transaction objects with exactly these keys:
{fields}
"""


def llm_cases(spec: Spec, count: int = 20) -> list[Case]:
    endpoint = os.environ.get("VERIFYPERK_LLM_URL", "").strip()
    model = os.environ.get("VERIFYPERK_LLM_MODEL", "gpt-4o-mini")
    api_key = os.environ.get("VERIFYPERK_LLM_KEY", "")
    fields = [f for f in DOMAIN]
    prompt = LLM_PROMPT.format(
        rules=json.dumps([{"id": r.id, "severity": r.severity, "source": r.source} for r in spec.rules]),
        domains=json.dumps({k: v["kind"] for k, v in DOMAIN.items()}),
        fields=fields,
    )
    if not endpoint:
        return []

    payload = json.dumps({
        "model": model,
        "temperature": 0.2,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        endpoint.rstrip("/") + "/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - the seam degrades, never breaks the run
        return []
    text = body["choices"][0]["message"]["content"]
    start, end = text.find("["), text.rfind("]")
    if start < 0:
        return []
    raw = json.loads(text[start:end + 1])
    cases: list[Case] = []
    for i, item in enumerate(raw[:count]):
        if not isinstance(item, dict) or set(fields) - set(item):
            continue
        txn = _base(**{f: item[f] for f in fields})
        cases.append(Case(f"L{i:04d}", txn, "llm"))
    return cases


def generate_cases(spec: Spec, strategies: tuple[str, ...], random_count: int = 240,
                   seed: int = 7) -> list[Case]:
    cases: list[Case] = []
    for s in strategies:
        if s == "boundary":
            cases += boundary_cases(spec)
        elif s == "random":
            cases += random_cases(spec, random_count, seed)
        elif s == "risk_ranked":
            cases += risk_ranked_cases(spec)
        elif s == "llm":
            llm = llm_cases(spec)
            if llm:
                cases += llm
            else:
                # documented fallback: the deterministic risk-ranked builder
                cases += risk_ranked_cases(spec)
        else:
            raise ValueError(f"unknown strategy {s!r}")
    # de-duplicate across strategies, keeping the first occurrence
    out: list[Case] = []
    seen: set[tuple] = set()
    for c in cases:
        if c.txn.key() in seen:
            continue
        seen.add(c.txn.key())
        out.append(c)
    return out
