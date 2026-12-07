#!/usr/bin/env python3
"""Audit daily opening-range / M15 ATR ratios without changing strategy logic."""
import csv, json, math
from collections import Counter, defaultdict
from pathlib import Path
import backtest_m15_regime_filter as bt

OUT = Path("range-ratio-diagnostics")
OUT.mkdir(parents=True, exist_ok=True)

m15 = bt.load_m15()
bars = bt.build_m15_strategy_bars(m15)
atrs = bt.calculate_atr(bars)
ranges = bt.make_ranges(bars)
indices = defaultdict(list)
counts = Counter()
for i, b in enumerate(bars):
    if bt.RANGE_START_HOUR <= b["dt"].hour < bt.RANGE_END_HOUR:
        indices[b["day"]].append(i)
        counts[b["day"]] += 1

rows = []
for day, (hi, lo) in sorted(ranges.items()):
    idxs = indices[day]
    last_i = max(idxs)
    atr = atrs[last_i]
    width = hi - lo
    row = {
        "date": day.isoformat(), "year": day.year,
        "range_bars": len(idxs), "expected_bars": 28,
        "missing_range_bars": max(0, 28-len(idxs)),
        "range_high_mid": round(hi, 5), "range_low_mid": round(lo, 5),
        "range_width": round(width, 5),
        "last_range_bar_time": bars[last_i]["dt"].isoformat(),
        "atr14_at_last_range_bar": round(atr, 5) if atr is not None else "",
        "range_atr_ratio": round(width/atr, 6) if atr and atr > 0 else "",
    }
    rows.append(row)

valid = [r for r in rows if r["range_atr_ratio"] != ""]
ratios = sorted(r["range_atr_ratio"] for r in valid)
def pct(p):
    if not ratios: return None
    pos = (len(ratios)-1)*p
    lo, hi = math.floor(pos), math.ceil(pos)
    return round(ratios[lo] + (ratios[hi]-ratios[lo])*(pos-lo), 6)

bins = [
    ("<0.25", lambda x:x<0.25), ("0.25-0.50", lambda x:0.25<=x<0.50),
    ("0.50-0.75", lambda x:0.50<=x<0.75), ("0.75-1.00", lambda x:0.75<=x<1.00),
    ("1.00-1.25", lambda x:1.00<=x<1.25), ("1.25-1.50", lambda x:1.25<=x<=1.50),
    ("1.50-2.00", lambda x:1.50<x<=2.00), ("2.00-3.00", lambda x:2.00<x<=3.00),
    (">=3.00", lambda x:x>3.00),
]
distribution = [{"bin":name,"days":sum(1 for x in ratios if test(x))} for name,test in bins]
yearly = []
for year in range(bt.START_YEAR, bt.END_YEAR+1):
    yr = [r for r in valid if r["year"] == year]
    yearly.append({
        "year":year, "valid_ratio_days":len(yr),
        "days_with_20plus_range_bars":sum(1 for d,n in counts.items() if d.year==year and n>=bt.MIN_RANGE_BARS),
        "days_with_28_range_bars":sum(1 for d,n in counts.items() if d.year==year and n>=28),
        "median_ratio":round(sorted(x["range_atr_ratio"] for x in yr)[len(yr)//2],6) if yr else None
    })

summary = {
    "period":f"{bt.START_YEAR}-{bt.END_YEAR}",
    "m15_candles_loaded":len(m15),
    "days_with_any_range_candles":len(counts),
    "days_with_valid_range":len(ranges),
    "days_with_valid_atr_ratio":len(valid),
    "days_missing_atr_ratio":len(ranges)-len(valid),
    "range_bar_count_distribution":{str(k):v for k,v in sorted(Counter(counts.values()).items())},
    "ratio_percentiles":{"min":min(ratios) if ratios else None,"p05":pct(.05),"p10":pct(.10),"p25":pct(.25),"p50":pct(.50),"p75":pct(.75),"p90":pct(.90),"p95":pct(.95),"max":max(ratios) if ratios else None},
    "current_band_counts":{
        "narrow_lt_0_75":sum(x<.75 for x in ratios),
        "medium_0_75_to_1_50":sum(.75<=x<=1.50 for x in ratios),
        "wide_gt_1_50":sum(x>1.50 for x in ratios)
    },
    "distribution":distribution,
    "definition":"(highest mid-price high minus lowest mid-price low) during 00:00-06:45 GMT+3 divided by M15 Wilder ATR(14) on the 06:45 candle; candle timestamps are treated as candle open times."
}
with (OUT/"daily_range_ratio.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
with (OUT/"ratio_distribution.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=["bin","days"]); w.writeheader(); w.writerows(distribution)
with (OUT/"yearly_coverage.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(yearly[0])); w.writeheader(); w.writerows(yearly)
(OUT/"diagnostic_summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
print(json.dumps(summary,indent=2))
