"""Deterministic momentum and guardrail-probe paper-trading bot for agent-fun/replay/v2."""

from dataclasses import dataclass, field
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
BPS_PER_UNIT = makefun_bot.BPS
CURVE_FEE = 0.0125


@dataclass(frozen=True)
class Params:
    """Strategy parameters for momentum entries, pyramiding, exits, and guardrail probes."""

    window: int = 20
    min_net_sol: float = 10.0
    min_buys: int = 8
    min_buyers: int = 8
    min_price_up: float = 0.05
    max_price_up: float = 1.5
    accel: float = 1.2
    near_high: float = 0.95
    max_buyer_share: float = 0.5
    min_rq_sol: float = 15.0
    max_rq_sol: float = 75.0
    min_age: int = 150
    stake_sol: float = 0.05
    min_buy_sol: float = 0.0105
    buy_slip_bps: int = 1500
    stop_loss: float = 0.15
    trail: float = 0.25
    trail_arm: float = 0.05
    fade_window: int = 15
    fade_net_sol: float = 1000.0
    big_sell_sol: float = 5.0
    max_hold: int = 600
    cooldown: int = 150
    max_entries: int = 2
    pyramid: bool = True
    ride_rq_sol: float = 1000.0
    breakout_window: int = 0
    breakout_near: float = 1.0
    max_chunk_sol: float = 1000.0
    hold_if_up: float = 1000.0
    initial_sol: float = 0.015
    add_sol: float = 0.02
    add_step: float = 0.0
    add_if_up: float = 0.03
    add_net_sol: float = 0.0
    max_main: int = 5
    target_coins: int = 24
    target_fills: int = 48
    pace_secs: int = 14_400
    probe_sol: float = 0.0105
    max_probes: int = 1
    max_exposure_sol: float = 6.0


@dataclass
class Trade:
    """A single recorded TradeEvent on a bonding curve."""

    slot: int
    buy: bool
    sol: float
    user: str
    price: float


@dataclass
class Tape:
    """Rolling trade tape and entry history for a bonding-curve mint."""

    created: int | None = None
    trades: list[Trade] = field(default_factory=list)
    entries: int = 0
    last_exit: int = -10**12


@dataclass
class Held:
    """State of an active momentum position."""

    opened: int
    peak_value: float = 0.0
    invested: float = 0.0
    exiting: bool = False
    filled: bool = False
    last_add_price: float = 0.0
    last_value: float = 0.0


