#!/usr/bin/env python3
"""Build and prove the fee program, and refuse to accept a build that is not proved.

Each proof is one part, because a full proof of this program takes about 100 seconds on one
core and the parts are meant to be run one per shell invocation. Parts are written under
`program/proof-fees-parts/` and `--check` verifies the whole set.

Usage, from the repository root:
    python3 research/liquidity-pools/program/check_program_fees.py --part good
    python3 research/liquidity-pools/program/check_program_fees.py --part good-2
    python3 research/liquidity-pools/program/check_program_fees.py --part broken_claim_twice
    ... one per broken variant ...
    python3 research/liquidity-pools/program/check_program_fees.py --check

The good program must be PROVED and its two independent builds must agree byte for byte
(ELF, IDL, and every rule verdict), ignoring only the wall-clock `seconds` field. Every broken
variant must come back refused, with the rule that was expected to break. A variant that
proves is a failure of this check, not a success.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POOL = HERE.parent
ROOT = HERE.parents[2]
PARTS = HERE / "proof-fees-parts"
GOOD = HERE / "fictional_lp_pool_fees.crust"
BROKEN_DIR = POOL / "fees"

BROKEN = {
    # The rule each variant is expected to break first. Observed values from the recorded parts.
    "broken_claim_twice": "ensure position.fee_debt_a == muldiv(position.shares, pool.fee_growth_a, 1000000)",
    "broken_deposit_retroactive": "ensure position.fee_debt_a == muldiv(position.shares, pool.fee_growth_a, 1000000)",
    "broken_redeem_drops_pending": "ensure position.claimed_a == old(position.claimed_a) + pend_a",
    "broken_claim_rounds_up": "ensure position.fee_debt_a == muldiv(position.shares, pool.fee_growth_a, 1000000)",
}


def crust() -> str:
    return str(ROOT / "crust")


def strip_seconds(receipt: dict) -> dict:
    out = json.loads(json.dumps(receipt))
    out.pop("seconds", None)
    return out


def run_part(name: str) -> int:
    PARTS.mkdir(parents=True, exist_ok=True)
    if name in ("good", "good-2"):
        source = GOOD
    elif name in BROKEN:
        source = BROKEN_DIR / f"{name}.crust"
    else:
        print(f"unknown part {name}", file=sys.stderr)
        return 2
    out_dir = PARTS / name
    if out_dir.exists():
        shutil.rmtree(out_dir)
    proc = subprocess.run(
        [crust(), "program", str(source), "--out-dir", str(out_dir), "--json"],
        capture_output=True, text=True,
    )
    # The artifact is named after the program declared inside the file, which every broken
    # variant keeps, so look the receipt up instead of guessing from the file name.
    receipts = sorted(out_dir.glob("*.proof.json"))
    if not receipts:
        print(f"{name}: no receipt written\n{proc.stdout[-800:]}\n{proc.stderr[-800:]}", file=sys.stderr)
        return 1
    receipt = json.loads(receipts[0].read_text())
    record = {
        "part": name,
        "source": str(source.relative_to(ROOT)),
        "status": receipt["status"],
        "rules_total": len(receipt["rules"]),
        "rules_proved": sum(1 for r in receipt["rules"] if r.get("status") == "proved"),
        "failed_rules": [r["rule"] for r in receipt["rules"] if r.get("status") != "proved"],
        "first_failed": next((r for r in receipt["rules"] if r.get("status") != "proved"), None),
        "elf_sha256": receipt["elf_sha256"],
        "elf_bytes": receipt["elf_bytes"],
        "source_sha256": receipt["source_sha256"],
        "exit_code": proc.returncode,
        "receipt": strip_seconds(receipt),
    }
    (PARTS / f"{name}.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    print(f"{name}: {record['status']} {record['rules_proved']}/{record['rules_total']} rules, "
          f"ELF {record['elf_bytes']} bytes {record['elf_sha256'][:16]}")
    if record["failed_rules"]:
        print(f"  first refused rule: {record['failed_rules'][0][:110]}")
    return 0


def check() -> int:
    needed = ["good", "good-2"] + list(BROKEN)
    missing = [n for n in needed if not (PARTS / f"{n}.json").exists()]
    if missing:
        print(f"missing parts: {missing}", file=sys.stderr)
        return 1
    parts = {n: json.loads((PARTS / f"{n}.json").read_text()) for n in needed}
    problems = []
    good = parts["good"]
    if good["status"] != "proved":
        problems.append(f"good build is {good['status']}, not proved")
    if good["rules_proved"] != good["rules_total"]:
        problems.append(f"good build proved {good['rules_proved']} of {good['rules_total']} rules")
    second = parts["good-2"]
    if second["elf_sha256"] != good["elf_sha256"] or second["elf_bytes"] != good["elf_bytes"]:
        problems.append("the two good builds produced different ELF bytes")
    if second["receipt"] != good["receipt"]:
        problems.append("the two good builds produced different receipts (ignoring seconds)")
    for name, expected in BROKEN.items():
        part = parts[name]
        if part["status"] == "proved":
            problems.append(f"{name} proved; a broken variant must be refused")
            continue
        if not part["failed_rules"]:
            problems.append(f"{name} was refused without naming a broken rule")
            continue
        if expected not in part["failed_rules"][0]:
            problems.append(f"{name} broke a different rule than expected: {part['failed_rules'][0][:90]}")
    summary = {
        "schema": "crust/lp-fees-program-check/v1",
        "good": {k: good[k] for k in ("status", "rules_total", "rules_proved", "elf_sha256", "elf_bytes", "source_sha256")},
        "determinism": {"identical_elf": parts["good"]["elf_sha256"] == second["elf_sha256"],
                        "identical_receipt": parts["good"]["receipt"] == second["receipt"]},
        "broken": {n: {"status": parts[n]["status"], "first_refused_rule": parts[n]["failed_rules"][0][:160]}
                   for n in BROKEN},
        "problems": problems,
        "ok": not problems,
    }
    (HERE / "proof_results_fees.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary["good"], indent=1))
    print("determinism:", summary["determinism"])
    for name, info in summary["broken"].items():
        print(f"  {name}: {info['status']} -> {info['first_refused_rule'][:80]}")
    if problems:
        for p in problems:
            print("PROBLEM:", p, file=sys.stderr)
        return 1
    print("check OK: good proved, two builds identical, four broken variants refused")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", help="good, good-2, or one of the broken variant names")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.part:
        return run_part(args.part)
    if args.check:
        return check()
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
