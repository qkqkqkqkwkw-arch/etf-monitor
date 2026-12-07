#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aggregate 5 free public finance RSS feeds into ETF Monitor kbCards-compatible daily briefing."""

import concurrent.futures
import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

RSS_FEEDS = [
    ("Google财经专项", "https://news.google.com/rss/search?q=ETF+%E7%BE%8E%E8%82%A1+%E6%B8%AF%E8%82%A1+A%E8%82%A1+%E9%BB%84%E9%87%91&hl=zh-CN&gl=CN&ceid=CN:zh-Hans", "zh"),
    ("Google财经综合", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=zh-CN&gl=CN&ceid=CN:zh-Hans", "zh"),
    ("FT中文网", "https://www.ftchinese.com/rss/feed", "zh"),
    ("Investing中文", "https://cn.investing.com/rss/news.rss", "zh"),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258", "en"),
]

CIRCLED = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]

CATEGORY_RULES = [
    ("美债利率", r"美联储|Fed|利率|国债|美债|通胀|CPI|非农|Powell|Treasury|yield|rate", "直接牵动美债10Y利率闸门与港股/中概估值折现率"),
    ("美股科技", r"纳指|纳斯达克|标普|美股|英伟达|苹果|微软|AI|芯片|Nasdaq|S&P|Wall Street|tech|stocks", "关注纳指100/标普500趋势及场内QDII溢价变化"),
    ("港股中概", r"港股|恒生|恒科|中概|腾讯|阿里|美团|小米|香港|China tech|Alibaba|Tencent", "对应恒生科技/中概互联/港股通互联网估值修复节奏"),
    ("A股政策", r"A股|沪深|中证|科创|央行|降准|降息|财政|证监会|汇金|红利|国常会", "关注沪深300/中证A500解锁条件与股债利差变化"),
    ("黄金大宗", r"黄金|金价|原油|油价|大宗|白银|铜|Gold|Oil|COMEX|OPEC", "对照黄金AISC成本锚与CFTC持仓拥挤度"),
    ("全球宏观", r".*", "纳入宏观环境背景观察，执行仍以六道闸门为准"),
]


def _clean_text(s):
    s = html.unescape(str(s or ""))
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _normalize_title(title):
    # Strip trailing " - Source" appended by Google News
    t = re.sub(r"\s+[-–—]\s+[^-–—]{2,24}$", "", title).strip()
    t = re.sub(r"[｜|]", "·", t)
    return t


def _fingerprint(title):
    return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fa5]+", "", title.lower())[:24]


def _classify(title, desc):
    text = f"{title} {desc}"
    for tag, pattern, impact in CATEGORY_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return tag, impact
    return "全球宏观", CATEGORY_RULES[-1][2]


def _fetch_one(feed):
    name, url, lang = feed
    items = []
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        for node in root.findall(".//item")[:15]:
            title = _normalize_title(_clean_text(node.findtext("title")))
            if len(title) < 8:
                continue
            desc = _clean_text(node.findtext("description"))
            pub = _clean_text(node.findtext("pubDate"))
            if desc and _fingerprint(desc).startswith(_fingerprint(title)[:12]):
                desc = ""
            if len(desc) > 140:
                desc = desc[:137] + "…"
            items.append(
                {
                    "source": name,
                    "lang": lang,
                    "title": title,
                    "desc": desc,
                    "pub": pub,
                }
            )
        return name, True, items, ""
    except Exception as exc:
        return name, False, [], str(exc)


