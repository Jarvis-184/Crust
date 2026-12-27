"""Independent exact-integer reference for the fictional LP fee layer in FEES.md.

Written from FEES.md alone. It imports nothing from Crust, nothing from `reference.py`, and
runs no compiled artifact. It keeps the pool and position records in ordinary Python integers
so that every rounding decision is visible and checkable by hand.

Run `python3 reference_fees.py --self-check` for the built-in assertions.
"""

MAX = 2**32 - 1
SCALE = 1_000_000
MAX_GROWTH = MAX

ACCEPTED = 0
ZERO_AMOUNT = 1
ABOVE_MAX = 2
POOL_NOT_EMPTY = 3
POOL_EMPTY = 4
INCONSISTENT_STATE = 5
RESULT_ABOVE_MAX = 6
ZERO_SHARES = 7
MATCHING_ABOVE_MAX_B = 8
SHARES_ABOVE_POSITION = 9
ZERO_OUTPUT = 10
BELOW_MIN_OUT = 11
NOTHING_TO_CLAIM = 12
CLAIM_ABOVE_VAULT = 13
GROWTH_ABOVE_MAX = 14

NAMES = {
    ACCEPTED: "accepted",
    ZERO_AMOUNT: "zero_amount",
    ABOVE_MAX: "above_max",
    POOL_NOT_EMPTY: "pool_not_empty",
    POOL_EMPTY: "pool_empty",
    INCONSISTENT_STATE: "inconsistent_state",
    RESULT_ABOVE_MAX: "result_above_max",
    ZERO_SHARES: "zero_shares",
    MATCHING_ABOVE_MAX_B: "matching_above_max_b",
    SHARES_ABOVE_POSITION: "shares_above_position",
    ZERO_OUTPUT: "zero_output",
    BELOW_MIN_OUT: "below_min_out",
    NOTHING_TO_CLAIM: "nothing_to_claim",
    CLAIM_ABOVE_VAULT: "claim_above_vault",
    GROWTH_ABOVE_MAX: "growth_above_max",
}


def name(code):
    return NAMES.get(code, f"unknown_{code}")


