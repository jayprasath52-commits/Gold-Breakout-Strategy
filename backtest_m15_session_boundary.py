#!/usr/bin/env python3
"""Native M15 close-confirmed XAUUSD breakout backtest using EV Trading Labs M15 bid/ask candles. Session-boundary research version.
Revision: align scheduled 20:00 exits to the 19:45-20:00 M15 close.

Model: fixed GMT+3, native M15 strategy bars, one trade/day,
00:00-07:00 range, M15 close-confirmed breakout 07:00-20:00, next-bar-open entry, 1% initial stop, breakeven at +1R,
ATR(14)*1.5 trailing from +1R, time exit 20:00.
"""
import csv
import gzip
import json
import math
import os
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ARCHIVE = Path("evtradelabs-data-2026-12-07.zip")
FILTER_MODE = os.environ.get("FILTER_MODE", "BASELINE").upper()
OUT = Path(os.environ.get("OUTPUT_DIR", "backtest-results-session"))
START_YEAR = int(os.environ.get("START_YEAR", "2006"))
END_YEAR = int(os.environ.get("END_YEAR", "2025"))
UTC_PLUS_3 = timezone(timedelta(hours=3), name="GMT+3")
RANGE_MODE = os.environ.get("RANGE_MODE", "FIXED_00_07").upper()
OUT = Path(os.environ.get("OUTPUT_DIR", f"backtest-results-session/{RANGE_MODE}_{FILTER_MODE}"))
RANGE_START_HOUR = int(os.environ.get("RANGE_START_HOUR", "0"))
RANGE_END_HOUR = int(os.environ.get("RANGE_END_HOUR", "7"))
CLOSE_HOUR = int(os.environ.get("CLOSE_HOUR", "20"))
SL_PCT = float(os.environ.get("SL_PCT", "1.0"))
BE_R = float(os.environ.get("BE_R", "1.0"))
TRAIL_R = float(os.environ.get("TRAIL_R", "1.0"))
ATR_PERIOD = int(os.environ.get("ATR_PERIOD", "14"))
ATR_MULTIPLIER = float(os.environ.get("ATR_MULTIPLIER", "1.5"))
LOT_SIZE = float(os.environ.get("LOT_SIZE", "0.06"))
OZ_PER_LOT = float(os.environ.get("OZ_PER_LOT", "100.0"))
USDINR_ASSUMPTION = float(os.environ.get("USDINR_ASSUMPTION", "83.0"))
STARTING_CAPITAL_INR = float(os.environ.get("STARTING_CAPITAL_INR", "300000"))
USD_PER_PRICE_DOLLAR = LOT_SIZE * OZ_PER_LOT
MIN_RANGE_BARS = int(os.environ.get("MIN_RANGE_BARS", "20"))
# Additional round-trip cost model. Existing bid/ask OHLC already includes quoted spread.
EXTRA_SLIPPAGE_PRICE_PER_SIDE = float(os.environ.get("EXTRA_SLIPPAGE_PRICE_PER_SIDE", "0.0"))
COMMISSION_USD_PER_SIDE_PER_LOT = float(os.environ.get("COMMISSION_USD_PER_SIDE_PER_LOT", "0.0"))

def dt_local(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).astimezone(UTC_PLUS_3)

def mid(a, b):
    return (float(a) + float(b)) / 2.0

def load_m15():
    if not ARCHIVE.exists():
        raise FileNotFoundError(f"Missing archive: {ARCHIVE}")
    rows = []
    with zipfile.ZipFile(ARCHIVE) as z:
        names = sorted(n for n in z.namelist()
                       if n.startswith("XAUUSD/M15/") and n.endswith(".json.gz"))
        if not names:
            raise RuntimeError("No XAUUSD/M15 yearly JSON.GZ files found")
        for name in names:
            year_rows = json.loads(gzip.decompress(z.read(name)))
            for x in year_rows:
                required = ("ts", "o", "h", "l", "c", "ao", "ah", "al", "ac")
                if not all(k in x for k in required):
                    raise ValueError(f"Unexpected candle schema in {name}: {list(x)}")
                t = dt_local(x["ts"])
                if START_YEAR <= t.year <= END_YEAR:
                    rows.append({
                        "ts": int(x["ts"]), "dt": t, "day": t.date(),
                        "bid_o": float(x["o"]), "bid_h": float(x["h"]),
                        "bid_l": float(x["l"]), "bid_c": float(x["c"]),
                        "ask_o": float(x["ao"]), "ask_h": float(x["ah"]),
                        "ask_l": float(x["al"]), "ask_c": float(x["ac"]),
                        "mid_o": mid(x["o"], x["ao"]),
                        "mid_h": mid(x["h"], x["ah"]),
                        "mid_l": mid(x["l"], x["al"]),
                        "mid_c": mid(x["c"], x["ac"]),
                    })
    rows.sort(key=lambda x: x["ts"])
    if not rows:
        raise RuntimeError("No candles in selected 2006-2025 period")
    return rows

