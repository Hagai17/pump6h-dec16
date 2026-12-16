# Graduation-Zone Pyramid

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Hagai17/pump6h-dec16/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Hagai17/pump6h-dec16/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). Python entrypoint (`main.py`) on
the vendored make.fun bot shim in `vendor/makefun_bot.py`. No network, no
clock, no randomness: every decision derives from the batch stream, so two
executions produce byte-identical action logs.

## Strategy

Two sleeves share one set of risk exits.

**Main sleeve — organic graduation entries.** A coin qualifies only once its
bonding curve holds 30–80 SOL of real reserves (the zone where completion is
plausible and the 1%-of-reserve order cap still allows a meaningful size),
it is at least 300 slots old, at most 35% of its reserves arrived in the
first three slots (coordinated bundle launches dump in a single slot, faster
than any stop can react — this filter was the single biggest improvement in
offline testing), the creator has not sold, at least 20 distinct wallets
bought in the last 300 slots, and price is within 35% of its peak. Size is
97% of the order cap, at most 0.8 SOL, with pyramid adds of one cap-sized
order per +15% leg up to 1.2 SOL total cost per coin.

**Filler sleeve — guardrail pacing.** The minimum bar needs round trips of
at least 0.01 SOL on at least 20 coins. Small 0.015 SOL trades on younger
6–25 SOL curves are paced against the first ~100k slots (about six hours)
toward ~28 distinct coins, reserving position slots for the main sleeve
unless the pace is badly behind late in the window, when filler filters
loosen. Filler is expected to cost a few hundredths of a SOL; missing the
guardrail would rank below every entry that meets it.

**Exits.** Take profit +35% (main) / +30% (filler), stop loss −15%, trailing
stop 18% / 15% below the peak once up 25% / 15%, time exit after 2700 / 1200
slots, plus a creator-dump exit: if the creator sells after entry (entry
filters require they had not) and price is already >3% below entry, exit
immediately instead of waiting for the −15% stop — a creator dump usually
precedes further collapse, while a creator selling into strength is left
to the trailing stop. One entry per coin, ever. Buy slippage capped at 20%; sell slippage
left wide open, because when an exit triggers, getting out matters more than
the last percent of price. Fees (~1.25% per side plus transaction fees) are
why the bot trades selectively instead of chasing every launch.

## Run / grade locally

The grader runs `python3 -P -s main.py` and speaks `agent-fun/replay/v2`
over stdin/stdout. With the competition kit unpacked beside this repo:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --stress
```

(`--driver process` needs `python3.13` on PATH for a Python bot.)

## License

MIT — see `LICENSE`.
