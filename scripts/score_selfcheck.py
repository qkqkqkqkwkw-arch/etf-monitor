#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strict self-consistency check and repair for ETF daily score records."""

import argparse
import json
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from config import MISSING_WORD, TOL, band_of, calc_total, fnum

RANK_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9]+)\s+([\d.]+|—|-)\s+(极端机会|良好买点|合理区间|过渡区|风险区间|中性偏高|数据缺失)([^\｜|]*)"
)


def parse_detail(detail_str):
    out = []
    if not detail_str:
        return out
    for seg in re.split(r"[；;]", str(detail_str)):
        parts = [x.strip() for x in seg.split("|")]
        if len(parts) >= 5 and parts[0]:
            while len(parts) < 8:
                parts.append("")
            out.append(
                {
                    "name": parts[0],
                    "eva": parts[1],
                    "pos": parts[2],
                    "emo": parts[3],
                    "total": parts[4],
                    "band": parts[5],
                    "low": parts[6],
                    "pe": parts[7],
                }
            )
    return out


def fmt_detail(rows):
    return " ； ".join(
        "|".join([r["name"], r["eva"], r["pos"], r["emo"], r["total"], r["band"], r["low"], r["pe"]])
        for r in rows
    )


def fmt_score_num(v):
    if v is None:
        return "—"
    return f"{v:.1f}"


def rebuild_rank_from_details(details, old_rank_str=""):
    suffix_map = {}
    for m in RANK_RE.finditer(str(old_rank_str or "")):
        nm, suf = m.group(1), (m.group(4) or "").strip()
        if suf:
            suffix_map[nm] = suf

    items = []
    for d in details:
        nm = d["name"]
        t_num = fnum(d["total"])
        t_str = "—" if t_num is None else f"{t_num:.1f}"
        bd = d["band"] or (MISSING_WORD if t_num is None else band_of(t_num))
        suf = suffix_map.get(nm, "")
        label = f"{nm} {t_str} {bd}" + (suf if suf else "")
        items.append((t_num is not None, t_num if t_num is not None else -1.0, label))

    items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return " ｜ ".join(x[2] for x in items)


def repair_records(records):
    """Repair every record in-place so total, missing-component, and band are 100% consistent."""
    repaired_rows = 0
    for rec in records:
        details = parse_detail(rec.get("评分明细"))
        if not details:
            continue
        changed = False
        for d in details:
            calc, _ = calc_total(d["name"], d["eva"], d["pos"], d["emo"])
            rec_t = fnum(d["total"])
            if calc is None:
                if rec_t is not None or d["total"] != "—" or d["band"] != MISSING_WORD:
                    d["total"] = "—"
                    d["band"] = MISSING_WORD
                    changed = True
                    repaired_rows += 1
            else:
                expected_band = band_of(calc)
                if rec_t is None or abs(rec_t - calc) > TOL or d["band"] != expected_band:
                    d["total"] = fmt_score_num(calc)
                    d["band"] = expected_band
                    changed = True
                    repaired_rows += 1
        if changed:
            rec["评分明细"] = fmt_detail(details)
            rec["买入评分"] = rebuild_rank_from_details(details, rec.get("买入评分", ""))
    return repaired_rows


def check_records(records):
    """Audit all records and return structured statistics."""
    total_rows = 0
    inconsistent = []
    missing_computed = []
    band_mismatch = []

    for rec in records:
        date = str(rec.get("日期", ""))[:10]
        details = parse_detail(rec.get("评分明细"))
        for d in details:
            total_rows += 1
            calc, why = calc_total(d["name"], d["eva"], d["pos"], d["emo"])
            rec_t = fnum(d["total"])
            if calc is None:
                if rec_t is not None:
                    missing_computed.append((date, d["name"], d["total"], why))
                elif d["band"] != MISSING_WORD:
                    band_mismatch.append((date, d["name"], d["band"], MISSING_WORD))
            else:
                if rec_t is None or abs(rec_t - calc) > TOL:
                    inconsistent.append((date, d["name"], d["total"], f"{calc:.1f}"))
                expected = band_of(calc)
                if d["band"] != expected:
                    band_mismatch.append((date, d["name"], d["band"], expected))

    return {
        "records": len(records),
        "rows": total_rows,
        "inconsistent": inconsistent,
        "missing_computed": missing_computed,
        "band_mismatch": band_mismatch,
    }


def load_json_records(path):
    with open(path, encoding="utf-8") as fh:
        payload = json.load(fh)
    if isinstance(payload, list):
        return payload, payload, "list"
    if isinstance(payload, dict) and "results" in payload:
        return payload, payload["results"], "results"
    if isinstance(payload, dict) and "data" in payload and "results" in payload["data"]:
        return payload, payload["data"]["results"], "data.results"
    raise ValueError(f"Unrecognized JSON structure in {path}")


def main():
    parser = argparse.ArgumentParser(description="Strict self-check for ETF scores.")
    parser.add_argument("action", nargs="?", default="check", choices=["check", "fix"], help="check (default) or fix")
    parser.add_argument("--file", default="data/daily.json", help="Path to daily.json")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on any inconsistency")
    parser.add_argument("--fix", dest="fix_flag", action="store_true", help="Repair inconsistencies in-place before checking")
    args = parser.parse_args()

    payload, records, _ = load_json_records(args.file)
    if args.action == "fix" or args.fix_flag:
        n_fix = repair_records(records)
        with open(args.file, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
        print(f"Repaired {n_fix} detail row(s) in {args.file}")

    st = check_records(records)
    n_bad = len(st["inconsistent"])
    n_miss = len(st["missing_computed"])
    n_band = len(st["band_mismatch"])
    ok = (n_bad == 0 and n_miss == 0 and n_band == 0)

    status = "PASS" if ok else "FAIL"
    print(
        f"记录 {st['records']} 条 · 明细 {st['rows']} 行 · "
        f"不自洽 {n_bad} · 缺分量 {n_miss} · 档位不符 {n_band} · {status}"
    )

    if not ok:
        for item in st["inconsistent"][:10]:
            print(f"  [不自洽] {item}", file=sys.stderr)
        for item in st["missing_computed"][:10]:
            print(f"  [缺分量] {item}", file=sys.stderr)
        for item in st["band_mismatch"][:10]:
            print(f"  [档位不符] {item}", file=sys.stderr)
        if args.strict:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
