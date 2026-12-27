# Crust LP fees: fictional pro-rata fee and reward accounting

Status: **draft specification, not reviewed.** December 28, 2026.
Companion to [`README.md`](README.md). This file adds a layer; it does not change the pool,
position or swap rules already specified and proved there.

Scope: an original teaching rule over made-up numbers. It is not a DEX, not a deployed protocol,
not an audit, and not compatible with, endorsed by or compared against any live protocol. It holds
no assets. There are no program IDs, accounts, wallets, transactions, RPC calls, price feeds or
funds anywhere in this layer.

## 1. What this layer adds

`README.md` models one kind of fee: a swap charges `fee = ceil(dx * fee_bps / 10000)`, the protocol
part goes to a bucket, and the rest stays in the reserve, so a position's return shows up only as a
higher redemption value. Nothing records what a particular position earned, when, or how much of it
was taken out.

This layer adds exactly that: a per-position fee entitlement, a claim, and the settle steps that
keep a position from claiming fees that accrued before it existed or after it left. It answers the
question "how much of the fee that this pool has already distributed does this position hold a claim
on, and has it been paid" with integer arithmetic that a compiled program can check.

"Reward" in this file means the position's share of swap fees only. There are no emissions, no
external rewards, no staking yield and no token of any kind.

## 2. Design decision: the LP fee is held as a claimable counter

The existing program leaves the LP part of a swap fee inside the reserve. If this layer also
recorded a claimable amount, the same fee would be counted twice: once as reserve value and once as
a claim. So the fee layer moves the LP part out of the reserve and into a counter:

| Quantity | Existing model and program | This layer |
| --- | --- | --- |
| Reserve after a swap in | `reserve_in + amount_in - protocol` (LP fee stays inside) | `reserve_in + amount_in - fee` (only the net enters) |
| LP part of the fee | implicit, inside the reserve | `fee_vault` counter, distributed to positions |
| Where a position's return comes from | higher redemption value | claims paid from `fee_vault` |
| Product rule | holds on `reserve_a * reserve_b` including the LP fee | holds on the reserves after the net only |

This is a deliberate, documented difference from `README.md` and from the compiled program in
`program/fictional_lp_pool.crust`. It is a separate program, `program/fictional_lp_pool_fees.crust`,
and the existing artifacts keep their own rules, hashes and receipts unchanged. A pool that keeps
the fee in the reserve and a pool that pays it out as a claim are two different teaching models; this
file describes the second one and says so in every receipt.

## 3. State

`Pool` keeps the fields of the existing program and adds six:

| Field | Meaning | Bound |
| --- | --- | --- |
| `fee_growth_a`, `fee_growth_b` | cumulative fee per LP share, in scaled units | `<= MAX_GROWTH` |
| `fee_vault_a`, `fee_vault_b` | distributed and not yet claimed | `<= MAX` |
| `distributed_a`, `distributed_b` | total ever distributed to positions | `<= MAX` |

`Position` keeps `pool`, `holder`, `shares` and adds four:

| Field | Meaning | Bound |
| --- | --- | --- |
| `fee_debt_a`, `fee_debt_b` | entitlement already recognised for this position | `<= MAX` |
| `claimed_a`, `claimed_b` | entitlement already paid to this position | `<= MAX` |

`MAX = 2^32 - 1`, as in `README.md`. `SHARE_SCALE = 1_000_000`. `MAX_GROWTH = MAX`.

## 4. Rules and rounding

- `entitlement_x(position) = floor(shares * fee_growth_x / SHARE_SCALE)`
- `pending_x(position) = entitlement_x - fee_debt_x`
- Accrual on a swap: with `lp_fee = fee - protocol` in the input asset,
  `distributed_x += lp_fee`, `fee_vault_x += lp_fee`,
  `fee_growth_x += floor(lp_fee * SHARE_SCALE / lp_supply)`.
- Every division rounds **down**. Rounding down means the vault can never owe more than it received:
  the leftover fraction of a scaled unit stays in the vault and is never claimable by anyone.
- `claim` pays `pending` and sets `fee_debt_x = entitlement_x`. It never changes `fee_growth_x`,
  and `fee_vault_x` is reduced by exactly the amount paid.

The invariants this layer asserts are deliberately narrow, because a position's entitlement falls
when it redeems while what it has already been paid does not:

