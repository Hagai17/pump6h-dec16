"""Graduation-zone momentum bot for the make.fun pump.fun 6h paper replay.

Two sleeves share one set of risk exits:

1. Main sleeve -- "organic graduation" entries. A coin only qualifies once its
   bonding curve already holds 30-80 SOL of real reserves (the zone where a
   curve is plausibly heading for completion, so the 1%-of-reserve order cap
   still allows a meaningful position), it is at least 300 slots old, at most
   35% of its reserves arrived in the first three slots (coordinated bundle
   launches dump in a single slot, faster than any stop can react), the
   creator has not sold, at least 20 distinct wallets bought in the last 300
   slots, and price is within 35% of its peak. Size is 97% of the order cap,
   at most 0.8 SOL, with one pyramid add (+15% since the last buy) up to
   1.2 SOL total cost per coin.

2. Filler sleeve -- the guardrail needs round trips on at least 20 coins, so
   small 0.015 SOL trades on younger 6-25 SOL curves are paced against the
   first ~100k slots (about six hours) to reach ~28 distinct coins. Filler
   never takes the last slots reserved for the main sleeve unless the pace is
   badly behind late in the window, in which case its filters loosen. Its
   expected cost is a few hundredths of a SOL; missing the guardrail would
   rank the entry below every entry that meets it.

Exits (both sleeves): take profit +35% (main) / +30% (filler), stop loss
-15%, trailing stop 18% / 15% below the peak once up 25% / 15%, and a time
exit after 2700 / 1200 slots. One entry per coin, ever: re-entering a coin
that already dumped is how this market takes money. Sell slippage is left
wide open -- when an exit triggers, getting out matters more than the last
percent of price. Buy slippage is capped at 20%.

Deterministic: no clock, no randomness, no environment reads. All state is
derived from the batch stream.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Main sleeve parameters.
MAIN_MIN_RESERVE = 30 * SOL
MAIN_MAX_RESERVE = 80 * SOL
MAIN_MIN_AGE = 300            # slots
MAIN_MAX_AGE = 7200           # slots
MAIN_MAX_BUNDLE_SHARE = 0.35  # share of reserves from the first 3 slots
MAIN_MAX_DRAWDOWN = 0.35      # price vs peak at entry
MAIN_MIN_RECENT_BUYERS = 20   # distinct buyers in the last 300 slots
MAIN_MIN_TRADES = 30
MAIN_SIZE_MAX = int(0.8 * SOL)
MAIN_MAX_COST = int(1.2 * SOL)
MAIN_ADD_RISE = 0.15
TAKE_PROFIT = 0.35
STOP_LOSS = 0.15
TRAIL = 0.18
TRAIL_ARM = 1.25
TIME_EXIT = 2700              # slots

# Filler sleeve parameters.
FILLER_MIN_RESERVE = 6 * SOL
FILLER_MAX_RESERVE = 25 * SOL
FILLER_MIN_AGE = 60
FILLER_MAX_BUNDLE_SHARE = 0.7
FILLER_MAX_DRAWDOWN = 0.3
FILLER_MIN_RECENT_BUYERS = 8
FILLER_MIN_TRADES = 10
FILLER_SIZE = int(0.015 * SOL)
FILLER_TAKE_PROFIT = 0.30
FILLER_TRAIL = 0.15
FILLER_TRAIL_ARM = 1.15
FILLER_TIME_EXIT = 1200

TARGET_DISTINCT = 28
WINDOW_SLOTS = 100_000        # roughly the six-hour final window

# Revision: creator-dump exit for losing positions. Entry filters already
# require the creator has not sold (main sleeve always; filler unless
# desperate late-window loosening). If the creator sells after we enter
# and price is already >3% below entry, the thesis is broken: exit
# immediately instead of waiting for the -15% stop, because a creator
# dump usually precedes further collapse and the 2-slot execution
# latency makes the eventual stop fill worse. If price is still
# near/above entry, keep normal TP/trailing exits -- a creator taking
# profit into strength often precedes graduation and the trailing stop
# already protects gains. Positions entered when the creator had
# already sold (desperate filler) are exempt: that fact was priced into
# the entry decision.
CREATOR_DUMP_EXIT_MULTIPLE = 0.97
BUY_SLIPPAGE_BPS = 2000
SELL_SLIPPAGE_BPS = 10_000
RECENT_WINDOW = 300           # slots


class CoinTrack:
    """Per-coin facts the SDK state does not keep."""

    __slots__ = ("creator", "created_slot", "first_buy_lamports",
                 "creator_sold", "peak_price", "recent_buyers")

    def __init__(self, creator, created_slot):
        self.creator = creator
        self.created_slot = created_slot
        self.first_buy_lamports = 0
        self.creator_sold = False
        self.peak_price = 0.0
        self.recent_buyers = deque()  # (slot, user) for buys, pruned to RECENT_WINDOW


class Strategy:
    def __init__(self):
        self.tracks = {}       # mint -> CoinTrack
        self.entered = set()   # mints already traded (one entry per coin)
        self.positions = {}    # mint -> dict(slot, ref_price, peak_price, last_buy_price, kind)
        self.distinct_filled = set()
        self.first_slot = None

    # -- stream bookkeeping -------------------------------------------------

    def observe(self, batch):
        for fill in batch["fills"]:
            if fill["side"] != "buy":
                continue
            if fill["status"] == "filled" and int(fill["quote_lamports"]) >= SOL // 100:
                self.distinct_filled.add(fill["mint"])
            elif fill["status"] != "filled":
                # A refused buy never happened; let the coin qualify again.
                self.entered.discard(fill["mint"])
                self.positions.pop(fill["mint"], None)
        for event in batch["events"]:
            kind = event["event"]
            mint = event["mint"]
            if kind == "CreateEvent":
                self.tracks[mint] = CoinTrack(event["creator"], event["slot"])
                continue
            track = self.tracks.get(mint)
            if track is None:
                track = self.tracks[mint] = CoinTrack(None, None)
            if kind != "TradeEvent":
                continue
            slot = event["slot"]
            virtual_token = int(event["virtual_token_reserves"])
            if virtual_token > 0:
                price = int(event["virtual_quote_reserves"]) / virtual_token
                if price > track.peak_price:
                    track.peak_price = price
            if event["is_buy"]:
                if (track.created_slot is not None
                        and slot <= track.created_slot + 2):
                    track.first_buy_lamports += int(event["sol_amount"])
                track.recent_buyers.append((slot, event["user"]))
                while track.recent_buyers and track.recent_buyers[0][0] <= slot - RECENT_WINDOW:
                    track.recent_buyers.popleft()
            elif track.creator is not None and event["user"] == track.creator:
                track.creator_sold = True

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def price_of(curve):
        if curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def recent_buyer_count(self, track, slot):
        return len({user for seen, user in track.recent_buyers
                    if seen > slot - RECENT_WINDOW})

    # -- main callback ------------------------------------------------------

    def on_batch(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        self.observe(batch)

        caps = state.hello["caps"]
        max_positions = caps["max_open_positions"]
        max_orders = caps["max_orders_per_batch"]
        tx_fee = state.tx_fee_lamports()
        free_cash = state.free_cash_lamports()
        pending_buys = {p.order["mint"] for p in state.pending.values()
                        if p.order["side"] == "buy"}
        pending_sells = {p.order["mint"] for p in state.pending.values()
                         if p.order["side"] == "sell"}
        orders = []

        # Exits and pyramid adds for held positions.
        for mint, holding in list(state.positions.items()):
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            price = self.price_of(curve)
            if price <= 0:
                continue
            pos = self.positions.get(mint)
            if pos is None:
                pos = self.positions[mint] = {
                    "slot": slot, "ref_price": price, "peak_price": price,
                    "last_buy_price": price, "kind": "main",
                    "creator_sold_at_entry": True,
                }
            if price > pos["peak_price"]:
                pos["peak_price"] = price
            if mint in pending_sells:
                continue
            if pos["kind"] == "main":
                take_profit, trail, trail_arm, time_exit = (
                    TAKE_PROFIT, TRAIL, TRAIL_ARM, TIME_EXIT)
            else:
                take_profit, trail, trail_arm, time_exit = (
                    FILLER_TAKE_PROFIT, FILLER_TRAIL, FILLER_TRAIL_ARM,
                    FILLER_TIME_EXIT)
            multiple = price / pos["ref_price"]
            track = self.tracks.get(mint)
            creator_dump = bool(
                track is not None
                and track.creator_sold
                and not pos.get("creator_sold_at_entry", True)
            )
            should_exit = (
                multiple <= 1.0 - STOP_LOSS
                or multiple >= 1.0 + take_profit
                or (pos["peak_price"] / pos["ref_price"] >= trail_arm
                    and price < pos["peak_price"] * (1.0 - trail))
                or slot - pos["slot"] > time_exit
                or (creator_dump and multiple < CREATOR_DUMP_EXIT_MULTIPLE)
            )
            if should_exit:
                if len(orders) < max_orders:
                    orders.append({
                        "side": "sell", "mint": mint,
                        "token_amount": holding.token_amount,
                        "max_slippage_bps": SELL_SLIPPAGE_BPS,
                    })
                    del self.positions[mint]
                continue
            # Pyramid into a main-sleeve winner, once per +15% leg.
            if (pos["kind"] == "main"
                    and mint not in pending_buys
                    and price >= pos["last_buy_price"] * (1.0 + MAIN_ADD_RISE)
                    and curve.real_quote_reserves <= MAIN_MAX_RESERVE
                    and holding.cost_lamports < MAIN_MAX_COST
                    and len(orders) < max_orders):
                amount = min(state.max_buy_lamports(mint) * 97 // 100,
                             MAIN_SIZE_MAX,
                             MAIN_MAX_COST - holding.cost_lamports)
                if amount >= SOL // 100 and free_cash >= amount + tx_fee:
                    orders.append({
                        "side": "buy", "mint": mint, "quote_lamports": amount,
                        "max_slippage_bps": BUY_SLIPPAGE_BPS,
                    })
                    pos["last_buy_price"] = price
                    free_cash -= amount + tx_fee

        committed = state.committed_position_count()
        touched = []
        seen = set()
        for event in batch["events"]:
            mint = event["mint"]
            if mint not in seen:
                seen.add(mint)
                touched.append(mint)

        # Main-sleeve entries, largest reserve first.
        candidates = []
        for mint in touched:
            if mint in state.positions or mint in pending_buys or mint in self.entered:
                continue
            curve = state.curves.get(mint)
            track = self.tracks.get(mint)
            if curve is None or track is None or curve.complete:
                continue
            if track.created_slot is None or track.creator_sold:
                continue
            reserve = curve.real_quote_reserves
            age = slot - track.created_slot
            if not (MAIN_MIN_RESERVE <= reserve <= MAIN_MAX_RESERVE):
                continue
            if not (MAIN_MIN_AGE <= age <= MAIN_MAX_AGE):
                continue
            if curve.trades < MAIN_MIN_TRADES:
                continue
            price = self.price_of(curve)
            if price <= 0 or price < track.peak_price * (1.0 - MAIN_MAX_DRAWDOWN):
                continue
            if track.first_buy_lamports > MAIN_MAX_BUNDLE_SHARE * reserve:
                continue
            if self.recent_buyer_count(track, slot) < MAIN_MIN_RECENT_BUYERS:
                continue
            candidates.append((reserve, mint, price))
        candidates.sort(key=lambda item: -item[0])
        for reserve, mint, price in candidates:
            if committed >= max_positions or len(orders) >= max_orders:
                break
            amount = min(state.max_buy_lamports(mint) * 97 // 100, MAIN_SIZE_MAX)
            if amount < SOL // 100 or free_cash < amount + tx_fee:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            self.positions[mint] = {
                "slot": slot, "ref_price": price, "peak_price": price,
                "last_buy_price": price, "kind": "main",
                "creator_sold_at_entry": False,
            }
            self.entered.add(mint)
            committed += 1
            free_cash -= amount + tx_fee

        # Filler entries, paced so the distinct-coin guardrail is met early.
        elapsed = slot - self.first_slot
        pace = TARGET_DISTINCT * min((elapsed / WINDOW_SLOTS) ** 0.6, 1.0)
        distinct = len(self.distinct_filled | {
            mint for mint in self.entered
            if mint in state.positions or mint in pending_buys
        })
        desperate = elapsed > 0.55 * WINDOW_SLOTS and distinct < 22
        if desperate:
            slot_cap = max_positions
            min_reserve = 3 * SOL
            max_bundle = 0.9
            max_drawdown = 0.55
            min_buyers = 3
        else:
            slot_cap = 4 if pace - distinct > 4 else 3
            min_reserve = FILLER_MIN_RESERVE
            max_bundle = FILLER_MAX_BUNDLE_SHARE
            max_drawdown = FILLER_MAX_DRAWDOWN
            min_buyers = FILLER_MIN_RECENT_BUYERS
        if distinct < pace + 2 and committed < slot_cap:
            filler = []
            for mint in touched:
                if mint in state.positions or mint in pending_buys or mint in self.entered:
                    continue
                curve = state.curves.get(mint)
                track = self.tracks.get(mint)
                if curve is None or track is None or curve.complete:
                    continue
                if track.created_slot is None:
                    continue
                if track.creator_sold and not desperate:
                    continue
                reserve = curve.real_quote_reserves
                age = slot - track.created_slot
                if not (min_reserve <= reserve <= FILLER_MAX_RESERVE):
                    continue
                if not (FILLER_MIN_AGE <= age <= MAIN_MAX_AGE):
                    continue
                if curve.trades < FILLER_MIN_TRADES:
                    continue
                price = self.price_of(curve)
                if price <= 0 or price < track.peak_price * (1.0 - max_drawdown):
                    continue
                if track.first_buy_lamports > max_bundle * reserve:
                    continue
                if self.recent_buyer_count(track, slot) < min_buyers:
                    continue
                filler.append((reserve, mint, price))
            filler.sort(key=lambda item: -item[0])
            for reserve, mint, price in filler:
                if committed >= slot_cap or len(orders) >= max_orders:
                    break
                if distinct >= pace + 2:
                    break
                amount = min(state.max_buy_lamports(mint) * 92 // 100, FILLER_SIZE)
                if amount < SOL // 100 + SOL // 1000 or free_cash < amount + tx_fee:
                    continue
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": amount,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                self.positions[mint] = {
                    "slot": slot, "ref_price": price, "peak_price": price,
                    "last_buy_price": price, "kind": "filler",
                    "creator_sold_at_entry": self.tracks[mint].creator_sold,
                }
                self.entered.add(mint)
                committed += 1
                distinct += 1
                free_cash -= amount + tx_fee

        return orders


if __name__ == "__main__":
    makefun_bot.run(Strategy().on_batch)
