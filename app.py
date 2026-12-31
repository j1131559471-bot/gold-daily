#!/usr/bin/env python3
"""每日黄金资讯 — zero-dependency Python app for cloady.

Data: goldauprice.com public quote endpoints (real-time quotes + daily
kline), with Yahoo Finance / Sina fallbacks. Brand / bank-bar / recycle
prices are linked estimates calibrated on 2026-12-22 list prices, and are
labelled as such. AI daily analysis via an OpenAI-compatible endpoint
(default: King's cloady AI gateway, DeepSeek). No push logic here:
the Altare briefing app fetches /api/gold and sends the daily Bark push.

Env: PORT (default 3000), AI_BASE_URL, AI_KEY, AI_MODEL, DATA_DIR.
Only the Python standard library is used.
"""

from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TZ = timezone(timedelta(hours=8))  # Asia/Shanghai
OZ = 31.1034768
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
PORT = int(os.environ.get("PORT", "3000"))
AI_BASE_URL = os.environ.get(
    "AI_BASE_URL", "https://ai-gateway-lm607gfa-brave-otter-8.cloady.io/v1").rstrip("/")
AI_MODEL = os.environ.get("AI_MODEL", "DeepSeek-V4.1-Flash")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}

# Calibration coefficients for linked estimates (brand / bank / recycle),
# as published by the data source; refreshed from its homepage when possible.
DEFAULT_CAL = {"au": 786.02, "pt": 330.9, "pd": 197.06, "ag": 10.05, "date": "2026-12-22"}
BRAND_NAMES = {
    "zhoudafu": "周大福", "laofengxiang": "老凤祥", "caibai": "菜百首饰",
    "zhouliufu": "周六福", "laomiao": "老庙黄金", "zhongguo": "中国黄金",
    "chaohongji": "潮宏基", "jinzhizun": "金至尊", "xieruilin": "谢瑞麟",
    "liufu": "六福珠宝", "zhoushengsheng": "周生生",
}
BANK_NAMES = {
    "icbc": "工商银行如意金条", "ccb": "建设银行龙鼎金条",
    "abc": "农业银行传世之宝金条", "boc": "中国银行金条",
    "spdb": "浦发银行投资金条", "pingan": "平安银行和谐金条",
}
RECYCLE_NAMES = {
    "gold": "足金 999/9999 回收", "24k": "24K 金回收", "18k": "18K 金回收",
    "14k": "14K 金回收", "silver": "足银回收", "silver-925": "925 银回收",
}
DEFAULT_BRANDS = [
    ["zhoudafu", 1111, None, 980], ["laofengxiang", 1109, 550, 974],
    ["caibai", 1098, 520, 985], ["zhouliufu", 1106, 536, 980],
    ["laomiao", 1110, 516, 935], ["zhongguo", 1106, 520, 802],
    ["chaohongji", 1111, 516, 980], ["jinzhizun", 1111, 516, 980],
    ["xieruilin", 1111, None, 980], ["liufu", 1109, 516, 980],
    ["zhoushengsheng", 1108, 516, 980],
]
DEFAULT_BANKS = [["icbc", 25.77], ["ccb", 20.28], ["abc", 21.48],
                 ["boc", 20.26], ["spdb", 33.98], ["pingan", 23.28]]
DEFAULT_RECYCLE = [["gold", "au", 784], ["24k", "au", 778], ["18k", "au", 579],
                   ["14k", "au", 448], ["silver", "ag", 8.92], ["silver-925", "ag", 7.73]]

_cache: dict = {}
_cache_lock = threading.Lock()


def _cached(key: str, ttl: int, loader, max_stale: int = 1800):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = loader()
    if value is not None:
        with _cache_lock:
            _cache[key] = (now, value)
        return value
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < max_stale:
            # Serve stale briefly but back off: don't hammer a failing source.
            _cache[key] = (now - ttl + 300, hit[1])
            return hit[1]
        return None