def fetch_rss_briefing(date_str, max_items=6):
    """Fetch 5 public RSS feeds concurrently and format into kbCards-ready Markdown."""
    feed_status = {}
    all_items = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(_fetch_one, fd) for fd in RSS_FEEDS]
        for fut in concurrent.futures.as_completed(futs):
            name, ok, items, err = fut.result()
            feed_status[name] = {"ok": ok, "count": len(items), "err": err}
            all_items.extend(items)

    ok_feeds = sum(1 for v in feed_status.values() if v["ok"])
    if not all_items:
        return "", {"ok": False, "ok_feeds": 0, "total_feeds": len(RSS_FEEDS), "count": 0, "feeds": feed_status}

    # Prefer Chinese feeds first, cap CNBC English items to at most 1-2 if Chinese feeds suffice
    zh_items = [x for x in all_items if x["lang"] == "zh"]
    en_items = [x for x in all_items if x["lang"] != "zh"]

    # Round-robin across Chinese sources for diversity
    by_src = {}
    for x in zh_items:
        by_src.setdefault(x["source"], []).append(x)
    ordered = []
    src_keys = list(by_src.keys())
    idx = 0
    while len(ordered) < max_items * 3 and src_keys:
        progressed = False
        for k in src_keys:
            if idx < len(by_src[k]):
                ordered.append(by_src[k][idx])
                progressed = True
        if not progressed:
            break
        idx += 1
    ordered.extend(en_items[:4])

    seen_fp = set()
    picked = []
    for it in ordered:
        fp = _fingerprint(it["title"])
        if not fp or fp in seen_fp:
            continue
        # Fuzzy duplicate check (substring overlap)
        if any(fp[:12] in old or old[:12] in fp for old in seen_fp if len(fp) >= 12 and len(old) >= 12):
            continue
        seen_fp.add(fp)
        tag, impact = _classify(it["title"], it["desc"])
        picked.append({**it, "tag": tag, "impact": impact})
        if len(picked) >= max_items:
            break

    lines = [
        f"# 全球财经早报 · {date_str}（公开财经 RSS 聚合）",
        f"> 已聚合 {ok_feeds}/{len(RSS_FEEDS)} 路免费公开财经源（Google 财经 / FT中文网 / Investing中文 / CNBC Markets），自动去重分类，滚动保留近 14 天。",
        "",
    ]
    for i, it in enumerate(picked):
        num = CIRCLED[i] if i < len(CIRCLED) else f"{i+1}."
        # Must strictly match index.html kbCards regex:
        # /^((?:[0-9]|[\u2460-\u2473]...))\s*([\u4e00-\u9fa5A-Za-z]{1,10})[｜|]\s*(.+)$/
        lines.append(f"{num} {it['tag']}｜{it['title']}")
        body_parts = []
        if it["desc"]:
            body_parts.append(it["desc"])
        body_parts.append(f"来源：{it['source']}" + (f" · {it['pub'][:22]}" if it["pub"] else ""))
        lines.append("（" + " ｜ ".join(body_parts) + "）" if not it["desc"] else f"{it['desc']}（来源：{it['source']}）")
        lines.append(f"｜解读：{it['impact']}")
        lines.append("")

    text = "\n".join(lines).strip()
    meta = {
        "ok": ok_feeds > 0 and len(picked) > 0,
        "ok_feeds": ok_feeds,
        "total_feeds": len(RSS_FEEDS),
        "count": len(picked),
        "feeds": feed_status,
    }
    return text, meta


def prune_rss_briefings(records, today_str, keep_days=14):
    """Remove legacy WorkBuddy briefings and retain rolling 14 days of RSS briefings."""
    try:
        cutoff = (datetime.strptime(today_str, "%Y-%m-%d") - timedelta(days=keep_days - 1)).strftime("%Y-%m-%d")
    except Exception:
        cutoff = today_str
    kept = 0
    for rec in records:
        d = str(rec.get("日期", ""))[:10]
        txt = str(rec.get("宏观早报") or "").strip()
        if not txt:
            continue
        is_rss = ("公开财经 RSS 聚合" in txt) or ("RSS" in txt and "来源：" in txt)
        if not is_rss or d < cutoff:
            rec.pop("宏观早报", None)
        else:
            kept += 1
    return kept


if __name__ == "__main__":
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    txt, meta = fetch_rss_briefing(today)
    print("META:", meta)
    print(txt)
