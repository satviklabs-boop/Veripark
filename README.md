# VerifyPerk

**An AI-assisted test accelerator for a bank's transaction risk rules engine.**

You point it at the risk spec. It writes a test suite that would take a person
days to write by hand, runs it against the engine, and shrinks every failure
to the smallest input that reproduces it. It is built for the version of this
problem I have actually lived: a 15-rule decisioning service, a sprint's
worth of tests, and a boundary bug that a green suite never saw.

**Repository:** <https://github.com/satviklabs-boop/Veripark>

Python 3.10+. Standard library only, no install step. Clone and run:

```powershell
git clone https://github.com/satviklabs-boop/Veripark.git
cd Veripark
python -m verifyperk.cli all
```

---

## 1. Problem statement

**Who has it:** a payments/fraud-risk team shipping a *rules engine* - a
service that turns a transaction into `ALLOW` / `REVIEW` / `BLOCK` by running
it through a stack of thresholds, categorical rules and tier gates.

**What the problem is:** the rules do not fail loudly. They fail at the edges.
`amount > 10000` vs `amount >= 10000`; a band that should be closed at 25 000
but is open; a block rule that someone forgot to gate to `STANDARD`-tier
customers; an FX rate cached at `0.12` instead of `0.012`, so an INR customer
is blocked at ₹600 instead of ₹5 800. Every one of these passes a suite written
by a person picking one example per rule, because the example sits in the
middle of the rule, not on its edge.

**How it was handled before this tool:** by hand, scenario by scenario.

- A test engineer reads the spec, writes one happy-path transaction per rule,
  and hand-derives the expected decision. That is **13 scenarios** for this
  spec, and it is what the file `verifyperk_baseline.py` reproduces - the
  honest "before" used for the measurements below.
- Boundary coverage is a *different* discipline that usually does not happen:
  for each numeric boundary you want a transaction at `v`, `v-1` and `v+1`, and
  because the threshold tables are quoted in USD you need each of those in each
  currency. That is **157 transactions** for this spec, each needing a
  hand-derived expectation, and every expectation is a place a human can make
  the same mistake the engine made (*the oracle bug*).
- The suite asserts the decision only. It cannot see that a rule fired when it
  should not have, whose severity happens to be masked by another rule.
- When something fails, a 13-field transaction is triaged by hand to work out
  which field mattered.

AI makes the writing fast but does not make it safe: an LLM that writes both
the test and the expectation has the same blind spot as a human who wrote both.
So the accelerator is built around **a spec-derived oracle that no generator
consults**, not around the model.

## 2. What VerifyPerk does

```
fixtures/spec.json  ──►  generators  ──►  cases.json  ──►  oracle (spec) ──►  compare ──►  minimise ──►  EVIDENCE.md
                                    └──►  engine (system under test) ──┘
```

- **One machine-readable spec** (`fixtures/spec.json`) is the only source of
  truth. Thresholds, operators, tier gates and reference FX rates live in it.
- **The oracle** (`verifyperk/interpreter.py`) is a tiny data-driven fold over
  that spec. It never touches the engine. It is reviewed once, by a human.
- **Three generators** (`verifyperk/generator.py`), each labelled by origin:
  - `boundary` - `v-1 / v / v+1` for every numeric predicate, in every
    currency, plus pair-wise catchers for equality-vs-inequality slips.
  - `random` - seeded fuzz; half uniform, half risk-biased toward the spec's
    own boundaries and high-risk parameters, so it actually fires REVIEW rules.
  - `risk_ranked` - one input per ordered pair of rules that can interact. This
    is the *LLM-shaped* strategy: it is the one to replace with a model, because
    it wants judgement about which two rules collide, not volume.
- **The runner** (`verifyperk/runner.py`) compares the oracle with the engine on
  *both* the decision and the fired-rule set, then shrinks each failure by
  delta-debugging towards a neutral transaction (2-4 non-default fields).
- **Attribution** (`verifyperk/metrics.py`) runs each planted defect in
  isolation, so "was this defect caught?" has a real answer, not an opinion.
- **The LLM seam** is opt-in: set `VERIFYPERK_LLM_URL` to any OpenAI-compatible
  endpoint and `--strategies ...,llm` asks the model for risk-ranked candidates.
  Without it, the deterministic risk-ranked generator is used, so everything
  below runs offline and reproduces exactly.

