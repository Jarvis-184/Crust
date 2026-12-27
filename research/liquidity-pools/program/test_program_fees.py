#!/usr/bin/env python3
"""Tests over the saved fee-layer receipts. No proof and no replay is run here.

    python3 research/liquidity-pools/program/test_program_fees.py
"""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ELF = HERE / "fictional_lp_pool_fees.so"
IDL = HERE / "fictional_lp_pool_fees.idl.json"
PROOF = HERE / "fictional_lp_pool_fees.proof.json"
CHECK = HERE / "proof_results_fees.json"
REPLAY = HERE / "replay_results_fees.json"


class SavedReceipts(unittest.TestCase):
    def test_elf_matches_the_proof_receipt(self):
        receipt = json.loads(PROOF.read_text())
        digest = hashlib.sha256(ELF.read_bytes()).hexdigest()
        self.assertEqual(receipt["elf_sha256"], digest)
        self.assertEqual(receipt["elf_bytes"], ELF.stat().st_size)

    def test_the_proof_is_complete(self):
        receipt = json.loads(PROOF.read_text())
        self.assertEqual(receipt["status"], "proved")
        failed = [r for r in receipt["rules"] if r.get("status") != "proved"]
        self.assertEqual(failed, [], "a saved proof receipt has unproved rules")
        self.assertEqual(len(receipt["rules"]), 111)

    def test_the_idl_has_the_expected_surface(self):
        idl = json.loads(IDL.read_text())
        self.assertEqual(len(idl["accounts"]), 2)
        names = [i["name"] for i in idl["instructions"]]
        self.assertEqual(sorted(names), sorted([
            "create_pool", "open_position", "initial_deposit", "deposit", "redeem",
            "claim_a", "claim_b", "swap_a_to_b", "swap_b_to_a"]))
        pool_fields = [f["name"] for f in idl["types"][0]["type"]["fields"]]
        self.assertIn("fee_growth_a", pool_fields)
        self.assertIn("fee_vault_b", pool_fields)
        self.assertIn("distributed_a", pool_fields)

    def test_the_program_check_is_clean(self):
        summary = json.loads(CHECK.read_text())
        self.assertTrue(summary["ok"], summary["problems"])
        self.assertEqual(summary["good"]["rules_proved"], summary["good"]["rules_total"])
        self.assertTrue(summary["determinism"]["identical_elf"])
        self.assertTrue(summary["determinism"]["identical_receipt"])
        self.assertEqual(len(summary["broken"]), 4)
        for name, info in summary["broken"].items():
            self.assertEqual(info["status"], "not proved", f"{name} was not refused")

    def test_the_replay_matches_the_reference(self):
        replay = json.loads(REPLAY.read_text())
        self.assertEqual(replay["summary"]["state_mismatches"], 0)
        self.assertEqual(replay["summary"]["mismatches"], [])
        self.assertEqual(replay["summary"]["cases_not_replayed"], ["growth-cap"])
        self.assertEqual(replay["elf_sha256"], hashlib.sha256(ELF.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main(verbosity=2)
