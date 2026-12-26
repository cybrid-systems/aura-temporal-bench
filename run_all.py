#!/usr/bin/env python3
"""Run all Aura v0.3.16 temporal-dimension verification & adversarial suites."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def make_cmd(aura_cmd: list[str], script: Path, extra_args: list[str] | None = None) -> list[str]:
    cmd = list(aura_cmd) + ["--quiet", "--preset", "dev"]
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(script))
    return cmd


def run_aura_json(
    aura_cmd: list[str],
    script: Path,
    *,
    extra_env: dict[str, str] | None = None,
    extra_args: list[str] | None = None,
    timeout: int = 120,
) -> dict:
    env = dict(os.environ)
    env["AURA_SANDBOX"] = "off"
    env.pop("AURA_LIFECYCLE", None)
    if extra_env:
        env.update(extra_env)
    cmd = make_cmd(aura_cmd, script, extra_args)
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if proc.returncode != 0:
        return {
            "error": True,
            "returncode": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "stdout": proc.stdout[-1500:],
            "stderr": proc.stderr[-1500:],
        }
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return {"error": True, "message": "empty stdout", "stderr": proc.stderr[-1000:]}
    data = json.loads(lines[-1])
    data["wall_ms"] = elapsed_ms
    return data


def run_overhead_bench(aura_cmd: list[str], iters: int = 1_000_000, rounds: int = 5) -> dict:
    script = ROOT / "bench" / "04_overhead_probe.aura"
    results = {}
    for mode_name, extra_args in [("default_jit", []), ("interpreter", ["--no-jit"])]:
        mode_res = {}
        for flag in ("0", "1"):
            times = []
            for _ in range(rounds):
                env = dict(os.environ)
                env["AURA_SANDBOX"] = "off"
                env["AURA_LIFECYCLE"] = flag
                env["LIFE_ITERS"] = str(iters)
                cmd = make_cmd(aura_cmd, script, extra_args)
                t0 = time.perf_counter()
                proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
                dt = (time.perf_counter() - t0) * 1000.0
                if proc.returncode != 0:
                    mode_res[f"lifecycle_{flag}_error"] = proc.stderr[-500:]
                    break
                times.append(round(dt, 2))
            if times:
                mode_res[f"lifecycle_{flag}_ms"] = times
                mode_res[f"lifecycle_{flag}_median_ms"] = round(statistics.median(times), 2)
        if "lifecycle_0_median_ms" in mode_res and "lifecycle_1_median_ms" in mode_res:
            off_m = mode_res["lifecycle_0_median_ms"]
            on_m = mode_res["lifecycle_1_median_ms"]
            mode_res["on_vs_off_overhead_pct"] = round(((on_m - off_m) / off_m) * 100.0, 2) if off_m > 0 else 0.0
        results[mode_name] = mode_res
    return results


def check_edsl_patch_compat(export_path: Path, edsl_patch_dir: Path | None) -> dict:
    raw = export_path.read_text(encoding="utf-8") if export_path.exists() else ""
    report: dict = {
        "export_exists": export_path.exists(),
        "bytes": len(raw.encode("utf-8")),
        "is_jsonl": False,
        "is_json_array": False,
        "record_count": 0,
        "duplicate_ids": [],
        "empty_old_count": 0,
        "empty_new_count": 0,
        "edsl_sample_compatible": False,
        "edsl_strand_trace_compatible": False,
        "incompatibilities": [],
    }
    if not raw.strip():
        report["incompatibilities"].append("exported file is empty")
        return report

    # Check JSONL vs JSON array
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 1 and lines[0].lstrip().startswith("["):
        report["is_json_array"] = True
        report["incompatibilities"].append("output is a single JSON array, not JSONL (edsl-patch expects one JSON object per line)")
    else:
        try:
            for ln in lines:
                obj = json.loads(ln)
                if not isinstance(obj, dict):
                    raise ValueError("not dict")
            report["is_jsonl"] = True
        except Exception:
            report["incompatibilities"].append("output is not valid JSONL")

    try:
        parsed = json.loads(raw)
    except Exception as exc:
        report["incompatibilities"].append(f"json.loads failed: {exc}")
        return report

    rows = parsed if isinstance(parsed, list) else [parsed]
    report["record_count"] = len(rows)
    seen_ids: set[str] = set()
    dups: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id", ""))
        if rid in seen_ids:
            dups.append(rid)
        seen_ids.add(rid)
        if row.get("old", "") == "":
            report["empty_old_count"] += 1
        if row.get("new", "") == "":
            report["empty_new_count"] += 1

    report["duplicate_ids"] = dups
    if dups:
        report["incompatibilities"].append(f"duplicate record IDs: {dups}")
    if report["empty_old_count"] == len(rows) and len(rows) > 0:
        report["incompatibilities"].append("all records have empty 'old' body (no source code before mutation)")
    if report["empty_new_count"] == len(rows) and len(rows) > 0:
        report["incompatibilities"].append("all records have empty 'new' body (no mutated code body)")

    # Check against edsl-patch/scripts/edsl_patch.py if available
    if edsl_patch_dir and (edsl_patch_dir / "scripts" / "edsl_patch.py").exists():
        sys.path.insert(0, str(edsl_patch_dir / "scripts"))
        try:
            from edsl_patch import PatchError, load_sample  # type: ignore

            valid_samples = 0
            sample_errors = []
            for idx, row in enumerate(rows):
                try:
                    load_sample(row)
                    valid_samples += 1
                except Exception as exc:
                    sample_errors.append(f"row[{idx}]: {type(exc).__name__}: {exc}")
            report["edsl_sample_valid_count"] = valid_samples
            report["edsl_sample_compatible"] = valid_samples == len(rows) and len(rows) > 0
            if sample_errors:
                report["incompatibilities"].append(f"edsl_patch.load_sample rejected all rows: {sample_errors[0]}")
        except Exception as exc:
            report["incompatibilities"].append(f"failed to import edsl_patch: {exc}")

        try:
            from ingest import from_strand_trace  # type: ignore

            with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
                for row in rows:
                    tf.write(json.dumps(row) + "\n")
                tmp_path = Path(tf.name)
            strand_rows = from_strand_trace(tmp_path)
            tmp_path.unlink(missing_ok=True)
            report["edsl_strand_trace_ingested_count"] = len(strand_rows)
            report["edsl_strand_trace_compatible"] = len(strand_rows) > 0
            if len(strand_rows) == 0:
                report["incompatibilities"].append("edsl-patch ingest.from_strand_trace extracted 0 samples (missing observe/post/label.op=='rebind')")
        except Exception as exc:
            report["incompatibilities"].append(f"from_strand_trace check failed: {exc}")

    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aura", default=os.environ.get("AURA_BIN", "aura"), help="Aura binary or command prefix")
    ap.add_argument("--edsl-patch", default=os.environ.get("EDSL_PATCH_DIR", "/workspace/edsl-patch"))
    ap.add_argument("--iters", type=int, default=1_000_000)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--out", default=str(ROOT / "results" / "latest.json"))
    args = ap.parse_args()

    aura_cmd = shlex.split(args.aura)
    ver_proc = subprocess.run(aura_cmd + ["--version"], capture_output=True, text=True)
    aura_version = (ver_proc.stdout or ver_proc.stderr).strip()

    with tempfile.TemporaryDirectory() as td:
        export_path = Path(td) / "evo_trajectories.json"
        s1 = run_aura_json(aura_cmd, ROOT / "bench" / "01_drift_forgetting.aura", extra_env={"AURA_LIFECYCLE": "1"})
        s1_jit = run_aura_json(aura_cmd, ROOT / "bench" / "01b_jit_workspace_hits.aura", extra_env={"AURA_LIFECYCLE": "1"})
        s1_nojit = run_aura_json(aura_cmd, ROOT / "bench" / "01b_jit_workspace_hits.aura", extra_env={"AURA_LIFECYCLE": "1"}, extra_args=["--no-jit"])
        s2 = run_aura_json(aura_cmd, ROOT / "bench" / "02_consolidation_retention.aura", extra_env={"AURA_LIFECYCLE": "1"})
        s3 = run_aura_json(aura_cmd, ROOT / "bench" / "03_cone_budget_gate.aura", extra_env={"AURA_LIFECYCLE": "1"})
        s3_compact = run_aura_json(
            aura_cmd,
            ROOT / "bench" / "03_cone_budget_gate.aura",
            extra_env={"AURA_LIFECYCLE": "1", "AURA_ARENA_MOVING_COMPACT": "1"},
        )
        s4 = run_aura_json(
            aura_cmd,
            ROOT / "bench" / "04_three_way.aura",
            extra_env={"AURA_LIFECYCLE": "1", "EXPORT_PATH": str(export_path)},
        )
        edsl_dir = Path(args.edsl_patch) if args.edsl_patch else None
        edsl_compat = check_edsl_patch_compat(export_path, edsl_dir)

    overhead = run_overhead_bench(aura_cmd, iters=args.iters, rounds=args.rounds)

    summary = {
        "aura_version": aura_version,
        "suite_01_drift_forgetting": s1,
        "suite_01b_jit_workspace_hits_default_jit": s1_jit,
        "suite_01b_jit_workspace_hits_no_jit": s1_nojit,
        "suite_02_consolidation_retention": s2,
        "suite_03_cone_budget_gate": s3,
        "suite_03_cone_budget_gate_moving_compact": s3_compact,
        "suite_04_three_way": s4,
        "suite_04_edsl_patch_compat": edsl_compat,
        "suite_04_overhead": overhead,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
