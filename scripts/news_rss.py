#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aggregate public finance RSS feeds + Sina 7x24 macro wire with strict relevance/48h-freshness/dedup filtering."""

import concurrent.futures
import email.utils
import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml, application/json;q=0.9, */*;q=0.8",
}

RSS_FEEDS = [
    ("Google财经ETF", "https://news.google.com/rss/search?q=ETF+%E7%BE%8E%E8%82%A1+%E6%B8%AF%E8%82%A1+%E9%BB%84%E9%87%91+when:2d&hl=zh-CN&gl=CN&ceid=CN:zh-Hans", "zh"),
    ("FT中文网", "https://www.ftchinese.com/rss/feed", "zh"),
    ("Investing中文", "https://cn.investing.com/rss/news.rss", "zh"),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258", "en"),
    ("CNBC Finance", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664", "en"),
]

SINA_7X24_URL = "https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size=40&zhibo_id=152"
BJT = timezone(timedelta(hours=8))

CIRCLED = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]

# Hard blacklist: drop non-macro / lifestyle / entertainment / irrelevant single-stock rating chatter
BLACKLIST_RE = re.compile(
    r"餐饮|申遗|中餐|餐桌|茶饮|奶茶|咖啡|沪上阿姨|喜茶|霸王茶姬|蜜雪|"
    r"阿尔斯通|Alstom|娱乐|明星|八卦|综艺|电影|票房|演唱会|体育|足球|篮球|奥运|\bNBA\b|"
    r"旅游|酒店|景区|美食|穿搭|fashion|celebrity|sports|restaurant|"
    r"房产八卦|楼市八卦|婚恋|星座|汽车评测|试驾|新车上市|电动自行车|空袭|地震|车祸|"
    r"维持.{0,4}评级|重申.{0,4}评级|给予.{0,4}评级|目标价.{0,8}欧元|目标价.{0,8}瑞郎|"
    r"maintains?\s+(?:buy|hold|sell|neutral|outperform|underperform|overweight|underweight)|"
    r"reaffirms?\s+(?:buy|hold|sell|rating)|price\s+target\s+on\s+(?!nvidia|apple|microsoft|tesla|meta|amazon|alphabet|google|broadcom)",
    re.IGNORECASE,
)

# Strict whitelist: MUST hit at least one core macro / ETF / asset keyword (with word boundaries for English tokens)
WHITELIST_RE = re.compile(
    r"美联储|美债|国债|降息|加息|通胀|\bCPI\b|\bPCE\b|非农|利率|鲍威尔|\bFed\b|\bPowell\b|\bFOMC\b|\bTreasury\b|\byields?\b|"
    r"美股|纳指|纳斯达克|标普|道指|英伟达|AI算力|微软|苹果|\bNasdaq\b|S&P\s*500|\bNVDA\b|\bNvidia\b|\bMicrosoft\b|\bApple\b|"
    r"黄金|金价|\bCOMEX\b|伦敦金|现货金|白银|gold\s+prices?|bullion|\bAISC\b|\bCFTC\b|"
    r"美元|\bDXY\b|人民币|离岸人民币|汇率|USD/CNY|\bdollar\b|\bFX\b|"
    r"港股|恒生|恒科|中概|腾讯|阿里|美团|小米|\bAlibaba\b|\bTencent\b|Hang\s+Seng|China\s+tech|"
    r"A股|沪深|中证|科创|央行|财政|降准|\bLPR\b|证监会|汇金|红利|国常会|\bMLF\b|"
    r"\bETF\b|\bQDII\b|关税|\btariffs?\b|原油|油价|\bOPEC\b|地缘|制裁|crude\s+oil|\bBrent\b|\bWTI\b",
    re.IGNORECASE,
)

# Weighted relevance rules: (category_tag, regex_pattern, weight)
SCORE_RULES = [
    ("美债利率", r"美联储|\bFed\b|\bFOMC\b|\bPowell\b|鲍威尔|美债|国债|\bTreasury\b|\byields?\b|降息|加息|通胀|\bCPI\b|\bPCE\b|非农|实际利率|利率决议", 5),
    ("美股科技", r"纳指|纳斯达克|\bNasdaq\b|标普|S&P\s*500|英伟达|\bNvidia\b|\bNVDA\b|AI算力|微软|\bMicrosoft\b|苹果|\bApple\b|美股|道指|\bQDII\b", 4),
    ("黄金大宗", r"黄金|金价|\bCOMEX\b|伦敦金|现货金|bullion|\bAISC\b|\bCFTC\b|央行购金|白银|gold\s+prices?", 4),
    ("汇率美元", r"美元指数|\bDXY\b|美元|人民币|离岸人民币|USD/CNY|汇率|\bdollar\b|\bFX\b", 3),
    ("港股中概", r"港股|恒生|恒科|中概|腾讯|阿里|美团|小米|Hang\s+Seng|China\s+tech|\bAlibaba\b|\bTencent\b", 3),
    ("A股政策", r"A股|沪深|中证|科创|央行|降准|\bLPR\b|财政|证监会|汇金|红利|国常会|\bMLF\b", 3),
    ("原油地缘", r"原油|油价|\bBrent\b|\bWTI\b|\bOPEC\b|关税|\btariffs?\b|地缘|制裁", 2),
    ("ETF资金", r"\bETF\b|资金流|净流入|溢价|折价|指数基金", 2),
]

BULLISH_RE = re.compile(r"降息|降准|宽松|利好|刺激|增持|净流入|反弹|大涨|创新高|新高|突破|超预期增长|缓和|cut\s+rates?|dovish|rally|surge|inflow|stimulus", re.IGNORECASE)
BEARISH_RE = re.compile(r"加息|鹰派|关税|制裁|大跌|暴跌|重挫|下行|承压|通胀反弹|通胀升温|收紧|冲突升级|避险情绪|hike|hawkish|tariff|sell-?off|plunge|drop|slump|inflation\s+heats", re.IGNORECASE)


def _clean_text(s):
    s = html.unescape(str(s or ""))
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _normalize_title(title):
    t = re.sub(r"\s+[-–—]\s+[^-–—]{2,24}$", "", title).strip()
    t = re.sub(r"\s*(?:港美股资讯|财经资讯|证券时报网|格隆汇)\s*$", "", t).strip()
    t = re.sub(r"[｜|]", "·", t)
    return t


def _fingerprint(title):
    return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fa5]+", "", title.lower())[:24]


def _parse_pub_dt(pub_str):
    if not pub_str:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _score_and_tag(title, desc):
    text = f"{title} {desc}"
    if BLACKLIST_RE.search(text):
        return None, 0
    if not WHITELIST_RE.search(text):
        return None, 0
    best_tag = None
    best_w = 0
    total_score = 0
    for tag, pattern, w in SCORE_RULES:
        t_hit = bool(re.search(pattern, title, re.IGNORECASE))
        d_hit = bool(re.search(pattern, desc, re.IGNORECASE))
        if t_hit or d_hit:
            pts = w * (2 if t_hit else 1)
            total_score += pts
            if pts > best_w:
                best_w = pts
                best_tag = tag
    if not best_tag or total_score <= 0:
        return None, 0
    return best_tag, total_score


def _detect_direction(tag, text):
    bull = bool(BULLISH_RE.search(text))
    bear = bool(BEARISH_RE.search(text))
    if bull and not bear:
        return "偏利多"
    if bear and not bull:
        return "偏承压"
    return "中性观察"


def _build_impact(tag, title, desc):
    text = f"{title} {desc}"
    direction = _detect_direction(tag, text)
    if tag == "美债利率":
        if re.search(r"降息|dovish|cut\s+rates?", text, re.IGNORECASE):
            return f"（{direction}）直接影响美债10Y闸门，宽松预期利好70%纳指(021000)估值与30%黄金(518850)实际利率定价。"
        if re.search(r"加息|鹰派|通胀|\bCPI\b|\bPCE\b|hike|hawkish", text, re.IGNORECASE):
            return f"（{direction}）通胀/紧缩信号易推升美债10Y，短线压制成长股估值，关注纳指定投节奏与黄金抗通胀属性。"
        return f"（{direction}）牵动美债10Y利率闸门与美元走势，同步作用于纳指(021000)折现率与港股中概流动性。"
    if tag == "美股科技":
        if re.search(r"英伟达|\bNvidia\b|\bNVDA\b|AI算力|微软|\bMicrosoft\b|苹果|\bApple\b", text, re.IGNORECASE):
            return f"（{direction}）核心权重股催化直接映射70%纳指100(021000)；执行端坚守场外零溢价，警惕513100高溢价。"
        return f"（{direction}）跟踪^NDX距52周高点回撤与MA200偏离，决定021000常规周二/四定投或暴跌加枪档位。"
    if tag == "黄金大宗":
        if re.search(r"央行|\bAISC\b|\bCFTC\b|成本", text, re.IGNORECASE):
            return f"（{direction}）对照30%黄金(518850)的AISC成本锚与CFTC拥挤度，回调靠近-40%档位分批补缺口。"
        return f"（{direction}）影响COMEX金价与人民币计价518850节奏，留意场内折溢价及年内高点回撤幅度。"
    if tag == "汇率美元":
        return f"（{direction}）美元/人民币变动同时作用于021000与518850的100%美元汇率敞口，避免汇率顺周期追高。"
    if tag == "港股中概":
        return f"（{direction}）对应159792(港股通互联网)等存量资产估值波动，反弹留意择机置换为30%黄金(518850)主线。"
    if tag == "A股政策":
        return f"（{direction}）关注沪深300/中证政策落地对A股风险偏好的提振，双核主线之外保持纪律不频繁切换。"
    if tag == "原油地缘":
        return f"（{direction}）油价与地缘扰动传导至再通胀预期与避险需求，重点观察518850黄金对冲效应与美债波动。"
    return f"（{direction}）关注ETF资金面与场内折溢价变化，严守021000场外零溢价与518850限价分批原则。"


def _recent_fingerprints(existing_records, date_str, lookback_days=5):
    fps = set()
    if not existing_records:
        return fps
    try:
        cutoff = (datetime.strptime(date_str[:10], "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    except Exception:
        cutoff = ""
    for rec in existing_records:
        d = str(rec.get("日期", ""))[:10]
        if d == date_str[:10]:
            continue
        if cutoff and d and d < cutoff:
            continue
        txt = str(rec.get("宏观早报") or "")
        if not txt:
            continue
        for line in txt.splitlines():
            m = re.match(r"^(?:[①②③④⑤⑥⑦⑧⑨⑩]|\d+\.)\s*[^｜|]{1,12}[｜|]\s*(.+)$", line.strip())
            if m:
                fp = _fingerprint(m.group(1))
                if fp:
                    fps.add(fp)
    return fps


def _fetch_one(feed):
    name, url, lang = feed
    items = []
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        for node in root.findall(".//item")[:20]:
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
                    "pub_dt": _parse_pub_dt(pub),
                }
            )
        return name, True, items, ""
    except Exception as exc:
        return name, False, [], str(exc)


def _fetch_sina_7x24():
    name = "新浪7x24财经"
    items = []
    try:
        req = urllib.request.Request(SINA_7X24_URL, headers=UA)
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        j = json.loads(raw)
        lst = (((j.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
        for row in lst:
            rt = _clean_text(row.get("rich_text") or "")
            if len(rt) < 12:
                continue
            # Split into title (first sentence / bracketed header) + desc
            m = re.match(r"^(?:【([^】]{6,60})】\s*)?(.+)$", rt)
            if m and m.group(1):
                title = m.group(1).strip()
                desc = m.group(2).strip()
            else:
                parts = re.split(r"[。；]", rt, maxsplit=1)
                title = parts[0].strip()
                desc = parts[1].strip() if len(parts) > 1 else ""
            title = _normalize_title(title)
            if len(title) < 8 or len(title) > 72:
                if len(title) > 72:
                    desc = title[68:] + ("。" + desc if desc else "")
                    title = title[:68] + "…"
                else:
                    continue
            if len(desc) > 140:
                desc = desc[:137] + "…"
            pub_str = str(row.get("create_time") or "").strip()
            pub_dt = None
            if pub_str:
                try:
                    pub_dt = datetime.strptime(pub_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJT).astimezone(timezone.utc)
                except Exception:
                    pub_dt = None
            items.append(
                {
                    "source": name,
                    "lang": "zh",
                    "title": title,
                    "desc": desc,
                    "pub": pub_str,
                    "pub_dt": pub_dt,
                }
            )
        return name, True, items, ""
    except Exception as exc:
        return name, False, [], str(exc)


def fetch_rss_briefing(date_str, max_items=6, existing_records=None):
    """Fetch public RSS feeds + Sina 7x24 macro wire with strict relevance/48h-freshness/dedup filtering."""
    feed_status = {}
    all_items = []
    total_feeds = len(RSS_FEEDS) + 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=total_feeds) as ex:
        futs = [ex.submit(_fetch_one, fd) for fd in RSS_FEEDS]
        futs.append(ex.submit(_fetch_sina_7x24))
        for fut in concurrent.futures.as_completed(futs):
            name, ok, items, err = fut.result()
            feed_status[name] = {"ok": ok, "count": len(items), "err": err}
            all_items.extend(items)

    ok_feeds = sum(1 for v in feed_status.values() if v["ok"])
    if not all_items:
        return "", {"ok": False, "ok_feeds": 0, "total_feeds": total_feeds, "count": 0, "feeds": feed_status}

    now_utc = datetime.now(timezone.utc)
    fresh_cutoff = now_utc - timedelta(hours=48)
    history_fps = _recent_fingerprints(existing_records, date_str, lookback_days=5)

    scored = []
    for it in all_items:
        pub_dt = it.get("pub_dt")
        if pub_dt is not None and pub_dt < fresh_cutoff:
            continue
        tag, score = _score_and_tag(it["title"], it["desc"])
        if not tag:
            continue
        final_score = score + (2 if it["lang"] == "zh" else 0)
        scored.append({**it, "tag": tag, "score": final_score})

    scored.sort(
        key=lambda x: (
            x["score"],
            x["pub_dt"].timestamp() if x.get("pub_dt") else 0.0,
        ),
        reverse=True,
    )

    seen_fp = set(history_fps)
    picked = []
    en_count = 0
    tag_count = {}
    src_count = {}
    for it in scored:
        fp = _fingerprint(it["title"])
        if not fp or fp in seen_fp:
            continue
        if any(fp[:12] in old or old[:12] in fp for old in seen_fp if len(fp) >= 12 and len(old) >= 12):
            continue
        if it["lang"] != "zh" and en_count >= 2:
            continue
        if tag_count.get(it["tag"], 0) >= 2 and len(scored) > max_items:
            continue
        if src_count.get(it["source"], 0) >= 3 and len(scored) > max_items:
            continue
        seen_fp.add(fp)
        impact = _build_impact(it["tag"], it["title"], it["desc"])
        picked.append({**it, "impact": impact})
        tag_count[it["tag"]] = tag_count.get(it["tag"], 0) + 1
        src_count[it["source"]] = src_count.get(it["source"], 0) + 1
        if it["lang"] != "zh":
            en_count += 1
        if len(picked) >= max_items:
            break

    if not picked:
        return "", {"ok": ok_feeds > 0, "ok_feeds": ok_feeds, "total_feeds": total_feeds, "count": 0, "feeds": feed_status}

    lines = [
        f"# 全球财经早报 · {date_str}（公开财经 RSS 聚合）",
        f"> 已聚合 {ok_feeds}/{total_feeds} 路免费公开财经源（新浪7x24 / Google 财经 / FT中文网 / Investing中文 / CNBC），严格白名单筛除无关杂讯、仅保留 48h 内高相关宏观/ETF 新闻并自动跨天去重。",
        "",
    ]
    for i, it in enumerate(picked):
        num = CIRCLED[i] if i < len(CIRCLED) else f"{i+1}."
        lines.append(f"{num} {it['tag']}｜{it['title']}")
        pub_tag = ""
        if it.get("pub_dt"):
            bjt_dt = it["pub_dt"] + timedelta(hours=8)
            pub_tag = f" · {bjt_dt.strftime('%m-%d %H:%M')}"
        if it["desc"]:
            lines.append(f"{it['desc']}（来源：{it['source']}{pub_tag}）")
        else:
            lines.append(f"（来源：{it['source']}{pub_tag}）")
        lines.append(f"｜解读：{it['impact']}")
        lines.append("")

    text = "\n".join(lines).strip()
    meta = {
        "ok": ok_feeds > 0 and len(picked) > 0,
        "ok_feeds": ok_feeds,
        "total_feeds": total_feeds,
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
    today = datetime.now(BJT).strftime("%Y-%m-%d")
    txt, meta = fetch_rss_briefing(today)
    print("META:", meta)
    print(txt)