- **Everything stays inside the field bound.** `entitlement_x = shares * fee_growth_x / SHARE_SCALE`
  can exceed `MAX` even though the product fits in u64, so every instruction that moves the debt or
  the claim requires `entitlement_x <= MAX` and `claimed_x + pending_x <= MAX`, including the debt
  re-based after minting in `deposit`. The prover found this with a concrete input on `deposit`
  (see section 4a); without those requirements the two `always` bounds on the position do not hold.
- **No recognition beyond pro-rata:** at every point, `fee_debt_x <= entitlement_x`.
- **No payout beyond pro-rata:** `claim` pays exactly `entitlement_x - fee_debt_x`, then leaves
  `fee_debt_x == entitlement_x`. A second claim in the same state pays nothing (code 12).
- **The vault cannot promise more than it received:** `fee_vault_x <= distributed_x`.
- **Distribution never rewinds:** `distributed_x >= old(distributed_x)`.

The identity `sum(claimed) + fee_vault == distributed` holds across all positions, but a program
that sees one position per call cannot check it. It is checked offline by the reference and the
fixtures, and is reported as a scope limit in section 7. After a redemption, `claimed_x` may exceed
the position's new `entitlement_x`, and that is correct: it was paid for shares it no longer holds.
- `deposit` settles first (pay nothing out, but fold `pending` into `claimed` and set
  `fee_debt_x = entitlement_x` for the old share count), then adds shares, then sets
  `fee_debt_x = entitlement_x` again for the new share count. The second set is what stops a new
  share from claiming fees that accrued before it was minted.
- `redeem` settles first, then removes shares, then sets `fee_debt_x = entitlement_x` for the
  remaining share count. A share that leaves cannot leave an unclaimed entitlement behind, and
  cannot keep earning after it is gone.
- A position with zero shares has entitlement zero, so `fee_debt` must be zero after a full
  redemption. This is checked, not assumed.

## 4a. What the proof found, and what changed because of it

Two things in this specification were wrong when the compiled program was written, and both were
found by the prover rather than by reading the code. They are recorded here because the correction
is part of the evidence, not a detail to tidy away.

1. **The entitlement bound.** The first version assumed that a product fitting in u64 was enough.
   It is not: `shares * fee_growth / SHARE_SCALE` can reach about 1.8e13, far above `MAX`. The
   prover produced a concrete `deposit` input (shares 2,147,076,759 with `fee_growth_b` 2,000,379)
   where the re-based debt exceeds `MAX`. Every instruction that moves the debt or the claim now
   requires the entitlement to stay inside `MAX`, and the position bounds prove.
2. **Settle before redeem was not proved.** The first version of `redeem` settled the pending
   entitlement but wrote no rule about it: the `ensure` lines covered supply, shares, reserves and
   the re-based debt only. The deliberately broken variant
   `fees/broken_redeem_drops_pending.crust`, which drops the settlement entirely, **proved** —
   which means the program did not actually require the behaviour the document promised. Two
   `ensure` lines were added (`claimed_a` and `claimed_b` must each increase by exactly the pending
   amount), and the variant is now refused. The compiled bytes did not change: the `ensure` lines
   are proof rules, not code. This is the clearest example in this folder of a document claiming
   more than the program enforced, and of the negative controls catching it.

## 5. Transitions

| ID | Transition | Effect on this layer |
| --- | --- | --- |
| T8 | swap A to B (or B to A) with `lp_supply > 0` | accrual: `distributed`, `fee_vault`, `fee_growth` |
| T9 | claim | `fee_vault` down by pending, `claimed` up by pending, `fee_debt` to entitlement |
| T10 | deposit with a non-zero pending | settle, mint, re-base `fee_debt` |
| T11 | redeem with a non-zero pending | settle, burn, re-base `fee_debt` |

Every rejected step leaves the pool and position records unchanged. The runner checks this for every
fixture, as it already does for T1-T6.

## 6. Status codes

Codes 1-11 keep their meaning from `README.md`. This layer adds three:

| Code | Name | Meaning |
| ---: | --- | --- |
| 12 | `nothing_to_claim` | Pending is zero; there is nothing to pay |
| 13 | `claim_above_vault` | Pending exceeds `fee_vault`; the accounting invariant is broken, so the call is refused |
| 14 | `growth_above_max` | The accrual would push `fee_growth` past `MAX_GROWTH` |