def _get(url: str, headers: dict | None = None, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _get_json(url: str, headers: dict | None = None):
    return json.loads(_get(url, headers))


# ---------------------------------------------------------------------------
# Data sources
# ---------------------------------------------------------------------------
def fetch_quotes_goldauprice() -> dict | None:
    try:
        data = _get_json("https://goldauprice.com/sinapi/quotes.php",
                         {**UA, "Referer": "https://goldauprice.com/"})
        if data.get("quotes"):
            data["source"] = "金价通 goldauprice.com"
            return data
    except Exception:
        pass
    return None


def fetch_quotes_fallback() -> dict | None:
    """Yahoo GC=F + USD/CNY and Sina AU0, shaped like the primary source."""
    quotes: dict = {}
    usdcny = None
    try:
        data = _get_json("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=5d&interval=1d")
        meta = data["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        if price:
            quotes["gc"] = {"key": "gc", "name": "纽约黄金", "price": price,
                            "high": meta.get("regularMarketDayHigh") or price,
                            "low": meta.get("regularMarketDayLow") or price,
                            "open": prev or price, "prevClose": prev or price,
                            "change": round(price - prev, 2) if prev else 0,
                            "changePct": round((price / prev - 1) * 100, 4) if prev else 0,
                            "updatedAt": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")}
        fx = _get_json("https://query1.finance.yahoo.com/v8/finance/chart/CNY=X?range=1d&interval=1d")
        usdcny = fx["chart"]["result"][0]["meta"].get("regularMarketPrice")
    except Exception:
        pass
    try:
        raw = _get("https://hq.sinajs.cn/list=nf_AU0",
                   {**UA, "Referer": "https://finance.sina.com.cn/"}).decode("gbk", "replace")
        fields = raw.split('"')[1].split(",") if '"' in raw else []
        latest, prev_settle = float(fields[8]), float(fields[10])
        if latest > 0:
            quotes["au9999"] = {"key": "au9999", "name": "沪金主力 AU0", "price": latest,
                                "high": float(fields[3]) or latest,
                                "low": float(fields[4]) or latest,
                                "open": float(fields[2]) or latest,
                                "prevClose": prev_settle or latest,
                                "change": round(latest - prev_settle, 2),
                                "changePct": round((latest / prev_settle - 1) * 100, 4)
                                if prev_settle else 0,
                                "updatedAt": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")}
    except Exception:
        pass
    if quotes:
        return {"quotes": quotes, "usdcny": usdcny,
                "fetchedAt": datetime.now(TZ).isoformat(),
                "source": "Yahoo Finance / 新浪财经（备用源）"}
    return None


def _valid_quote(q) -> bool:
    return isinstance(q, dict) and isinstance(q.get("price"), (int, float)) and q["price"] > 0


def _load_quotes() -> dict | None:
    primary = fetch_quotes_goldauprice()
    if primary:
        primary["quotes"] = {k: v for k, v in primary["quotes"].items() if _valid_quote(v)}
        fx = primary.get("usdcny")
        if not (isinstance(fx, (int, float)) and 5 < fx < 9):
            primary["usdcny"] = None
        if primary["quotes"].get("au9999") and primary["usdcny"]:
            return primary
        fallback = fetch_quotes_fallback()
        if fallback:
            for k, v in fallback["quotes"].items():
                primary["quotes"].setdefault(k, v)
            primary["usdcny"] = primary["usdcny"] or fallback.get("usdcny")
        return primary if primary["quotes"] else fallback
    return fetch_quotes_fallback()


def fetch_quotes() -> dict | None:
    return _cached("quotes", 60, _load_quotes, max_stale=1800)


def fetch_kline() -> list | None:
    def load():
        try:
            data = _get_json("https://goldauprice.com/sinapi/kline.php?key=domestic",
                             {**UA, "Referer": "https://goldauprice.com/"}, )
            points = [p for p in data.get("points", []) if p.get("close", 0) > 0]
            return points[-60:] or None
        except Exception:
            return None
    return _cached("kline", 6 * 3600, load)


def fetch_calibration() -> dict:
    def load():
        try:
            page = _get("https://goldauprice.com/", UA).decode("utf-8", "replace")
            match = re.search(r"window\.__GOLD=(\{.*?\});?</script>", page, re.S)
            if match:
                cfg = json.loads(match.group(1))
                cal = cfg.get("cal") or {}
                if (all(isinstance(cal.get(k), (int, float)) and cal[k] > 0
                        for k in ("au", "pt", "pd", "ag"))
                        and isinstance(cfg.get("brands"), list) and cfg["brands"]
                        and all(isinstance(r, list) and len(r) >= 4 for r in cfg["brands"])):
                    return {"cal": cal, "brands": cfg["brands"],
                            "banks": cfg.get("banks") or DEFAULT_BANKS,
                            "recycle": cfg.get("recycle") or DEFAULT_RECYCLE}
        except Exception:
            pass
        return None
    return _cached("cal", 24 * 3600, load) or {
        "cal": DEFAULT_CAL, "brands": DEFAULT_BRANDS,
        "banks": DEFAULT_BANKS, "recycle": DEFAULT_RECYCLE}


# ---------------------------------------------------------------------------
# Derived data
# ---------------------------------------------------------------------------
def build_snapshot() -> dict:
    data = fetch_quotes() or {"quotes": {}, "usdcny": None, "source": "暂无数据源"}
    quotes = data.get("quotes", {})
    usdcny = data.get("usdcny")
    cal_cfg = fetch_calibration()
    cal = cal_cfg["cal"]
    au = (quotes.get("au9999") or quotes.get("autd") or {}).get("price")
    bases = {
        "au": au,
        "pt": (quotes.get("pt9995") or {}).get("price") or (
            quotes["xpt"]["price"] * usdcny / OZ if quotes.get("xpt") and usdcny else None),
        "pd": quotes["xpd"]["price"] * usdcny / OZ if quotes.get("xpd") and usdcny else None,
        "ag": quotes["agtd"]["price"] / 1000 if quotes.get("agtd") else None,
    }

    def cny(q):
        return round(q["price"] * usdcny / OZ, 2) if q and usdcny else None

    brands = []
    for slug, gold, pt, bar in cal_cfg["brands"]:
        brands.append({
            "name": BRAND_NAMES.get(slug, slug),
            "gold": round(gold * au / cal["au"]) if au else None,
            "pt": round(pt * bases["pt"] / cal["pt"]) if pt and bases["pt"] else None,
            "bar": round(bar * au / cal["au"]) if au else None,
        })
    banks = [{"name": BANK_NAMES.get(slug, slug),
              "price": round(au + premium, 2) if au else None,
              "premium": round(premium, 2)}
             for slug, premium in cal_cfg["banks"]]
    recycle = []
    for slug, base_key, ref in cal_cfg["recycle"]:
        base = bases.get(base_key)
        recycle.append({"name": RECYCLE_NAMES.get(slug, slug),
                        "price": round(ref * base / cal[base_key], 2)
                        if base and cal.get(base_key) else None})

    # History: domestic daily kline; replace/append today with live price.
    points = list(fetch_kline() or [])
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    if au:
        if points and points[-1]["date"] == today:
            last = points[-1]
            points[-1] = {**last, "close": au,
                          "high": max(last["high"], au), "low": min(last["low"], au)}
        elif datetime.now(TZ).weekday() < 5 and (not points or points[-1]["date"] < today):
            # Trading day only: never fabricate a weekend/holiday bar.
            points.append({"date": today, "open": au, "high": au, "low": au, "close": au})
    last7 = []
    for i, p in enumerate(points[-7:]):
        idx = len(points) - len(points[-7:]) + i
        prev = points[idx - 1]["close"] if idx > 0 else None
        last7.append({"date": p["date"], "close": p["close"],
                      "change": round(p["close"] - prev, 2) if prev else None})
    month_points = [p for p in points if p["date"][:7] == today[:7]]
    month = None
    if month_points and au:
        closes = [p["close"] for p in month_points]
        hi = max(max(p["high"] for p in month_points), au)
        lo = min(min(p["low"] for p in month_points), au)
        month = {"open": month_points[0]["open"], "high": hi, "low": lo,
                 "position_pct": round((au - lo) / (hi - lo) * 100) if hi > lo else 50,
                 "change": round(au - month_points[0]["open"], 2)}

    def vs(days_back: int):
        if au and len(points) > days_back:
            return round(au - points[-1 - days_back]["close"], 2)
        return None

    return {
        "date": today,
        "fetched_at": data.get("fetchedAt"),
        "source": data.get("source"),
        "usdcny": usdcny,
        "au9999": quotes.get("au9999"),
        "autd": quotes.get("autd"),
        "xau": quotes.get("xau"), "xau_cny": cny(quotes.get("xau")),
        "gc": quotes.get("gc"), "gc_cny": cny(quotes.get("gc")),
        "quotes": quotes,
        "brands": brands, "banks": banks, "recycle": recycle,
        "cal_date": cal.get("date"),
        "last7": last7, "month": month,
        "vs_yesterday": vs(1), "vs_week": vs(5), "vs_month": vs(22),
    }


# ---------------------------------------------------------------------------
# AI daily analysis (once per day, cached on disk)
# ---------------------------------------------------------------------------
def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_json(path: Path, payload: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def ai_analysis(snap: dict) -> list[str]:
    today = snap["date"]
    cache_file = DATA_DIR / "ai_analysis.json"
    cached = _load_json(cache_file)
    if cached.get("date") == today and cached.get("lines"):
        return cached["lines"]
    lines, from_ai = _ai_analysis_fresh(snap)
    if lines and from_ai:
        _save_json(cache_file, {"date": today, "lines": lines})
    return lines


def _fallback_analysis(snap: dict) -> list[str]:
    au = snap.get("au9999") or {}
    lines = []
    if au.get("price"):
        lines.append(f"上海金 Au99.99 现报 {au['price']:.2f} 元/克，"
                     f"较昨收 {au.get('change', 0):+.2f} 元（{au.get('changePct', 0):+.2f}%）。")
    if snap.get("xau"):
        lines.append(f"伦敦金 {snap['xau']['price']:,.2f} 美元/盎司"
                     + (f"，折合人民币 {snap['xau_cny']:.2f} 元/克。" if snap.get("xau_cny") else "。"))
    if snap.get("month"):
        m = snap["month"]
        lines.append(f"本月区间 {m['low']:.2f}–{m['high']:.2f} 元/克，"
                     f"当前处于月内区间 {m['position_pct']}% 位置。")
    return lines or ["今日黄金数据暂缺，请稍后刷新。"]


def _ai_analysis_fresh(snap: dict) -> tuple[list[str], bool]:
    key = os.environ.get("AI_KEY", "").strip()
    if not key:
        return _fallback_analysis(snap), False
    facts = {
        "日期": snap["date"],
        "上海金Au9999(元/克)": snap.get("au9999"),
        "伦敦金(美元/盎司)": snap.get("xau"), "伦敦金折合人民币(元/克)": snap.get("xau_cny"),
        "纽约期金(美元/盎司)": snap.get("gc"), "纽约期金折合人民币(元/克)": snap.get("gc_cny"),
        "比昨天(元/克)": snap.get("vs_yesterday"), "比上周(元/克)": snap.get("vs_week"),
        "比上月(元/克)": snap.get("vs_month"), "本月区间": snap.get("month"),
        "近7个交易日收盘": snap.get("last7"),
        "品牌足金测算价(元/克)": {b["name"]: b["gold"] for b in snap["brands"][:5]},
    }
    payload = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content":
             "你是「每日黄金资讯」的行情分析编辑，输出简体中文纯文本。只能使用用户消息中给出的数据，"
             "所有数字与输入完全一致，禁止换算、推算、自行计算涨跌幅；数据缺失直接跳过，不猜测。"
             "共5行：前4行依次为今日综述、走势解读（结合近7日与月内区间位置）、品牌测算价提示、"
             "风险提示；第5行固定写「以上为行情整理，不构成投资建议。」"
             "不预测涨跌、不给投资建议、不用情绪化词汇、不得解释涨跌原因、"
             "不得使用「受……影响/由于/推动」等因果表述；纯文本，不加标题、序号、markdown、表情。"},
            {"role": "user", "content":
             "今日黄金数据如下，请按系统规则写每日行情分析：\n"
             + json.dumps(facts, ensure_ascii=False)},
        ],
        "temperature": 0.3,
    }
    try:
        req = urllib.request.Request(
            AI_BASE_URL + "/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"},
            method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        text = data["choices"][0]["message"]["content"]
    except Exception:
        return _fallback_analysis(snap), False
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", ln).strip()
             for ln in (text or "").splitlines()]
    lines = [ln[:160] for ln in lines if ln][:6]
    return (lines, True) if lines else (_fallback_analysis(snap), False)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def fmt(v, digits: int = 2) -> str:
    if v is None:
        return "--"
    return f"{v:,.{digits}f}"


def signed(v, digits: int = 2) -> str:
    if v is None:
        return "--"
    return f"{v:+,.{digits}f}"


def trend_class(v) -> str:
    if not v:
        return "flat"
    return "up" if v > 0 else "down"


def arrow(v) -> str:
    if not v:
        return "—"
    return "▲" if v > 0 else "▼"


def sparkline(points: list[dict], width: int = 640, height: int = 150) -> str:
    closes = [p["close"] for p in points]
    if len(closes) < 2:
        return '<p class="muted">暂无走势数据</p>'
    lo, hi = min(closes), max(closes)
    span = (hi - lo) or 1
    pad = 14
    xs = [pad + i * (width - 2 * pad) / (len(closes) - 1) for i in range(len(closes))]
    ys = [height - pad - (c - lo) / span * (height - 2 * pad) for c in closes]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    area = f"{pad},{height - pad} " + line + f" {width - pad},{height - pad}"
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" class="dot"/>'
                   for x, y in zip(xs, ys))
    color = "#c0392b" if closes[-1] >= closes[0] else "#1e8449"
    return (f'<svg viewBox="0 0 {width} {height}" class="spark" role="img" '
            f'aria-label="近7日走势">'
            f'<polygon points="{area}" fill="{color}" opacity="0.10"/>'
            f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="2.5"/>'
            f'{dots}</svg>'
            f'<div class="spark-labels"><span>{points[0]["date"][5:]}</span>'
            f'<span>近 {len(points)} 个交易日</span><span>{points[-1]["date"][5:]}</span></div>')


