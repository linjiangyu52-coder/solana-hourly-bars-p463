"""Volatility-targeted trend carry for hourly Solana bars.

Idea, in one breath: in a 72-hour forward window nobody knows the
direction, so this bot does not bet on a story.  It rents exposure
only from the names whose recent trend is strong *relative to their
own noise*, sizes each position so every holding contributes roughly
the same hourly volatility, scales the whole book by market breadth,
and lets a drawdown governor cut exposure when the book itself starts
bleeding.  Calm strength is carried; loud weakness is left in cash.

Mechanics
---------
* Score every symbol by a blend of 12h and 24h log-return divided by
  the matching realised volatility (a Sharpe-like trend quality).
* Hold at most three names with a positive score, rebalanced every
  six bars, with a hysteresis bonus for incumbents so small score
  flips do not churn the book and pay fees for nothing.
* Weight by inverse volatility, capped by the harness max weight.
* Total exposure follows breadth: the fraction of the universe with
  a positive 12h return maps to 25%..95% invested.
* A crash brake halves exposure when the median 6h return is deeply
  negative, and a per-position trailing stop exits a holding that
  falls 6% from its post-entry peak close.
* An equity drawdown governor trims exposure after a 6% peak-to-
  trough fall in the book itself.

Everything is deterministic: fixed horizons, fixed thresholds, no
clock, no randomness, no network, standard library only.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# ---------------------------------------------------------------- parameters
REBALANCE_EVERY = 6          # bars between scheduled rebalances
MAX_HOLDINGS = 4             # names held at once
SHORT_HORIZON = 12           # hours, fast trend leg
LONG_HORIZON = 24            # hours, slow trend leg
MIN_HISTORY = 25             # bars needed before any score is trusted
HYSTERESIS = 0.35            # score bonus for a name already held
MIN_SCORE = 0.05             # a name must clear this to be bought
EXPOSURE_FLOOR = 0.25        # invested fraction when breadth is zero
EXPOSURE_CEIL = 0.95         # invested fraction when breadth is full
CRASH_MEDIAN_6H = -0.025     # median 6h log-return that trips the brake
CRASH_SCALE = 0.45           # exposure multiplier while the brake is on
TRAILING_STOP = 0.06         # exit after a 7% fall from the peak close
GOVERNOR_DRAWDOWN = 0.06     # book drawdown that starts trimming
GOVERNOR_SCALE = 0.55        # exposure multiplier under the governor
MAX_SLIPPAGE_BPS = 250       # generous versus modelled impact, still a guard
MIN_TRADE_FRACTION = 0.004   # ignore rebalances smaller than 0.4% of equity
VOL_FLOOR = 0.002            # hourly vol floor, stops division blow-ups

# ---------------------------------------------------------------- state
history = {}                 # symbol -> list of closes (floats, scaled raw)
peak_close = {}              # symbol -> highest close since entry
peak_equity = [0]            # highest equity seen, quote units
last_rebalance = [-100]      # seq of the last scheduled rebalance


def record_bars(batch):
    """Append this batch's closes to the per-symbol history."""
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        close = int(bar["c"])
        if close <= 0:
            continue
        series = history.setdefault(symbol, [])
        series.append(float(close))
        if len(series) > 96:
            del series[:-96]


def log_returns(series, horizon):
    """The last `horizon` hourly log-returns of a close series."""
    out = []
    start = max(1, len(series) - horizon)
    for i in range(start, len(series)):
        prev, cur = series[i - 1], series[i]
        if prev > 0 and cur > 0:
            out.append(math.log(cur / prev))
    return out


def realised_vol(series, horizon):
    """Hourly realised volatility over the horizon, floored."""
    rets = log_returns(series, horizon)
    if len(rets) < 4:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), VOL_FLOOR)


def horizon_return(series, horizon):
    """Total log-return over the horizon, or None without history."""
    if len(series) <= horizon:
        return None
    start, end = series[-horizon - 1], series[-1]
    if start <= 0 or end <= 0:
        return None
    return math.log(end / start)


def trend_score(series):
    """Volatility-normalised trend quality, blended over two horizons.

    A name that drifted up steadily scores higher than a name that
    jumped once and thrashed, because the denominator is its own
    hourly noise scaled to the horizon.
    """
    parts = []
    for horizon, weight in ((SHORT_HORIZON, 0.55), (LONG_HORIZON, 0.45)):
        ret = horizon_return(series, horizon)
        vol = realised_vol(series, horizon)
        if ret is None or vol is None:
            return None
        parts.append(weight * ret / (vol * math.sqrt(horizon)))
    return sum(parts)


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def market_regime(symbols):
    """Breadth and crash readings across the whole universe."""
    positive = 0
    counted = 0
    six_hour = []
    for symbol in symbols:
        series = history.get(symbol, [])
        ret12 = horizon_return(series, SHORT_HORIZON)
        if ret12 is not None:
            counted += 1
            if ret12 > 0:
                positive += 1
        ret6 = horizon_return(series, 6)
        if ret6 is not None:
            six_hour.append(ret6)
    breadth = (positive / counted) if counted else 0.0
    return breadth, median(six_hour)


