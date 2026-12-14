import json, logging, os, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
from dotenv import load_dotenv

load_dotenv()
BASE = os.getenv("BIQUOTE_BASE_URL", "https://biquote.io").rstrip("/")
SYMBOL = os.getenv("SYMBOL", "XAUUSD")
TZ = ZoneInfo(os.getenv("STRATEGY_TIMEZONE", "Etc/GMT-3"))
START, END, CLOSE = (int(os.getenv(k, d)) for k, d in [("RANGE_START_HOUR","0"),("RANGE_END_HOUR","7"),("CLOSE_HOUR","20")])
SKIP_RANGE_TIMES = {tuple(map(int, item.strip().split(":"))) for item in os.getenv("RANGE_SKIP_TIMES", "01:30").split(",") if item.strip()}
SL_PCT = float(os.getenv("SL_PCT","1"))
BE_R, TRAIL_R = float(os.getenv("BE_TRIGGER_R","1")), float(os.getenv("TRAIL_START_R","1"))
ATR_N, ATR_MULT = int(os.getenv("ATR_PERIOD","14")), float(os.getenv("ATR_MULTIPLIER","1.5"))
LOTS, OZ_PER_LOT = float(os.getenv("LOT_SIZE","0.06")), float(os.getenv("CONTRACT_OZ_PER_LOT","100"))
PNL_EVERY, POLL = int(os.getenv("PNL_NOTIFY_MINUTES","5"))*60, float(os.getenv("POLL_SECONDS","3"))
MAX_AGE = int(os.getenv("QUOTE_MAX_AGE_SECONDS","90"))
STATE = Path(os.getenv("STATE_FILE","state.json"))
TOKEN, CHAT = os.getenv("TELEGRAM_BOT_TOKEN",""), os.getenv("TELEGRAM_CHAT_ID","")
logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("xauusd-notifier")
http = requests.Session()

def localnow():
    return datetime.now(timezone.utc).astimezone(TZ)

