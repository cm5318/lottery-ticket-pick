"""双色球选号分析工具（统计 + 娱乐，不预测）。

用法：
    python ssq.py             用本地缓存（没有则联网抓取）生成 report.html
    python ssq.py --refresh   忽略缓存，强制重新抓取最近 200 期
    python ssq.py fetch       只更新数据缓存（配合 --refresh 强制抓取）
    python ssq.py report      只用本地缓存生成报告
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import analyzer

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CACHE_PATH = DATA_DIR / "ssq_history.json"
REPORT_PATH = ROOT / "report.html"
HISTORY_LIMIT = 200
MIN_DRAWS = 30

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.cwl.gov.cn/",
    "Accept": "application/json, text/plain, */*",
}

CWL_URL = "https://www.cwl.gov.cn/cwl_admin/front/cwlkj/search/kjxx/findDrawNotice"
FIVE_HUNDRED_URL = "https://datachart.500.com/ssq/history/newinc/history.php"


# ---------- 网络抓取 ----------

def _http_get(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_from_cwl(limit=HISTORY_LIMIT):
    """首选数据源：福彩官网开奖公告 JSON 接口。"""
    url = f"{CWL_URL}?name=ssq&issueCount={limit}"
    payload = json.loads(_http_get(url).decode("utf-8"))
    if payload.get("state") != 0:
        raise ValueError(f"福彩接口返回异常：{payload.get('message')}")
    draws = []
    for item in payload.get("result") or []:
        draws.append({
            "code": str(item["code"]).strip(),
            "date": str(item["date"]).split("(")[0].strip(),
            "reds": sorted(int(x) for x in str(item["red"]).split(",")),
            "blue": int(item["blue"]),
        })
    return draws


def _strip_tags(text):
    """去掉 <td> 内可能出现的嵌套标签，只留文本。"""
    return re.sub(r"<[^>]+>", "", text).strip()


def _parse_500_code(raw_code, date):
    """把 500.com 的期号（如 26147 = 2026 年第 147 期）补全为 7 位；年份取自开奖日期，不硬编码世纪。"""
    raw_code = raw_code.strip()
    if raw_code.isdigit() and len(raw_code) >= 7:
        return raw_code
    year_match = re.match(r"(\d{4})", date or "")
    if raw_code.isdigit() and len(raw_code) >= 3 and year_match:
        return year_match.group(1) + raw_code[-3:]
    return None


def fetch_from_500(limit=HISTORY_LIMIT):
    """备选数据源：500.com 历史开奖表格页（HTML）。

    表格列序为：期号、6 个红球、蓝球、空占位、若干统计列、开奖日期（最后一列）；
    单元格先剥掉嵌套标签再做数值校验，任何异常行直接跳过。
    """
    url = f"{FIVE_HUNDRED_URL}?limit={limit}&sort=0"
    raw = _http_get(url).decode("gb2312", errors="ignore")
    draws = []
    for row in re.findall(r'<tr[^>]*class="t_tr1"[^>]*>(.*?)</tr>', raw, re.S):
        row = re.sub(r"<!--.*?-->", "", row, flags=re.S)
        cells = [_strip_tags(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 9:
            continue
        date = cells[-1]
        code = _parse_500_code(cells[0], date)
        if not code:
            continue
        try:
            reds = sorted(int(c) for c in cells[1:7])
            blue = int(cells[7])
        except ValueError:
            continue
        draws.append({"code": code, "date": date, "reds": reds, "blue": blue})
    return draws


def clean_draws(draws, limit=HISTORY_LIMIT):
    """校验号码合法性、按期号去重，按期号倒序（最新在前）保留 limit 期。"""
    valid = {}
    for d in draws:
        reds = d.get("reds") or []
        blue = d.get("blue")
        if len(reds) != 6 or len(set(reds)) != 6 or any(not 1 <= r <= 33 for r in reds):
            continue
        if not isinstance(blue, int) or not 1 <= blue <= 16:
            continue
        if not str(d.get("code", "")).isdigit():
            continue
        valid[d["code"]] = {
            "code": d["code"],
            "date": d.get("date", ""),
            "reds": sorted(reds),
            "blue": blue,
        }
    ordered = sorted(valid.values(), key=lambda d: int(d["code"]), reverse=True)
    return ordered[:limit]


def fetch_online(limit=HISTORY_LIMIT):
    """依次尝试两个数据源，返回 (draws, 来源名)。"""
    errors = []
    sources = (("福彩官网 JSON 接口", fetch_from_cwl), ("500.com 历史数据页", fetch_from_500))
    for name, fetcher in sources:
        try:
            draws = clean_draws(fetcher(limit), limit)
            if len(draws) < MIN_DRAWS:
                raise ValueError(f"仅解析到 {len(draws)} 期有效数据")
            return draws, name
        except Exception as exc:  # 一个源失败就换下一个
            errors.append(f"{name} -> {exc}")
    raise RuntimeError("；".join(errors))


# ---------- 缓存读写 ----------

def save_cache(draws, source):
    DATA_DIR.mkdir(exist_ok=True)
    payload = {
        "source": source,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(draws),
        "draws": draws,
    }
    tmp = CACHE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def load_cache():
    """读取本地缓存，文件不存在或内容损坏时返回 None。"""
    if not CACHE_PATH.exists():
        return None
    try:
        payload = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    draws = clean_draws(payload.get("draws") or [])
    if len(draws) < MIN_DRAWS:
        return None
    payload["draws"] = draws
    payload["count"] = len(draws)
    return payload


def ensure_draws(refresh=False):
    """有缓存且未要求刷新时直接读缓存，否则联网抓取并写入缓存。"""
    cached = load_cache()
    if cached and not refresh:
        print(f"使用本地缓存 {CACHE_PATH}（{cached['count']} 期，抓取于 {cached['fetched_at']}）")
        return cached
    try:
        draws, source = fetch_online()
    except RuntimeError as exc:
        if cached:
            print(f"联网抓取失败，改用本地缓存：{exc}", file=sys.stderr)
            return cached
        raise
    save_cache(draws, source)
    print(f"已抓取 {len(draws)} 期并写入缓存（来源：{source}）")
    return load_cache()


def describe_range(draws):
    return f"{draws[-1]['code']}（{draws[-1]['date']}） ~ {draws[0]['code']}（{draws[0]['date']}）"


# ---------- 分析流程 ----------

def run_analysis(refresh=False):
    cache = ensure_draws(refresh)
    draws = analyzer.with_blue_lists(cache["draws"])
    red_stats = analyzer.number_stats(draws, "reds", analyzer.REDS, 6)
    blue_stats = analyzer.number_stats(draws, "blues", analyzer.BLUES, 1)
    shape = analyzer.shape_stats(draws)
    shape_profile = analyzer.shape_profile(draws)
    bundle = {
        "draws": draws,
        "source": cache["source"],
        "fetched_at": cache["fetched_at"],
        "red_stats": red_stats,
        "blue_stats": blue_stats,
        "shape": shape,
        "recommended": analyzer.recommend_tickets(red_stats, blue_stats, shape, 5),
        "shape_profile": shape_profile,
        "shape_first": analyzer.shape_first_tickets(draws, shape_profile, 5),
        "cold_pool": analyzer.cold_pool(red_stats),
        "cold": analyzer.cold_tickets(red_stats, blue_stats, shape, 5),
        "random_tickets": analyzer.random_tickets(5),
    }
    REPORT_PATH.write_text(analyzer.build_report_html(bundle), encoding="utf-8")
    print_summary(bundle)
    return bundle


def print_summary(bundle):
    draws = bundle["draws"]
    red_stats = bundle["red_stats"]
    shape = bundle["shape"]
    print()
    print(f"数据范围：{describe_range(draws)}，共 {len(draws)} 期")
    hot = sorted(red_stats, key=lambda n: -red_stats[n]["count_200"])[:3]
    cold = sorted(red_stats, key=lambda n: red_stats[n]["count_200"])[:3]
    print("红球最热：" + "  ".join(f"{n:02d}({red_stats[n]['count_200']}次)" for n in hot))
    print("红球最冷：" + "  ".join(f"{n:02d}({red_stats[n]['count_200']}次)" for n in cold))
    print(f"和值常见区间：{shape['sum_low']}~{shape['sum_high']}（均值 {shape['sum_mean']:.1f} ± {shape['sum_std']:.1f}）")
    print()
    print("推荐 5 注（评分加权 + 形态约束）：")
    for i, ticket in enumerate(bundle["recommended"], 1):
        reds = " ".join(f"{r:02d}" for r in ticket["reds"])
        print(f"  {i}. 红 {reds} | 蓝 {ticket['blue']:02d}")
    print("备选 A · 形态蒙特卡洛 5 注（只看形态，不看号码热度）：")
    for i, ticket in enumerate(bundle["shape_first"], 1):
        reds = " ".join(f"{r:02d}" for r in ticket["reds"])
        print(f"  {i}. 红 {reds} | 蓝 {ticket['blue']:02d}")
    print("备选 B · 冷号回补 5 注（只买当前最冷）：")
    for i, ticket in enumerate(bundle["cold"], 1):
        reds = " ".join(f"{r:02d}" for r in ticket["reds"])
        print(f"  {i}. 红 {reds} | 蓝 {ticket['blue']:02d}")
    print("随机对照 5 注（secrets 纯随机）：")
    for i, ticket in enumerate(bundle["random_tickets"], 1):
        reds = " ".join(f"{r:02d}" for r in ticket["reds"])
        print(f"  {i}. 红 {reds} | 蓝 {ticket['blue']:02d}")
    print()
    print(analyzer.REQUIRED_SENTENCE)
    print(f"报告：{REPORT_PATH}")


# ---------- 命令行入口 ----------

def _force_utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    _force_utf8_stdout()
    parser = argparse.ArgumentParser(description="双色球选号分析工具（统计 + 娱乐）")
    parser.add_argument("command", nargs="?", default="all", choices=["all", "fetch", "report"],
                        help="all=按需抓取并生成报告（默认）；fetch=只准备数据；report=只用缓存生成报告")
    parser.add_argument("--refresh", action="store_true", help="忽略缓存，强制重新抓取最近 200 期")
    args = parser.parse_args(argv)
    if args.command == "fetch":
        cache = ensure_draws(args.refresh)
        print(f"当前数据：{describe_range(cache['draws'])}，共 {len(cache['draws'])} 期")
        return 0
    run_analysis(args.refresh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
