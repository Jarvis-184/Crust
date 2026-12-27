#!/usr/bin/env python3
"""Replay the compiled fee program in a local LiteSVM and compare it with the reference.

Usage, from the repository root:
    python3 research/liquidity-pools/program/replay_litesvm_fees.py            # print the results
    python3 research/liquidity-pools/program/replay_litesvm_fees.py --write    # write replay_results_fees.json
    python3 research/liquidity-pools/program/replay_litesvm_fees.py --check    # fail unless the receipt is current

Nothing here touches a network, a wallet with value, or a deployed program: LiteSVM runs the
compiled ELF locally. Each fixture step becomes one transaction, and the accept/refuse decision
is compared with the pinned expectation. After each case the pool and position accounts are read
back from the VM and compared with the reference's final state.

The `growth-cap` case cannot be replayed: it needs the accumulator placed at a chosen value, which
is a fixture hook, not a program instruction. It is recorded as not replayed rather than faked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POOL_DIR = HERE.parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from solders.keypair import Keypair  # noqa: E402
from solders.pubkey import Pubkey  # noqa: E402
from solders.instruction import Instruction, AccountMeta  # noqa: E402
from solders.message import Message  # noqa: E402
from solders.transaction import Transaction  # noqa: E402
from solders.system_program import create_account, CreateAccountParams  # noqa: E402
from solders.litesvm import LiteSVM  # noqa: E402

IDL_PATH = HERE / "fictional_lp_pool_fees.idl.json"
ELF_PATH = HERE / "fictional_lp_pool_fees.so"
FIXTURES = POOL_DIR / "fixtures_fees.json"
RESULTS = POOL_DIR / "results_fees.json"
RECEIPT = HERE / "replay_results_fees.json"

# A fixed local program id, so the receipt is reproducible. This program is never deployed, and
# the key that would control it is not kept anywhere.
PROGRAM_ID = Pubkey.from_string("9H8TtQWK4J4JtJpUS66mWfirTzpUEcbZNPsMkmRtYRTk")

IDL = json.loads(IDL_PATH.read_text())
DISCS = {i["name"]: bytes(i["discriminator"]) for i in IDL["instructions"]}
ACC_DISC = {a["name"]: bytes(a["discriminator"]) for a in IDL["accounts"]}
FIELDS = {t["name"]: [f["name"] for f in t["type"]["fields"]] for t in IDL["types"]}
POOL_SIZE = 8 + 32 + 8 * (len(FIELDS["Pool"]) - 1)
POSITION_SIZE = 8 + 32 + 32 + 8 * (len(FIELDS["Position"]) - 2)


def data(name, *args):
    out = bytearray(DISCS[name])
    for a in args:
        out += int(a).to_bytes(8, "little")
    return bytes(out)


def decode(kind, raw):
    assert raw[:8] == ACC_DISC[kind], f"{kind} discriminator mismatch"
    off = 8
    out = {}
    for field in FIELDS[kind]:
        if field in ("authority", "pool", "holder"):
            out[field] = str(Pubkey.from_bytes(raw[off:off + 32]))
            off += 32
        else:
            out[field] = int.from_bytes(raw[off:off + 8], "little")
            off += 8
    return out


def send(svm, payer, ixs, signers, label):
    # LiteSVM refuses a second transaction on an unchanged blockhash, so advance it first.
    svm.expire_blockhash()
    bh = svm.latest_blockhash()
    msg = Message.new_with_blockhash(ixs, payer.pubkey(), bh)
    tx = Transaction([payer] + signers, msg, bh)
    meta = svm.send_transaction(tx)
    err = getattr(meta, "err", None)
    if err is None:
        raw = str(meta)
        err = None if "err: None" in raw or "Ok(" in raw else ("unknown" if "Err(" in raw else None)
    return err, meta


def run_case(svm, payer, program_id, case, expected_steps):
    pools, positions = {}, {}
    observed = []
    for index, step in enumerate(case["steps"]):
        op = step["op"]
        expect_ok = expected_steps[index]["status"] == 0
        if op == "set_growth":
            observed.append({"op": op, "replayed": False, "reason": "fixture hook, not a program instruction"})
            continue
        if op == "create_pool":
            pool = Keypair()
            pools[step["pool"]] = pool
            state = case.get("state", {})
            ixs = [
                create_account(CreateAccountParams(from_pubkey=payer.pubkey(), to_pubkey=pool.pubkey(),
                                                   lamports=svm.minimum_balance_for_rent_exemption(POOL_SIZE),
                                                   space=POOL_SIZE, owner=program_id)),
                Instruction(program_id, data("create_pool", state.get("fee_bps", 0), state.get("protocol_bps", 0)),
                            [AccountMeta(pool.pubkey(), True, True), AccountMeta(payer.pubkey(), True, False)]),
            ]
            err, _ = send(svm, payer, ixs, [pool], op)
        elif op == "open_position":
            pos = Keypair()
            positions[step["who"]] = pos
            ixs = [
                create_account(CreateAccountParams(from_pubkey=payer.pubkey(), to_pubkey=pos.pubkey(),
                                                   lamports=svm.minimum_balance_for_rent_exemption(POSITION_SIZE),
                                                   space=POSITION_SIZE, owner=program_id)),
                Instruction(program_id, data("open_position"),
                            [AccountMeta(pos.pubkey(), True, True),
                             AccountMeta(pools[step["pool"]].pubkey(), False, False),
                             AccountMeta(payer.pubkey(), True, False)]),
            ]
            err, _ = send(svm, payer, ixs, [pos], op)
        else:
            pool = pools[step["pool"]].pubkey() if "pool" in step else pools[case["steps"][0].get("pool", "p")].pubkey()
            if op.startswith("swap"):
                ixs = [Instruction(program_id, data(op, step["amount_in"], step["min_out"]),
                                   [AccountMeta(pool, False, True)])]
                err, _ = send(svm, payer, ixs, [], op)
            else:
                pos = positions[step["who"]].pubkey()
                args = ()
                if op == "initial_deposit":
                    args = (step["amount_a"], step["amount_b"], step["claimed_shares"])
                elif op == "deposit":
                    args = (step["amount_a"], step["max_b"])
                elif op == "redeem":
                    args = (step["shares"],)
                ixs = [Instruction(program_id, data(op, *args),
                                   [AccountMeta(pool, False, True), AccountMeta(pos, False, True),
                                    AccountMeta(payer.pubkey(), True, False)])]
                err, _ = send(svm, payer, ixs, [], op)
        ok = err is None
        observed.append({"op": op, "replayed": True, "accepted": ok, "expected_accepted": expect_ok,
                         "match": ok == expect_ok})
    # read back the accounts
    final = {"pools": {}, "positions": {}}
    for name, kp in pools.items():
        acct = svm.get_account(kp.pubkey())
        final["pools"][name] = decode("Pool", bytes(acct.data))
    for name, kp in positions.items():
        acct = svm.get_account(kp.pubkey())
        final["positions"][name] = decode("Position", bytes(acct.data))
    return observed, final


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    fixtures = json.loads(FIXTURES.read_text())
    expected = {c["id"]: c for c in json.loads(RESULTS.read_text())["cases"]}
    elf = ELF_PATH.read_bytes()
    program_id = PROGRAM_ID
    svm = LiteSVM()
    payer = Keypair()
    svm.airdrop(payer.pubkey(), 100_000_000_000)
    svm.add_program(program_id, elf)

    cases = []
    mismatches = []
    for case in fixtures["cases"]:
        if any(step["op"] == "set_growth" for step in case["steps"]):
            # The case needs the accumulator placed at a chosen value. That is a fixture hook,
            # not an instruction, so the compiled program cannot reach that starting state here.
            cases.append({"id": case["id"], "steps": [], "state_matches_reference": None,
                          "replayed": False,
                          "reason": "needs the set_growth fixture hook; the cap itself is a proved rule"})
            continue
        steps, final = run_case(svm, payer, program_id, case, expected[case["id"]]["steps"])
        want = expected[case["id"]]["final"]
        state_ok = True
        for kind in ("pools", "positions"):
            for name, want_fields in want[kind].items():
                got = final[kind].get(name, {})
                for field, value in want_fields.items():
                    if field in ("authority", "pool", "holder"):
                        # The reference stores fictional labels; the VM stores the account key.
                        # Only check that the key is set, not that it equals the label.
                        if not got.get(field) or set(got[field]) == {"1"}:
                            state_ok = False
                            mismatches.append(f"{case['id']}: {kind}.{name}.{field} is unset in the VM")
                        continue
                    if got.get(field) != value:
                        state_ok = False
                        mismatches.append(f"{case['id']}: {kind}.{name}.{field} vm={got.get(field)} reference={value}")
        for step in steps:
            if step.get("replayed") and not step["match"]:
                mismatches.append(f"{case['id']}: {step['op']} vm accepted={step['accepted']} expected={step['expected_accepted']}")
        cases.append({"id": case["id"], "steps": steps, "state_matches_reference": state_ok, "replayed": True})
    receipt = {
        "schema": "crust/lp-fees-replay/v1",
        "program": "fictional_lp_pool_fees",
        "elf_sha256": hashlib.sha256(elf).hexdigest(),
        "elf_bytes": len(elf),
        "program_id": str(program_id),
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "cases_replayed": sum(1 for c in cases if c.get("replayed")),
            "cases_not_replayed": [c["id"] for c in cases if not c.get("replayed")],
            "steps_replayed": sum(1 for c in cases for s in c["steps"] if s.get("replayed")),
            "steps_not_replayed": sum(1 for c in cases for s in c["steps"] if not s.get("replayed")),
            "state_mismatches": len(mismatches),
            "mismatches": mismatches,
        },
    }
    if args.write:
        RECEIPT.write_text(json.dumps(receipt, indent=1, sort_keys=True) + "\n")
        print(f"wrote {RECEIPT.name}: {receipt['summary']}")
        return
    if args.check:
        current = RECEIPT.read_text() if RECEIPT.exists() else ""
        if json.dumps(receipt, indent=1, sort_keys=True) + "\n" != current:
            raise SystemExit("replay_results_fees.json is not current; rerun with --write")
        if mismatches:
            raise SystemExit(f"{len(mismatches)} mismatches: {mismatches[:3]}")
        print(f"check OK: {receipt['summary']['cases']} cases, {receipt['summary']['steps_replayed']} steps replayed, "
              f"{receipt['summary']['steps_not_replayed']} not replayed, 0 mismatches")
        return
    print(json.dumps(receipt["summary"], indent=1))


if __name__ == "__main__":
    main()
