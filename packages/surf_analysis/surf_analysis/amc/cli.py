"""Local AMC tools. The benchmark never acquires a receiver."""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import Config, known
from .report import render_report

Record = dict[str, Any]


def export(folder: Path, results: Record, models: list[Record]) -> None:
    (folder / "report.html").write_text(render_report(results), encoding="utf-8")
    (folder / "results.json").write_text(json.dumps(results, allow_nan=False, indent=2))
    with (folder / "comparison.csv").open("w", newline="") as csvfile:
        fields: tuple[str, ...] = (
            "model",
            "model_version",
            "scope",
            "count",
            "known",
            "accuracy",
            "always_unknown_accuracy",
            "raw_accuracy",
            "balanced_accuracy",
            "macro_f1",
            "top3",
            "coverage",
            "selective_accuracy",
            "accepted_known",
            "accepted_unsupported",
            "accepted_family_accuracy",
            "overlap_cases",
            "overlap_hits",
            "overlap_selective_accuracy",
            "overlap_accuracy",
            "overlap_always_unknown_accuracy",
            "correct_classifications",
            "wrong_classifications",
            "unknown_recall",
            "false_accept_rate",
            "ece",
            "load_ms",
            "cold_ms",
            "parameters",
            "checkpoint_bytes",
            "peak_rss_mb",
            "incremental_rss_mb",
            "batch_size",
            "median_ms",
            "p95_ms",
            "model_ms",
            "preprocessing_ms",
            "throughput",
            "cpu_percent",
        )
        writer = csv.DictWriter(
            csvfile, fieldnames=fields, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        for m in results["models"]:
            for scope, metrics in m["comparisons"].items():
                for batch in m["batches"]:
                    writer.writerow({**m, "scope": scope, **metrics, **batch})
    with (folder / "cases.csv").open("w", newline="") as csvfile:
        fields = (
            "model",
            "model_version",
            "truth",
            "snr",
            "snr_key",
            "trial",
            "status",
            "reason",
            "modulation",
            "family",
            "confidence",
            "entropy",
            "agreement",
            "margin",
            "inference_ms",
            "windows_evaluated",
            "probabilities",
        )
        writer = csv.DictWriter(
            csvfile, fieldnames=fields, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        for m in models:
            for row in m["cases"]:
                writer.writerow({**row, "probabilities": json.dumps(row["probabilities"])})
    print(folder / "report.html")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="surf-amc", description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("list-models")
    known.add_arguments(commands.add_parser("evaluate"))
    for name in ("download", "benchmark", "compare"):
        sub = commands.add_parser(name)
        group = sub.add_mutually_exclusive_group(required=name == "download")
        group.add_argument("--model", action="append", help="Registered adapter, repeatable")
        group.add_argument("--all", action="store_true")
        if name != "download":
            sub.add_argument("--profile", choices=("smoke", "quick", "full"), default="quick")
            sub.add_argument("--seed", type=int, default=20261223)
            sub.add_argument("--output-dir", type=Path, help="Default .surf/amc/PROFILE")
        if name == "benchmark":
            sub.add_argument("--download", action="store_true", help="Fetch missing pinned weights")
            sub.add_argument("--fresh", action="store_true", help="Remeasure completed cases")
    return p


def run(args: argparse.Namespace) -> int:
    if args.command == "evaluate":
        print(json.dumps(known.run(args), allow_nan=False, indent=2))
        return 0
    from .registry import MODELS

    if args.command == "list-models":
        for name, cls in MODELS.items():
            state = "cached" if all(a.path.is_file() for a in cls.artifacts) else "missing"
            print(
                f"{name}  {cls.version}  {len(cls.labels)} classes  "
                f"{cls.window_size} samples  {sum(a.size for a in cls.artifacts)} bytes  {state}"
            )
        return 0
    names = list(dict.fromkeys(args.model or ()))
    if args.all or (args.command == "compare" and not names):
        names = list(MODELS)
    if not names:
        names = [Config.from_env().model]
    for name in names:
        if name not in MODELS:
            raise ValueError(f"unregistered model {name}")
    if args.command == "download":
        for name in names:
            for artifact in MODELS[name].artifacts:
                artifact.download()
            print(f"{name} verified")
        return 0

    from .benchmark import compare, completed_runs, key, plan, run_model

    folder = args.output_dir or Path(".surf/amc") / args.profile
    cache = folder / "runs"
    cache.mkdir(parents=True, exist_ok=True)
    errors: dict[str, str] = {}
    models: list[Record] = []
    if args.command == "compare":
        models = completed_runs(cache, names, args.profile, args.seed)
        if args.model or args.all:
            for missing in set(names) - {m["model"] for m in models}:
                errors[missing] = "No matching completed run in this environment"
        names = []
    for name in names:
        cfg = replace(Config.from_env(name), enabled=True)
        spec = plan(cfg, args.profile, args.seed)
        path = cache / (key(spec) + ".json")
        try:
            fresh = args.fresh
            if not path.exists() or fresh:
                for item in MODELS[name].artifacts:
                    if args.download:
                        item.download()
                    elif not item.path.is_file():
                        raise FileNotFoundError("missing checkpoint, use --download")
            action = "measuring" if fresh or not path.exists() else "reusing"
            print(action, name, flush=True)
            models.append(run_model(spec, cache, fresh))
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            errors[name] = str(exc)
            print(name, errors[name], file=sys.stderr)
    if not models:
        raise ValueError("no completed benchmarks for these settings")
    export(folder, compare(models, errors, args.profile, args.seed), models)
    return int(bool(errors))


def main() -> int:
    args = parser().parse_args()
    try:
        return run(args)
    except ImportError as exc:
        print(f"Missing {exc.name}. Run uv sync --frozen --group amc.", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"AMC error: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
