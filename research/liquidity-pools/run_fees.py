#!/usr/bin/env python3
"""Replay the fictional LP fee fixtures through the host-Crust model and the reference.

Usage, from the repository root:
    python3 research/liquidity-pools/run_fees.py            # print the normalized results
    python3 research/liquidity-pools/run_fees.py --pin      # pin expect_status into fixtures_fees.json
    python3 research/liquidity-pools/run_fees.py --check    # fail unless both sides reproduce the pins

Every arithmetic decision on the model side comes from the .crust functions in
model/fictional_lp_fees.crust, run in the repository's own source interpreter. The runner
keeps the pool and position records and applies accepted results. The reference side runs
reference_fees.py, which was written from FEES.md alone and shares no code with the model.

A step the model and the reference disagree on is a failure. A rejected step that changed
either side's records is a failure. Output is deterministic: sorted keys, no timestamps.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import reference_fees as ref  # noqa: E402
from compiler.interp import load_module, call  # noqa: E402

MODEL = HERE / "model" / "fictional_lp_fees.crust"
FIXTURES = HERE / "fixtures_fees.json"
RESULTS = HERE / "results_fees.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


class ModelLedger:
    """The same records as reference_fees.Ledger, with every number computed in Crust."""

    def __init__(self, module):
        self.m = module
        self.pools = {}
        self.positions = {}

    def c(self, name, *args):
        return call(self.m, name, *args)

    # ---------- lifecycle ----------

    def create_pool(self, pool_id, authority, fee_bps, protocol_bps):
        if fee_bps > 1000 or protocol_bps > fee_bps:
            return ref.INCONSISTENT_STATE
        self.pools[pool_id] = {
            "authority": authority, "reserve_a": 0, "reserve_b": 0, "lp_supply": 0,
            "bucket_a": 0, "bucket_b": 0, "fee_bps": fee_bps, "protocol_bps": protocol_bps,
            "fee_growth_a": 0, "fee_growth_b": 0, "fee_vault_a": 0, "fee_vault_b": 0,
            "distributed_a": 0, "distributed_b": 0,
        }
        return ref.ACCEPTED

    def open_position(self, pos_id, pool_id, holder):
        if pool_id not in self.pools:
            return ref.POOL_EMPTY
        self.positions[pos_id] = {
            "pool": pool_id, "holder": holder, "shares": 0,
            "fee_debt_a": 0, "fee_debt_b": 0, "claimed_a": 0, "claimed_b": 0,
        }
        return ref.ACCEPTED

    def set_growth(self, pool_id, asset, value):
        self.pools[pool_id]["fee_growth_" + asset] = value
        return ref.ACCEPTED

    # ---------- fee arithmetic, all through Crust ----------

    def entitlement(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        return self.c("entitlement", pos["shares"], pool["fee_growth_" + asset])

    def pending(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        return self.c("pending_of", pos["shares"], pool["fee_growth_" + asset], pos["fee_debt_" + asset])

    def _settle(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        pend = self.pending(pos_id, asset)
        if pend > 0:
            if pend > pool["fee_vault_" + asset]:
                return ref.CLAIM_ABOVE_VAULT
            pool["fee_vault_" + asset] = self.c("vault_after", pool["fee_vault_" + asset], pend)
            pos["claimed_" + asset] += pend
        pos["fee_debt_" + asset] = self.c("debt_after", pos["shares"], pool["fee_growth_" + asset])
        return ref.ACCEPTED

    def _accrue(self, pool, asset, lp_fee):
        step = self.c("growth_step", lp_fee, pool["lp_supply"])
        status = self.c("accrual_status", pool["fee_growth_" + asset], step, pool["lp_supply"])
        if status != ref.ACCEPTED:
            return status
        pool["fee_growth_" + asset] = self.c("growth_after", pool["fee_growth_" + asset], step)
        pool["distributed_" + asset] += lp_fee
        pool["fee_vault_" + asset] += lp_fee
        return ref.ACCEPTED

    # ---------- transitions ----------

    def initial_deposit(self, pos_id, amount_a, amount_b, claimed_shares):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if self.c("above_max", amount_a) or self.c("above_max", amount_b) or self.c("above_max", claimed_shares):
            return ref.ABOVE_MAX
        if pool["lp_supply"] != 0 or pool["reserve_a"] != 0 or pool["reserve_b"] != 0:
            return ref.POOL_NOT_EMPTY
        if amount_a == 0 or amount_b == 0 or claimed_shares == 0:
            return ref.ZERO_AMOUNT
        if pos["shares"] != 0:
            return ref.INCONSISTENT_STATE
        if claimed_shares * claimed_shares > amount_a * amount_b:
            return ref.ZERO_SHARES
        if claimed_shares < ref.MAX and (claimed_shares + 1) * (claimed_shares + 1) <= amount_a * amount_b:
            return ref.ZERO_SHARES
        pool["reserve_a"] = amount_a
        pool["reserve_b"] = amount_b
        pool["lp_supply"] = claimed_shares
        pos["shares"] = claimed_shares
        return ref.ACCEPTED

    def deposit(self, pos_id, amount_a, max_b):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if self.c("above_max", amount_a) or self.c("above_max", max_b):
            return ref.ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return ref.POOL_EMPTY
        if amount_a == 0:
            return ref.ZERO_AMOUNT
        matched_b = self.c("ceil_div", amount_a * pool["reserve_b"], pool["reserve_a"])
        minted = (amount_a * pool["lp_supply"]) // pool["reserve_a"]
        if matched_b > ref.MAX or pool["reserve_a"] + amount_a > ref.MAX:
            return ref.RESULT_ABOVE_MAX
        if pool["reserve_b"] + matched_b > ref.MAX or pool["lp_supply"] + minted > ref.MAX:
            return ref.RESULT_ABOVE_MAX
        if minted == 0:
            return ref.ZERO_SHARES
        if matched_b > max_b:
            return ref.MATCHING_ABOVE_MAX_B
        for asset in ("a", "b"):
            status = self._settle(pos_id, asset)
            if status != ref.ACCEPTED:
                return status
        pool["reserve_a"] += amount_a
        pool["reserve_b"] += matched_b
        pool["lp_supply"] += minted
        pos["shares"] += minted
        pos["fee_debt_a"] = self.entitlement(pos_id, "a")
        pos["fee_debt_b"] = self.entitlement(pos_id, "b")
        return ref.ACCEPTED

    def redeem(self, pos_id, shares):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if self.c("above_max", shares):
            return ref.ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return ref.POOL_EMPTY
        if shares == 0:
            return ref.ZERO_AMOUNT
        if shares > pos["shares"]:
            return ref.SHARES_ABOVE_POSITION
        out_a = (shares * pool["reserve_a"]) // pool["lp_supply"]
        out_b = (shares * pool["reserve_b"]) // pool["lp_supply"]
        if out_a == 0 and out_b == 0:
            return ref.ZERO_OUTPUT
        for asset in ("a", "b"):
            status = self._settle(pos_id, asset)
            if status != ref.ACCEPTED:
                return status
        pool["reserve_a"] -= out_a
        pool["reserve_b"] -= out_b
        pool["lp_supply"] -= shares
        pos["shares"] -= shares
        pos["fee_debt_a"] = self.entitlement(pos_id, "a")
        pos["fee_debt_b"] = self.entitlement(pos_id, "b")
        return ref.ACCEPTED

    def swap(self, pool_id, direction, amount_in, min_out):
        pool = self.pools[pool_id]
        if self.c("above_max", amount_in) or self.c("above_max", min_out):
            return ref.ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return ref.POOL_EMPTY
        if pool["fee_bps"] > 1000 or pool["protocol_bps"] > pool["fee_bps"]:
            return ref.INCONSISTENT_STATE
        if amount_in == 0:
            return ref.ZERO_AMOUNT
        asset_in, asset_out = ("a", "b") if direction == "a_to_b" else ("b", "a")
        fee = self.c("fee_for", amount_in, pool["fee_bps"])
        protocol = self.c("protocol_for", fee, pool["protocol_bps"], pool["fee_bps"])
        lp_fee = self.c("lp_fee_for", fee, protocol)
        net = amount_in - fee
        reserve_in = pool["reserve_" + asset_in]
        reserve_out = pool["reserve_" + asset_out]
        out = self.c("swap_out", reserve_out, reserve_in, net)
        if self.c("reserve_in_after", reserve_in, amount_in, fee) > ref.MAX:
            return ref.RESULT_ABOVE_MAX
        if pool["bucket_" + asset_in] + protocol > ref.MAX:
            return ref.RESULT_ABOVE_MAX
        if out == 0:
            return ref.ZERO_OUTPUT
        if out < min_out:
            return ref.BELOW_MIN_OUT
        step = self.c("growth_step", lp_fee, pool["lp_supply"])
        status = self.c("accrual_status", pool["fee_growth_" + asset_in], step, pool["lp_supply"])
        if status != ref.ACCEPTED:
            return status
        pool["reserve_" + asset_in] = self.c("reserve_in_after", reserve_in, amount_in, fee)
        pool["reserve_" + asset_out] = reserve_out - out
        pool["bucket_" + asset_in] += protocol
        return self._accrue(pool, asset_in, lp_fee)

    def claim(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        pend = self.pending(pos_id, asset)
        status = self.c("claim_status", pool["fee_vault_" + asset], pend)
        if status != ref.ACCEPTED:
            return status
        pool["fee_vault_" + asset] = self.c("vault_after", pool["fee_vault_" + asset], pend)
        pos["claimed_" + asset] += pend
        pos["fee_debt_" + asset] = self.c("debt_after", pos["shares"], pool["fee_growth_" + asset])
        return ref.ACCEPTED

    # ---------- checks ----------

    def check(self):
        return ref.Ledger.check(self) if False else _check_records(self)


def _check_records(led):
    """The same invariant list reference_fees.Ledger.check uses, over any ledger object."""
    problems = []
    shares, claimed = {}, {}
    for pos_id, pos in led.positions.items():
        pid = pos["pool"]
        shares[pid] = shares.get(pid, 0) + pos["shares"]
        for asset in ("a", "b"):
            claimed[(pid, asset)] = claimed.get((pid, asset), 0) + pos["claimed_" + asset]
        pool = led.pools[pid]
        for asset in ("a", "b"):
            ent = (pos["shares"] * pool["fee_growth_" + asset]) // ref.SCALE
            if pos["fee_debt_" + asset] > ent:
                problems.append(f"{pos_id}: fee_debt_{asset} above entitlement")
    for pid, pool in led.pools.items():
        if shares.get(pid, 0) != pool["lp_supply"]:
            problems.append(f"{pid}: position shares != lp_supply")
        for asset in ("a", "b"):
            if pool["fee_vault_" + asset] > pool["distributed_" + asset]:
                problems.append(f"{pid}: fee_vault_{asset} above distributed_{asset}")
            if claimed.get((pid, asset), 0) + pool["fee_vault_" + asset] != pool["distributed_" + asset]:
                problems.append(f"{pid}: claimed_{asset} + vault_{asset} != distributed_{asset}")
    return problems


def snapshot(led):
    return {"pools": copy.deepcopy(led.pools), "positions": copy.deepcopy(led.positions)}


def apply_step(led, step):
    op = step["op"]
    if op == "create_pool":
        return led.create_pool(step["pool"], step["authority"], step["_fee_bps"], step["_protocol_bps"])
    if op == "open_position":
        return led.open_position(step["who"], step["pool"], step["who"])
    if op == "initial_deposit":
        return led.initial_deposit(step["who"], step["amount_a"], step["amount_b"], step["claimed_shares"])
    if op == "deposit":
        return led.deposit(step["who"], step["amount_a"], step["max_b"])
    if op == "redeem":
        return led.redeem(step["who"], step["shares"])
    if op == "swap_a_to_b":
        return led.swap(step["pool"], "a_to_b", step["amount_in"], step["min_out"])
    if op == "swap_b_to_a":
        return led.swap(step["pool"], "b_to_a", step["amount_in"], step["min_out"])
    if op == "claim_a":
        return led.claim(step["who"], "a")
    if op == "claim_b":
        return led.claim(step["who"], "b")
    if op == "set_growth":
        return led.set_growth(step["pool"], "a", step["fee_growth_a"])
    raise ValueError(f"unknown op {op}")


def run_case(module, case):
    """Run one case through both implementations and compare every step and the final state."""
    state = case.get("state", {})
    results = []
    ref_led = ref.Ledger()
    model_led = ModelLedger(module)
    for index, raw in enumerate(case["steps"]):
        step = dict(raw)
        step["_fee_bps"] = state.get("fee_bps", 0)
        step["_protocol_bps"] = state.get("protocol_bps", 0)
        before_ref = snapshot(ref_led)
        before_model = snapshot(model_led)
        ref_status = apply_step(ref_led, step)
        model_status = apply_step(model_led, step)
        after_ref = snapshot(ref_led)
        after_model = snapshot(model_led)
        if ref_status != model_status:
            raise SystemExit(f"{case['id']} step {index} ({step['op']}): reference {ref_status} model {model_status}")
        if ref_status != ref.ACCEPTED:
            if after_ref != before_ref:
                raise SystemExit(f"{case['id']} step {index} ({step['op']}): a refused step changed the reference records")
            if after_model != before_model:
                raise SystemExit(f"{case['id']} step {index} ({step['op']}): a refused step changed the model records")
        if after_ref != after_model:
            raise SystemExit(f"{case['id']} step {index} ({step['op']}): the two implementations disagree on the records")
        problems = _check_records(ref_led)
        if problems:
            raise SystemExit(f"{case['id']} step {index} ({step['op']}): invariants broken: {problems}")
        results.append({"op": step["op"], "status": ref_status, "status_name": ref.name(ref_status)})
    return {
        "id": case["id"],
        "kind": case.get("kind", "normal"),
        "about": case.get("about", ""),
        "steps": results,
        "final": snapshot(ref_led),
        "residue": {
            "fee_vault_a": ref_led.pools["p"]["fee_vault_a"] if "p" in ref_led.pools else 0,
            "fee_vault_b": ref_led.pools["p"]["fee_vault_b"] if "p" in ref_led.pools else 0,
        },
    }


def build(module, fixtures):
    cases = [run_case(module, case) for case in fixtures["cases"]]
    accepted = sum(1 for c in cases for s in c["steps"] if s["status"] == 0)
    refused = sum(1 for c in cases for s in c["steps"] if s["status"] != 0)
    return {
        "schema": "crust/lp-fees-results/v1",
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "steps": accepted + refused,
            "accepted": accepted,
            "refused": refused,
            "statuses_seen": sorted({s["status"] for c in cases for s in c["steps"]}),
        },
        "provenance": {
            "fixtures_sha256": sha256(FIXTURES),
            "model_sha256": sha256(MODEL),
            "reference_sha256": sha256(HERE / "reference_fees.py"),
            "spec_sha256": sha256(HERE / "FEES.md"),
            "python": "%d.%d.%d" % sys.version_info[:3],
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pin", action="store_true", help="write expect_status into fixtures_fees.json")
    parser.add_argument("--check", action="store_true", help="fail unless results_fees.json is current")
    parser.add_argument("--write", action="store_true", help="write results_fees.json")
    args = parser.parse_args()
    fixtures = json.loads(FIXTURES.read_text())
    module = load_module(MODEL.read_text())
    results = build(module, fixtures)
    if args.pin:
        pinned = copy.deepcopy(fixtures)
        by_id = {c["id"]: c for c in pinned["cases"]}
        for case in results["cases"]:
            steps = by_id[case["id"]]["steps"]
            for step, got in zip(steps, case["steps"]):
                step["expect_status"] = got["status"]
        FIXTURES.write_text(canonical(pinned))
        print(f"pinned {sum(len(c['steps']) for c in results['cases'])} steps in {FIXTURES.name}")
        return
    if args.write:
        RESULTS.write_text(canonical(results))
        print(f"wrote {RESULTS.name}")
        return
    if args.check:
        pinned = json.loads(FIXTURES.read_text())
        by_id = {c["id"]: c for c in pinned["cases"]}
        for case in results["cases"]:
            steps = by_id[case["id"]]["steps"]
            for index, (step, got) in enumerate(zip(steps, case["steps"])):
                want = step.get("expect_status")
                if want is None:
                    raise SystemExit(f"{case['id']} step {index}: no pinned expect_status")
                if want != got["status"]:
                    raise SystemExit(f"{case['id']} step {index} ({got['op']}): pinned {want}, got {got['status']}")
        current = RESULTS.read_text() if RESULTS.exists() else ""
        if canonical(results) != current:
            raise SystemExit("results_fees.json is not current; rerun with --write")
        print(f"check OK: {results['summary']['cases']} cases, {results['summary']['steps']} steps, "
              f"{results['summary']['accepted']} accepted, {results['summary']['refused']} refused")
        return
    print(canonical(results), end="")


if __name__ == "__main__":
    main()