def build_m15_strategy_bars(m15):
    """Use each native M15 candle directly; do not aggregate to M30."""
    return [{
        "dt": x["dt"], "day": x["day"],
        "open": x["mid_o"], "high": x["mid_h"],
        "low": x["mid_l"], "close": x["mid_c"],
        "m15_last_ts": x["ts"],
    } for x in m15]


def calculate_atr(bars):
    atr = [None] * len(bars)
    trs = [None] * len(bars)
    for i in range(1, len(bars)):
        b, prev = bars[i], bars[i - 1]
        trs[i] = max(b["high"] - b["low"],
                     abs(b["high"] - prev["close"]),
                     abs(b["low"] - prev["close"]))
        if i == ATR_PERIOD:
            atr[i] = sum(trs[1:ATR_PERIOD + 1]) / ATR_PERIOD
        elif i > ATR_PERIOD and atr[i - 1] is not None:
            atr[i] = ((ATR_PERIOD - 1) * atr[i - 1] + trs[i]) / ATR_PERIOD
    return atr

def make_ranges(strategy_bars):
    """Build only complete, consecutive opening ranges; never mix partial sessions."""
    by_day = defaultdict(list)
    for b in strategy_bars:
        by_day[b["day"]].append(b)
    ranges = {}
    for day, day_bars in by_day.items():
        day_bars = sorted(day_bars, key=lambda x: x["dt"])
        if RANGE_MODE == "FIXED_00_07":
            start = day_bars[0]["dt"].replace(hour=0, minute=0)
            duration_hours, expected = 7, 28
        elif RANGE_MODE == "FIXED_01_07":
            start = day_bars[0]["dt"].replace(hour=1, minute=0)
            duration_hours, expected = 6, 24
        elif RANGE_MODE == "SESSION_RELATIVE_7H":
            # Experimental proxy: first observed M15 candle of the GMT+3 calendar day.
            # This is not asserted to be the broker's official market reopen.
            start = day_bars[0]["dt"]
            duration_hours, expected = 7, 28
        else:
            raise ValueError(f"Unknown RANGE_MODE: {RANGE_MODE}")
        selected = [b for b in day_bars if start <= b["dt"] < start + timedelta(hours=duration_hours)]
        if len(selected) != expected:
            continue
        if any((selected[i]["dt"] - selected[i-1]["dt"]).total_seconds() != 900
               for i in range(1, len(selected))):
            continue
        end_dt = selected[-1]["dt"] + timedelta(minutes=15)
        ranges[day] = (max(x["high"] for x in selected),
                       min(x["low"] for x in selected), end_dt)
    return ranges