def parse_dt(x):
    d = datetime.fromisoformat(x.replace("Z","+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

def send(msg):
    if not TOKEN or not CHAT:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    r = http.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id":CHAT,"text":msg,"disable_web_page_preview":True},timeout=15)
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError(r.text)

def api(path, params=None):
    r=http.get(BASE+path,params=params,timeout=15); r.raise_for_status(); return r.json()

def get_quote():
    q=api(f"/api/{SYMBOL}")
    if not all(k in q for k in ("bid","ask","mid","timestamp")):
        raise ValueError(f"Unexpected quote response: {q}")
    age=(datetime.now(timezone.utc)-parse_dt(q["timestamp"]).astimezone(timezone.utc)).total_seconds()
    if age < -10 or age > MAX_AGE or q.get("stale") is True:
        raise ValueError(f"BiQuote quote stale/invalid (age {age:.1f}s)")
    return q

def get_bars():
    data=api(f"/api/{SYMBOL}/ohlc",{"interval":"30m","limit":192})
    out=[]
    for b in data.get("bars",[]):
        if not b.get("isOpen",False):
            x=dict(b); x["_dt"]=parse_dt(x["openTime"]).astimezone(TZ); out.append(x)
    return sorted(out,key=lambda x:x["_dt"])

def expected_range_slots(day):
    expected=[]
    cursor=datetime(day.year,day.month,day.day,START,0,tzinfo=TZ)
    finish=datetime(day.year,day.month,day.day,END,0,tzinfo=TZ)
    while cursor<finish:
        if (cursor.hour,cursor.minute) not in SKIP_RANGE_TIMES:
            expected.append(cursor)
        cursor += timedelta(minutes=30)
    return expected

def get_range_status(bars,day):
    """Build range from real candles; Monday permits a leading reopening gap."""
    expected=expected_range_slots(day)
    by_time={b["_dt"]:b for b in bars
             if b["_dt"].date()==day and START<=b["_dt"].hour<END
             and (b["_dt"].hour,b["_dt"].minute) not in SKIP_RANGE_TIMES}
    # Monday weekly reopening: allow only a leading gap, never internal or trailing gaps.
    if day.weekday()==0 and by_time:
        first=min(by_time)
        expected=[t for t in expected if t>=first]
        log.info("Monday range starts at first observed candle %s GMT+3", first.strftime("%H:%M"))
    missing=[t for t in expected if t not in by_time]
    log.info("Range validation %s: received=%d required=%d missing=%s", day, len(expected)-len(missing), len(expected), ",".join(t.strftime("%H:%M") for t in missing) or "none")
    if missing or not expected:
        return None,len(expected)-len(missing),missing
    rr=[by_time[t] for t in expected]
    return (max(float(x["high"]) for x in rr),
            min(float(x["low"]) for x in rr)),len(rr),[]

def get_range(bars,day):
    return get_range_status(bars,day)[0]

def notify_incomplete_range(st,day,count,missing):
    if st.get("range_warning_sent")==day.isoformat():
        return
    missing_text=", ".join(t.strftime("%H:%M") for t in missing[:6])
    if len(missing)>6:
        missing_text += f" (+{len(missing)-6} more)"
    expected_count=count+len(missing)
    send(f"⚠️ XAUUSD RANGE DATA INCOMPLETE | M30 | GMT+3\\nDate: {day}\\n"
         f"Received {count}/{expected_count} required closed candles for {START:02d}:00–{END:02d}:00.\\n"
         f"Missing required candle starts: {missing_text or 'unknown'}.\\n"
         "The configured 01:30 candle is excluded; no candle is fabricated.")
    st["range_warning_sent"]=day.isoformat()
    save(st)

def get_atr(bars):
    trs=[]
    for i in range(1,len(bars)):
        h,l,pc=float(bars[i]["high"]),float(bars[i]["low"]),float(bars[i-1]["close"])
        trs.append(max(h-l,abs(h-pc),abs(l-pc)))
    if len(trs)<ATR_N: return None
    a=sum(trs[:ATR_N])/ATR_N
    for x in trs[ATR_N:]: a=((ATR_N-1)*a+x)/ATR_N
    return a

def fmt(x): return f"{x:,.2f}"

def save(st):
    tmp=STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(st,indent=2),encoding="utf-8"); tmp.replace(STATE)

def load():
    if STATE.exists():
        try: return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception: log.exception("Could not read state file")
    return {"date":None,"plan_sent":False,"traded_date":None,"position":None}

def pnl(p,px):
    sign=1 if p["side"]=="BUY" else -1
    return (px-p["entry"])*sign*LOTS*OZ_PER_LOT

def send_plan(st,day,hi,lo):
    bsl,ssl=hi*(1-SL_PCT/100),lo*(1+SL_PCT/100)
    send(f"📋 XAUUSD PLAN | 30M | GMT+3\nDate: {day}\nBUY breakout: {fmt(hi)} | SL: {fmt(bsl)}\n"
         f"SELL breakout: {fmt(lo)} | SL: {fmt(ssl)}\nTarget: No fixed target\n"
         f"BE at +{BE_R:g}R | ATR({ATR_N}) × {ATR_MULT:g} trail from +{TRAIL_R:g}R\nTime exit: {CLOSE:02d}:00 GMT+3")
    st["plan_sent"]=True; save(st)

def open_signal(st,side,px,day):
    sl=px*(1-SL_PCT/100) if side=="BUY" else px*(1+SL_PCT/100)
    st["position"]={"side":side,"entry":px,"sl":sl,"risk":abs(px-sl),"best":px,
        "tag":"INITIAL SL","planned_basis":True,"last_pnl":0,"last_bar":None}
    st["traded_date"]=day.isoformat(); save(st)
    send(f"🚀 XAUUSD ENTRY | 30M\nDirection: {side}\nPlanned breakout entry: {fmt(px)}\n"
         f"Initial SL: {fmt(sl)}\nTime: {localnow():%Y-%m-%d %H:%M:%S} GMT+3\nNo fixed target")

def close_signal(st,px,reason):
    p=st.get("position")
    if not p:return
    net=pnl(p,px)
    money=("$" + f"{net:,.2f}")
    send(f"🏁 XAUUSD EXIT | 30M\nDirection: {p['side']}\nEntry: {fmt(p['entry'])}\n"
         f"Exit price: {fmt(px)}\nFinal estimated P&L: {money}\nReason: {reason}\n"
         f"Time: {localnow():%Y-%m-%d %H:%M:%S} GMT+3\nExcludes spread, fees, swaps and slippage.")
    st["position"]=None; save(st)

def manage(st,q,bars,day):
    p=st.get("position")
    if not p:return
    bid,ask=float(q["bid"]),float(q["ask"])
    trigger=bid if p["side"]=="BUY" else ask
    hit=trigger<=p["sl"] if p["side"]=="BUY" else trigger>=p["sl"]
    if hit:
        reason={"BREAKEVEN":"Breakeven SL","ATR TRAIL":"ATR trailing SL"}.get(p["tag"],"Initial stop-loss")
        close_signal(st,trigger,reason); return
    n=localnow()
    if n.date()==day and n.hour>=CLOSE:
        close_signal(st,float(q["mid"]),f"Scheduled time exit ({CLOSE:02d}:00 GMT+3)"); return
    if len(bars)<ATR_N+2:return
    b=bars[-1]
    if p.get("last_bar")==b["openTime"] or n<b["_dt"]+timedelta(minutes=30):return
    a=get_atr(bars); p["last_bar"]=b["openTime"]
    if a is None:save(st);return
    if p["side"]=="BUY":
        p["best"]=max(p["best"],float(b["high"])); fav=p["best"]-p["entry"]
    else:
        p["best"]=min(p["best"],float(b["low"])); fav=p["entry"]-p["best"]
    old,new,tag=float(p["sl"]),float(p["sl"]),p["tag"]
    if fav>=BE_R*p["risk"]:
        be=p["entry"]
        if (p["side"]=="BUY" and be>new) or (p["side"]=="SELL" and be<new):new,tag=be,"BREAKEVEN"
    if fav>=TRAIL_R*p["risk"]:
        tr=p["best"]-a*ATR_MULT if p["side"]=="BUY" else p["best"]+a*ATR_MULT
        if (p["side"]=="BUY" and tr>new) or (p["side"]=="SELL" and tr<new):new,tag=tr,"ATR TRAIL"
    if abs(new-old)>1e-8:
        p["sl"],p["tag"]=new,tag;save(st)
        send(f"🛡️ XAUUSD SL REVISION | 30M\nDirection: {p['side']}\nPrevious SL: {fmt(old)}\n"
             f"Revised SL: {fmt(new)}\nReason: {tag}")
        if (p["side"]=="BUY" and bid<=new) or (p["side"]=="SELL" and ask>=new):
            close_signal(st,bid if p["side"]=="BUY" else ask,
                "Breakeven SL" if tag=="BREAKEVEN" else "ATR trailing SL")
    else:save(st)

def live_pnl(st,q):
    p=st.get("position")
    if not p or int(time.time()//PNL_EVERY)==int(p.get("last_pnl",0)//PNL_EVERY):return
    value=pnl(p,float(q["mid"]));p["last_pnl"]=time.time();save(st)
    money=("$" + f"{value:,.2f}")
    send(f"📊 XAUUSD LIVE P&L | 30M\nDirection: {p['side']}\nReference entry: {fmt(p['entry'])}\nCurrent price: {fmt(float(q['mid']))}\n"
         f"Floating estimated P&L: {money}\nActive SL: {fmt(p['sl'])} ({p['tag']})\nLot reference: {LOTS:g}")

def waiting_update(st,q,hi,lo):
    slot=int(time.time()//PNL_EVERY)
    if st.get("last_wait_slot")==slot:return
    px=float(q["mid"])
    send(f"⏳ XAUUSD WAITING FOR ENTRY | M30 | GMT+3\nCurrent price: {fmt(px)}\nBUY breakout: {fmt(hi)}\nSELL breakout: {fmt(lo)}\nStatus: No entry yet")
    st["last_wait_slot"]=slot
    save(st)

def run_once():
    """Run one scheduled monitoring cycle; state is restored between GitHub Actions runs."""
    if not TOKEN or not CHAT:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID as repository Actions secrets")
    if not START<END<CLOSE:
        raise SystemExit("Require range start < range end < close hour")
    if localnow().weekday()>=5:
        log.info("Weekend: monitoring skipped")
        return
    st=load()
    q=get_quote()
    bars=get_bars()
    n=localnow()
    day=n.date()
    if st.get("date")!=day.isoformat():
        st.update({"date":day.isoformat(),"plan_sent":False,"range_warning_sent":None})
        save(st)
    rng,count,missing=get_range_status(bars,day)
    if not rng and END<=n.hour<CLOSE:
        notify_incomplete_range(st,day,count,missing)
    if rng and not st.get("plan_sent") and END<=n.hour<CLOSE:
        send_plan(st,day,*rng)
    if st.get("position"):
        p=st["position"]
        if rng and st.get("traded_date")==day.isoformat() and not p.get("planned_basis"):
            reference=rng[0] if p["side"]=="BUY" else rng[1]
            p["entry"]=reference
            initial=reference*(1-SL_PCT/100) if p["side"]=="BUY" else reference*(1+SL_PCT/100)
            p["risk"]=abs(reference-initial)
            if p["tag"]=="INITIAL SL":p["sl"]=initial
            p["planned_basis"]=True
            save(st)
            log.info("Existing position migrated to planned breakout reference %.2f", reference)
        manage(st,q,bars,day)
        if st.get("position"):
            live_pnl(st,q)
    elif rng and st.get("traded_date")!=day.isoformat() and END<=n.hour<CLOSE:
        hi,lo=rng
        if float(q["ask"])>=hi:
            open_signal(st,"BUY",hi,day)
        elif float(q["bid"])<=lo:
            open_signal(st,"SELL",lo,day)
        else:
            waiting_update(st,q,hi,lo)
    save(st)
    log.info("Scheduled check completed at %s GMT+3; range=%s; position=%s",
             n.strftime("%Y-%m-%d %H:%M:%S"), bool(rng), bool(st.get("position")))

def main():
    if "--once" in sys.argv:
        try:
            run_once()
        except Exception:
            log.exception("Scheduled monitoring cycle failed")
            raise
        return

    if not TOKEN or not CHAT:
        raise SystemExit("Fill TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    if not START<END<CLOSE:
        raise SystemExit("Require range start < range end < close hour")
    st,bars,last_fetch=load(),[],0
    send(f"✅ Gold breakout notifier online\\nBiQuote {SYMBOL} | M30 | GMT+3\\nRange {START:02d}:00–{END:02d}:00 | Trade {END:02d}:00–{CLOSE:02d}:00\\nNo fixed target | Alerts only; no orders")
    while True:
        try:
            q=get_quote(); n=localnow(); day=n.date()
            if st.get("date")!=day.isoformat():
                st.update({"date":day.isoformat(),"plan_sent":False});save(st)
            if time.time()-last_fetch>=30:bars,last_fetch=get_bars(),time.time()
            rng,count,missing=get_range_status(bars,day)
            if not rng and END<=n.hour<CLOSE:notify_incomplete_range(st,day,count,missing)
            if rng and not st.get("plan_sent") and END<=n.hour<CLOSE:send_plan(st,day,*rng)
            if st.get("position"):
                manage(st,q,bars,day);live_pnl(st,q)
            elif rng and st.get("traded_date")!=day.isoformat() and END<=n.hour<CLOSE:
                hi,lo=rng
                if float(q["ask"])>=hi:open_signal(st,"BUY",hi,day)
                elif float(q["bid"])<=lo:open_signal(st,"SELL",lo,day)
            time.sleep(POLL)
        except KeyboardInterrupt:
            log.info("Stopped")
            break
        except Exception as e:
            log.warning("Cycle error: %s",e)
            time.sleep(max(POLL,5))

if __name__=="__main__":
    main()