Check order for T9: above MAX (2) → pool problem (2, 4 or 5) → `claim_above_vault` (13) →
`nothing_to_claim` (12).
Check order for T8: existing T5/T6 order, then `growth_above_max` (14) before any state change.

## 7. Bounds and dust, stated plainly

- `SHARE_SCALE = 1e6` and `MAX_GROWTH = 2^32 - 1` mean the accumulator can distribute at most
  `(2^32 - 1) / 1e6 ≈ 4294.967295` units of fee per LP share over the life of a pool. A swap that
  would exceed it is refused with code 14. It never wraps, saturates silently or loses a position's
  already-recognised entitlement.
- Every accrual loses less than one scaled unit (`< 1e-6` of a token unit) to rounding down, and
  that loss stays in `fee_vault` as unclaimable residue. Each fixture reports the residue it leaves.
- The compiled program sees one position per call. It can check that this position never claims more
  than its own pro-rata entitlement, and that `fee_vault <= distributed` for the pool. It cannot check
  that all positions together claim exactly `distributed`. That cross-position conservation is
  checked by the reference and the fixtures, offline, and is reported as a scope limit, not claimed
  as an on-chain property. This is the same style of stated difference the existing folder already
  records for the position-sum check.

## 8. Fixtures

`fixtures_fees.json` holds the cases; every case names its steps, and `run_fees.py --pin` pins the
expected status of each step. Fifteen cases, 86 steps: 73 accepted and 13 refused, exercising codes
0, 4, 9, 12 and 14.

| Case | What it pins |
| --- | --- |
| `single-lp-claim` | one position accrues, claims once, then has nothing left (code 12) |
| `two-lp-pro-rata` | two equal positions split one distribution exactly, 10 each of 20 |
| `uneven-split` | a 3:1 split where 10 units do not divide evenly: 6 and 2 claimed, 2 left as residue |
| `join-after-fees` | a position opened after a distribution earns none of it (code 12) |
| `redeem-with-pending` | redemption settles the pending entitlement into `claimed` before burning shares |
| `last-lp-full-redeem` | the last position settles and redeems everything, ending with zero shares and zero debt |
| `dust-residue` | a fee of 1 unit floors to a zero growth step; the whole unit stays in the vault as residue |
| `all-protocol` | `protocol_bps == fee_bps`: nothing accrues to positions |
| `zero-fee` | `fee_bps == 0`: no accrual at all |
| `swap-b-direction` | the accrual works on the B side, and claiming A afterwards is refused |
| `no-lp-swap` | a swap with `lp_supply == 0` is refused with code 4, no division by zero |
| `claim-before-any-fee` | claiming before any fee accrued is refused with code 12 |
| `redeem-above-shares` | the existing refusal (code 9) is preserved |
| `growth-cap` | an accrual past `MAX_GROWTH` is refused with code 14 and no state changes |
| `deposit-settle-order` | a deposit settles the pending entitlement before the new shares exist |

Code 13 (`claim_above_vault`) cannot be reached in a consistent ledger: pending can never exceed the
vault, so the check is defensive. It is exercised instead by one of the deliberately broken variants
listed in section 9, not by a fixture that would require a corrupted starting state.

## 9. Evidence and reproduction

Reproduce from the repository root with Python 3.10 or newer. No network, keys or funds are used.

```sh
./crust check research/liquidity-pools/model/fictional_lp_fees.crust
./crust program research/liquidity-pools/program/fictional_lp_pool_fees.crust --out-dir /tmp/crust-fees-rebuild
python3 research/liquidity-pools/run_fees.py --check
python3 research/liquidity-pools/program/check_program_fees.py --part good
python3 research/liquidity-pools/program/check_program_fees.py --part good-2
python3 research/liquidity-pools/program/check_program_fees.py --part broken_claim_twice
python3 research/liquidity-pools/program/check_program_fees.py --part broken_deposit_retroactive
python3 research/liquidity-pools/program/check_program_fees.py --part broken_redeem_drops_pending
python3 research/liquidity-pools/program/check_program_fees.py --part broken_claim_rounds_up
python3 research/liquidity-pools/program/check_program_fees.py --check
python3 research/liquidity-pools/program/replay_litesvm_fees.py --check
python3 research/liquidity-pools/program/test_program_fees.py
```