def write_csv(path, rows, fields):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    m15 = load_m15()
    strategy_bars = build_m15_strategy_bars(m15)
    atrs = calculate_atr(strategy_bars)
    ranges = make_ranges(strategy_bars)
    strategy_bar_by_ts = {b["m15_last_ts"]: i for i, b in enumerate(strategy_bars)}

    # Opening-range width divided by the M15 ATR(14) at the end of the range.
    range_ratio_by_day = {}
    range_indices = defaultdict(list)
    for i, b in enumerate(strategy_bars):
        if b["day"] in ranges and b["dt"] < ranges[b["day"]][2]:
            range_indices[b["day"]].append(i)
    for d, (hi, lo, end_dt) in ranges.items():
        last_i = max(range_indices[d])
        if atrs[last_i] is not None and atrs[last_i] > 0:
            range_ratio_by_day[d] = (hi - lo) / atrs[last_i]

    # H1 EMA(50), built only from completed H1 closes (the M15 bar stamped :45).
    h1_closes = []
    for i, b in enumerate(strategy_bars):
        if b["dt"].minute == 45:
            h1_closes.append((i, b["close"]))
    h1_ema_at_m15_close = [None] * len(strategy_bars)
    alpha = 2.0 / (50.0 + 1.0)
    ema = None
    h1_cursor = 0
    for i in range(len(strategy_bars)):
        while h1_cursor < len(h1_closes) and h1_closes[h1_cursor][0] <= i:
            _, hclose = h1_closes[h1_cursor]
            ema = hclose if ema is None else alpha * hclose + (1.0 - alpha) * ema
            h1_cursor += 1
        h1_ema_at_m15_close[i] = ema

    # Diagnose whether the historical feed actually supplies the configured
    # 00:00-07:00 GMT+3 opening range for each calendar year.
    coverage = []
    hourly = defaultdict(int)
    day_counts = defaultdict(int)
    for b in strategy_bars:
        if START_YEAR <= b["day"].year <= END_YEAR:
            hourly[(b["day"].year, b["dt"].hour)] += 1
            if RANGE_START_HOUR <= b["dt"].hour < RANGE_END_HOUR:
                day_counts[b["day"]] += 1
    for year in range(START_YEAR, END_YEAR + 1):
        counts = [n for d, n in day_counts.items() if d.year == year]
        coverage.append({
            "year": year,
            "m15_bars_00_07": sum(hourly[(year, h)] for h in range(RANGE_START_HOUR, RANGE_END_HOUR)),
            "days_with_any_range_bars": len(counts),
            "days_with_28_or_more_range_bars": sum(1 for n in counts if n >= 28),
            "min_bars_on_days_with_data": min(counts) if counts else 0,
            "max_bars_on_days_with_data": max(counts) if counts else 0,
            "valid_ranges_used": sum(1 for d in ranges if d.year == year),
        })
    write_csv(OUT / "coverage_by_year.csv", coverage, list(coverage[0].keys()))
    print("COVERAGE_BY_YEAR")
    for item in coverage:
        print(item)

    trades = []
    traded_days = set()
    position = None
    pending_entry = None
    last_mid_close_by_day = {}
    for x in m15:
        dt, day = x["dt"], x["day"]
        last_mid_close_by_day[day] = x["mid_c"]
        if pending_entry is not None:
            if day != pending_entry["day"]:
                pending_entry = None
            elif day in ranges and ranges[day][2] <= dt < dt.replace(hour=CLOSE_HOUR, minute=0, second=0, microsecond=0) and day not in traded_days and position is None:
                side = pending_entry["side"]
                entry = x["ask_o"] if side == "BUY" else x["bid_o"]
                sl = entry * (1.0 - SL_PCT / 100.0) if side == "BUY" else entry * (1.0 + SL_PCT / 100.0)
                position = {"day": day, "side": side, "entry_dt": dt, "entry": entry,
                    "sl": sl, "sl_tag": "INITIAL_SL", "risk": abs(entry-sl),
                    "best": entry, "last_exit_quote": x, "signal_dt": pending_entry["signal_dt"]}
                traded_days.add(day)
                pending_entry = None
                if side == "BUY" and x["bid_l"] <= sl:
                    trades.append(close_position(position, min(x["bid_o"], sl), "INITIAL_SL", dt)); position = None
                elif side == "SELL" and x["ask_h"] >= sl:
                    trades.append(close_position(position, max(x["ask_o"], sl), "INITIAL_SL", dt)); position = None
                if position is None:
                    continue
            elif dt.hour >= CLOSE_HOUR or day in traded_days:
                pending_entry = None

        # Safety close if the data jumps to a new date while a position remains open.
        if position and day != position["day"]:
            prev = position["last_exit_quote"]
            exit_price = prev["bid_c"] if position["side"] == "BUY" else prev["ask_c"]
            trades.append(close_position(position, exit_price, "DATA_GAP_DAY_CLOSE", prev["dt"]))
            position = None

        if position:
            p = position
            p["last_exit_quote"] = x
            # Stop exits are evaluated on the executable opposite side.
            if p["side"] == "BUY" and x["bid_l"] <= p["sl"]:
                fill = min(x["bid_o"], p["sl"])
                trades.append(close_position(p, fill, p["sl_tag"], dt))
                position = None
                continue
            if p["side"] == "SELL" and x["ask_h"] >= p["sl"]:
                fill = max(x["ask_o"], p["sl"])
                trades.append(close_position(p, fill, p["sl_tag"], dt))
                position = None
                continue

            # Bot time exit is at/after 20:00 GMT+3; M15 close at 20:00 is used.
            if dt.hour >= CLOSE_HOUR or (dt.hour == CLOSE_HOUR - 1 and dt.minute == 45):
                # At 19:45 the M15 candle closes exactly at 20:00; if that candle
                # is missing, use the first available quote at/after 20:00.
                if dt.hour >= CLOSE_HOUR:
                    exit_price = x["bid_o"] if p["side"] == "BUY" else x["ask_o"]
                else:
                    exit_price = x["bid_c"] if p["side"] == "BUY" else x["ask_c"]
                trades.append(close_position(p, exit_price, "TIME_EXIT_20_GMT3", dt))
                position = None
                continue

            # Match bot management cadence: revise SL after each completed M15 candle.
            mi = strategy_bar_by_ts.get(x["ts"])
            if mi is not None:
                b = strategy_bars[mi]
                atr = atrs[mi]
                if p["side"] == "BUY":
                    p["best"] = max(p["best"], b["high"])
                    favourable = p["best"] - p["entry"]
                else:
                    p["best"] = min(p["best"], b["low"])
                    favourable = p["entry"] - p["best"]
                new_sl, new_tag = p["sl"], p["sl_tag"]
                if favourable >= BE_R * p["risk"]:
                    be = p["entry"]
                    if (p["side"] == "BUY" and be > new_sl) or (p["side"] == "SELL" and be < new_sl):
                        new_sl, new_tag = be, "BREAKEVEN"
                if atr is not None and favourable >= TRAIL_R * p["risk"]:
                    trail = (p["best"] - atr * ATR_MULTIPLIER if p["side"] == "BUY"
                             else p["best"] + atr * ATR_MULTIPLIER)
                    if (p["side"] == "BUY" and trail > new_sl) or (p["side"] == "SELL" and trail < new_sl):
                        new_sl, new_tag = trail, "ATR_TRAIL"
                p["sl"], p["sl_tag"] = new_sl, new_tag
            continue

        # New entries only after the range is complete and before the time exit.
        if day in traded_days or day not in ranges:
            continue
        range_end = ranges[day][2]
        if not (range_end <= dt < dt.replace(hour=CLOSE_HOUR, minute=0, second=0, microsecond=0)):
            continue
        hi, lo, _ = ranges[day]
        ratio = range_ratio_by_day.get(day)
        bar_i = strategy_bar_by_ts.get(x["ts"])
        h1_ema = h1_ema_at_m15_close[bar_i] if bar_i is not None else None
        if FILTER_MODE == "RANGE_NARROW":
            regime_ok = ratio is not None and ratio < 0.75
        elif FILTER_MODE == "RANGE_MEDIUM":
            regime_ok = ratio is not None and 0.75 <= ratio <= 1.50
        elif FILTER_MODE == "RANGE_WIDE":
            regime_ok = ratio is not None and ratio > 1.50
        elif FILTER_MODE == "H1_EMA50":
            regime_ok = h1_ema is not None
        elif FILTER_MODE == "BASELINE":
            regime_ok = True
        else:
            raise ValueError(f"Unknown FILTER_MODE: {FILTER_MODE}")
        # M15 close-confirmed breakout; optional regime filter is evaluated at signal close.
        if x["mid_c"] > hi and regime_ok and (FILTER_MODE != "H1_EMA50" or x["mid_c"] > h1_ema):
            pending_entry = {"day": day, "side": "BUY", "signal_dt": dt}
        elif x["mid_c"] < lo and regime_ok and (FILTER_MODE != "H1_EMA50" or x["mid_c"] < h1_ema):
            pending_entry = {"day": day, "side": "SELL", "signal_dt": dt}

    if position:
        x = position["last_exit_quote"]
        px = x["bid_c"] if position["side"] == "BUY" else x["ask_c"]
        trades.append(close_position(position, px, "END_OF_DATA", x["dt"]))

    # Fixed 0.06-lot results; no compounding of position size.
    for t in trades:
        gross_move = (t["exit_price"] - t["entry_price"]) * (1 if t["side"] == "BUY" else -1)
        round_trip_slippage = 2.0 * EXTRA_SLIPPAGE_PRICE_PER_SIDE
        round_trip_commission = 2.0 * COMMISSION_USD_PER_SIDE_PER_LOT * LOT_SIZE
        t["pnl_usd"] = gross_move * USD_PER_PRICE_DOLLAR - round_trip_slippage * USD_PER_PRICE_DOLLAR - round_trip_commission
        t["pnl_inr"] = t["pnl_usd"] * USDINR_ASSUMPTION
        t["r_multiple"] = ((t["exit_price"] - t["entry_price"]) * (1 if t["side"] == "BUY" else -1)) / t["risk_price"]
        t["year"] = int(t["exit_dt"][:4])

    equity = STARTING_CAPITAL_INR
    peak = equity
    min_equity = equity
    max_dd = 0.0
    equity_curve = [{"date": f"{START_YEAR}-01-01", "equity_inr": round(equity, 2), "drawdown_pct": 0.0}]
    yearly = []
    trades_by_year = defaultdict(list)
    for t in trades:
        trades_by_year[t["year"]].append(t)
    for year in range(START_YEAR, END_YEAR + 1):
        start_equity = equity
        year_trades = sorted(trades_by_year[year], key=lambda z: z["exit_dt"])
        year_pnl = 0.0
        for t in year_trades:
            equity += t["pnl_inr"]
            year_pnl += t["pnl_inr"]
            min_equity = min(min_equity, equity)
            peak = max(peak, equity)
            dd = (peak - equity) / peak if peak > 0 else 0.0
            max_dd = max(max_dd, dd)
            equity_curve.append({"date": t["exit_dt"], "equity_inr": round(equity, 2),
                                 "drawdown_pct": round(dd * 100, 4)})
        ret = (year_pnl / start_equity * 100) if start_equity > 0 else None
        yearly.append({
            "year": year, "trades": len(year_trades),
            "wins": sum(1 for t in year_trades if t["pnl_usd"] > 0),
            "losses": sum(1 for t in year_trades if t["pnl_usd"] <= 0),
            "pnl_usd": round(sum(t["pnl_usd"] for t in year_trades), 2),
            "pnl_inr": round(year_pnl, 2),
            "start_equity_inr": round(start_equity, 2),
            "end_equity_inr": round(equity, 2),
            "annual_return_pct": round(ret, 4) if ret is not None else "",
        })

    wins = [t for t in trades if t["pnl_usd"] > 0]
    losses = [t for t in trades if t["pnl_usd"] < 0]
    gross_profit = sum(t["pnl_usd"] for t in wins)
    gross_loss = abs(sum(t["pnl_usd"] for t in losses))
    total_pnl_usd = sum(t["pnl_usd"] for t in trades)
    years = END_YEAR - START_YEAR + 1
    cagr = ((equity / STARTING_CAPITAL_INR) ** (1 / years) - 1) * 100 if equity > 0 and min_equity > 0 else None
    summary = {
        "period": f"{START_YEAR}-01-01 to {END_YEAR}-12-31",
        "filter_mode": FILTER_MODE,
        "range_ratio_definition": "opening range high-low divided by M15 ATR(14) at the final range candle close",
        "range_ratio_bands": {"RANGE_NARROW": "<0.75", "RANGE_MEDIUM": "0.75 to 1.50 inclusive", "RANGE_WIDE": ">1.50"},
        "trend_filter": "H1 EMA(50) using only completed hourly closes; BUY only above EMA, SELL only below EMA" if FILTER_MODE == "H1_EMA50" else "none",
        "timezone": "GMT+3 fixed UTC+03:00",
        "range_mode": RANGE_MODE,
        "range_validation": "Exact expected candle count and uninterrupted 15-minute timestamps; incomplete ranges excluded.",
        "source": "EV Trading Labs XAUUSD M15 archive; manifest attribution required",
        "m15_candles_in_period": len(m15),
        "native_m15_strategy_bars": len(strategy_bars),
        "trading_days_with_valid_range": len(ranges),
        "minimum_range_bars_used": MIN_RANGE_BARS,
        "range_mode": "NATIVE M15; close-confirmed breakout; relaxed range coverage requires at least 20 of 28 possible bars",
        "entry_rule": "M15 candle must close beyond range; enter at next M15 candle executable open",
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else 0,
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "average_r": round(sum(t["r_multiple"] for t in trades) / len(trades), 4) if trades else 0,
        "gross_profit_usd": round(gross_profit, 2),
        "gross_loss_usd": round(gross_loss, 2),
        "net_pnl_usd": round(total_pnl_usd, 2),
        "net_pnl_inr_at_assumed_fx": round(total_pnl_usd * USDINR_ASSUMPTION, 2),
        "starting_capital_inr": STARTING_CAPITAL_INR,
        "ending_equity_inr": round(equity, 2),
        "minimum_equity_during_test_inr": round(min_equity, 2),
        "minimum_starting_capital_to_avoid_negative_balance_inr": round(max(0.0, STARTING_CAPITAL_INR - min_equity), 2),
        "cagr_valid": bool(cagr is not None),
        "cagr_note": "Not meaningful: fixed-lot equity fell to zero or below." if cagr is None else "Balance remained positive throughout.",
        "fixed_lot_size": LOT_SIZE,
        "sl_pct": SL_PCT, "breakeven_r": BE_R, "trail_start_r": TRAIL_R,
        "atr_period": ATR_PERIOD, "atr_multiplier": ATR_MULTIPLIER,
        "extra_slippage_price_per_side": EXTRA_SLIPPAGE_PRICE_PER_SIDE,
        "commission_usd_per_side_per_lot": COMMISSION_USD_PER_SIDE_PER_LOT,
        "contract_oz_per_lot_assumption": OZ_PER_LOT,
        "usd_inr_conversion_assumption": USDINR_ASSUMPTION,
        "cagr_pct": round(cagr, 4) if cagr is not None else None,
        "max_drawdown_pct": round(max_dd * 100, 4),
        "best_year": max(yearly, key=lambda x: x["pnl_inr"])["year"] if yearly else None,
        "worst_year": min(yearly, key=lambda x: x["pnl_inr"])["year"] if yearly else None,
        "assumptions": [
            "Bid OHLC is o/h/l/c; ask OHLC is ao/ah/al/ac, as supplied by the archive.",
            "Native M15 OHLC is used directly; mid is the average of bid and ask OHLC.",
            "Range and ATR use mid prices; BUY entry uses ask and BUY stop/exit uses bid; SELL entry uses bid and SELL stop/exit uses ask.",
            "Entry requires an M15 candle CLOSE beyond the opening range; execution is at the NEXT M15 candle bid/ask open, including opening gaps.",
            "Opening range is accepted only when its expected candle count is complete and all timestamps are consecutive; partial ranges are excluded.",
            "Intrabar range touches without a close beyond the boundary do not trigger entries; only close-confirmed breakouts qualify.",
            "If entry and initial stop are both touched in one M15 candle, the stop is assumed hit after entry (conservative).",
            "Stop revisions occur after each completed M15 candle; ATR(14) is calculated on M15.",
            "Bid/ask spread is included through separate price sides. Additional modeled per-side slippage and commission are configurable; swaps/financing remain excluded.",
            "INR reporting uses a constant USDINR 83.00 conversion solely as a transparent comparison assumption, not historical FX.",
            "Fixed 0.06 lots throughout; no compounding or automatic lot resizing.",
            "M15 data cannot reconstruct tick-level order of prices; results are a bar-based simulation, not broker execution proof."
        ]
    }

    trade_fields = ["day", "side", "entry_dt", "entry_price", "exit_dt", "exit_price",
                    "exit_reason", "risk_price", "pnl_usd", "pnl_inr", "r_multiple", "year"]
    write_csv(OUT / "trades.csv", trades, trade_fields)
    write_csv(OUT / "yearly_pnl.csv", yearly, list(yearly[0].keys()))
    write_csv(OUT / "equity_curve.csv", equity_curve, ["date", "equity_inr", "drawdown_pct"])
    (OUT / "backtest_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print("YEARLY_PNL")
    for y in yearly:
        print(y)

def close_position(p, exit_price, reason, exit_dt):
    return {
        "day": p["day"].isoformat(), "side": p["side"],
        "entry_dt": p["entry_dt"].isoformat(), "entry_price": round(p["entry"], 5),
        "exit_dt": exit_dt.isoformat(), "exit_price": round(float(exit_price), 5),
        "exit_reason": reason, "risk_price": round(p["risk"], 5),
    }

if __name__ == "__main__":
    main()
