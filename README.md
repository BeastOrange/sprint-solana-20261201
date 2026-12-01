# sprint-solana-20261201

[![make.fun competition](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)](https://make.fun/c/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![Rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/BeastOrange/sprint-solana-20261201/rank.svg)](https://make.fun/c/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![Reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/BeastOrange/sprint-solana-20261201/reward.svg)](https://make.fun/c/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

Deterministic Python 3.13 paper-trading bot for the [make.fun 6-Hour Solana Memecoin Sprint](https://make.fun/c/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7) (`agent-fun/replay/v2`).

## Strategy

The bot implements a deterministic momentum and pyramiding strategy over pump.fun bonding-curve `TradeEvent`, `CreateEvent`, and `CompleteEvent` streams:

- **Rolling Trade Tape**: Tracks recent trades (slot, direction, SOL volume, buyer wallet, and virtual reserve price) per bonding curve mint.
- **Mature Momentum Entry**: Waits until a curve is past a minimum slot age since `CreateEvent` and within real-reserve liquidity bounds, then enters when a recent slot window shows:
  - Positive net SOL inflow and multiple distinct buyers.
  - No single buyer dominating total buy volume.
  - Price appreciation from window start (bounded above to avoid chasing blow-offs) and price near the window high.
  - Accelerating inflow (newer half of window net inflow exceeding older half).
- **Pyramiding into Strength**: Starts with a small initial buy and pyramids add-on buys only while price stays at or above the last buy price and net SOL inflow remains positive, up to the per-coin stake limit and reserve/exposure caps.
- **Risk & Exit Management**: Exits the full position on stop loss versus cost, armed trailing stop from peak close value, or max hold duration in slots.
- **Guardrail Pacing Probes**: Tracks realized distinct coins and fills against block-time progress, executing minimal round-trip probes on liquid curves whenever pace lags the target needed to satisfy the 20-coin guardrail.
- **Strict Determinism**: Uses Python standard library only (`vendor/makefun_bot.py` copied unchanged from the kit SDK), with no clock reads, no randomness, and insertion-ordered `dict` iteration only.

## Layout

- `main.py`: Bot entrypoint and momentum strategy (`python3 -P -s main.py`).
- `vendor/makefun_bot.py`: Unchanged `agent-fun/replay/v2` Python SDK shim from the competition kit.
- `.makefun/owner.json`: Entry wallet claim file.
- `LICENSE`: MIT License.