def quote_card(title: str, sub: str, q: dict | None, unit: str,
               cny: float | None = None) -> str:
    if not q:
        return (f'<section class="card"><h2>{title}</h2>'
                f'<p class="muted">数据暂缺</p></section>')
    chg, pct = q.get("change"), q.get("changePct")
    cny_line = f'<p class="sub">折合人民币 <b>{fmt(cny)}</b> 元/克</p>' if cny else ""
    return f"""
<section class="card hero">
  <div class="hero-head"><h2>{title}</h2><span class="badge">{unit}</span></div>
  <p class="sub">{sub}</p>
  <p class="big {trend_class(chg)}">{fmt(q.get('price'))}
    <span class="chg">{arrow(chg)} {signed(chg)} ({signed(pct)}%)</span></p>
  {cny_line}
  <div class="ohlc">
    <div><span>开盘</span><b>{fmt(q.get('open'))}</b></div>
    <div><span>最高</span><b class="up">{fmt(q.get('high'))}</b></div>
    <div><span>最低</span><b class="down">{fmt(q.get('low'))}</b></div>
    <div><span>昨收</span><b>{fmt(q.get('prevClose'))}</b></div>
  </div>
  <p class="muted small">更新时间：{html.escape(str(q.get('updatedAt') or ''))}</p>
</section>"""