def ceil_div(x, d):
    return -(-x // d)


def floor_div(x, d):
    return x // d


class Ledger:
    """Pools and positions as plain records. Every transition returns a status code."""

    def __init__(self):
        self.pools = {}
        self.positions = {}

    # ---------- pool and position lifecycle ----------

    def create_pool(self, pool_id, authority, fee_bps, protocol_bps):
        if fee_bps > 1000 or protocol_bps > fee_bps:
            return INCONSISTENT_STATE
        self.pools[pool_id] = {
            "authority": authority,
            "reserve_a": 0, "reserve_b": 0, "lp_supply": 0,
            "bucket_a": 0, "bucket_b": 0,
            "fee_bps": fee_bps, "protocol_bps": protocol_bps,
            "fee_growth_a": 0, "fee_growth_b": 0,
            "fee_vault_a": 0, "fee_vault_b": 0,
            "distributed_a": 0, "distributed_b": 0,
        }
        return ACCEPTED

    def open_position(self, pos_id, pool_id, holder):
        if pool_id not in self.pools:
            return POOL_EMPTY
        self.positions[pos_id] = {
            "pool": pool_id, "holder": holder, "shares": 0,
            "fee_debt_a": 0, "fee_debt_b": 0,
            "claimed_a": 0, "claimed_b": 0,
        }
        return ACCEPTED

    # ---------- fee arithmetic ----------

    def entitlement(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        return floor_div(pos["shares"] * pool["fee_growth_" + asset], SCALE)

    def pending(self, pos_id, asset):
        return self.entitlement(pos_id, asset) - self.positions[pos_id]["fee_debt_" + asset]

    def _accrue(self, pool, asset, lp_fee):
        """Add lp_fee to the pool's distribution and move the accumulator. Returns a status."""
        if lp_fee == 0:
            return ACCEPTED
        if pool["lp_supply"] == 0:
            return POOL_EMPTY
        step = floor_div(lp_fee * SCALE, pool["lp_supply"])
        if pool["fee_growth_" + asset] + step > MAX_GROWTH:
            return GROWTH_ABOVE_MAX
        pool["fee_growth_" + asset] += step
        pool["distributed_" + asset] += lp_fee
        pool["fee_vault_" + asset] += lp_fee
        return ACCEPTED

    def _settle(self, pos_id, asset):
        """Fold the pending entitlement into claimed and re-base the debt. Pays nothing out."""
        ent = self.entitlement(pos_id, asset)
        pos = self.positions[pos_id]
        pend = ent - pos["fee_debt_" + asset]
        if pend > 0:
            pool = self.pools[pos["pool"]]
            if pend > pool["fee_vault_" + asset]:
                return CLAIM_ABOVE_VAULT
            pool["fee_vault_" + asset] -= pend
            pos["claimed_" + asset] += pend
        pos["fee_debt_" + asset] = ent
        return ACCEPTED

    def set_growth(self, pool_id, asset, value):
        """Fixture hook: place the accumulator at a chosen value so the cap can be exercised.

        This is not a program instruction. It exists so a fixture can reach the cap without
        running thousands of swaps, and it is applied identically on both sides.
        """
        self.pools[pool_id]["fee_growth_" + asset] = value
        return ACCEPTED

    # ---------- transitions ----------

    def initial_deposit(self, pos_id, amount_a, amount_b, claimed_shares):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if max(amount_a, amount_b, claimed_shares) > MAX:
            return ABOVE_MAX
        if pool["lp_supply"] != 0 or pool["reserve_a"] != 0 or pool["reserve_b"] != 0:
            return POOL_NOT_EMPTY
        if amount_a == 0 or amount_b == 0 or claimed_shares == 0:
            return ZERO_AMOUNT
        if pos["shares"] != 0:
            return INCONSISTENT_STATE
        if claimed_shares * claimed_shares > amount_a * amount_b:
            return ZERO_SHARES
        if claimed_shares < MAX and (claimed_shares + 1) * (claimed_shares + 1) <= amount_a * amount_b:
            return ZERO_SHARES
        pool["reserve_a"] = amount_a
        pool["reserve_b"] = amount_b
        pool["lp_supply"] = claimed_shares
        pos["shares"] = claimed_shares
        return ACCEPTED

    def deposit(self, pos_id, amount_a, max_b):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if max(amount_a, max_b) > MAX:
            return ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return POOL_EMPTY
        if amount_a == 0:
            return ZERO_AMOUNT
        matched_b = ceil_div(amount_a * pool["reserve_b"], pool["reserve_a"])
        minted = floor_div(amount_a * pool["lp_supply"], pool["reserve_a"])
        if matched_b > MAX or pool["reserve_a"] + amount_a > MAX:
            return RESULT_ABOVE_MAX
        if pool["reserve_b"] + matched_b > MAX or pool["lp_supply"] + minted > MAX:
            return RESULT_ABOVE_MAX
        if minted == 0:
            return ZERO_SHARES
        if matched_b > max_b:
            return MATCHING_ABOVE_MAX_B
        # settle before the new shares exist, then re-base for the new share count
        status = self._settle(pos_id, "a")
        if status != ACCEPTED:
            return status
        status = self._settle(pos_id, "b")
        if status != ACCEPTED:
            return status
        pool["reserve_a"] += amount_a
        pool["reserve_b"] += matched_b
        pool["lp_supply"] += minted
        pos["shares"] += minted
        pos["fee_debt_a"] = self.entitlement(pos_id, "a")
        pos["fee_debt_b"] = self.entitlement(pos_id, "b")
        return ACCEPTED

    def redeem(self, pos_id, shares):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        if shares > MAX:
            return ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return POOL_EMPTY
        if shares == 0:
            return ZERO_AMOUNT
        if shares > pos["shares"]:
            return SHARES_ABOVE_POSITION
        out_a = floor_div(shares * pool["reserve_a"], pool["lp_supply"])
        out_b = floor_div(shares * pool["reserve_b"], pool["lp_supply"])
        if out_a == 0 and out_b == 0:
            return ZERO_OUTPUT
        status = self._settle(pos_id, "a")
        if status != ACCEPTED:
            return status
        status = self._settle(pos_id, "b")
        if status != ACCEPTED:
            return status
        pool["reserve_a"] -= out_a
        pool["reserve_b"] -= out_b
        pool["lp_supply"] -= shares
        pos["shares"] -= shares
        pos["fee_debt_a"] = self.entitlement(pos_id, "a")
        pos["fee_debt_b"] = self.entitlement(pos_id, "b")
        return ACCEPTED

    def swap(self, pool_id, direction, amount_in, min_out):
        """direction is 'a_to_b' or 'b_to_a'. The LP fee leaves the reserve for the fee vault."""
        pool = self.pools[pool_id]
        if amount_in > MAX or min_out > MAX:
            return ABOVE_MAX
        if pool["lp_supply"] == 0 or pool["reserve_a"] == 0 or pool["reserve_b"] == 0:
            return POOL_EMPTY
        if pool["fee_bps"] > 1000 or pool["protocol_bps"] > pool["fee_bps"]:
            return INCONSISTENT_STATE
        if amount_in == 0:
            return ZERO_AMOUNT
        asset_in, asset_out = ("a", "b") if direction == "a_to_b" else ("b", "a")
        fee = 0 if pool["fee_bps"] == 0 else ceil_div(amount_in * pool["fee_bps"], 10000)
        protocol = 0 if pool["fee_bps"] == 0 else floor_div(fee * pool["protocol_bps"], pool["fee_bps"])
        lp_fee = fee - protocol
        net = amount_in - fee
        reserve_in = pool["reserve_" + asset_in]
        reserve_out = pool["reserve_" + asset_out]
        out = floor_div(reserve_out * net, reserve_in + net)
        if reserve_in + net > MAX or pool["bucket_" + asset_in] + protocol > MAX:
            return RESULT_ABOVE_MAX
        if out == 0:
            return ZERO_OUTPUT
        if out < min_out:
            return BELOW_MIN_OUT
        if pool["fee_growth_" + asset_in] + (0 if lp_fee == 0 else floor_div(lp_fee * SCALE, pool["lp_supply"])) > MAX_GROWTH:
            return GROWTH_ABOVE_MAX
        pool["reserve_" + asset_in] = reserve_in + net
        pool["reserve_" + asset_out] = reserve_out - out
        pool["bucket_" + asset_in] += protocol
        return self._accrue(pool, asset_in, lp_fee)

    def claim(self, pos_id, asset):
        pos = self.positions[pos_id]
        pool = self.pools[pos["pool"]]
        ent = self.entitlement(pos_id, asset)
        pend = ent - pos["fee_debt_" + asset]
        if pend > pool["fee_vault_" + asset]:
            return CLAIM_ABOVE_VAULT
        if pend == 0:
            return NOTHING_TO_CLAIM
        pool["fee_vault_" + asset] -= pend
        pos["claimed_" + asset] += pend
        pos["fee_debt_" + asset] = ent
        return ACCEPTED

    # ---------- checks ----------

    def check(self):
        """Return a list of violated invariants. Empty means every stated rule holds."""
        problems = []
        shares = {}
        claimed = {}
        for pos_id, pos in self.positions.items():
            pid = pos["pool"]
            shares[pid] = shares.get(pid, 0) + pos["shares"]
            for asset in ("a", "b"):
                claimed[(pid, asset)] = claimed.get((pid, asset), 0) + pos["claimed_" + asset]
            pool = self.pools[pid]
            for asset in ("a", "b"):
                ent = floor_div(pos["shares"] * pool["fee_growth_" + asset], SCALE)
                if pos["fee_debt_" + asset] > ent:
                    problems.append(f"{pos_id}: fee_debt_{asset} {pos['fee_debt_' + asset]} > entitlement {ent}")
        for pid, pool in self.pools.items():
            if shares.get(pid, 0) != pool["lp_supply"]:
                problems.append(f"{pid}: position shares {shares.get(pid, 0)} != lp_supply {pool['lp_supply']}")
            for asset in ("a", "b"):
                if pool["fee_vault_" + asset] > pool["distributed_" + asset]:
                    problems.append(f"{pid}: fee_vault_{asset} > distributed_{asset}")
                if claimed.get((pid, asset), 0) + pool["fee_vault_" + asset] != pool["distributed_" + asset]:
                    problems.append(f"{pid}: sum(claimed_{asset}) + vault_{asset} != distributed_{asset}")
        return problems


def pool_id_of(pos):
    return pos["pool"]


def _self_check():
    # two positions, one distribution, pro-rata split, then a claim each
    led = Ledger()
    assert led.create_pool("p", "auth", 30, 10) == ACCEPTED
    assert led.open_position("alice", "p", "alice-key") == ACCEPTED
    assert led.open_position("bob", "p", "bob-key") == ACCEPTED
    # 1,000,000 A and 1,000,000 B give 1,000,000 shares
    assert led.initial_deposit("alice", 1_000_000, 1_000_000, 1_000_000) == ACCEPTED
    assert led.deposit("bob", 1_000_000, MAX) == ACCEPTED
    pool = led.pools["p"]
    assert pool["lp_supply"] == 2_000_000, pool["lp_supply"]
    # a swap of 10,000 A: fee 30, protocol 10, lp_fee 20
    assert led.swap("p", "a_to_b", 10_000, 0) == ACCEPTED
    assert pool["distributed_a"] == 20 and pool["fee_vault_a"] == 20, pool
    assert pool["fee_growth_a"] == floor_div(20 * SCALE, 2_000_000), pool["fee_growth_a"]
    # each position holds half the shares, so each is entitled to half of the 20
    assert led.pending("alice", "a") == 10, led.pending("alice", "a")
    assert led.pending("bob", "a") == 10
    assert led.claim("alice", "a") == ACCEPTED
    assert led.claim("alice", "a") == NOTHING_TO_CLAIM
    assert led.claim("bob", "a") == ACCEPTED
    assert pool["fee_vault_a"] == 0
    assert led.check() == [], led.check()
    # a position opened after the distribution earns none of it
    assert led.open_position("carol", "p", "carol-key") == ACCEPTED
    assert led.pending("carol", "a") == 0
    # dust: a fee of 1 scaled unit that does not divide evenly
    led2 = Ledger()
    assert led2.create_pool("q", "auth", 1000, 0) == ACCEPTED
    assert led2.open_position("solo", "q", "k") == ACCEPTED
    assert led2.initial_deposit("solo", 3_000_000, 3_000_000, 3_000_000) == ACCEPTED
    assert led2.swap("q", "a_to_b", 3, 0) == ACCEPTED
    q = led2.pools["q"]
    # fee = ceil(3 * 1000 / 10000) = 1, all of it to the LP side
    assert q["distributed_a"] == 1, q["distributed_a"]
    # 1 * 1e6 / 3e6 floors to zero, so nothing is recognised and nothing can be claimed
    assert led2.claim("solo", "a") == NOTHING_TO_CLAIM
    assert q["fee_growth_a"] == 0, q["fee_growth_a"]
    assert q["fee_vault_a"] == 1, "the residue stays in the vault and is reported"
    assert led2.check() == [], led2.check()
    print("self-check OK")


if __name__ == "__main__":
    import sys
    if "--self-check" in sys.argv:
        _self_check()
    else:
        print(__doc__)