def target_exposure(state, breadth, median_6h):
    """How much of equity should be invested right now, 0..1."""
    exposure = EXPOSURE_FLOOR + (EXPOSURE_CEIL - EXPOSURE_FLOOR) * breadth
    if median_6h < CRASH_MEDIAN_6H:
        exposure *= CRASH_SCALE
    if peak_equity[0] > 0 and state.equity > 0:
        drawdown = 1.0 - state.equity / peak_equity[0]
        if drawdown > GOVERNOR_DRAWDOWN:
            exposure *= GOVERNOR_SCALE
    return max(0.0, min(0.98, exposure))


def pick_holdings(state, symbols):
    """Rank symbols, keep the best few positive scores with hysteresis."""
    scored = []
    for symbol in symbols:
        series = history.get(symbol, [])
        if len(series) < MIN_HISTORY:
            continue
        score = trend_score(series)
        if score is None:
            continue
        if symbol in state.positions:
            score += HYSTERESIS
        scored.append((score, symbol))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picks = []
    for score, symbol in scored:
        if score <= MIN_SCORE:
            break
        picks.append(symbol)
        if len(picks) >= MAX_HOLDINGS:
            break
    return picks


def inverse_vol_weights(picks):
    """Weights proportional to conviction over vol, normalised to one.

    The tilt is deliberately mild: a name scoring one unit above a
    peer gets about 40% more weight before the volatility divisor,
    so the book leans into its best idea without becoming a single
    coin flip.
    """
    raw = {}
    for symbol in picks:
        vol = realised_vol(history[symbol], LONG_HORIZON) or VOL_FLOOR
        score = trend_score(history[symbol]) or 0.0
        tilt = math.exp(0.35 * max(-1.5, min(1.5, score)))
        raw[symbol] = tilt / vol
    total = sum(raw.values())
    if total <= 0:
        return {symbol: 1.0 / len(picks) for symbol in picks}
    return {symbol: value / total for symbol, value in raw.items()}


def trailing_stop_orders(state):
    """Sell any holding that fell too far from its post-entry peak."""
    orders = []
    stopped = set()
    for symbol, holding in sorted(state.positions.items()):
        series = history.get(symbol, [])
        if not series:
            continue
        peak = max(peak_close.get(symbol, series[-1]), series[-1])
        peak_close[symbol] = peak
        if peak > 0 and series[-1] <= peak * (1.0 - TRAILING_STOP):
            orders.append({
                "side": "sell",
                "symbol": symbol,
                "qty": holding.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            stopped.add(symbol)
            peak_close.pop(symbol, None)
    return orders, stopped


def rebalance_orders(state, picks, exposure, stopped):
    """Orders that move the book toward the target weights.

    Sells are emitted for names leaving the book; buys only spend
    cash already on hand (a sell in the same reply cannot fund a
    buy), scaled down proportionally if cash is short.
    """
    orders = []
    equity = state.equity
    if equity <= 0:
        return orders
    weights = inverse_vol_weights(picks) if picks else {}
    max_weight = state.hello["caps"]["max_weight_bps"] / 10000.0
    targets = {}
    for symbol, weight in weights.items():
        targets[symbol] = min(weight * exposure, max_weight * 0.98) * equity

    # Exit names that are no longer picked.
    for symbol, holding in sorted(state.positions.items()):
        if symbol in stopped:
            continue
        if symbol not in targets:
            orders.append({
                "side": "sell",
                "symbol": symbol,
                "qty": holding.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            peak_close.pop(symbol, None)

    # Trim or top up the picked names.
    buys = []
    for symbol in picks:
        if symbol in stopped:
            continue
        held = state.positions.get(symbol)
        held_value = state.value(symbol, held.qty) if held else 0
        delta = targets[symbol] - held_value
        if delta < -MIN_TRADE_FRACTION * equity and held:
            sell_fraction = min(1.0, -delta / max(held_value, 1))
            qty = int(held.qty * sell_fraction)
            if qty > 0:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        elif delta > MIN_TRADE_FRACTION * equity:
            buys.append((symbol, delta))

    cash = state.cash
    total_buy = sum(amount for _, amount in buys)
    if total_buy > cash and total_buy > 0:
        scale = (cash * 0.995) / total_buy
        buys = [(symbol, amount * scale) for symbol, amount in buys]
    for symbol, amount in buys:
        notional = int(amount)
        room = state.weight_room(symbol)
        if room > 0:
            notional = min(notional, room)
        if notional >= 1_000_000:  # harness minimum notional, quote units
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            series = history.get(symbol, [])
            if series and symbol not in peak_close:
                peak_close[symbol] = series[-1]
    return orders


def on_batch(state, batch):
    record_bars(batch)
    if state.equity > peak_equity[0]:
        peak_equity[0] = state.equity
    if state.warming_up:
        return []
    symbols = sorted(state.symbols.keys())
    if any(len(history.get(s, [])) < MIN_HISTORY for s in symbols):
        # Still trade the names with enough history once most are ready.
        ready = [s for s in symbols if len(history.get(s, [])) >= MIN_HISTORY]
        if len(ready) < 3:
            return []
        symbols = ready

    orders, stopped = trailing_stop_orders(state)
    due = (state.seq - last_rebalance[0]) >= REBALANCE_EVERY
    if due or stopped:
        last_rebalance[0] = state.seq
        breadth, median_6h = market_regime(symbols)
        exposure = target_exposure(state, breadth, median_6h)
        picks = pick_holdings(state, symbols)
        orders.extend(rebalance_orders(state, picks, exposure, stopped))
    cap = state.hello["caps"]["max_orders_per_bar"]
    return orders[:cap]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
