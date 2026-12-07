#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Single source of truth for ETF Monitor weights, bands, pools, and thresholds."""

from decimal import Decimal, ROUND_HALF_UP

# 10-ETF pool + watchlist
POOL = [
    {"name": "中概互联", "code": "sh513050", "code6": "513050", "dj": "CSIH30533", "csi": None, "group": "港股中概", "value_trap_cap": 80.0},
    {"name": "恒生科技", "code": "sh513260", "code6": "513260", "dj": "HKHSTECH", "csi": None, "group": "港股中概", "value_trap_cap": 80.0},
    {"name": "纳指100", "code": "sh513100", "code6": "513100", "dj": "NDX", "csi": None, "group": "美股", "value_trap_cap": None},
    {"name": "港股通互联网", "code": "sz159792", "code6": "159792", "dj": None, "csi": "931637", "group": "港股中概", "value_trap_cap": 80.0},
    {"name": "标普500", "code": "sh513500", "code6": "513500", "dj": "SP500", "csi": None, "group": "美股", "value_trap_cap": None},
    {"name": "沪深300", "code": "sh510300", "code6": "510300", "dj": "SH000300", "csi": None, "group": "A股宽基", "value_trap_cap": None},
    {"name": "中证A500", "code": "sh512050", "code6": "512050", "dj": None, "csi": "000510", "group": "A股宽基", "value_trap_cap": None},
    {"name": "科创50", "code": "sh588000", "code6": "588000", "dj": "SH000688", "csi": None, "group": "科创50", "value_trap_cap": None},
    {"name": "红利", "code": "sh515180", "code6": "515180", "dj": "SH000015", "csi": None, "group": "红利", "value_trap_cap": None},
    {"name": "黄金", "code": "sh518850", "code6": "518850", "dj": None, "csi": None, "group": "黄金", "value_trap_cap": None},
]

POOL_BY_NAME = {x["name"]: x for x in POOL}
POOL_BY_CODE6 = {x["code6"]: x for x in POOL}

# Group weights: (估值, 位置, 情绪)
WEIGHTS = {
    "沪深300": (55, 30, 15),
    "中证A500": (55, 30, 15),
    "恒生科技": (55, 30, 15),
    "中概互联": (55, 30, 15),
    "港股通互联网": (55, 30, 15),
    "红利": (65, 35, 0),
    "科创50": (45, 35, 20),
    "纳指100": (50, 15, 35),
    "纳指": (50, 15, 35),
    "标普500": (50, 15, 35),
    "黄金": (40, 30, 30),
}

# Band thresholds: ≥85 极端机会 | 78-85 良好买点 | 55-78 合理区间 | 45-55 过渡区 | <45 风险区间
BANDS = [
    (85.0, "极端机会"),
    (78.0, "良好买点"),
    (55.0, "合理区间"),
    (45.0, "过渡区"),
    (-1e9, "风险区间"),
]
MISSING_WORD = "数据缺失"
TOL = 0.5
NA_TOKENS = {"", "-", "—", "－", "N/A", "n/a", "None", "null"}

# Gate & state-machine thresholds (synchronized across backend, index.html, summary.html)
RATE_FULL = 5.0
RATE_STOP = 5.5
PE_GATE_MAX = 70.0
PREM_BAN = 5.0
PREM_WATCH = 2.0

# US index state machine thresholds (10% / 15% / 80% / 5% / 2%)
US_HIGH_DD = 10.0
US_HOT_MA = 15.0
US_PE_PCT = 80.0
US_PREM_BAN = 5.0
US_PREM_WATCH = 2.0

# Gold AISC cost anchor (World Gold Council 2026Q1, USD/oz)
GOLD_AISC_USD = 1785.0
GOLD_AISC_SRC = "世界黄金协会 2026Q1"

# Monthly execution quota (4 execution ETFs × ¥1,000 = ¥4,000)
QUOTA_LIST = [
    {"code6": "513260", "name": "恒生科技", "q": 1000, "need_rate": True, "need_prem": True, "need_unlock": False},
    {"code6": "510300", "name": "沪深300", "q": 1000, "need_rate": False, "need_prem": False, "need_unlock": True},
    {"code6": "513050", "name": "中概互联", "q": 1000, "need_rate": True, "need_prem": True, "need_unlock": False},
    {"code6": "159792", "name": "港股通互联网", "q": 1000, "need_rate": True, "need_prem": True, "need_unlock": False},
]
QUOTA_TOTAL = 4000
QUOTA_MIN = 1000

# QDII / cross-border ETFs for NAV premium monitoring (queried one-by-one on Eastmoney)
QDII_NAV_LIST = [
    ("513100", "sh513100", "纳指100"),
    ("513500", "sh513500", "标普500"),
    ("159792", "sz159792", "港股通互联网"),
    ("513050", "sh513050", "中概互联"),
    ("513260", "sh513260", "恒生科技"),
]

# A800 reference channel (CSI 800, 7.5y range)
A800_STATIC = {"hi": 5677.2, "hiDate": "2026-06-30", "lo": 3199.9, "loDate": "2018-12-28"}


def r1(x):
    return float(Decimal(str(x)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def fnum(v):
    if v is None:
        return None
    s = str(v).strip()
    if s in NA_TOKENS:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def band_of(score):
    for line, word in BANDS:
        if score >= line:
            return word
    return "风险区间"


def calc_total(name, eva, pos, emo):
    """Return (weighted_total_or_None, reason). Any missing component with weight > 0 yields None."""
    w = WEIGHTS.get(name)
    if w is None:
        return None, f"未知标的:{name}"
    vals = [fnum(eva), fnum(pos), fnum(emo)]
    miss = [i for i in range(3) if vals[i] is None and w[i] > 0]
    if miss:
        labels = ["估值", "位置", "情绪"]
        return None, "缺" + "/".join(labels[i] for i in miss)
    total = sum((vals[i] or 0.0) * w[i] for i in range(3)) / 100.0
    return r1(total), ""


def gold_aisc_score(gold_usd, aisc=GOLD_AISC_USD):
    """Score gold by price / AISC ratio (0-100)."""
    if gold_usd is None or gold_usd <= 0 or aisc <= 0:
        return None, None
    ratio = gold_usd / aisc
    if ratio <= 1.10:
        sc = 100.0
    elif ratio <= 1.50:
        sc = 90.0 - (ratio - 1.10) / 0.40 * 35.0
    elif ratio <= 2.20:
        sc = 55.0 - (ratio - 1.50) / 0.70 * 40.0
    else:
        sc = max(0.0, 15.0 - (ratio - 2.20) * 10.0)
    return r1(sc), round(ratio, 3)
