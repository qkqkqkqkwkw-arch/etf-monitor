#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone 17-source ETF Monitor data engine + RSS + daily knowledge + holdings.txt."""

import argparse
import concurrent.futures
import csv
import io
import json
import math
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from config import (
    A800_STATIC,
    GOLD_AISC_USD,
    MISSING_WORD,
    PE_GATE_MAX,
    POOL,
    POOL_BY_NAME,
    PREM_BAN,
    PREM_WATCH,
    QDII_NAV_LIST,
    QUOTA_LIST,
    QUOTA_MIN,
    QUOTA_TOTAL,
    RATE_FULL,
    RATE_STOP,
    US_HIGH_DD,
    US_HOT_MA,
    US_PE_PCT,
    US_PREM_BAN,
    US_PREM_WATCH,
    band_of,
    calc_total,
    fnum,
    gold_aisc_score,
    r1,
)
from knowledge_bank import build_daily_knowledge
from news_rss import fetch_rss_briefing, prune_rss_briefings
from score_selfcheck import check_records, fmt_detail, rebuild_rank_from_details, repair_records

BJT = timezone(timedelta(hours=8))

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}


def http_get(url, headers=None, timeout=18, encoding="utf-8"):
    hdrs = dict(UA)
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode(encoding, errors="replace")


def clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, float(v)))


# ======================== 17 Public Data Sources ========================


def src_tencent_quotes():
    codes = [p["code"] for p in POOL] + ["hk01810", "sh000300", "sh000906"]
    uniq = list(dict.fromkeys(codes))
    txt = http_get(f"https://qt.gtimg.cn/q={','.join(uniq)}", encoding="gbk")
    out = {}
    for line in txt.splitlines():
        if '="' not in line:
            continue
        key = line.split("=")[0].replace("v_", "").strip()
        m = re.search(r'="([^"]*)"', line)
        if not m:
            continue
        f = m.group(1).split("~")
        if len(f) < 35:
            continue
        px = fnum(f[3])
        prev = fnum(f[4])
        chg = fnum(f[32])
        if chg is None and px and prev and prev > 0:
            chg = (px - prev) / prev * 100.0
        nav = fnum(f[81]) if len(f) > 81 else None
        pe = fnum(f[39]) if len(f) > 39 else None
        out[key] = {
            "name": f[1],
            "px": px,
            "prev": prev,
            "chg": round(chg, 2) if chg is not None else None,
            "nav": nav,
            "pe": pe,
            "raw_date": f[30] if len(f) > 30 else "",
        }
    if len(out) < 10:
        raise RuntimeError(f"Tencent quotes incomplete: {len(out)}")
    return out


def _fetch_qq_kline(code, period="day", count=260):
    url = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={code},{period},,,{count},qfq"
    data = json.loads(http_get(url, timeout=16))
    node = (data.get("data") or {}).get(code) or {}
    key_map = {"day": ("qfqday", "day"), "week": ("qfqweek", "week")}
    rows = []
    for k in key_map[period]:
        if node.get(k):
            rows = node[k]
            break
    parsed = []
    for row in rows:
        if len(row) < 5:
            continue
        d = str(row[0])
        c = fnum(row[2])
        hi = fnum(row[3])
        lo = fnum(row[4])
        vol = fnum(row[5]) if len(row) > 5 else 0.0
        if c is not None and c > 0:
            parsed.append({"d": d, "c": c, "hi": hi or c, "lo": lo or c, "vol": vol or 0.0})
    return parsed


def src_tencent_day_klines():
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(_fetch_qq_kline, p["code"], "day", 265): p["name"] for p in POOL}
        for fut, nm in futs.items():
            kl = fut.result()
            if kl:
                out[nm] = kl
    if len(out) < 8:
        raise RuntimeError(f"Tencent day klines incomplete: {len(out)}")
    return out


def src_tencent_week_klines():
    targets = [(p["name"], p["code"], 260) for p in POOL] + [
        ("__sh000300", "sh000300", 120),
        ("__sh000906", "sh000906", 300),
        ("__usNDX", "usNDX", 300),
        ("__usINX", "usINX", 300),
    ]
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(_fetch_qq_kline, code, "week", cnt): nm for nm, code, cnt in targets}
        for fut, nm in futs.items():
            kl = fut.result()
            if kl:
                out[nm] = kl
    if len(out) < 12:
        raise RuntimeError(f"Tencent week klines incomplete: {len(out)}")
    return out


def calc_multi_window_pos(kl):
    """Multi-window weekly position score: 1Y(52w)*25% + 2Y(104w)*35% + 5Y(260w)*40%."""
    if not kl or len(kl) < 30:
        return None, None
    windows = [(52, 0.25), (104, 0.35), (260, 0.40)]
    weighted_sum = 0.0
    weight_total = 0.0
    for win, w in windows:
        if len(kl) < int(win * 0.8):
            continue
        seg = kl[-win:] if len(kl) > win else kl
        cur = seg[-1]["c"]
        hi = max(x["hi"] for x in seg)
        lo = min(x["lo"] for x in seg)
        sc = 50.0 if hi <= lo else clamp((hi - cur) / (hi - lo) * 100.0)
        weighted_sum += sc * w
        weight_total += w
    if weight_total <= 0:
        return None, None
    w52 = kl[-52:] if len(kl) >= 52 else kl
    lo52 = min(x["lo"] for x in w52)
    cur_c = kl[-1]["c"]
    low_dist = f"{max(0.0, (cur_c / lo52 - 1.0) * 100.0):.2f}" if lo52 > 0 else "-"
    return r1(weighted_sum / weight_total), low_dist


def _analyze_us_index(code):
    kl = _fetch_qq_kline(code, "day", 265)
    if len(kl) < 30:
        raise RuntimeError(f"US index kline too short for {code}: {len(kl)}")
    last = kl[-1]
    px = last["c"]
    w52 = kl[-250:]
    hi52 = max(x["hi"] for x in w52)
    lo52 = min(x["lo"] for x in w52)
    dd = (px / hi52 - 1.0) * 100.0 if hi52 > 0 else None
    gain = (px / lo52 - 1.0) * 100.0 if lo52 > 0 else None
    ma200 = sum(x["c"] for x in kl[-200:]) / 200.0 if len(kl) >= 200 else None
    ma_dev = (px / ma200 - 1.0) * 100.0 if ma200 and ma200 > 0 else None
    vol_ratio = None
    if len(kl) >= 22:
        ma_vol = sum(x["vol"] for x in kl[-21:-1]) / 20.0
        if ma_vol > 0 and last["vol"] > 0:
            vol_ratio = round(last["vol"] / ma_vol, 2)
    ret = (kl[-1]["c"] / kl[-2]["c"] - 1.0) * 100.0 if len(kl) >= 2 else None
    return {
        "code": code,
        "date": last["d"],
        "px": round(px, 2),
        "high": round(hi52, 2),
        "low": round(lo52, 2),
        "dd": round(dd, 2) if dd is not None else None,
        "gain": round(gain, 2) if gain is not None else None,
        "ma200": round(ma200, 2) if ma200 is not None else None,
        "maDev": round(ma_dev, 2) if ma_dev is not None else None,
        "volRatio": vol_ratio,
        "ret": round(ret, 2) if ret is not None else None,
    }


