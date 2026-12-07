#!/usr/bin/env python3
"""Inspect raw EV XAUUSD M15 timestamp cadence and GMT+3 session coverage."""
import csv, gzip, json, zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ARCHIVE = Path("evtradelabs-data-2026-12-07.zip")
OUT = Path("timestamp-audit")
OUT.mkdir(exist_ok=True)
TZ = timezone(timedelta(hours=3))
START, END = 2006, 2025

rows = []
with zipfile.ZipFile(ARCHIVE) as z:
    names = sorted(n for n in z.namelist() if n.startswith("XAUUSD/M15/") and n.endswith(".json.gz"))
    for name in names:
        data = json.loads(gzip.decompress(z.read(name)))
        for x in data:
            ts = int(x["ts"])
            utc = datetime.fromtimestamp(ts, timezone.utc)
            local = utc.astimezone(TZ)
            if START <= local.year <= END:
                rows.append((ts, utc, local, name))
rows.sort(key=lambda x: x[0])

by_day = defaultdict(list)
hour_year = Counter()
utc_hour_year = Counter()
year_file = defaultdict(lambda: {"rows":0,"first_utc":"","last_utc":"","first_gmt3":"","last_gmt3":""})
for ts, utc, local, name in rows:
    by_day[local.date()].append((ts, utc, local))
    hour_year[(local.year, local.hour)] += 1
    utc_hour_year[(utc.year, utc.hour)] += 1
    y = local.year
    d = year_file[y]
    d["rows"] += 1
    if not d["first_utc"]:
        d["first_utc"], d["first_gmt3"] = utc.isoformat(), local.isoformat()
    d["last_utc"], d["last_gmt3"] = utc.isoformat(), local.isoformat()

daily = []
for day, candles in sorted(by_day.items()):
    session = [(ts,u,l) for ts,u,l in candles if 0 <= l.hour < 7]
    mins = [l.hour*60+l.minute for _,_,l in session]
    diffs = [((session[i][0]-session[i-1][0])//60) for i in range(1,len(session))]
    missing = []
    if mins:
        expected = set(range(0,420,15))
        missing = sorted(expected-set(mins))
    daily.append({
        "date":day.isoformat(),"weekday":day.strftime("%A"),
        "total_day_candles":len(candles),"range_candles_00_07":len(session),
        "first_range_gmt3":session[0][2].isoformat() if session else "",
        "last_range_gmt3":session[-1][2].isoformat() if session else "",
        "missing_expected_minutes":",".join(f"{m//60:02d}:{m%60:02d}" for m in missing),
        "max_gap_minutes_in_range":max(diffs) if diffs else 0,
        "timestamp_alignment_mod_900":sorted(set(ts%900 for ts,_,_ in session))
    })

with (OUT/"daily_timestamp_coverage.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(daily[0])); w.writeheader(); w.writerows(daily)
with (OUT/"hourly_coverage_gmt3.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.writer(f); w.writerow(["year","hour_gmt3","candles"])
    for (y,h),n in sorted(hour_year.items()): w.writerow([y,h,n])
with (OUT/"year_file_bounds.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=["year","rows","first_utc","last_utc","first_gmt3","last_gmt3"]); w.writeheader()
    for y,d in sorted(year_file.items()): w.writerow({"year":y,**d})

range_counts = Counter(r["range_candles_00_07"] for r in daily if r["range_candles_00_07"])
by_year = defaultdict(list)
for r in daily:
    if r["range_candles_00_07"]: by_year[int(r["date"][:4])].append(r)
yearly = []
for y, ds in sorted(by_year.items()):
    yearly.append({
        "year":y,"days_with_range":len(ds),
        "days_28_bars":sum(d["range_candles_00_07"]==28 for d in ds),
        "days_20_bars":sum(d["range_candles_00_07"]==20 for d in ds),
        "days_24_bars":sum(d["range_candles_00_07"]==24 for d in ds),
        "days_other":sum(d["range_candles_00_07"] not in (20,24,28) for d in ds),
        "most_common_first_range_time":Counter(d["first_range_gmt3"][11:16] for d in ds).most_common(1)[0][0],
        "most_common_last_range_time":Counter(d["last_range_gmt3"][11:16] for d in ds).most_common(1)[0][0]
    })
with (OUT/"yearly_session_summary.csv").open("w",newline="",encoding="utf-8") as f:
    w=csv.DictWriter(f,fieldnames=list(yearly[0])); w.writeheader(); w.writerows(yearly)

# Keep concise raw examples for the exact historical transitions and common counts.
examples = []
for target in ["2006-01-02","2011-01-03","2012-01-03","2013-01-02","2025-01-02"]:
    examples.extend([r for r in daily if r["date"]==target])
for count in (20,24,28):
    candidates=[r for r in daily if r["range_candles_00_07"]==count]
    examples.extend(candidates[:3])
summary = {
    "archive_rows":len(rows),"first_utc":rows[0][1].isoformat() if rows else None,
    "last_utc":rows[-1][1].isoformat() if rows else None,
    "gmt3_range_bar_count_distribution":dict(sorted(range_counts.items())),
    "yearly_summary":yearly,"examples":examples,
    "timestamp_interval_seconds_distribution":dict(sorted(Counter(
        rows[i][0]-rows[i-1][0] for i in range(1,len(rows))
    ).most_common(20))),
    "note":"Timestamps are interpreted as Unix seconds in UTC, then converted to fixed UTC+03:00. Range session is candle OPEN time 00:00 inclusive to 07:00 exclusive."
}
(OUT/"timestamp_audit_summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
print(json.dumps(summary,indent=2))