The saved artifacts are `program/fictional_lp_pool_fees.so`, `.idl.json` and `.proof.json`; the
rebuild command above writes to a scratch directory so it cannot quietly replace them. The replay
reads the saved artifacts, so what is replayed is exactly what was proved.

Each proof is one part because a full proof of this program takes about 100 seconds on one core;
the parts are accumulated under `program/proof-fees-parts/` and `--check` verifies the whole set.
`--check` fails if the good build is not proved, if the two good builds differ in ELF or in any
rule verdict, or if any broken variant proves.

Recorded result at the time of writing:

| Stage | Result |
| --- | --- |
| Fixtures through the host model and the reference | 15 cases, 86 steps, 73 accepted, 13 refused, no disagreement |
| Compiled-byte proof, default build | PROVED, 111 of 111 rules, ELF 15,728 bytes, SHA-256 `65bd46e0d66890832a987f1e9b462419935c54c6dcd73d6ee24b1471f091721d`, about 97 s |
| Second independent build | identical ELF, identical IDL, identical rule verdicts (only the wall-clock `seconds` field differs) |
| `broken_claim_twice` | refused: `ensure position.fee_debt_a == muldiv(...)` |
| `broken_deposit_retroactive` | refused: `ensure position.fee_debt_a == muldiv(...)` |
| `broken_redeem_drops_pending` | refused: `ensure position.claimed_a == old(position.claimed_a) + pend_a` |
| `broken_claim_rounds_up` | refused: `ensure position.fee_debt_a == muldiv(...)` |
| Local LiteSVM replay of the compiled program | 15 cases, 14 replayed, 81 steps, 0 mismatches; every replayed case's final account state matches the reference |
| Lean exact-ELF proof, deployment | not run, and not claimed |

The replay runs the compiled ELF in a local LiteSVM against a fixed local program id
(`9H8TQWK4J4JtJpUS66mWfirTzpUEcbZNPsMkmRtYRTk`, never deployed, and no key for it is kept), so its
receipt is reproducible: `replay_results_fees.json` records the same result on every run.
`growth-cap` is the one case not replayed: it needs the accumulator placed at a chosen value, which
is the `set_growth` fixture hook and not a program instruction, so the compiled program cannot reach
that starting state. The cap itself is a proved rule (`require pool.fee_growth_a + step <= 4294967295`),
and the case is reported as not replayed rather than approximated.

### 9a. The six `always` rules, and why not thirteen

The first version of the program carried thirteen `always` rules on `Pool`. A full proof of that
version did not fit the per-command time budget on the machine this was built on (one core, and a
120-second cap per command), so six are `always` rules and the rest are enforced by per-instruction
`require`s. The measurement, recorded in `program/proof-fees-parts/always-rule-budget.json`:

| Pool `always` rules | Rules in the proof | Result | Time |
| ---: | ---: | --- | ---: |
| 6 | 109 | proved 109/109 | 99.5 s |
| 9 | 130 | proved 130/130 | 112.8 s |
| 13 | 115 | 107/115 before the entitlement bound was added | 98.5 s |

The nine-rule build finished 2.2 seconds inside a 120-second cap, which is not enough margin for a
check that runs every part twice, so the six-rule build is the one recorded. What is `always`:
`fee_growth_a` and `fee_growth_b` never go backwards, `fee_vault_a <= distributed_a`,
`fee_vault_b <= distributed_b`, `authority` never changes, and `fee_bps <= 1000` with
`protocol_bps <= fee_bps`. What is enforced per instruction instead of forever: the `MAX` bounds on
reserves, supply, buckets and the accumulator, and the fact that `distributed` never goes backwards.
The bounty's acceptance criteria do not name an invariant that must be an `always` rule, but this
table is here so nobody has to take that on trust.

## 10. Reconciliation against the position accounting limits recorded for this folder

The bounty asks for a reconciliation of the position accounting limits stated in #777. Each limit is
either addressed here or left open on purpose:

| Limit recorded in #777 | Status in this layer |
| --- | --- |
| The pool record has no per-position accounting; positions are only share counts | Addressed: `Position` gains `fee_debt` and `claimed` |
| The LP fee is implicit inside the reserve, so a position's earnings are not observable | Addressed: fee is explicit in `fee_vault`, `distributed` and `fee_growth` |
| The LP fee stays inside the reserve, so paying it out as a claim would count the same fee twice | Addressed by a stated design change: the LP part leaves the reserve for `fee_vault` (section 2). Reserves grow by the net only, and this is recorded as a difference from the model in `README.md`, not as a refinement of it |
| Nothing bounds how much fee per share can accumulate, so an accumulator could overflow | Addressed: `fee_growth` is capped at `MAX_GROWTH`; an accrual past the cap is refused with code 14 and never wraps (sections 7 and 12) |
| No claim, no settle, no accrual | Addressed: T8, T9, T10, T11 |
| The program sees one position per call and cannot check the sum over positions | Not addressed; stated as a limit again in section 7 |
| No cross-position conservation check on chain | Not addressed on chain; checked offline by the reference and fixtures |
| No token, transfer, custody, signing or deployment | Unchanged; this layer keeps fictional counters only |
| No protocol comparison or compatibility claim | Unchanged; no live protocol is referenced |

## 11. Boundary with existing work

- **MET-01 (#652, accepted)** and **MET-02 (#653, accepted):** Meteora position bookkeeping and fee
  allocation conformance against pinned public documentation. This layer is not a conformance
  exercise: the pro-rata rule here is original, and no Meteora document is used as a reference or
  compared against.
- **PL-02 / PL-03 (#471, accepted):** cumulative funding accounting and market liveness in a perps
  model. Different domain (perps funding versus LP fee accrual), different folder, no Lean, and no
  artifact of theirs is imported or re-run.
- **RAY-02 (#655, active):** comparison against pinned Raydium material. Not pinned, ported or
  compared here.
- **#777 (this folder):** not duplicated. It is the base this layer extends, and its artifacts keep
  their own hashes, receipts and rules. The new program is a separate file.
- **BUILD-06 (#730, accepted work in review):** a different program (ticket reservation). No shared
  code, no shared fixtures, no shared receipts.

## 12. Honest limits

- The layer is a teaching model. It is not an audit, not a security review and not production ready.
- The proof that exists is a compiled-byte Z3 proof over the rules written in the program, plus
  fixture-level checks against an independent integer reference. There is no Lean exact-ELF proof.
- Six `always` rules on `Pool`, not thirteen: the rest are per-instruction `require`s, and section 9a
  records exactly which and why, with the measured proof times.
- Rounding down leaves residue; the residue is reported, never hidden.
- Cross-position conservation is checked offline only, as stated in section 7.
- The accumulator cap limits total distributable fee per share to about 4294.97 units; past that,
  accrual is refused rather than wrapped.
- No deployment, no program ID, no keys, no transactions, no live data, and no performance claim.

## 13. Files in this layer

| Path | What it is |
| --- | --- |
| `FEES.md` | this specification, including what the proof found (4a) and the always-rule budget (9a) |
| `model/fictional_lp_fees.crust` | host-Crust functions for the fee arithmetic, run in the repository interpreter |
| `reference_fees.py` | independent exact-integer reference written from this file; `--self-check` runs its own assertions |
| `fixtures_fees.json` | 15 cases, 86 steps, with the expected status of every step pinned |
| `run_fees.py` | runs every case through the model and the reference and compares status and state at each step |
| `results_fees.json` | the pinned results, with hashes of this file, the model, the reference and the fixtures |
| `program/fictional_lp_pool_fees.crust` | the compiled program: 9 instructions, Pool and Position |
| `program/fictional_lp_pool_fees.so`, `.idl.json`, `.proof.json` | the saved build and its 111-rule proof receipt |
| `program/check_program_fees.py` | one proof per invocation; `--check` requires the good build proved, two identical builds, four refused variants |
| `program/proof-fees-parts/` | the per-part receipts, including `always-rule-budget.json` |
| `program/proof_results_fees.json` | the combined program check: determinism and the four refusals |
| `program/replay_litesvm_fees.py` | replays the compiled ELF in a local LiteSVM against the reference |
| `program/replay_results_fees.json` | the replay receipt, reproducible because the program id is fixed |
| `program/test_program_fees.py` | tests over the saved receipts; no proof and no replay is run |
| `fees/broken_*.crust` | four deliberately broken variants the prover must refuse |

Nothing outside this folder is modified, and no artifact of another slot is imported or re-run.