def src_us_ndx():
    return _analyze_us_index("usNDX")


def src_us_inx():
    return _analyze_us_index("usINX")


def src_eastmoney_nav():
    """Query official unit NAV one-by-one (never comma-joined; never ACCNAV)."""
    out = {}

    def fetch_one(code6):
        url = (
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo"
            f"?pageIndex=1&pageSize=1&plat=Android&appType=ttjj&product=EFund&Version=1&deviceid=1&Fcodes={code6}"
        )
        # Eastmoney mobile endpoint rejects desktop Chrome UA with ErrCode 61136403
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=14) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="replace"))
        datas = d.get("Datas") or []
        if not datas:
            return None
        row = datas[0]
        nav = fnum(row.get("NAV"))
        if nav is None or nav <= 0:
            return None
        return {"code": code6, "nav": nav, "pdate": str(row.get("PDATE") or "")[:10], "name": row.get("SHORTNAME", "")}

    codes = [c[0] for c in QDII_NAV_LIST] + ["159501", "513650"]
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(fetch_one, c): c for c in codes}
        for fut, c in futs.items():
            try:
                res = fut.result()
                if res:
                    out[c] = res
            except Exception:
                pass
    if len(out) < 3:
        raise RuntimeError(f"Eastmoney NAV incomplete: {len(out)}")
    return out


def src_danjuan_eva():
    d = json.loads(http_get("https://danjuanfunds.com/djapi/index_eva/dj", timeout=16))
    items = (d.get("data") or {}).get("items") or []
    out = {}
    for it in items:
        code = str(it.get("index_code") or "")
        pe = fnum(it.get("pe"))
        pep = fnum(it.get("pe_percentile"))
        pb = fnum(it.get("pb"))
        pbp = fnum(it.get("pb_percentile"))
        yld = fnum(it.get("yeild"))
        out[code] = {
            "name": it.get("name", ""),
            "pe": round(pe, 2) if pe is not None and pe > 0 else None,
            "pe_pct": round(pep * 100.0, 2) if pep is not None else None,
            "pb": round(pb, 2) if pb is not None and pb > 0 else None,
            "pb_pct": round(pbp * 100.0, 2) if pbp is not None else None,
            "yield": round(yld * 100.0, 2) if yld is not None else None,
        }
    if "SH000300" not in out:
        raise RuntimeError("Danjuan missing SH000300")
    return out


def _fetch_csi_valuation(index_code, years=3):
    """Fetch CSI official daily PE ('peg' field) in 1-year chunks for speed & reliability."""
    now = datetime.now(BJT)
    windows = []
    for y in range(years):
        end_dt = now - timedelta(days=365 * y)
        start_dt = now - timedelta(days=365 * (y + 1))
        windows.append((start_dt.strftime("%Y%m%d"), end_dt.strftime("%Y%m%d")))

    def fetch_win(w):
        s, e = w
        url = f"https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={index_code}&startDate={s}&endDate={e}"
        d = json.loads(http_get(url, timeout=16))
        return d.get("data") or []

    all_rows = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        for rows in ex.map(fetch_win, windows):
            for r in rows:
                td = str(r.get("tradeDate") or "")
                pe = fnum(r.get("peg"))
                if td and pe is not None and pe > 0:
                    all_rows[td] = pe
    if not all_rows:
        raise RuntimeError(f"CSI {index_code} returned no PE data")
    dates = sorted(all_rows.keys())
    cur_date = dates[-1]
    cur_pe = all_rows[cur_date]
    vals = [all_rows[d] for d in dates]
    below = sum(1 for v in vals if v < cur_pe)
    pe_pct = round(below / len(vals) * 100.0, 2)
    return {
        "index_code": index_code,
        "date": f"{cur_date[:4]}-{cur_date[4:6]}-{cur_date[6:8]}",
        "pe": round(cur_pe, 2),
        "pe_pct": pe_pct,
        "samples": len(vals),
    }


def src_csi_000510():
    return _fetch_csi_valuation("000510", years=3)


def src_csi_931637():
    return _fetch_csi_valuation("931637", years=3)


def src_eastmoney_treasury():
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get"
        "?reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&sortColumns=SOLAR_DATE&sortTypes=-1&pageNumber=1&pageSize=5"
    )
    d = json.loads(http_get(url, timeout=16))
    rows = (d.get("result") or {}).get("data") or []
    if not rows:
        raise RuntimeError("Eastmoney treasury empty")
    cn10 = us2 = us10 = us30 = us2s10s = None
    us_date = cn_date = ""
    for r in rows:
        dt = str(r.get("SOLAR_DATE") or "")[:10]
        if cn10 is None and fnum(r.get("EMM00166466")) is not None:
            cn10 = round(fnum(r.get("EMM00166466")), 3)
            cn_date = dt
        if us10 is None and fnum(r.get("EMG00001310")) is not None:
            us10 = round(fnum(r.get("EMG00001310")), 3)
            us2 = fnum(r.get("EMG00001306"))
            us30 = fnum(r.get("EMG00001312"))
            us2s10s = fnum(r.get("EMG01339436"))
            us_date = dt
    if cn10 is None and us10 is None:
        raise RuntimeError("Eastmoney treasury missing both CN10Y and US10Y")
    return {
        "cn10y": cn10,
        "cn_date": cn_date,
        "us2y": round(us2, 3) if us2 is not None else None,
        "us10y": us10,
        "us30y": round(us30, 3) if us30 is not None else None,
        "us2s10s": round(us2s10s, 3) if us2s10s is not None else (round(us10 - us2, 3) if us10 and us2 else None),
        "us_date": us_date,
    }


def src_us_tips():
    year = datetime.now(timezone.utc).year
    for yr in (year, year - 1):
        url = (
            f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            f"daily-treasury-rates.csv/{yr}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={yr}&page&_format=csv"
        )
        try:
            txt = http_get(url, timeout=15)
            reader = csv.DictReader(io.StringIO(txt))
            for row in reader:
                v = fnum(row.get("10 YR") or row.get("10 Yr"))
                if v is not None:
                    return {"real10y": round(v, 2), "date": row.get("Date", ""), "source": "treasury.gov"}
        except Exception:
            pass
    # Fallback: FRED DFII10 CSV
    txt = http_get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFII10", timeout=15)
    for line in reversed(txt.splitlines()[1:]):
        parts = line.split(",")
        if len(parts) >= 2:
            v = fnum(parts[1])
            if v is not None:
                return {"real10y": round(v, 2), "date": parts[0], "source": "FRED DFII10"}
    raise RuntimeError("US TIPS real yield unavailable")


