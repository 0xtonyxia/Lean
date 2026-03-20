#!/usr/bin/env python3.11
"""
Run a Lean backtest and collect all output into:
    <repo>/output/<strategy_name>-<YYYYMMDD_HHMMSS>/

Automatically:
  1. Creates a timestamped output directory
  2. Invokes the Lean engine with --results-destination-folder
  3. Generates an interactive HTML report from the JSON results
  4. Prints a summary with file locations

Usage:
    python3.11 run_backtest.py                                # uses config.json defaults
    python3.11 run_backtest.py --strategy MyAlgo               # override strategy class name
    python3.11 run_backtest.py --algo-file /path/to/algo.py    # override algorithm location
    python3.11 run_backtest.py --no-report                     # skip HTML report generation

Prerequisites:
    export DOTNET_ROOT="/opt/homebrew/opt/dotnet/libexec"
    export PATH="$DOTNET_ROOT:$PATH"
    export PYTHONNET_PYDLL="<path-to-python3.11-dylib>"
"""

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT   = Path(__file__).resolve().parents[2]
LAUNCHER    = REPO_ROOT / "Launcher"
OUTPUT_ROOT = REPO_ROOT / "output"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run a Lean backtest with automatic output management.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--strategy", "-s",
        metavar="NAME",
        default=None,
        help="Algorithm class name (overrides algorithm-type-name in config.json).",
    )
    p.add_argument(
        "--algo-file", "-f",
        metavar="PATH",
        default=None,
        help="Path to the Python algorithm file (overrides algorithm-location).",
    )
    p.add_argument(
        "--no-report",
        action="store_true",
        help="Skip HTML report generation after backtest.",
    )
    p.add_argument(
        "--no-open",
        action="store_true",
        help="Do NOT open the HTML report in the browser (default: auto-open).",
    )
    return p.parse_args()


def _parse_lean_json(path: Path) -> dict:
    """Parse Lean's config.json (tolerates // comments and trailing commas)."""
    import json, re
    text = path.read_text()
    # Strip // comments but not inside quoted strings (e.g. URLs like ws://...)
    text = re.sub(
        r'"(?:[^"\\]|\\.)*"|//.*',
        lambda m: m.group() if m.group().startswith('"') else '',
        text,
    )
    text = re.sub(r',\s*([}\]])', r'\1', text)  # strip trailing commas
    return json.loads(text)


def resolve_strategy_name(args: argparse.Namespace) -> str:
    """Determine the strategy name for the output folder prefix."""
    if args.strategy:
        return args.strategy
    if args.algo_file:
        return Path(args.algo_file).stem
    # Fall back to reading config.json
    cfg = _parse_lean_json(LAUNCHER / "config.json")
    return cfg.get("algorithm-type-name", "Backtest")


def build_lean_args(args: argparse.Namespace, output_dir: Path) -> list[str]:
    """Build CLI arguments for the Lean engine."""
    lean_args: list[str] = [
        "--results-destination-folder", str(output_dir),
        "--close-automatically", "true",
    ]
    if args.strategy:
        lean_args += ["--algorithm-type-name", args.strategy]
    if args.algo_file:
        lean_args += [
            "--algorithm-location", str(Path(args.algo_file).resolve()),
            "--algorithm-language", "Python",
        ]
    return lean_args


def run_lean(lean_args: list[str]) -> int:
    """Run the Lean engine via dotnet run and return exit code."""
    cmd = [
        "dotnet", "run",
        "--project", str(LAUNCHER / "QuantConnect.Lean.Launcher.csproj"),
        "-c", "Release",
        "--no-build",
        "--",
    ] + lean_args

    print(f"\n{'='*60}")
    print(f"  Running Lean Engine")
    print(f"{'='*60}")
    print(f"  Command: dotnet run ... -- {' '.join(lean_args)}")
    print()

    result = subprocess.run(cmd, cwd=str(LAUNCHER))
    return result.returncode


def generate_report(output_dir: Path, strategy_name: str, open_browser: bool) -> None:
    """Run generate_report.py against the backtest output."""
    results_json = output_dir / f"{strategy_name}.json"

    if not results_json.exists():
        print(f"\n  WARNING: {results_json.name} not found, skipping report generation.")
        return

    output_html = output_dir / f"{strategy_name}.html"
    report_script = Path(__file__).parent / "generate_report.py"

    if not report_script.exists():
        print(f"\n  WARNING: generate_report.py not found at {report_script}")
        return

    subprocess.run([
        sys.executable, str(report_script),
        str(results_json),
        str(output_html),
    ])

    if open_browser and output_html.exists():
        subprocess.run(["open", str(output_html)])


def main() -> None:
    args = parse_args()

    strategy_name = resolve_strategy_name(args)
    timestamp     = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir    = OUTPUT_ROOT / f"{strategy_name}-{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"  Strategy : {strategy_name}")
    print(f"  Output   : {output_dir}")

    # ── Run Lean ────────────────────────────────────────────────
    lean_args = build_lean_args(args, output_dir)
    exit_code = run_lean(lean_args)

    # ── HTML Report ─────────────────────────────────────────────
    if not args.no_report:
        generate_report(output_dir, strategy_name, not args.no_open)

    # ── Symlink latest ──────────────────────────────────────────
    latest_link = OUTPUT_ROOT / "latest"
    if latest_link.is_symlink() or latest_link.exists():
        latest_link.unlink()
    latest_link.symlink_to(output_dir.name)

    # ── Summary (after report so HTML appears in listing) ──────
    output_files = sorted(output_dir.iterdir())
    print(f"\n{'='*60}")
    print(f"  Backtest Complete")
    print(f"{'='*60}")
    print(f"  Output directory: {output_dir}")
    print(f"  Symlink:          output/latest -> {output_dir.name}")
    print(f"  Files:")
    for f in output_files:
        size = f.stat().st_size
        unit = "KB" if size < 1_048_576 else "MB"
        val  = size / 1024 if unit == "KB" else size / 1_048_576
        print(f"    {f.name:50s} {val:>8.1f} {unit}")

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