## 3. Run it in under 10 minutes

No dependencies. From the folder containing this README:

```powershell
python -m verifyperk.cli all
```

That's it. Expect something like:

```
generate: 404 cases in 0.01s -> out/cases.json
run: 276 failing / 404 cases, 0 after fix -> out/results.json
=== VerifyPerk ============================================
spec rules                : 15
generated cases           : 404  {'boundary': 116, 'random': 240, 'risk_ranked': 48}
hand-written equivalent   : 157 transactions (boundary x currency)
planted defects caught    : 13/13 (100.0%)
shipped engine            : 276 failing / 404 cases (13 distinct signatures)
after fix (defects=())    : 0 failing / 404 cases
minimal repro avg fields  : 1.07
...
baseline: 13 hand-written scenarios catch 3/15 engine variants; known bugs caught 2/13
```

Steps individually, and the self-tests (9 tests, ~0.1 s):

```powershell
python -m verifyperk.cli generate
python -m verifyperk.cli run
python -m verifyperk.cli report
python -m verifyperk.cli baseline
python -m unittest discover -s tests -v
```

Smoke-test one transaction through the oracle and the engine. The sample is
deliberately clean, so both agree (`ALLOW`); set `"channel": "ECOM"` with the
amount above 500 to see both return a `BLOCK`:

```powershell
python -c "import json; from verifyperk.spec import load_spec; from verifyperk.model import Txn; from verifyperk.interpreter import oracle; from verifyperk.engine import evaluate; t=Txn(**json.load(open('fixtures/SAMPLE_INPUT.json'))['transaction']); print('oracle', oracle(load_spec('fixtures/spec.json'), t).as_dict()); print('engine', evaluate(t).as_dict())"
```

The engine's input shape is exactly the 13-field object in
`fixtures/SAMPLE_INPUT.json`.

Artifacts land in `out/`:

| file | what it is |
|---|---|
| `cases.json` | the generated suite (transactions only - expectations are recomputed every run) |
| `results.json` | every failure with full and minimal diff |
| `evidence.csv` | the metrics table, machine-readable |
| `EVIDENCE.md` | the report, with one minimal repro per defect |
| `baseline.json` | the hand-written suite's score |

**What the system under test is:** `verifyperk/engine.py` - a hand-written
decisioning engine with 13 planted defects, each one a real failure mode (off-by-one
boundaries, inverted window, missing tier gate, missed OR branch, stale FX).
`evaluate(txn, defects=())` gives the corrected engine, so the same run shows
"276 failing" and "0 failing after fix" without touching code.

## 4. Evidence that it helps

All numbers from one run of `python -m verifyperk.cli all` on this repo
(`out/evidence.csv`, `out/baseline.json`). Reproduce with one command.

| metric | hand-written baseline | VerifyPerk | how measured |
|---|---|---|---|
| test transactions to author | 13 (each with a hand-derived expectation) | 404 generated, 0 expectations authored | counting files |
| defect boundaries covered (`v-1/v/v+1` x currency) | 0 | 116 boundary cases | `cases.json` by origin |
| of 13 known defects, caught | **2 (15%)** | **13 (100%)** | engine run per defect, in isolation |
| engine variants detected (single defect / all defects / clean) | 3 of 15 | 15 of 15 | `baseline.json` vs `metrics.defects_caught` |
| false failures on the *correct* engine | 0 | 0 | corrected engine == oracle on all 404 cases (pinned by a test) |
| distinct failure signatures reported | - | 13 | one per planted defect |
| human effort per failure | read a 13-field transaction | **1.07 non-default fields** on average | delta-debugging shrinker |
| generate + shrink + verify time | - | **0.10 s total** | wall clock |

The headline: the same 15-rule spec, the same engine, the same green "looks
fine" hand suite - and the accelerator finds 11 defects the hand suite never
saw, with a reproduction one line long. What would have been days of
case-writing is 0.1 s, and what a human reviewer gets handed is not a
transcript but a minimal input.

The per-defect table (from `out/EVIDENCE.md`) is the part worth reading:

| defect | minimal input | decision oracle -> engine |
|---|---|---|
| `D01_velocity_count_off_by_one` | `txn_count_24h=5` | REVIEW -> BLOCK |
| `D02_high_value_band_strict` | `amount=25000.0` | REVIEW -> ALLOW |
| `D03_night_window_inverted` | `hour_of_day=22` | REVIEW -> ALLOW |
| `D04_untrusted_device_no_tier` | `device_trusted=False` | ALLOW -> BLOCK |
| `D05_cross_border_no_tier` | `is_cross_border=True` | ALLOW -> BLOCK |
| `D06_inr_fx_stale` | `amount=8333.33, currency=INR` | *rule delta only* |
| `D07_foreign_large_inclusive` | `amount=5000.0, is_cross_border=True` | ALLOW -> REVIEW |
| `D08_gift_country_strict` | `amount=1000.0, merchant_category=GIFT_CNTRY` | BLOCK -> ALLOW |
| `D09_high_risk_missing_ru` | `country=RU` | REVIEW -> ALLOW |
| `D10_auto_allow_over_broad` | `amount=200.0` | *rule delta only* |
| `D11_ecom_inclusive` | `amount=500.0, channel=ECOM` | ALLOW -> BLOCK |
| `D12_new_account_inclusive` | `account_age_days=30` | ALLOW -> REVIEW |
| `D13_velocity_review_strict` | `txn_count_24h=4` | REVIEW -> ALLOW |

## 5. Limits and risks, and what I would change before a bank uses it

- **The oracle is the spec, not the system.** If `fixtures/spec.json` is wrong,
  VerifyPerk asserts the wrong thing with great confidence. The spec must be a
  governed artefact owned by the risk product owner, versioned, and reviewed
  by a human who understands the business intent. This is the single biggest
  risk, and it is why the tool is built *around* the spec rather than around
  a model's idea of the spec.
- **Black-box only.** It tests inputs and outputs. It cannot prove internal
  invariants and it will not see defects that only appear under the real
  orchestrator: retries, idempotency keys, concurrency, a different FX snapshot
  than the one pinned in the spec, or the interaction with a downstream
  case-management system.
- **Planted defects are a calibration fixture, not evidence about the real
  engine.** "100% caught" says the suite detects these 13 known failure modes.
  It does not say the engine has no others. Real engines are buggy in ways I
  did not plant.
- **Rule-set equality is a policy choice.** The tool fails a case when either
  the decision *or* the fired-rule set changes. A team that only cares about the
  decision can loosen it; a team that does will under-test.
- **Severity ordering is definitional, not testable.** "REVIEW escalates
  BLOCK" cannot be inferred from examples; the spec has to say so.
- **The LLM seam is untrusted by design.** With an endpoint configured, the
  model proposes transactions; the oracle still decides what is correct, and an
  LLM case that disagrees with the oracle is *reported*, never auto-corrected.
  I have not run it against a production-grade model here, so no LLM-specific
  metric is claimed - the reproducible evidence above is all deterministic.
- **Volume is not coverage.** The 404 cases are de-duplicated and targeted;
  they are not proof over the input space. Confidence comes from boundary +
  risk-ranked structure, not case count.
- **Before real use I would:** (1) make the spec schema-validated and diffed in
  CI so a threshold change is a reviewable event; (2) generate expectations
  only from the oracle and additionally require a *second independent* reviewer
  for the oracle itself; (3) add property-based invariants (monotonicity of
  severity, FX neutrality); (4) wire it to the real service over HTTP so the
  fixture engine is replaced by the actual system under test, keeping this repo
  as the reference oracle and fixture.

## 6. Layout

```
fixtures/
  spec.json            the machine-readable risk spec (single source of truth)
  SAMPLE_INPUT.json    one transaction, for smoke tests
verifyperk/
  spec.py              spec parsing; OR-groups, unconditional rules, FX normalisation
  model.py             Txn / Outcome, severity order, failure definition
  interpreter.py       the oracle (data-driven fold over the spec)
  engine.py            the system under test + 13 planted defects
  generator.py         boundary / random / risk_ranked, plus the LLM seam
  runner.py            execution, delta-debugging shrinker, per-defect attribution
  metrics.py           local-data metrics
  report.py            EVIDENCE.md rendering
  cli.py               generate | run | report | baseline | all
verifyperk_baseline.py the hand-written "before" suite
tests/                 9 self-tests pinning the invariants above
```