def table(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>"
                   for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def render_page(snap: dict, analysis: list[str]) -> str:
    now = datetime.now(TZ)
    au = snap.get("au9999") or {}
    month = snap.get("month") or {}
    pos = month.get("position_pct", 0)
    analysis_html = "".join(f"<p>{html.escape(ln)}</p>" for ln in analysis)
    core_rows = [
        ["开盘", fmt(au.get("open")), "最高", f'<span class="up">{fmt(au.get("high"))}</span>'],
        ["最低", f'<span class="down">{fmt(au.get("low"))}</span>',
         "比昨天", f'<span class="{trend_class(snap.get("vs_yesterday"))}">{signed(snap.get("vs_yesterday"))}</span>'],
        ["比上周", f'<span class="{trend_class(snap.get("vs_week"))}">{signed(snap.get("vs_week"))}</span>',
         "比上月", f'<span class="{trend_class(snap.get("vs_month"))}">{signed(snap.get("vs_month"))}</span>'],
    ]
    gc = snap.get("gc") or {}
    last7_rows = [[p["date"], fmt(p["close"]),
                   f'<span class="{trend_class(p["change"])}">{arrow(p["change"])} {signed(p["change"])}</span>']
                  for p in snap["last7"]]
    brand_rows = [[b["name"], fmt(b["gold"], 0), fmt(b["pt"], 0), fmt(b["bar"], 0)]
                  for b in snap["brands"]]
    bank_rows = [[b["name"], fmt(b["price"]), signed(b["premium"])] for b in snap["banks"]]
    recycle_rows = [[r["name"], fmt(r["price"])] for r in snap["recycle"]]
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>每日黄金资讯 · {now:%Y年%m月%d日}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f7f3ea;color:#2b2118}}
.wrap{{max-width:880px;margin:0 auto;padding:16px 14px 40px}}
header.top{{background:linear-gradient(135deg,#8a6d1f,#b8912f);color:#fff;border-radius:16px;
padding:22px 18px;text-align:center;margin-bottom:14px}}
header.top h1{{margin:0;font-size:26px;letter-spacing:2px}}
header.top p{{margin:6px 0 0;opacity:.88;font-size:13px}}
.card{{background:#fffdf7;border:1px solid #eadfc4;border-radius:14px;padding:16px 18px;margin-bottom:14px;
box-shadow:0 2px 10px rgba(138,109,31,.08)}}
.card h2{{margin:0 0 8px;font-size:17px;color:#8a6d1f}}
.grid{{display:grid;grid-template-columns:1fr;gap:14px}}
@media(min-width:720px){{.grid{{grid-template-columns:1fr 1fr 1fr}}}}
.hero-head{{display:flex;justify-content:space-between;align-items:center}}
.badge{{background:#f3e5bd;color:#8a6d1f;border-radius:6px;padding:2px 8px;font-size:12px}}
.big{{font-size:38px;font-weight:800;margin:6px 0}}
.big .chg{{font-size:15px;font-weight:600}}
.up{{color:#c0392b}}.down{{color:#1e8449}}.flat{{color:#777}}
.sub{{color:#8a7a5c;margin:2px 0;font-size:13px}}
.muted{{color:#9a8a6c}}.small{{font-size:12px}}
.ohlc{{display:grid;grid-template-columns:repeat(4,1fr);border-top:1px solid #f0e6cc;
margin-top:10px;padding-top:10px;text-align:center}}
.ohlc span{{display:block;color:#9a8a6c;font-size:12px}}
.ohlc b{{font-size:15px}}
.posbar{{height:12px;background:#f0e6cc;border-radius:6px;position:relative;margin:10px 0 4px}}
.posbar i{{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#1e8449,#b8912f);
border-radius:6px}}
.poslabels{{display:flex;justify-content:space-between;font-size:12px;color:#9a8a6c}}
.spark{{width:100%;height:auto}}.dot{{fill:#b8912f;stroke:#fff;stroke-width:1.5}}
.spark-labels{{display:flex;justify-content:space-between;font-size:12px;color:#9a8a6c}}
.table-wrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:14px}}
th{{background:#f7ecd2;color:#8a6d1f;text-align:left;padding:8px 10px}}
td{{padding:8px 10px;border-bottom:1px solid #f0e6cc}}
td:nth-child(n+2){{text-align:right}}th:nth-child(n+2){{text-align:right}}
.analysis p{{line-height:1.75;margin:6px 0}}
footer{{color:#9a8a6c;font-size:12px;line-height:1.7;text-align:center}}
a{{color:#8a6d1f}}
</style></head><body><div class="wrap">
<header class="top"><h1>每日黄金资讯</h1>
<p>{now:%Y年%m月%d日} 星期{'一二三四五六日'[now.weekday()]} · 上海金 / 伦敦金 / 纽约期金</p></header>

<div class="grid">
{quote_card("黄金9999 今日价格", "上海黄金交易所 · 元/克", snap.get("au9999"), "Au 99.99")}
{quote_card("伦敦金（现货黄金）", "伦敦金银市场 · 美元/盎司", snap.get("xau"), "XAU", snap.get("xau_cny"))}
{quote_card("纽约期金（COMEX）", "纽约商品交易所 · 美元/盎司", snap.get("gc"), "GC", snap.get("gc_cny"))}
</div>

<section class="card analysis"><h2>AI 每日行情分析</h2>
<p class="sub">由 DeepSeek 依据今日行情数据整理</p>
{analysis_html}
<p class="sub" style="margin-top:12px">当前处于月内区间 {pos}% 位置
（月内最低 {fmt(month.get('low'))} · 月内最高 {fmt(month.get('high'))}）</p>
<div class="posbar"><i style="width:{pos}%"></i></div>
<div class="poslabels"><span>{fmt(month.get('low'))}</span><span>月内价格区间定位</span><span>{fmt(month.get('high'))}</span></div>
{sparkline(snap["last7"])}
</section>

<section class="card"><h2>今日核心数据 · 黄金（元/克）</h2>
{table(["项目", "数值", "项目", "数值"], core_rows)}
<p class="sub">美黄金 COMEX（美元/盎司）：开盘 {fmt(gc.get('open'))} · 最高 {fmt(gc.get('high'))} · 最低 {fmt(gc.get('low'))}</p>
</section>

<section class="card"><h2>近 7 日黄金走势（元/克）</h2>
{table(["日期", "收盘", "涨跌"], last7_rows)}
<p class="muted small">近 {len(snap['last7'])} 个交易日收盘价，今日为实时价</p></section>

<section class="card"><h2>品牌金价（测算参考 · 元/克）</h2>
{table(["品牌", "足金饰品", "铂金饰品", "金条"], brand_rows)}
<p class="muted small">基于 {html.escape(str(snap.get('cal_date') or ''))} 品牌挂牌价溢价关系随上海金联动测算，以门店公示为准</p></section>

<section class="card"><h2>银行金条（测算参考 · 元/克）</h2>
{table(["金条", "参考价", "较上海金溢价"], bank_rows)}
<p class="muted small">为联动测算参考，实际以银行挂牌价为准</p></section>

<section class="card"><h2>黄金回收（测算参考 · 元/克）</h2>
{table(["品类", "回收价"], recycle_rows)}
<p class="muted small">回收价为联动测算参考，实际以回收商报价为准</p></section>

<footer>数据来源：{html.escape(str(snap.get('source') or ''))}
（<a href="https://goldauprice.com/">goldauprice.com</a>）· 美元兑人民币 {fmt(snap.get('usdcny'), 4)}<br>
数据时间 {html.escape(str(snap.get('fetched_at') or ''))} · 本页为行情整理，不构成投资建议</footer>
</div></body></html>"""


# ---------------------------------------------------------------------------
# Server (page + JSON only; daily Bark push is sent by the Altare briefing
# app, which fetches /api/gold — plan B chosen by King 2026-12-31)
# ---------------------------------------------------------------------------
def gold_summary_payload(snap: dict, analysis: list[str]) -> dict:
    au = snap.get("au9999") or {}
    return {
        "date": snap["date"],
        "fetched_at": snap.get("fetched_at"),
        "source": snap.get("source"),
        "au9999_price": au.get("price"),
        "au9999_change": au.get("change"),
        "au9999_change_pct": au.get("changePct"),
        "au9999_updated_at": au.get("updatedAt"),
        "xau_price": (snap.get("xau") or {}).get("price"),
        "xau_cny": snap.get("xau_cny"),
        "gc_price": (snap.get("gc") or {}).get("price"),
        "gc_cny": snap.get("gc_cny"),
        "usdcny": snap.get("usdcny"),
        "month": snap.get("month"),
        "last7": snap.get("last7"),
        "analysis": analysis,
        "brands": snap.get("brands"),
        "banks": snap.get("banks"),
        "recycle": snap.get("recycle"),
        "cal_date": snap.get("cal_date"),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "GoldDaily/1.0"

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        try:
            if path in ("/", "/index.html"):
                snap = build_snapshot()
                page = render_page(snap, ai_analysis(snap))
                self._send(page.encode(), "text/html; charset=utf-8")
            elif path == "/api/gold":
                snap = build_snapshot()
                payload = gold_summary_payload(snap, ai_analysis(snap))
                self._send(json.dumps(payload, ensure_ascii=False).encode(),
                           "application/json; charset=utf-8")
            elif path == "/health":
                snap = build_snapshot()
                ok = bool((snap.get("au9999") or {}).get("price"))
                self._send(json.dumps({"ok": ok, "date": snap["date"],
                                       "source": snap.get("source")}).encode(),
                           "application/json")
            else:
                self._send(b"Not found", "text/plain; charset=utf-8", 404)
        except Exception as exc:
            self._send(json.dumps({"ok": False, "error": type(exc).__name__}).encode(),
                       "application/json", 500)

    def log_message(self, fmt, *args) -> None:
        print(f"{self.address_string()} - {fmt % args}", flush=True)


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"每日黄金资讯 listening on 0.0.0.0:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
