# Calm Strength Carry — volatility-targeted trend book

[![make.fun competition](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/linjiangyu52-coder/solana-hourly-bars-p463/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/linjiangyu52-coder/solana-hourly-bars-p463/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)

An offline, deterministic hourly Solana trading strategy for the
[Free Solana Hourly Bars Sprint](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
on make.fun.

## Idea

In a 72-hour forward window nobody knows the direction, so this bot
does not bet on a story. It rents exposure only from names whose
recent trend is strong relative to their own noise, sizes positions
by inverse volatility with a mild conviction tilt, scales total
exposure by market breadth, and lets crash and drawdown brakes cut
the book when the tape or the portfolio starts bleeding.

- Score: blended 12h/24h log-return divided by realised volatility.
- Hold at most four positive-score names, rebalanced every six bars
  with incumbent hysteresis to avoid fee churn.
- Exposure 25%–95% by breadth; halved in a median-crash regime.
- Per-position 6% trailing stop; book-level drawdown governor.

## Layout

- `main.py` — the strategy (Python standard library only).
- `vendor/makefun_bars.py` — the official make.fun bars-replay shim.

Licensed under MIT (see `LICENSE`).