def _fetch_vol(cboe_sym, yahoo_sym):
    try:
        d = json.loads(http_get(f"https://cdn.cboe.com/api/global/delayed_quotes/quotes/{cboe_sym}.json", timeout=12))
        px = fnum((d.get("data") or {}).get("current_price") or (d.get("data") or {}).get("close"))
        if px is not None and px > 0:
            return {"val": round(px, 2), "source": "CBOE"}
    except Exception:
        pass
    d = json.loads(http_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?range=5d&interval=1d", timeout=14))
    meta = ((d.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
    px = fnum(meta.get("regularMarketPrice") or meta.get("chartPreviousClose"))
    if px is not None and px > 0:
        return {"val": round(px, 2), "source": "Yahoo"}
    raise RuntimeError(f"Vol {cboe_sym}/{yahoo_sym} unavailable")


def src_vix():
    return _fetch_vol("_VIX", "%5EVIX")


def src_vxn():
    return _fetch_vol("_VXN", "%5EVXN")


def src_sina_macro():
    txt = http_get(
        "https://hq.sinajs.cn/list=hf_GC,hf_SI,hf_CL,fx_susdcny",
        headers={"Referer": "https://finance.sina.com.cn"},
        encoding="gbk",
        timeout=14,
    )
    vals = {}
    for line in txt.splitlines():
        m = re.search(r'hq_str_([^=]+)="([^"]*)"', line)
        if not m:
            continue
        k, body = m.group(1).strip(), m.group(2)
        parts = body.split(",")
        if k == "fx_susdcny":
            px = fnum(parts[1]) if len(parts) > 1 else None
            if px is None or px <= 0:
                px = fnum(parts[8]) if len(parts) > 8 else None
            vals["usdcny"] = px
        else:
            px = fnum(parts[0])
            if px is None or px <= 0:
                px = fnum(parts[2]) if len(parts) > 2 else None
            vals[k] = px
    gold = vals.get("hf_GC")
    silver = vals.get("hf_SI")
    oil = vals.get("hf_CL")
    usdcny = vals.get("usdcny")
    if gold is None:
        raise RuntimeError("Sina macro missing hf_GC")
    return {
        "gold_usd": round(gold, 2),
        "silver_usd": round(silver, 3) if silver else None,
        "oil_usd": round(oil, 2) if oil else None,
        "usdcny": round(usdcny, 4) if usdcny else None,
        "gold_oil": round(gold / oil, 4) if (gold and oil and oil > 0) else None,
        "gold_silver": round(gold / silver, 4) if (gold and silver and silver > 0) else None,
    }


def src_shiller_cape():
    try:
        html_txt = http_get("https://www.multpl.com/shiller-pe", timeout=12)
        m = re.search(r"Current Shiller PE Ratio[^0-9]*([0-9]+(?:\.[0-9]+)?)", html_txt, re.IGNORECASE | re.DOTALL)
        if not m:
            m = re.search(r'<div[^>]*id="current"[^>]*>[\s\S]*?([0-9]{2}\.[0-9]{1,2})', html_txt, re.IGNORECASE)
        if m:
            return {"cape": round(float(m.group(1)), 2), "source": "multpl.com"}
    except Exception:
        pass
    # Fallback: official Yale/Shiller dataset CSV mirrored on GitHub
    csv_txt = http_get("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv", timeout=15)
    reader = csv.DictReader(io.StringIO(csv_txt))
    latest = None
    for row in reader:
        v = fnum(row.get("PE10"))
        if v is not None and v > 0:
            latest = (row.get("Date", ""), v)
    if not latest:
        raise RuntimeError("Shiller CAPE unavailable")
    return {"cape": round(latest[1], 2), "date": latest[0], "source": "shiller-csv"}


def src_cftc_gold_cot():
    """Fetch 200 weekly COMEX Gold futures (088691) COT records from CFTC official API."""
    url = (
        "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
        "?cftc_contract_market_code=088691&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=200"
    )
    rows = json.loads(http_get(url, timeout=20))
    if not isinstance(rows, list) or len(rows) < 30:
        raise RuntimeError(f"CFTC COT insufficient rows: {len(rows) if isinstance(rows, list) else 0}")
    out = []
    for r in rows:
        d = str(r.get("report_date_as_yyyy_mm_dd") or "")[:10]
        oi = fnum(r.get("open_interest_all"))
        nl = fnum(r.get("noncomm_positions_long_all"))
        ns = fnum(r.get("noncomm_positions_short_all"))
        cl = fnum(r.get("comm_positions_long_all"))
        cs = fnum(r.get("comm_positions_short_all"))
        if not d or not oi or oi <= 0 or nl is None or ns is None or ns <= 0:
            continue
        out.append(
            {
                "日期": f"{d}T00:00:00Z",
                "总持仓": int(round(oi)),
                "非商业多头": int(round(nl)),
                "非商业空头": int(round(ns)),
                "非商业多空比": round(nl / ns, 4),
                "非商业净多占比%": round((nl - ns) / oi * 100.0, 2),
                "商业净头寸占比%": round(((cl or 0.0) - (cs or 0.0)) / oi * 100.0, 2),
            }
        )
    if len(out) < 30:
        raise RuntimeError("CFTC COT parsed rows < 30")
    return out


# ======================== Helpers & Builders ========================


def load_holdings_txt(path):
    if not path or not os.path.exists(path):
        return ""
    lines = []
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            lines.append(s)
    return "\n".join(lines).strip()


def merge_historical_records(raw_records):
    """Deduplicate historical records by YYYY-MM-DD (prefer fuller fields)."""
    by_day = {}
    for rec in raw_records:
        d = str(rec.get("日期", ""))[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            continue
        m = by_day.setdefault(d, {"日期": d})
        for k, v in rec.items():
            if k in ("_id", "record_id", "日期"):
                continue
            if v is None or (isinstance(v, str) and v.strip() == ""):
                continue
            old = m.get(k)
            if old is None:
                m[k] = v
            elif isinstance(v, (int, float)) and isinstance(old, (int, float)):
                m[k] = v
            elif len(str(v)) > len(str(old)):
                m[k] = v
    return [by_day[d] for d in sorted(by_day.keys(), reverse=True)]


def build_series_string(kl_map, date_fmt_compact=True):
    """Build 'D=20250101,...~沪深300=4.01,...' format expected by summary.html & index.html."""
    all_dates = sorted({x["d"] for kl in kl_map.values() for x in kl})
    if not all_dates:
        return ""
    d_out = [d.replace("-", "") if date_fmt_compact else d for d in all_dates]
    parts = ["D=" + ",".join(d_out)]
    for p in POOL:
        nm = p["name"]
        kl = kl_map.get(nm) or []
        by_d = {x["d"]: x["c"] for x in kl}
        vals = [f"{by_d[d]:.3f}" if d in by_d else "" for d in all_dates]
        parts.append(f"{nm}=" + ",".join(vals))
    return "~".join(parts)


def strip_old_series(records):
    """Retain K线/周线 ONLY on the latest 1 record to keep daily.json compact."""
    for i, rec in enumerate(records):
        if i > 0:
            rec.pop("K线", None)
            rec.pop("周线", None)


def carry_forward_value(records, key, default=None):
    for rec in records:
        v = fnum(rec.get(key))
        if v is not None:
            return v
    return default


def compute_scores_and_record(today_str, now_bjt, sources, existing_records, holdings_text, rss_text):
    quotes = sources.get("tencent_quotes") or {}
    day_kl = sources.get("tencent_day_kline") or {}
    wk_kl = sources.get("tencent_week_kline") or {}
    us_ndx = sources.get("tencent_us_ndx")
    us_inx = sources.get("tencent_us_inx")
    em_nav = sources.get("eastmoney_nav") or {}
    dj = sources.get("danjuan_eva") or {}
    csi_a500 = sources.get("csi_000510")
    csi_hknet = sources.get("csi_931637")
    tr = sources.get("eastmoney_treasury") or {}
    tips_d = sources.get("us_treasury_tips")
    vix_d = sources.get("cboe_yahoo_vix")
    vxn_d = sources.get("cboe_yahoo_vxn")
    sina = sources.get("sina_macro") or {}
    cape_d = sources.get("shiller_cape")
    cot_rows = sources.get("cftc_gold_cot") or []

    # Macro scalar values (prefer fresh live; carry-forward only if unreachable)
    y10 = tr.get("us10y") if tr.get("us10y") is not None else carry_forward_value(existing_records, "美债10Y")
    y30 = tr.get("us30y") if tr.get("us30y") is not None else carry_forward_value(existing_records, "美债30Y")
    cn10 = tr.get("cn10y")
    us2s10s = tr.get("us2s10s")
    real_rate = tips_d["real10y"] if tips_d else carry_forward_value(existing_records, "实际利率")
    vix = vix_d["val"] if vix_d else carry_forward_value(existing_records, "VIX")
    vxn = vxn_d["val"] if vxn_d else carry_forward_value(existing_records, "VXN")
    cape = cape_d["cape"] if cape_d else carry_forward_value(existing_records, "CAPE")
    gold_usd = sina.get("gold_usd")
    usdcny = sina.get("usdcny") or carry_forward_value(existing_records, "美元人民币")
    gold_oil = sina.get("gold_oil") or carry_forward_value(existing_records, "金油比")
    gold_silver = sina.get("gold_silver") or carry_forward_value(existing_records, "金银比")

    # 1. Valuation map across 10 ETFs
    eva_map = {}
    for p in POOL:
        nm = p["name"]
        if p["dj"] and p["dj"] in dj:
            eva_map[nm] = dict(dj[p["dj"]])
        elif p["csi"] == "000510" and csi_a500:
            eva_map[nm] = {"pe": csi_a500["pe"], "pe_pct": csi_a500["pe_pct"], "pb_pct": None, "yield": None, "src": "000510官方"}
        elif p["csi"] == "931637" and csi_hknet:
            eva_map[nm] = {"pe": csi_hknet["pe"], "pe_pct": csi_hknet["pe_pct"], "pb_pct": None, "yield": None, "src": "931637官方"}

    # Gold AISC cost anchor valuation
    gold_sc, gold_ratio = gold_aisc_score(gold_usd, GOLD_AISC_USD)

    # HS300 ERP (100/PE - CN10Y)
    hs300_pe = (eva_map.get("沪深300") or {}).get("pe") or (quotes.get("sh000300") or {}).get("pe")
    hs300_erp = round(100.0 / hs300_pe - cn10, 2) if (hs300_pe and hs300_pe > 0 and cn10 and cn10 > 0) else None

    # A800 300-week channel
    a800_kl = wk_kl.get("__sh000906") or []
    a800_info = None
    if a800_kl:
        vals = [x["c"] for x in a800_kl]
        cur_a800 = (quotes.get("sh000906") or {}).get("px") or vals[-1]
        hi_a = A800_STATIC["hi"]
        lo_a = A800_STATIC["lo"]
        ma50 = sum(vals[-50:]) / min(50, len(vals))
        ma250 = sum(vals[-250:]) / min(250, len(vals))
        pct_a = (cur_a800 - lo_a) / (hi_a - lo_a) * 100.0
        a800_info = {
            "cur": round(cur_a800, 2),
            "hi": hi_a,
            "lo": lo_a,
            "ma50": round(ma50, 2),
            "ma250": round(ma250, 2),
            "pct": round(pct_a, 2),
            "date": a800_kl[-1]["d"],
        }

    # HS300 3-choose-1 unlock
    hs300_wk = wk_kl.get("__sh000300") or []
    hs300_px = (quotes.get("sh000300") or {}).get("px") or (hs300_wk[-1]["c"] if hs300_wk else None)
    hs300_ma5w = sum(x["c"] for x in hs300_wk[-5:]) / 5.0 if len(hs300_wk) >= 5 else None
    hs300_lo52 = min(x["lo"] for x in hs300_wk[-52:]) if len(hs300_wk) >= 20 else None
    c1_unlock = (y10 is not None and y10 <= RATE_FULL)
    c2_unlock = (hs300_px is not None and hs300_ma5w is not None and hs300_px >= hs300_ma5w)
    c3_unlock = (hs300_px is not None and hs300_lo52 is not None and hs300_px > hs300_lo52 * 1.01)
    unlock_cnt = int(c1_unlock) + int(c2_unlock) + int(c3_unlock)

    # COT percentile for gold emotion
    cot_pct = None
    if len(cot_rows) >= 30:
        ratios = [r["非商业多空比"] for r in cot_rows if r.get("非商业多空比")]
        if ratios:
            cur_r = ratios[0]
            cot_pct = round(sum(1 for x in ratios if x < cur_r) / len(ratios) * 100.0, 1)

    # QDII / cross-border premiums using Eastmoney official unit NAV (fallback Tencent f[81])
    qdii_prems = {}
    qdii_segs = []
    for code6, qcode, nm in QDII_NAV_LIST:
        px = (quotes.get(qcode) or {}).get("px")
        nav_info = em_nav.get(code6)
        nav = nav_info["nav"] if nav_info else (quotes.get(qcode) or {}).get("nav")
        pdate = nav_info["pdate"] if nav_info else "T-1"
        if px and nav and nav > 0:
            prem = round((px / nav - 1.0) * 100.0, 2)
            qdii_prems[code6] = {"code": code6, "name": nm, "px": px, "nav": nav, "prem": prem, "pdate": pdate}
            ban_tag = " 禁买" if prem >= PREM_BAN else ""
            qdii_segs.append(f"{code6} {prem:+.2f}%{ban_tag}（净值{nav:.4f}｜{pdate or 'T-1'}）")

    # 2. Score all 10 ETFs strictly according to config.WEIGHTS & config.BANDS
    detail_rows = []
    val_caps = {}
    for p in POOL:
        nm = p["name"]
        code = p["code"]
        kl = day_kl.get(nm) or []
        px = (quotes.get(code) or {}).get("px") or (kl[-1]["c"] if kl else None)

        # Valuation component
        ev = eva_map.get(nm) or {}
        capped_80 = False
        if nm == "黄金":
            eva_sc = gold_sc
            pe_col = f"AISC {gold_ratio:.2f}x" if gold_ratio is not None else "-"
        elif nm in ("纳指100", "标普500"):
            # US equities: pure real-time PE percentile (100 - PE%, cap 92); never mix CAPE/PB
            pep = ev.get("pe_pct")
            eva_sc = r1(clamp(min(100.0 - pep, 92.0))) if pep is not None else None
            pe_col = f"{pep:.2f}%" if pep is not None else "-"
        else:
            pep = ev.get("pe_pct")
            pbp = ev.get("pb_pct")
            if pep is not None and pbp is not None:
                mix = pep * 0.6 + pbp * 0.4
            elif pep is not None:
                mix = pep
            elif pbp is not None:
                mix = pbp
            else:
                mix = None
            if mix is not None:
                v_raw = min(100.0 - mix, 92.0)
                cap = p.get("value_trap_cap")
                if cap and v_raw > cap:
                    v_sc = cap
                    capped_80 = True
                else:
                    v_sc = v_raw
                eva_sc = r1(clamp(v_sc))
            else:
                eva_sc = None
            pe_col = f"{pep:.2f}%" if pep is not None else "-"
            if capped_80:
                pe_col += "·封顶80"
                val_caps[nm] = {"raw": r1(clamp(v_raw)), "cap": cap}

        # Position component
        # US equities use native index (usNDX / usINX) 300-week qfq multi-window (1Y*25% + 2Y*35% + 5Y*40%)
        pos_sc = None
        low_dist = "-"
        if nm in ("纳指100", "标普500"):
            idx_wk = wk_kl.get("__usNDX" if nm == "纳指100" else "__usINX") or []
            pos_sc, low_dist = calc_multi_window_pos(idx_wk)
        elif len(kl) >= 20 and px is not None:
            w250 = kl[-250:]
            hi250 = max(x["hi"] for x in w250)
            lo250 = min(x["lo"] for x in w250)
            if hi250 > lo250:
                pos_sc = r1(clamp((hi250 - px) / (hi250 - lo250) * 100.0))
            else:
                pos_sc = 50.0
            if lo250 > 0:
                low_dist = f"{max(0.0, (px / lo250 - 1.0) * 100.0):.2f}"

        # Emotion component
        # 纳指100: 50% VIX + 50% VXN; 标普500: pure VIX; 红利: weight 0 -> None ('-')
        emo_sc = None
        if nm == "纳指100":
            if vix is not None:
                v_base = clamp((vix - 10.0) / 25.0 * 80.0 + 15.0)
                if vxn is not None:
                    vx_base = clamp((vxn - 14.0) / 26.0 * 80.0 + 15.0)
                    emo_sc = r1(v_base * 0.5 + vx_base * 0.5)
                else:
                    emo_sc = r1(v_base)
        elif nm == "标普500":
            if vix is not None:
                emo_sc = r1(clamp((vix - 10.0) / 25.0 * 80.0 + 15.0))
        elif nm == "黄金":
            parts = []
            if real_rate is not None:
                parts.append(clamp((3.5 - real_rate) / 3.0 * 80.0 + 10.0))
            if cot_pct is not None:
                parts.append(clamp(100.0 - cot_pct))
            if parts:
                emo_sc = r1(sum(parts) / len(parts))
        elif nm == "红利":
            # Weight = 0: strictly return None so UI displays '— 权0'
            emo_sc = None
        else:
            if len(kl) >= 20 and px is not None:
                w60 = kl[-60:]
                hi60 = max(x["hi"] for x in w60)
                dd60 = max(0.0, (1.0 - px / hi60) * 100.0) if hi60 > 0 else 0.0
                base = clamp(35.0 + dd60 * 2.5)
                if eva_sc is not None:
                    base = clamp(base * 0.55 + eva_sc * 0.45)
                emo_sc = r1(base)

        total, _ = calc_total(nm, eva_sc, pos_sc, emo_sc)
        band = MISSING_WORD if total is None else band_of(total)
        detail_rows.append(
            {
                "name": nm,
                "eva": "-" if eva_sc is None else f"{eva_sc:.1f}",
                "pos": "-" if pos_sc is None else f"{pos_sc:.1f}",
                "emo": "-" if emo_sc is None else f"{emo_sc:.1f}",
                "total": "—" if total is None else f"{total:.1f}",
                "band": band,
                "low": low_dist,
                "pe": pe_col,
                "_sort": total if total is not None else -1.0,
            }
        )

    detail_rows.sort(key=lambda x: x["_sort"], reverse=True)
    detail_str = fmt_detail(detail_rows)
    rank_str = rebuild_rank_from_details(detail_rows)

    # 3. Valuation summary string ('估值分位')
    ev_order = [
        ("中概互联", "中概互联50"),
        ("恒生科技", "恒生科技"),
        ("港股通互联网", "港股通互联网"),
        ("中证A500", "中证A500"),
        ("纳指100", "纳指100"),
        ("标普500", "标普500"),
        ("沪深300", "沪深300"),
        ("科创50", "科创50"),
        ("红利", "红利"),
    ]
    ev_segs = []
    for nm, disp in ev_order:
        ev = eva_map.get(nm)
        if not ev or ev.get("pe") is None or ev.get("pe_pct") is None:
            continue
        pbp = f"{ev['pb_pct']:.2f}%" if ev.get("pb_pct") is not None else "—"
        yld = f"{ev['yield']:.2f}%" if ev.get("yield") is not None else "—"
        suf = f"（{ev['src']}）" if ev.get("src") else ""
        ev_segs.append(f"{disp} PE{ev['pe']:.2f} 分位{ev['pe_pct']:.2f}% PB分位{pbp} 股息{yld}{suf}")
    val_str = " ｜ ".join(ev_segs)

    # 4. Monthly 1-15 low prices for execution targets + A500
    ym = today_str[:7]
    day_num = int(today_str[8:10])
    low_fields = {}
    for nm, fld in [
        ("恒生科技", "恒生科技最低"),
        ("中概互联", "中概互联最低"),
        ("港股通互联网", "港股通互联网最低"),
        ("沪深300", "沪深300最低"),
        ("中证A500", "中证A500最低"),
    ]:
        kl = day_kl.get(nm) or []
        m_closes = [x["c"] for x in kl if x["d"].startswith(ym) and int(x["d"][8:10]) <= 15]
        if not m_closes:
            # Fallback to current price on early month / before first close
            px = (quotes.get(POOL_BY_NAME[nm]["code"]) or {}).get("px")
            if px:
                m_closes = [px]
        if m_closes:
            low_fields[fld] = round(min(m_closes), 3)

    # 5. Rate gate + today's advice ('利率闸门' + '今日建议')
    if y10 is None:
        rate_factor, rate_word = 0.0, "待取"
        rate_gate_txt = "待取｜10Y 暂未取到｜≤5.0%买满 / 5.0~5.5%减半 / >5.5%停手"
    elif y10 > RATE_STOP:
        rate_factor, rate_word = 0.0, "停手"
        rate_gate_txt = f"停手｜10Y {y10:.2f}%（>{RATE_STOP}%熔断）｜≤5.0%买满 / 5.0~5.5%减半 / >5.5%停手"
    elif y10 > RATE_FULL:
        rate_factor, rate_word = 0.5, "减半"
        rate_gate_txt = f"减半｜10Y {y10:.2f}%（{tr.get('us_date','最新')}）｜≤5.0%买满 / 5.0~5.5%减半 / >5.5%停手｜当前落在「5.0~5.5% 减半档，各¥500照买」区间"
    else:
        rate_factor, rate_word = 1.0, "买满"
        rate_gate_txt = f"买满｜10Y {y10:.2f}%（{tr.get('us_date','最新')}）｜≤5.0%买满 / 5.0~5.5%减半 / >5.5%停手｜利率过闸"
    if us2s10s is not None:
        bp = int(round(us2s10s * 100))
        rate_gate_txt += f"｜2s10s {bp:+d}bp {'正斜率未倒挂' if bp >= 0 else '倒挂'}"

    phase_txt = "1-15日观察期" if day_num <= 15 else ("16-27日买入窗口" if day_num <= 27 else "28日+月末兜底")
    can_buy_phase = 16 <= day_num <= 27
    verdict_parts = []
    total_buy = 0
    for qit in QUOTA_LIST:
        nm = qit["name"]
        c6 = qit["code6"]
        ev = eva_map.get(nm) or {}
        pep = ev.get("pe_pct")
        prem_obj = qdii_prems.get(c6)
        prem_v = prem_obj["prem"] if prem_obj else None
        reasons = []
        f_rate = rate_factor if qit["need_rate"] else 1.0
        if qit["need_rate"] and f_rate == 0:
            reasons.append("利率停手")
        elif qit["need_rate"] and f_rate == 0.5:
            reasons.append("利率减半")
        if pep is not None and pep > PE_GATE_MAX:
            reasons.append(f"PE分位{pep:.1f}%>70%")
        if qit["need_prem"] and prem_v is not None and prem_v >= PREM_BAN:
            reasons.append(f"溢价{prem_v:+.2f}%≥5%禁买")
        if qit["need_unlock"] and unlock_cnt < 1:
            reasons.append(f"解锁{unlock_cnt}/3")
        if not can_buy_phase:
            reasons.append("观察期" if day_num <= 15 else "月末兜底")

        hard_block = (
            (qit["need_rate"] and f_rate == 0)
            or (pep is not None and pep > PE_GATE_MAX)
            or (qit["need_prem"] and prem_v is not None and prem_v >= PREM_BAN)
            or (qit["need_unlock"] and unlock_cnt < 1)
            or (not can_buy_phase)
        )
        amt = 0 if hard_block else int(round(qit["q"] * f_rate))
        total_buy += amt
        if hard_block:
            verdict_parts.append(f"{c6}{nm} 闸门拦({'+'.join(reasons)})/滚存¥0")
        else:
            verdict_parts.append(f"{c6}{nm} 可买¥{amt}" + (f"({'+'.join(reasons)})" if reasons else ""))

    us_prem_note = []
    for c6 in ("513100", "513500"):
        if c6 in qdii_prems:
            pv = qdii_prems[c6]["prem"]
            us_prem_note.append(f"{c6}溢价{pv:+.2f}%" + ("(禁买)" if pv >= PREM_BAN else ""))
    adv_str = (
        f"利率闸门10Y {y10:.2f}%({rate_word})，沪深300解锁 {unlock_cnt}/3。"
        f"月度时机闸门{phase_txt}：" + "；".join(verdict_parts) + "。"
        + (f"合计：四只一律不买，本月可买¥0，¥{QUOTA_TOTAL}全额滚存。" if total_buy == 0 else f"合计：今日可买¥{total_buy}，滚存¥{QUOTA_TOTAL - total_buy}。")
        + ((" QDII：" + " / ".join(us_prem_note)) if us_prem_note else "")
    )

    # 6. Target detail prices ('标的明细')
    hold_segs = []
    for p in POOL:
        q = quotes.get(p["code"])
        if q and q.get("px") is not None:
            chg_s = f" ({q['chg']:+.2f}%)" if q.get("chg") is not None else ""
            hold_segs.append(f"{p['name']} {p['code6']} {q['px']:.3f}{chg_s}")
    xm = quotes.get("hk01810")
    if xm and xm.get("px") is not None:
        chg_s = f" ({xm['chg']:+.2f}%)" if xm.get("chg") is not None else ""
        hold_segs.append(f"小米 01810 {xm['px']:.3f}{chg_s}")

    # 7. Knowledge point (preserve today's if already generated; otherwise generate next unseen concept!)
    today_existing = next((r for r in existing_records if str(r.get("日期", ""))[:10] == today_str), None)
    existing_kp = str((today_existing or {}).get("硬核知识点") or "").strip()
    if len(existing_kp) >= 30:
        kp_text = existing_kp
        m_kp = re.search(r"(?:研究生级)?概念[：:]\s*\**([^\n*>（(【]{2,40})", existing_kp)
        kp_name = m_kp.group(1).strip() if m_kp else "当日知识点"
    else:
        snap = {
            "top_name": detail_rows[0]["name"] if detail_rows else "港股通互联网",
            "top_score": detail_rows[0]["total"] if detail_rows else "—",
            "y10": y10,
            "real_rate": real_rate,
            "cape": cape,
            "vix": vix,
            "gold_usd": gold_usd,
            "gold_aisc_ratio": gold_ratio,
            "ndx_prem": (qdii_prems.get("513100") or {}).get("prem"),
            "spx_prem": (qdii_prems.get("513500") or {}).get("prem"),
            "hs300_erp": hs300_erp,
        }
        kp_text, kp_name = build_daily_knowledge(today_str, existing_records, snap)

    # 8. Backend extra JSON for frontend direct use & fallback
    def _us_sm(idx_obj, code6, nm):
        prem_v = (qdii_prems.get(code6) or {}).get("prem")
        pe_v = (eva_map.get(nm) or {}).get("pe_pct")
        if prem_v is not None and prem_v >= US_PREM_BAN:
            return {"state": "ban", "label": "溢价禁买", "prem": prem_v}
        reasons = []
        if prem_v is not None and prem_v >= US_PREM_WATCH:
            reasons.append(f"溢价{prem_v:+.2f}%")
        if idx_obj and idx_obj.get("dd") is not None and abs(idx_obj["dd"]) < US_HIGH_DD:
            reasons.append(f"距52周高{idx_obj['dd']:.1f}%")
        if idx_obj and idx_obj.get("maDev") is not None and idx_obj["maDev"] > US_HOT_MA:
            reasons.append(f"偏离200日线+{idx_obj['maDev']:.1f}%")
        if pe_v is not None and pe_v > US_PE_PCT:
            reasons.append(f"PE分位{pe_v:.1f}%")
        if reasons:
            return {"state": "watch", "label": "观察", "reasons": reasons, "prem": prem_v}
        return {"state": "ok", "label": "可买", "reasons": [], "prem": prem_v}

    extra_json = {
        "updatedAt": now_bjt.strftime("%Y-%m-%d %H:%M"),
        "valCaps": val_caps,
        "usNDX": us_ndx,
        "usINX": us_inx,
        "usState": {
            "纳指100": _us_sm(us_ndx, "513100", "纳指100"),
            "标普500": _us_sm(us_inx, "513500", "标普500"),
        },
        "usThresholds": {
            "highDD": US_HIGH_DD,
            "hotMA": US_HOT_MA,
            "pePct": US_PE_PCT,
            "premBan": US_PREM_BAN,
            "premWatch": US_PREM_WATCH,
        },
        "erp": {
            "pe": hs300_pe,
            "cn10y": cn10,
            "val": hs300_erp,
            "date": tr.get("cn_date") or today_str,
        },
        "a800": a800_info,
        "gold": {
            "usd": gold_usd,
            "aisc": GOLD_AISC_USD,
            "ratio": gold_ratio,
            "score": gold_sc,
            "usdcny": usdcny,
        },
        "qdiiNav": qdii_prems,
        "hs300Unlock": {
            "y10": y10,
            "price": hs300_px,
            "ma5w": round(hs300_ma5w, 2) if hs300_ma5w else None,
            "low52": round(hs300_lo52, 2) if hs300_lo52 else None,
            "c1": c1_unlock,
            "c2": c2_unlock,
            "c3": c3_unlock,
            "cnt": unlock_cnt,
        },
    }

    rec = dict(today_existing or {})
    rec.update(
        {
            "日期": today_str,
            "生成时间": now_bjt.strftime("%H:%M"),
            "评分明细": detail_str,
            "买入评分": rank_str,
            "估值分位": val_str,
            "今日建议": adv_str,
            "利率闸门": rate_gate_txt,
            "QDII溢价": " ｜ ".join(qdii_segs),
            "标的明细": " ｜ ".join(hold_segs),
            "美债10Y": y10,
            "美债30Y": y30,
            "实际利率": real_rate,
            "CAPE": cape,
            "VIX": vix,
            "VXN": vxn,
            "美元人民币": usdcny,
            "金油比": gold_oil,
            "金银比": gold_silver,
            "硬核知识点": kp_text,
            "后端补充JSON": json.dumps(extra_json, ensure_ascii=False, separators=(",", ":")),
            "K线": build_series_string(day_kl, date_fmt_compact=True),
            "周线": build_series_string(wk_kl, date_fmt_compact=True),
        }
    )
    if csi_hknet:
        rec["港股通PE"] = csi_hknet["pe"]
        rec["港股通PE分位"] = csi_hknet["pe_pct"]
        rec["港股通估值日期"] = csi_hknet["date"]
    if gold_ratio is not None:
        rec["金价AISC倍数"] = gold_ratio
    rec.update(low_fields)
    if rss_text:
        rec["宏观早报"] = rss_text
    if holdings_text:
        rec["买入记录"] = holdings_text

    return rec, kp_name


def run_pipeline(out_dir, holdings_path, bootstrap_file=None, strict=True):
    os.makedirs(out_dir, exist_ok=True)
    now_bjt = datetime.now(BJT)
    today_str = now_bjt.strftime("%Y-%m-%d")

    daily_path = os.path.join(out_dir, "daily.json")
    cot_path = os.path.join(out_dir, "cot.json")

    # Load existing historical store (either local daily.json or one-time bootstrap snapshot)
    existing_records = []
    if bootstrap_file and os.path.exists(bootstrap_file):
        with open(bootstrap_file, encoding="utf-8") as fh:
            raw = json.load(fh)
        raw_list = raw["data"]["results"] if isinstance(raw, dict) and "data" in raw else (raw.get("results", raw) if isinstance(raw, dict) else raw)
        existing_records = merge_historical_records(raw_list)
        # Clean legacy platform 88 briefings immediately on bootstrap
        prune_rss_briefings(existing_records, today_str, keep_days=14)
        # Repair historical scores so --strict is 100% clean
        repair_records(existing_records)
    elif os.path.exists(daily_path):
        with open(daily_path, encoding="utf-8") as fh:
            payload = json.load(fh)
        existing_records = payload.get("results", payload) if isinstance(payload, dict) else payload

    existing_cot = []
    if os.path.exists(cot_path):
        with open(cot_path, encoding="utf-8") as fh:
            cp = json.load(fh)
        existing_cot = cp.get("results", cp) if isinstance(cp, dict) else cp

    # Concurrently run 17 market sources + 18th RSS aggregator
    source_fns = {
        "1_tencent_quotes": ("tencent_quotes", src_tencent_quotes),
        "2_tencent_day_kline": ("tencent_day_kline", src_tencent_day_klines),
        "3_tencent_week_kline": ("tencent_week_kline", src_tencent_week_klines),
        "4_tencent_us_ndx": ("tencent_us_ndx", src_us_ndx),
        "5_tencent_us_inx": ("tencent_us_inx", src_us_inx),
        "6_eastmoney_nav": ("eastmoney_nav", src_eastmoney_nav),
        "7_danjuan_eva": ("danjuan_eva", src_danjuan_eva),
        "8_csi_000510": ("csi_000510", src_csi_000510),
        "9_csi_931637": ("csi_931637", src_csi_931637),
        "10_eastmoney_treasury": ("eastmoney_treasury", src_eastmoney_treasury),
        "11_us_treasury_tips": ("us_treasury_tips", src_us_tips),
        "12_cboe_yahoo_vix": ("cboe_yahoo_vix", src_vix),
        "13_cboe_yahoo_vxn": ("cboe_yahoo_vxn", src_vxn),
        "14_sina_macro": ("sina_macro", src_sina_macro),
        "15_shiller_cape": ("shiller_cape", src_shiller_cape),
        "16_cftc_gold_cot": ("cftc_gold_cot", src_cftc_gold_cot),
        "18_news_rss": ("news_rss", lambda: fetch_rss_briefing(today_str, max_items=6)),
    }

    results = {}
    health = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        fut_map = {ex.submit(fn): (label, key) for label, (key, fn) in source_fns.items()}
        for fut in concurrent.futures.as_completed(fut_map):
            label, key = fut_map[fut]
            try:
                val = fut.result()
                results[key] = val
                health[label] = {"ok": True}
            except Exception as exc:
                results[key] = None
                health[label] = {"ok": False, "err": str(exc)[:140]}

    # Source 17: derived macro/index/AISC/ERP/A800 synthesis (always ok if quotes/klines ok)
    health["17_derived_macro"] = {"ok": bool(results.get("tencent_quotes") and results.get("tencent_week_kline"))}

    rss_val = results.get("news_rss")
    rss_text, rss_meta = rss_val if isinstance(rss_val, tuple) else ("", {"ok": False, "count": 0})
    if not rss_meta.get("ok"):
        health["18_news_rss"] = {"ok": False, "err": "RSS feeds returned 0 items"}

    # Fallback COT to existing store if CFTC unreachable locally
    cot_rows = results.get("cftc_gold_cot") or existing_cot
    results["cftc_gold_cot"] = cot_rows

    holdings_text = load_holdings_txt(holdings_path)

    today_rec, kp_name = compute_scores_and_record(
        today_str, now_bjt, results, existing_records, holdings_text, rss_text
    )

    # Merge today's record at top, prune RSS briefings to rolling 14 days, strip old K/W series
    merged = [today_rec] + [r for r in existing_records if str(r.get("日期", ""))[:10] != today_str]
    merged.sort(key=lambda r: str(r.get("日期", ""))[:10], reverse=True)
    rss_kept = prune_rss_briefings(merged, today_str, keep_days=14)
    strip_old_series(merged)
    # Ensure holdings are reflected on latest record
    if holdings_text:
        merged[0]["买入记录"] = holdings_text

    # Strict self-check before persisting
    st = check_records(merged)
    if strict and (st["inconsistent"] or st["missing_computed"] or st["band_mismatch"]):
        raise RuntimeError(
            f"Score selfcheck FAILED: bad={len(st['inconsistent'])}, "
            f"miss={len(st['missing_computed'])}, band={len(st['band_mismatch'])}"
        )

    synced_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ok_sources = sum(1 for v in health.values() if v.get("ok"))
    total_sources = len(health)
    kp_count = sum(1 for r in merged if len(str(r.get("硬核知识点") or "").strip()) >= 8)

    merged[0]["数据源健康"] = f"{ok_sources}/{total_sources} 源正常（{now_bjt.strftime('%m-%d %H:%M')} BJT）"

    def save_json(path, obj):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))

    save_json(daily_path, {"syncedAt": synced_at, "results": merged})
    save_json(os.path.join(out_dir, "daily-30.json"), {"syncedAt": synced_at, "results": merged[:30]})
    if cot_rows:
        save_json(cot_path, {"syncedAt": synced_at, "results": cot_rows[:200]})

    meta = {
        "syncedAt": synced_at,
        "bjtTime": now_bjt.strftime("%Y-%m-%d %H:%M:%S"),
        "sourcesOk": ok_sources,
        "sourcesTotal": total_sources,
        "sourceHealth": health,
        "dailyCount": len(merged),
        "dailyLatest": today_str,
        "cotCount": len(cot_rows[:200]) if cot_rows else 0,
        "cotLatest": str((cot_rows[0] or {}).get("日期", ""))[:10] if cot_rows else "",
        "knowledgeCount": kp_count,
        "todayKnowledge": kp_name,
        "rssCount": rss_kept,
        "rssHeadlinesToday": rss_meta.get("count", 0),
        "holdingsLoaded": bool(holdings_text),
        "selfcheck": {
            "records": st["records"],
            "rows": st["rows"],
            "inconsistent": len(st["inconsistent"]),
            "missing": len(st["missing_computed"]),
            "bandMismatch": len(st["band_mismatch"]),
        },
    }
    save_json(os.path.join(out_dir, "meta.json"), meta)

    print(
        f"[etf_ops] 源健康 {ok_sources}/{total_sources} | 记录 {len(merged)} 条 (明细 {st['rows']} 行, 自检 PASS) | "
        f"知识点 {kp_count} 期 (今日: {kp_name}) | RSS早报 {rss_kept} 期 (今日 {rss_meta.get('count', 0)} 条) | "
        f"持仓 {'已加载' if holdings_text else '空'} | COT {meta['cotCount']} 周 (最新 {meta['cotLatest']})"
    )
    for k in sorted(health.keys()):
        if not health[k]["ok"]:
            print(f"  [warn] {k}: {health[k].get('err')}", file=sys.stderr)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Standalone 17-source ETF Monitor pipeline.")
    parser.add_argument("--out", default="data", help="Output directory (default: data)")
    parser.add_argument("--holdings", default="data/holdings.txt", help="Path to holdings.txt")
    parser.add_argument("--no-bootstrap", action="store_true", help="Run 100% standalone without external bootstrap")
    parser.add_argument("--bootstrap-file", default=None, help="One-time local historical JSON file to seed data/daily.json")
    args = parser.parse_args()

    boot = None if args.no_bootstrap else args.bootstrap_file
    return run_pipeline(args.out, args.holdings, bootstrap_file=boot, strict=True)


if __name__ == "__main__":
    sys.exit(main())
