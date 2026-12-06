"""Command line:

``generate``  write out/cases.json from the spec
``run``       execute the generated cases against the engine -> out/results.json
``report``    metrics, out/evidence.csv and out/EVIDENCE.md
``baseline``  the pre-tool way: a hand-written 10-scenario suite -> out/baseline.json
``all``       generate, run, report, baseline (the 10-minute path)
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .engine import DEFECTS
from .generator import Case, generate_cases
from .metrics import compute
from .runner import run_suite
from .spec import load_spec
from verifyperk_baseline import BASELINE, BUGS_KNOWN, baseline_failures
from .engine import evaluate

DEFAULT_SPEC = "fixtures/spec.json"
DEFAULT_OUT = "out"


def _load_cases(path: Path) -> list[Case]:
    from .model import Txn

    data = json.loads(path.read_text(encoding="utf-8"))
    return [Case(c["id"], Txn(**c["transaction"]), c["origin"], c.get("note", "")) for c in data["cases"]]


def _write_cases(path: Path, cases: list[Case]) -> None:
    path.write_text(
        json.dumps(
            {
                "note": "Generated cases. Expectations are NOT stored here: "
                        "the runner recomputes them from the spec on every run, "
                        "so a stale oracle cannot pass silently.",
                "count": len(cases),
                "cases": [c.as_dict() for c in cases],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _csv_report(path: Path, data: dict) -> None:
    m = data["metrics"]
    rows = [
        ("rules", m["rules"], "spec"),
        ("numeric boundary points", m["boundary_points"], "spec"),
        ("generated cases (accelerator)", m["generated_cases"], "generated"),
        ("hand-written txn = boundary x currency", m["hand_written_equivalent"], "hand"),
        ("planted defects", m["defects_planted"], "engine"),
        ("defects caught", m["defects_caught"], "local run"),
        ("defect coverage %", m["defect_coverage_pct"], "local run"),
        ("shipped engine failures", m["failures_shipped"], "local run"),
        ("passes on shipped engine", m["passes_shipped"], "local run"),
        ("distinct failure signatures", m["failure_signatures"], "local run"),
        ("failures after fix", m["failures_after_fix"], "local run"),
        ("avg non-default fields in minimal repro", m["minimal_fields_avg"], "local run"),
        ("generate+shrink seconds", m["generate_shrink_seconds"], "measured"),
        ("verify seconds", m["verify_seconds"], "measured"),
    ]
    lines = ["metric,value,source"]
    lines += [f'"{name}",{value},"{source}"' for name, value, source in rows]
    lines.append("")
    lines.append("defect,caught,case_count,origins,minimal_repro")
    for defect, info in data["attribution"].items():
        origins = ";".join(f"{k}:{v}" for k, v in info["origins"].items())
        repro = ";".join(f"{k}={v}" for k, v in info.get("minimal_repro", {}).items())
        lines.append(f'"{defect}",{info["caught"]},{info["case_count"]},"{origins}","{repro}"')
    lines.append("")
    lines.append("origin,cases,failed")
    for origin, info in data["by_origin_results"].items():
        lines.append(f'"{origin}",{info.get("total", 0)},{info.get("failed", 0)}')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _print_summary(data: dict) -> None:
    m = data["metrics"]
    print("\n=== VerifyPerk ============================================")
    print(f"spec rules                : {m['rules']}")
    print(f"generated cases           : {m['generated_cases']}  {m['by_origin']}")
    print(f"hand-written equivalent   : {m['hand_written_equivalent']} transactions (boundary x currency)")
    print(f"planted defects caught    : {m['defects_caught']}/{m['defects_planted']} ({m['defect_coverage_pct']}%)")
    print(f"shipped engine            : {m['failures_shipped']} failing / {m['generated_cases']} cases"
          f" ({m['failure_signatures']} distinct signatures)")
    print(f"after fix (defects=())    : {m['failures_after_fix']} failing / {m['generated_cases']} cases")
    print(f"minimal repro avg fields  : {m['minimal_fields_avg']}")
    print(f"generate+shrink / verify  : {m['generate_shrink_seconds']}s / {m['verify_seconds']}s")
    print("\nDefect coverage:")
    for defect, info in m["attribution"].items():
        mark = "CAUGHT" if info["caught"] else "MISSED"
        repro = ", ".join(f"{k}={v}" for k, v in info.get("minimal_repro", {}).items())
        print(f"  {mark:6} {defect:32} cases={info['case_count']:3}  {repro}")
    print("\nArtifacts: out/cases.json, out/results.json, out/evidence.csv, out/EVIDENCE.md\n")


def cmd_generate(args) -> list[Case]:
    t0 = time.perf_counter()
    spec = load_spec(args.spec)
    cases = generate_cases(spec, tuple(args.strategies), args.random_count, args.seed)
    elapsed = time.perf_counter() - t0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    _write_cases(out / "cases.json", cases)
    print(f"generate: {len(cases)} cases in {elapsed:.2f}s -> {out / 'cases.json'}")
    return cases


def cmd_run(args, cases: list[Case] | None = None) -> None:
    spec = load_spec(args.spec)
    if cases is None:
        cases = _load_cases(Path(args.out) / "cases.json")
    shipped = run_suite(spec, cases)
    fixed = run_suite(spec, cases, defects=frozenset(), shrink=False)
    _write_json(Path(args.out) / "results.json", {
        "shipped_defects": sorted(DEFECTS),
        "shipped_summary": {"cases": shipped.cases, "passed": shipped.passed,
                            "failed": len(shipped.failures)},
        "failures": [f.as_dict() for f in shipped.failures],
        "after_fix_summary": {"cases": fixed.cases, "passed": fixed.passed,
                              "failed": len(fixed.failures)},
    })
    print(f"run: {len(shipped.failures)} failing / {shipped.cases} cases, "
          f"{len(fixed.failures)} after fix -> {Path(args.out) / 'results.json'}")


def cmd_report(args, cases: list[Case] | None = None) -> dict:
    from .report import build_report

    spec = load_spec(args.spec)
    if cases is None:
        cases = _load_cases(Path(args.out) / "cases.json")
    data = compute(spec, cases, tuple(args.strategies))
    doc = {
        "shipped_defects": sorted(DEFECTS),
        "shipped_summary": {"cases": data["shipped"].cases,
                            "passed": data["shipped"].passed,
                            "failed": len(data["shipped"].failures)},
        "failures": [f.as_dict() for f in data["shipped"].failures],
        "attribution": data["metrics"]["attribution"],
    }
    out = Path(args.out)
    _write_json(out / "results.json", doc)
    _csv_report(out / "evidence.csv", {
        "metrics": data["metrics"],
        "attribution": data["metrics"]["attribution"],
        "by_origin_results": data["metrics"]["by_origin_results"],
    })
    data["spec"] = spec
    (out / "EVIDENCE.md").write_text(build_report(data), encoding="utf-8")
    _print_summary(data)
    return data


def cmd_baseline(args) -> dict:
    t0 = time.perf_counter()
    # A variant = the engine with one planted defect (or none / all).
    variants = [frozenset({d}) for d in sorted(DEFECTS)] + [frozenset(), frozenset(DEFECTS)]
    failing_variants = [v for v in variants if baseline_failures(v)]
    elapsed = time.perf_counter() - t0
    misses = []
    for defect in sorted(BUGS_KNOWN):
        caught_by_hand = any(
            evaluate(txn, frozenset()).decision != evaluate(txn, frozenset({defect})).decision
            for _, txn, _ in BASELINE
        )
        if not caught_by_hand:
            misses.append(defect)

    payload = {
        "scenarios": len(BASELINE),
        "failing_on_variants": len(failing_variants),
        "variants_checked": len(variants),
        "known_bugs_expected": len(BUGS_KNOWN),
        "known_bugs_not_caught": misses,
        "known_bugs_caught": len(BUGS_KNOWN) - len(misses),
        "seconds": round(elapsed, 2),
    }
    _write_json(Path(args.out) / "baseline.json", payload)
    print(f"baseline: {payload['scenarios']} hand-written scenarios catch "
          f"{payload['failing_on_variants']}/{payload['variants_checked']} engine variants; "
          f"known bugs caught {payload['known_bugs_caught']}/{payload['known_bugs_expected']}")
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="verifyperk", description=__doc__)
    ap.add_argument("--spec", default=DEFAULT_SPEC)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--random-count", type=int, default=240)
    ap.add_argument("--strategies", default="boundary,random,risk_ranked",
                    help="comma separated: boundary,random,risk_ranked,llm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("generate", "write out/cases.json"),
        ("run", "execute cases -> out/results.json"),
        ("report", "metrics + evidence.csv + EVIDENCE.md"),
        ("baseline", "the pre-tool hand-written suite -> out/baseline.json"),
        ("all", "generate, run, report, baseline (the 10-minute path)"),
    ):
        sub.add_parser(name, help=help_text)
    args = ap.parse_args(argv)
    args.strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    Path(args.out).mkdir(parents=True, exist_ok=True)

    if args.cmd == "generate":
        cmd_generate(args)
    elif args.cmd == "run":
        cmd_run(args)
    elif args.cmd == "report":
        cmd_report(args)
    elif args.cmd == "baseline":
        cmd_baseline(args)
    elif args.cmd == "all":
        cases = cmd_generate(args)
        cmd_run(args, cases)
        cmd_report(args, cases)
        cmd_baseline(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