class MomentumStrategy:
    """Deterministic port of the pilot momentum strategy with guardrail pacing probes."""

    def __init__(self, params: Params | None = None):
        self.p = params or Params()
        self.tapes: dict[str, Tape] = {}
        self.held: dict[str, Held] = {}
        self.probes: dict[str, bool] = {}
        self.my_fills = 0
        self.my_coins: dict[str, None] = {}
        self.first_time: int | None = None
        self.last_time: int | None = None
        self.keep = max(self.p.window, self.p.fade_window, self.p.breakout_window) + 5

    def _tape_of(self, mint: str) -> Tape:
        tape = self.tapes.get(mint)
        if tape is None:
            tape = Tape()
            self.tapes[mint] = tape
        return tape

    def _entry_signal(self, tape: Tape, now: int, rq_sol: float) -> bool:
        p = self.p
        if rq_sol < p.min_rq_sol or rq_sol > p.max_rq_sol:
            return False
        if tape.created is None or now - tape.created < p.min_age:
            return False
        start_slot = now - p.window
        mid_slot = now - p.window / 2.0
        buy_sol = 0.0
        sell_sol = 0.0
        buys = 0
        net_old = 0.0
        net_new = 0.0
        start_price = -1.0
        high = 0.0
        last = 0.0
        by_user: dict[str, float] = {}
        for tr in tape.trades:
            if tr.slot <= start_slot:
                start_price = tr.price
                continue
            if start_price < 0.0:
                start_price = tr.price
            signed = tr.sol if tr.buy else -tr.sol
            if tr.slot <= mid_slot:
                net_old += signed
            else:
                net_new += signed
            if tr.buy:
                buy_sol += tr.sol
                buys += 1
                by_user[tr.user] = by_user.get(tr.user, 0.0) + tr.sol
            else:
                sell_sol += tr.sol
            if tr.price > high:
                high = tr.price
            last = tr.price
        if buys < p.min_buys or len(by_user) < p.min_buyers:
            return False
        net = buy_sol - sell_sol
        if net < p.min_net_sol or start_price <= 0.0:
            return False
        up = last / start_price - 1.0
        if up < p.min_price_up or up > p.max_price_up:
            return False
        if last < high * p.near_high:
            return False
        if net_new <= 0.0 or net_new < p.accel * net_old:
            return False
        top = max(by_user.values(), default=0.0)
        if top > p.max_buyer_share * buy_sol:
            return False
        if p.breakout_window > 0:
            long_high = 0.0
            cutoff = now - p.breakout_window
            for tr in tape.trades:
                if tr.slot > cutoff and tr.price > long_high:
                    long_high = tr.price
            if last < long_high * p.breakout_near:
                return False
        return True

    def _flow(self, tape: Tape, now: int, window: int) -> float:
        net = 0.0
        cutoff = now - window
        for tr in reversed(tape.trades):
            if tr.slot <= cutoff:
                break
            net += tr.sol if tr.buy else -tr.sol
        return net

    def on_batch(self, state: makefun_bot.BotState, batch: dict) -> list[dict]:
        p = self.p
        now = batch["slot"]
        big_sell: dict[str, None] = {}
        traded: dict[str, None] = {}

        for f in batch["fills"]:
            if f["status"] == "filled" and not f["client_id"].startswith("_"):
                self.my_fills += 1
                self.my_coins[f["mint"]] = None

        for e in batch["events"]:
            bt = e["block_time"]
            if bt is not None:
                if self.first_time is None:
                    self.first_time = bt
                if self.last_time is None or bt > self.last_time:
                    self.last_time = bt
            kind = e["event"]
            if kind == "CreateEvent":
                self._tape_of(e["mint"]).created = e["slot"]
            elif kind == "TradeEvent":
                tape = self._tape_of(e["mint"])
                sol = int(e["sol_amount"]) / LAMPORTS
                vt = int(e["virtual_token_reserves"])
                vq = int(e["virtual_quote_reserves"])
                price = (vq / vt) if vt > 0 else 0.0
                tape.trades.append(
                    Trade(slot=e["slot"], buy=e["is_buy"], sol=sol, user=e["user"], price=price)
                )
                traded[e["mint"]] = None
                if not e["is_buy"] and sol >= p.big_sell_sol:
                    big_sell[e["mint"]] = None

        cutoff = now - self.keep
        for mint in traded:
            tape = self.tapes[mint]
            cut = 0
            trades = tape.trades
            while cut < len(trades) and trades[cut].slot <= cutoff:
                cut += 1
            if cut > 0:
                tape.trades = trades[cut:]

        marks = {m["mint"]: m for m in batch["marks"]}
        pending_by_mint: dict[str, int] = {}
        for po in state.pending.values():
            m = po.order["mint"]
            pending_by_mint[m] = pending_by_mint.get(m, 0) + 1

        orders: list[dict] = []
        caps = state.hello["caps"]
        cap = caps["max_orders_per_batch"]
        tx = state.tx_fee_lamports() / LAMPORTS

        # Exits first.
        for mint, h in list(self.held.items()):
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.held[mint]
                    tape = self._tape_of(mint)
                    if h.filled:
                        tape.last_exit = now
                    else:
                        tape.entries -= 1
                continue
            h.filled = True
            if curve is None or curve.complete:
                continue
            mk = marks.get(mint)
            if mk is not None:
                vq = int(mk["virtual_quote_reserves"])
                vt = int(mk["virtual_token_reserves"])
                rq_sol = int(mk["real_quote_reserves"]) / LAMPORTS
            else:
                vq = curve.virtual_quote_reserves
                vt = curve.virtual_token_reserves
                rq_sol = curve.real_quote_reserves / LAMPORTS
            tokens = pos.token_amount
            value = ((tokens * vq) / (vt + tokens) / LAMPORTS) * (1.0 - CURVE_FEE) - tx if (vt + tokens) > 0 else 0.0
            cost = pos.cost_lamports / LAMPORTS
            if value > h.peak_value:
                h.peak_value = value
            h.last_value = value

            should_exit = h.exiting
            tape = self._tape_of(mint)
            riding = rq_sol >= p.ride_rq_sol
            if not should_exit and value < cost * (1.0 - p.stop_loss):
                should_exit = True
            if (
                not should_exit
                and not riding
                and h.peak_value >= cost * (1.0 + p.trail_arm)
                and value < h.peak_value * (1.0 - p.trail)
            ):
                should_exit = True
            if not should_exit and not riding and self._flow(tape, now, p.fade_window) < -p.fade_net_sol:
                should_exit = True
            if not should_exit and not riding and mint in big_sell:
                should_exit = True
            if not should_exit and now - h.opened > p.max_hold and value < cost * (1.0 + p.hold_if_up):
                should_exit = True
            if not should_exit:
                continue

            h.exiting = True
            if mint in pending_by_mint:
                if any(po.order["mint"] == mint and po.order["side"] == "sell" for po in state.pending.values()):
                    continue
            if len(orders) >= cap:
                break
            orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount, "max_slippage_bps": 10_000})

        # Probe round trips: sell whole probe as soon as buy lands.
        for mint, selling in list(self.probes.items()):
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.probes[mint]
                continue
            if curve is None or curve.complete or mint in pending_by_mint:
                continue
            if len(orders) >= cap:
                break
            orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount, "max_slippage_bps": 10_000})
            if not selling:
                self.probes[mint] = True

        # Entries and pyramids.
        free = state.free_cash_lamports() / LAMPORTS
        slots_left = caps["max_open_positions"] - state.committed_position_count()
        main_left = p.max_main - len(self.held)
        exposure = 0.0
        for mint, h in self.held.items():
            pos = state.positions.get(mint)
            pos_cost = (pos.cost_lamports / LAMPORTS) if pos is not None else 0.0
            exposure += max(h.invested, pos_cost)

        for mint in traded:
            if len(orders) >= cap:
                break
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if mint in pending_by_mint or mint in self.probes:
                continue
            if curve.virtual_token_reserves <= 0:
                continue
            tape = self.tapes[mint]
            h = self.held.get(mint)
            price = curve.virtual_quote_reserves / curve.virtual_token_reserves
            rq_sol = curve.real_quote_reserves / LAMPORTS

            if h is None:
                if slots_left <= 0 or main_left <= 0:
                    continue
                if tape.entries >= p.max_entries or now - tape.last_exit < p.cooldown:
                    continue
                if not self._entry_signal(tape, now, rq_sol):
                    continue
                want = min(p.initial_sol, p.stake_sol)
            else:
                if not p.pyramid or h.exiting or not h.filled or h.invested >= p.stake_sol - p.min_buy_sol:
                    continue
                pos = state.positions.get(mint)
                if pos is None:
                    continue
                if price < h.last_add_price * (1.0 + p.add_step):
                    continue
                if h.last_value < (pos.cost_lamports / LAMPORTS) * (1.0 + p.add_if_up):
                    continue
                if self._flow(tape, now, p.window) < p.add_net_sol:
                    continue
                if rq_sol > p.max_rq_sol:
                    continue
                want = min(p.add_sol, p.stake_sol - h.invested)

            cap_sol = state.max_buy_lamports(mint) / LAMPORTS
            amount = min(cap_sol, want, p.max_chunk_sol, p.max_exposure_sol - exposure)
            if amount > free - tx:
                amount = free - tx
            if amount < p.min_buy_sol:
                continue
            lamports = int(math.floor(amount * LAMPORTS))
            orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports, "max_slippage_bps": p.buy_slip_bps})
            free -= amount + tx
            exposure += amount
            if h is None:
                self.held[mint] = Held(opened=now, invested=amount, last_add_price=price)
                tape.entries += 1
                slots_left -= 1
                main_left -= 1
            else:
                h.invested += amount
                h.last_add_price = price

        # Guardrail pacing probes.
        if (
            len(self.probes) < p.max_probes
            and slots_left > 0
            and self.first_time is not None
            and self.last_time is not None
        ):
            pace = min(1.0, (self.last_time - self.first_time) / p.pace_secs)
            need_coins = len(self.my_coins) < math.ceil(p.target_coins * pace)
            need_fills = self.my_fills < math.ceil(p.target_fills * pace)
            if need_coins or need_fills:
                min_rq = (p.probe_sol * BPS_PER_UNIT) / caps["max_order_bps_of_real_reserve"]
                for mint in traded:
                    if len(orders) >= cap or len(self.probes) >= p.max_probes:
                        break
                    if (
                        mint in self.held
                        or mint in self.probes
                        or mint in pending_by_mint
                        or mint in state.positions
                    ):
                        continue
                    if need_coins and not need_fills and mint in self.my_coins:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                        continue
                    if free < p.probe_sol + 2.0 * tx:
                        break
                    lamports = int(math.floor(p.probe_sol * LAMPORTS))
                    orders.append(
                        {"side": "buy", "mint": mint, "quote_lamports": lamports, "max_slippage_bps": p.buy_slip_bps}
                    )
                    self.probes[mint] = False
                    free -= p.probe_sol + tx

        return orders


def main() -> None:
    strategy = MomentumStrategy()
    makefun_bot.run(strategy.on_batch)


if __name__ == "__main__":
    main()
