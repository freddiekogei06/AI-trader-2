"""Forward SELL-only paper test for XAU/USD using Twelve Data.

Research-only simulation. External feed; not broker MT5. Never places orders.
Runs from GitHub Actions and persists state in paper_test_state.json.
"""
import json, math, os, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import requests

API_URL = "https://api.twelvedata.com/time_series"
SYMBOL = "XAU/USD"
STATE_FILE = Path("paper_test_state.json")
REPORT_FILE = Path("paper_test_report.json")
DURATION_DAYS = 30
CANDLE_COUNT = 100
MIN_CANDLES = 55
COST_SCENARIOS_R = [0.0, 0.05, 0.10, 0.20]
SAFETY = {"broker_mt5_connected": False, "trading_enabled": False,
          "automatic_order_execution": False, "real_trading_enabled": False}
FRAMES = {"M5": {"interval":"5min","seconds":300,"max_age":7},
          "M15":{"interval":"15min","seconds":900,"max_age":20},
          "H1":{"interval":"1h","seconds":3600,"max_age":70}}

def utc_now(): return datetime.now(timezone.utc)
def iso(value): return value.astimezone(timezone.utc).isoformat()
def parse_time(value): return datetime.strptime(value,"%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
def finite(value):
    try: return math.isfinite(float(value))
    except (TypeError,ValueError,OverflowError): return False

def fetch_frame(name, settings, api_key):
    response=requests.get(API_URL,params={"symbol":SYMBOL,"interval":settings["interval"],
        "outputsize":CANDLE_COUNT,"timezone":"UTC","apikey":api_key},timeout=30)
    response.raise_for_status()
    payload=response.json()
    if not isinstance(payload,dict) or payload.get("status")=="error" or "code" in payload:
        raise ValueError("Twelve Data returned an API error.")
    values=payload.get("values")
    if not isinstance(values,list) or not values: raise ValueError("No candle history returned.")
    rows=[]
    for item in values:
        if not isinstance(item,dict): raise ValueError("Malformed candle record.")
        stamp=parse_time(item["datetime"])
        prices={key:float(item[key]) for key in ("open","high","low","close")}
        if not all(finite(v) and v>0 for v in prices.values()): raise ValueError("Invalid candle price.")
        if prices["high"]<max(prices.values()) or prices["low"]>min(prices.values()):
            raise ValueError("Invalid OHLC relationship.")
        rows.append({"timestamp":stamp,**prices})
    frame=pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    if frame["timestamp"].duplicated().any(): raise ValueError("Duplicate candle timestamps.")
    now=utc_now(); seconds=settings["seconds"]
    frame["end_time"]=frame["timestamp"].apply(lambda t:t+timedelta(seconds=seconds))
    frame=frame[frame["end_time"]<=now].copy().reset_index(drop=True)
    if len(frame)<MIN_CANDLES: raise ValueError(f"Only {len(frame)} closed candles; need {MIN_CANDLES}.")
    gaps=frame["timestamp"].diff().dropna().dt.total_seconds()
    if ((gaps<=0)|(gaps%seconds!=0)).any(): raise ValueError("Irregular candle timestamps.")
    latest=frame.iloc[-1]
    age=(now-latest["end_time"].to_pydatetime()).total_seconds()/60
    if age<0 or age>settings["max_age"]: raise ValueError(f"Stale {name} candles ({age:.1f} minutes old).")
    return frame,round(age,2)

def indicators(frame):
    close,high,low=frame["close"],frame["high"],frame["low"]
    e20=close.ewm(span=20,adjust=False).mean(); e50=close.ewm(span=50,adjust=False).mean()
    change=close.diff()
    gain=change.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    loss=(-change.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    rsi=100-100/(1+gain/loss)
    rsi=rsi.mask((gain==0)&(loss==0),50).mask((loss==0)&(gain!=0),100).mask((gain==0)&(loss!=0),0)
    prev=close.shift()
    tr=pd.concat([high-low,(high-prev).abs(),(low-prev).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    return e20,e50,rsi,atr

def signal_at(frame,end_time=None):
    eligible=frame if end_time is None else frame[frame["end_time"]<=end_time]
    if len(eligible)<MIN_CANDLES: return "WAIT",None
    row=eligible.iloc[-1]; e20,e50,rsi,atr=indicators(eligible)
    values=[row["close"],e20.iloc[-1],e50.iloc[-1],rsi.iloc[-1],atr.iloc[-1]]
    if not all(finite(x) for x in values): return "WAIT",None
    close,fast,slow,strength,vol=map(float,values)
    if min(close,fast,slow,vol)<=0 or not 0<=strength<=100 or abs(fast-slow)/vol<0.15:
        return "WAIT",None
    if close<fast<slow and 32<strength<=50:
        return "SELL",{"close":close,"ema20":fast,"ema50":slow,"rsi14":strength,
                       "atr14":vol,"ema_separation_atr":abs(fast-slow)/vol}
    if close>fast>slow and 50<=strength<68: return "BUY",None
    return "WAIT",None

def fresh_state(now):
    return {"version":1,"started_at_utc":iso(now),"ends_at_utc":iso(now+timedelta(days=DURATION_DAYS)),
            "status":"RUNNING","last_processed_m5_close_utc":None,"open_trade":None,
            "trades":[],"signals":[],"data_errors":[],**SAFETY}

def load_state(now):
    if not STATE_FILE.exists(): return fresh_state(now)
    state=json.loads(STATE_FILE.read_text(encoding="utf-8"))
    if not isinstance(state,dict) or state.get("version")!=1: raise ValueError("Invalid paper-test state.")
    if any(state.get(k) is not False for k in SAFETY): raise ValueError("Safety flag changed; stopping.")
    return state

def check_open_trade(state,m5):
    trade=state.get("open_trade")
    if not trade: return
    entry_time=datetime.fromisoformat(trade["entry_time_utc"])
    for _,c in m5[m5["timestamp"]>=entry_time].iterrows():
        stop_hit=float(c["high"])>=trade["stop_loss"]
        target_hit=float(c["low"])<=trade["take_profit"]
        if stop_hit or target_hit:
            exit_price=trade["stop_loss"] if stop_hit else trade["take_profit"]
            result=(trade["entry"]-exit_price)/trade["risk_distance"]
            trade.update({"exit_time_utc":iso(c["timestamp"].to_pydatetime()),
                "exit_price":round(exit_price,5),"exit_reason":"STOP_LOSS" if stop_hit else "TAKE_PROFIT",
                "gross_result_r":round(result,3),"status":"CLOSED"})
            state["trades"].append(trade); state["open_trade"]=None
            break

def process(state,frames,ages):
    m5=frames["M5"]; check_open_trade(state,m5)
    last=state.get("last_processed_m5_close_utc")
    # Anchor the first run at the latest fully closed M5 candle. This starts
    # the forward test now and prevents replaying historical candles as if
    # they were newly observed signals.
    if last is None:
        state["last_processed_m5_close_utc"]=iso(m5.iloc[-1]["end_time"].to_pydatetime())
        state["first_live_observation_utc"]=iso(utc_now())
        return state
    last_dt=datetime.fromisoformat(last)
    new_rows=m5[m5["end_time"]>last_dt]
    for _,candle in new_rows.iterrows():
        close_time=candle["end_time"].to_pydatetime()
        if last_dt is not None and close_time<=last_dt: continue
        state["last_processed_m5_close_utc"]=iso(close_time)
        if state.get("open_trade") is not None: continue
        m5sig,details=signal_at(m5[m5["end_time"]<=close_time])
        m15sig,_=signal_at(frames["M15"],close_time); h1sig,_=signal_at(frames["H1"],close_time)
        if m5sig==m15sig==h1sig=="SELL" and details:
            entries=m5[m5["timestamp"]>candle["timestamp"]]
            if entries.empty: continue
            entry_candle=entries.iloc[0]; entry=float(entry_candle["open"]); risk=float(details["atr14"])
            trade={"side":"SELL","signal_time_utc":iso(candle["timestamp"].to_pydatetime()),
                "signal_candle_close_utc":iso(close_time),"entry_time_utc":iso(entry_candle["timestamp"].to_pydatetime()),
                "entry":round(entry,5),"stop_loss":round(entry+risk,5),"take_profit":round(entry-2*risk,5),
                "risk_distance":risk,"signal_indicators":details,
                "confirmation":{"M5":m5sig,"M15":m15sig,"H1":h1sig},"status":"OPEN"}
            state["signals"].append({"signal_time_utc":trade["signal_time_utc"],"signal":"SELL",
                "confirmation":trade["confirmation"],"data_age_minutes":ages})
            state["open_trade"]=trade
    return state

def summarize(state):
    closed=state["trades"]; results=[float(t["gross_result_r"]) for t in closed]
    wins=[x for x in results if x>0]; losses=[x for x in results if x<0]
    out={"closed_trades":len(closed),"wins":len(wins),"losses":len(losses),
         "win_rate_percent":round(100*len(wins)/len(closed),2) if closed else None,
         "gross_net_result_r":round(sum(results),3),
         "profit_factor":round(sum(wins)/abs(sum(losses)),3) if losses else None,
         "open_trade":state.get("open_trade"),"cost_sensitivity":{}}
    for cost in COST_SCENARIOS_R:
        net=[x-cost for x in results]; pos=sum(x for x in net if x>0); neg=abs(sum(x for x in net if x<0))
        out["cost_sensitivity"][str(cost)]={"assumed_cost_r_per_trade":cost,
            "net_result_r":round(sum(net),3),"profit_factor":round(pos/neg,3) if neg else None}
    return out

def main():
    now=utc_now(); state=load_state(now)
    if now>=datetime.fromisoformat(state["ends_at_utc"]): state["status"]="COMPLETE"
    elif state["status"]=="RUNNING":
        key=os.environ.get("TWELVE_DATA_API_KEY")
        if not key: raise RuntimeError("TWELVE_DATA_API_KEY secret is missing.")
        frames,ages={},{}
        for name,settings in FRAMES.items():
            frames[name],ages[name]=fetch_frame(name,settings,key); time.sleep(8)
        process(state,frames,ages); state["last_successful_update_utc"]=iso(now)
        state["latest_data_age_minutes"]=ages; state["data_errors"]=[]
        if now>=datetime.fromisoformat(state["ends_at_utc"]): state["status"]="COMPLETE"
    state.update(SAFETY)
    report={"project":"Gold Signal Scanner — SELL-only forward paper test",
        "feed":"Twelve Data XAU/USD — EXTERNAL MARKET DATA, NOT BROKER MT5",
        "experimental":True,"execution":"SIMULATED ONLY — NO ORDERS","generated_at_utc":iso(now),
        "duration_days":DURATION_DAYS,"strategy":"SELL only; M5 confirmed by last fully closed M15 and H1",
        "state":state,"summary":summarize(state),**SAFETY}
    STATE_FILE.write_text(json.dumps(state,indent=2,allow_nan=False),encoding="utf-8")
    REPORT_FILE.write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")

if __name__=="__main__": main()
