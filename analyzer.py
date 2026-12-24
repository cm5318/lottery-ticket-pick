"""双色球统计分析与 HTML 报告生成。

口径约定：
- draws 按时间倒序排列，draws[0] 为最新一期；
- “近 N 期” = draws[:N]；
- 遗漏 = 该号码连续未开出的期数（0 表示最新一期刚开出）；
- 三区：一区 1-11 / 二区 12-22 / 三区 23-33；
- 大小：1-16 为小，17-33 为大。
"""

from __future__ import annotations

import html
import random
import secrets
from collections import Counter

REDS = list(range(1, 34))
BLUES = list(range(1, 17))
WINDOWS = (200, 100, 50)

# 评分权重：可自行调整。分数只用于挑选候选号池，与中奖概率无关。
SCORE_CONFIG = {
    "w_freq_all": 1.0,     # 全窗口相对频率权重：出现次数 / 理论期望次数（1.0 即平均水平）
    "w_freq_recent": 1.5,  # 近期加权相对频率权重：按 recent_weights 对各窗口相对频率加权求和
    "w_omission": 0.8,     # 遗漏回补权重：当前遗漏 / 历史最大遗漏，越接近最大值越“该回补”
    "recent_weights": {200: 0.2, 100: 0.3, 50: 0.5},  # 近 200 / 近 100 / 近 50 期的加权系数
    "omission_cap": 1.0,   # 遗漏修正项上限，避免极冷号一家独大
}

REQUIRED_SENTENCE = "每注中奖概率 1/17,721,088，任何统计都不能预测下一期，纯属娱乐"


def with_blue_lists(draws):
    """给每期数据补上 blues 列表，方便红球和蓝球用同一套统计函数。"""
    return [{**d, "blues": [d["blue"]]} for d in draws]


# ---------- 频率、遗漏 ----------

def window_counter(draws, key, n):
    """统计最近 n 期里每个号码出现的次数。"""
    counter = Counter()
    for draw in draws[:n]:
        counter.update(draw[key])
    return counter


def omission_stats(draws, key, pool):
    """计算每个号码的当前遗漏和窗口内历史最大遗漏。"""
    timeline = list(reversed(draws))  # 从旧到新扫描
    result = {}
    for num in pool:
        gap = max_gap = 0
        for draw in timeline:
            if num in draw[key]:
                max_gap = max(max_gap, gap)
                gap = 0
            else:
                gap += 1
        # 末尾的 gap 就是当前遗漏；窗口起点那段不完整遗漏也计入最大遗漏（按“至少”计）
        result[num] = {"current": gap, "max": max(max_gap, gap)}
    return result


def _relative_freq(counter, num, n, picks, pool):
    """相对频率：实际出现次数 / 理论期望次数，1.0 表示处于平均水平。"""
    expected = n * picks / pool
    return counter[num] / expected if expected else 0.0


def number_stats(draws, key, pool, picks):
    """给每个号码算统计量 + 可解释评分，返回 {号码: {...}}。"""
    total = len(draws)
    windows = {w: (window_counter(draws, key, min(w, total)), min(w, total)) for w in WINDOWS}
    omissions = omission_stats(draws, key, pool)
    cfg = SCORE_CONFIG
    stats = {}
    for num in pool:
        pool_size = len(pool)
        rel_all = _relative_freq(windows[200][0], num, windows[200][1], picks, pool_size)
        rel_recent = sum(
            weight * _relative_freq(windows[w][0], num, windows[w][1], picks, pool_size)
            for w, weight in cfg["recent_weights"].items()
        )
        om = omissions[num]
        om_rel = om["current"] / om["max"] if om["max"] else 0.0
        om_part = min(om_rel, cfg["omission_cap"])
        score = cfg["w_freq_all"] * rel_all + cfg["w_freq_recent"] * rel_recent + cfg["w_omission"] * om_part
        stats[num] = {
            "score": round(score, 4),
            "freq_all": round(rel_all, 3),
            "freq_recent": round(rel_recent, 3),
            "omission_part": round(om_part, 3),
            "count_200": windows[200][0][num],
            "count_100": windows[100][0][num],
            "count_50": windows[50][0][num],
            "current_omission": om["current"],
            "max_omission": om["max"],
        }
    return stats


# ---------- 形态统计 ----------

def zone_counts(reds):
    """返回 [一区个数, 二区个数, 三区个数]。"""
    return [sum(1 for r in reds if lo <= r <= hi) for lo, hi in ((1, 11), (12, 22), (23, 33))]


def has_consecutive(reds):
    """是否含至少一组连号。"""
    ordered = sorted(reds)
    return any(b - a == 1 for a, b in zip(ordered, ordered[1:]))


def has_run(reds, length):
    """是否含 length 个连续号码（如 4 连号）。"""
    ordered = sorted(reds)
    run = 1
    for a, b in zip(ordered, ordered[1:]):
        run = run + 1 if b - a == 1 else 1
        if run >= length:
            return True
    return False


def _quantile(sorted_values, q):
    """线性插值分位数。"""
    if not sorted_values:
        return 0.0
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def shape_stats(draws):
    """整体形态：和值、奇偶比、大小比、三区分布、连号比例、与上期重号个数。"""
    n = len(draws)
    sums = sorted(sum(d["reds"]) for d in draws)
    mean = sum(sums) / n
    std = (sum((s - mean) ** 2 for s in sums) / n) ** 0.5
    return {
        "sum_mean": mean,
        "sum_std": std,
        "sum_min": sums[0],
        "sum_max": sums[-1],
        "sum_quantiles": {q: _quantile(sums, q) for q in (0.1, 0.25, 0.5, 0.75, 0.9)},
        "sum_low": max(21, int(mean - std)),
        "sum_high": min(183, int(mean + std)),
        "odd_dist": Counter(sum(1 for r in d["reds"] if r % 2 == 1) for d in draws),
        "big_dist": Counter(sum(1 for r in d["reds"] if r >= 17) for d in draws),
        "zone_dist": Counter(":".join(str(c) for c in zone_counts(d["reds"])) for d in draws),
        "consec_draws": sum(1 for d in draws if has_consecutive(d["reds"])),
        "consec_ratio": sum(1 for d in draws if has_consecutive(d["reds"])) / n,
        "four_consec": sum(1 for d in draws if has_run(d["reds"], 4)),
        "repeat_dist": Counter(len(set(cur["reds"]) & set(prev["reds"])) for cur, prev in zip(draws, draws[1:])),
        "total_pairs": max(n - 1, 0),
    }


# ---------- 推荐与随机对照 ----------

def _weighted_sample(rng, items, weights, k):
    """按权重不放回抽样 k 个（Efraimidis–Spirakis 键值法）。"""
    keyed = [
        (rng.random() ** (1.0 / weight) if weight > 0 else 0.0, item)
        for item, weight in zip(items, weights)
    ]
    keyed.sort(reverse=True)
    return [item for _, item in keyed[:k]]


def _ticket_ok(reds, bounds):
    """约束：奇偶 2:4~4:2、和值在均值±1σ 区间、三区不扎堆（每区最多 3 个，故必然至少覆盖两区）、不含 4 连号。"""
    odd = sum(1 for r in reds if r % 2 == 1)
    if not 2 <= odd <= 4:
        return False
    if not bounds[0] <= sum(reds) <= bounds[1]:
        return False
    if max(zone_counts(reds)) > 3:
        return False
    return not has_run(reds, 4)


def recommend_tickets(red_stats, blue_stats, shape, count=5):
    """按评分加权抽样生成 count 注推荐号，并用同样方式选出蓝球（不放回）。"""
    rng = random.Random(secrets.randbits(64))
    bounds = (shape["sum_low"], shape["sum_high"])
    red_weights = [red_stats[n]["score"] ** 2 for n in REDS]
    blue_weights = [blue_stats[n]["score"] ** 2 for n in BLUES]
    tickets, seen = [], set()
    for _ in range(20000):
        if len(tickets) >= count:
            break
        reds = sorted(_weighted_sample(rng, REDS, red_weights, 6))
        key = tuple(reds)
        if key in seen or not _ticket_ok(reds, bounds):
            continue
        seen.add(key)
        tickets.append({"reds": reds, "blue": None})
    if len(tickets) < count:
        raise RuntimeError("约束条件下未能生成足够的推荐注数，请放宽约束条件")
    for ticket, blue in zip(tickets, _weighted_sample(rng, BLUES, blue_weights, count)):
        ticket["blue"] = blue
    return tickets


def random_tickets(count=5):
    """纯随机对照注（secrets 模块，系统熵源）。"""
    rng = random.SystemRandom()
    return [
        {"reds": sorted(rng.sample(REDS, 6)), "blue": secrets.randbelow(16) + 1}
        for _ in range(count)
    ]


# ---------- HTML 报告 ----------

CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;background:#f3f5f8;color:#1f2a37;line-height:1.55}
.wrap{max-width:1080px;margin:0 auto;padding:24px 16px 48px}
header h1{font-size:23px;margin:0 0 6px}
.sub{color:#5b6b7f;font-size:13.5px;margin:0}
.disclaimer{background:#fff4e5;border:1px solid #f0b35a;color:#8a4b00;padding:11px 16px;border-radius:10px;font-weight:700;margin:14px 0 20px;font-size:14.5px}
section{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:16px 20px;margin-bottom:16px}
h2{font-size:17px;margin:0 0 4px}
h3{font-size:14px;margin:14px 0 6px;color:#3b4a5e}
.note{color:#6b7a8d;font-size:12.5px;margin:0 0 12px}
.ball{display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;border-radius:50%;color:#fff;font-weight:700;font-size:13px;font-variant-numeric:tabular-nums;flex:0 0 auto}
.ball.red{background:linear-gradient(145deg,#e85b52,#c2382f)}
.ball.blue{background:linear-gradient(145deg,#4b8ef0,#2b62c4)}
.ball.sm{width:24px;height:24px;font-size:12px}
.tag{display:inline-block;font-size:11px;padding:1px 8px;border-radius:999px;margin-left:6px;vertical-align:middle;font-weight:600}
.tag.pick{background:#fde8e6;color:#b3352c}
.tag.ctrl{background:#e5eefc;color:#2b5fb0}
.meta-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:10px}
.meta-item{background:#f8fafc;border:1px solid #e8edf3;border-radius:10px;padding:9px 12px;min-width:0}
.meta-item .k{font-size:12px;color:#6b7a8d}
.meta-item .v{font-size:14.5px;font-weight:700;margin-top:2px;word-break:break-word}
.chart-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(430px,100%),1fr));gap:2px 28px}
.bar-row{display:grid;grid-template-columns:26px minmax(50px,1fr) auto;gap:8px;align-items:center;margin:3.5px 0}
.bar-track{background:#eef2f7;border-radius:6px;height:15px;overflow:hidden}
.bar-fill{height:100%;border-radius:6px;min-width:2px}
.bar-fill.red{background:linear-gradient(90deg,#ef8078,#d0453c)}
.bar-fill.blue{background:linear-gradient(90deg,#78aaf5,#2f6fd0)}
.bar-val{font-size:12.5px;color:#3b4a5e;white-space:nowrap;font-variant-numeric:tabular-nums}
.bar-val .muted{color:#8b9cb0}
.cols2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:4px 26px}
.om-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(92px,1fr));gap:8px}
.om-cell{display:flex;flex-direction:column;align-items:center;gap:2px;background:#f8fafc;border:1px solid #e8edf3;border-radius:10px;padding:7px 4px;font-size:11.5px;color:#6b7a8d;text-align:center}
.om-cell .cur{color:#1f2a37;font-weight:700;font-size:12px}
.om-cell.due{border-color:#f0b35a;background:#fff7ea}
.om-cell.due .cur{color:#b3352c}
.stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:10px;margin-bottom:6px}
.dist-row{display:grid;grid-template-columns:74px 1fr 96px;gap:8px;align-items:center;margin:4px 0;font-size:12.5px}
.dist-track{background:#eef2f7;border-radius:5px;height:12px;overflow:hidden}
.dist-fill{height:100%;background:#8fb3e8;border-radius:5px;min-width:2px}
.ticket{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:9px 12px;border:1px solid #e8edf3;border-radius:12px;margin:8px 0;background:#fbfcfe}
.ticket .idx{width:18px;color:#8b9cb0;font-size:13px}
.ticket .sep{color:#b9c5d3;margin:0 1px;font-weight:700}
.ticket .meta{margin-left:auto;font-size:12px;color:#7b8a9d;white-space:nowrap}
footer{margin-top:4px}
@media (max-width:560px){
  .bar-val{white-space:normal;font-size:11.5px}
  .ticket .meta{margin-left:0;width:100%;white-space:normal}
  section{padding:14px 14px}
}
"""


def _meta_item(label, value):
    return f'<div class="meta-item"><div class="k">{html.escape(label)}</div><div class="v">{html.escape(value)}</div></div>'


def _freq_chart(stats, pool, color, total):
    max_count = max((stats[n]["count_200"] for n in pool), default=1) or 1
    rows = []
    for num in pool:
        s = stats[num]
        width = s["count_200"] / max_count * 100
        pct = s["count_200"] / total * 100 if total else 0.0
        rows.append(
            f'<div class="bar-row"><span class="ball sm {color}">{num:02d}</span>'
            f'<div class="bar-track"><div class="bar-fill {color}" style="width:{width:.1f}%"></div></div>'
            f'<span class="bar-val">{s["count_200"]} 次 ({pct:.1f}%) '
            f'<span class="muted">近100 {s["count_100"]} · 近50 {s["count_50"]}</span></span></div>'
        )
    return '<div class="chart-cols">' + "".join(rows) + "</div>"


def _omission_grid(stats, pool, color):
    cells = []
    for num in pool:
        s = stats[num]
        due = s["max_omission"] > 0 and s["current_omission"] >= s["max_omission"]
        cls = "om-cell due" if due else "om-cell"
        cells.append(
            f'<div class="{cls}"><span class="ball sm {color}">{num:02d}</span>'
            f'<span class="cur">当前遗漏 {s["current_omission"]}</span>'
            f'<span>历史最大 {s["max_omission"]}</span></div>'
        )
    return '<div class="om-grid">' + "".join(cells) + "</div>"


def _dist_html(counter, label_fn, total, top_n=None):
    items = sorted(counter.items())
    if top_n is not None and len(items) > top_n:
        head = sorted(counter.items(), key=lambda kv: -kv[1])[:top_n]
        head_keys = {k for k, _ in head}
        rest = sum(v for k, v in counter.items() if k not in head_keys)
        items = sorted(head, key=lambda kv: str(kv[0]))
        if rest:
            items.append(("其他", rest))
    peak = max((v for _, v in items), default=1) or 1
    rows = []
    for key, count in items:
        label = "其他" if key == "其他" else label_fn(key)
        pct = count / total * 100 if total else 0.0
        rows.append(
            f'<div class="dist-row"><span>{html.escape(str(label))}</span>'
            f'<div class="dist-track"><div class="dist-fill" style="width:{count / peak * 100:.1f}%"></div></div>'
            f'<span class="bar-val">{count} 期 ({pct:.1f}%)</span></div>'
        )
    return "".join(rows)


def _ticket_html(tickets, tag_cls, tag_text):
    rows = []
    for idx, ticket in enumerate(tickets, 1):
        reds = "".join(f'<span class="ball sm red">{r:02d}</span>' for r in ticket["reds"])
        odd = sum(1 for r in ticket["reds"] if r % 2 == 1)
        zones = "-".join(str(z) for z in zone_counts(ticket["reds"]))
        meta = f'和值 {sum(ticket["reds"])} · 奇偶 {odd}:{6 - odd} · 三区 {zones}'
        rows.append(
            f'<div class="ticket"><span class="idx">{idx}</span>{reds}'
            f'<span class="sep">+</span><span class="ball sm blue">{ticket["blue"]:02d}</span>'
            f'<span class="tag {tag_cls}">{tag_text}</span>'
            f'<span class="meta">{html.escape(meta)}</span></div>'
        )
    return "".join(rows)


def build_report_html(bundle):
    draws = bundle["draws"]
    red_stats = bundle["red_stats"]
    blue_stats = bundle["blue_stats"]
    shape = bundle["shape"]
    total = len(draws)
    latest, earliest = draws[0], draws[-1]
    sentence = html.escape(REQUIRED_SENTENCE)

    meta_html = "".join([
        _meta_item("数据期数", f"{total} 期"),
        _meta_item("最新一期", f"{latest['code']}（{latest['date']}）"),
        _meta_item("最早一期", f"{earliest['code']}（{earliest['date']}）"),
        _meta_item("数据来源", str(bundle["source"])),
        _meta_item("缓存更新时间", str(bundle["fetched_at"])),
    ])

    freq_html = (
        "<h3>红球（1-33）近 200 期出现次数</h3>"
        + _freq_chart(red_stats, REDS, "red", total)
        + "<h3>蓝球（1-16）近 200 期出现次数</h3>"
        + _freq_chart(blue_stats, BLUES, "blue", total)
    )

    omission_html = (
        "<h3>红球遗漏</h3>"
        + _omission_grid(red_stats, REDS, "red")
        + "<h3>蓝球遗漏</h3>"
        + _omission_grid(blue_stats, BLUES, "blue")
    )

    q = shape["sum_quantiles"]
    shape_cards = "".join([
        _meta_item("和值均值", f"{shape['sum_mean']:.1f}"),
        _meta_item("和值标准差", f"{shape['sum_std']:.1f}"),
        _meta_item("和值常见区间（均值±1σ）", f"{shape['sum_low']} ~ {shape['sum_high']}"),
        _meta_item("和值分位数",
                   f"p10 {q[0.1]:.0f} · p25 {q[0.25]:.0f} · p50 {q[0.5]:.0f} · p75 {q[0.75]:.0f} · p90 {q[0.9]:.0f}"),
        _meta_item("和值范围", f"{shape['sum_min']} ~ {shape['sum_max']}"),
        _meta_item("含连号的期数",
                   f"{shape['consec_ratio'] * 100:.1f}%（{shape['consec_draws']}/{total} 期，其中 4 连号 {shape['four_consec']} 期）"),
    ])
    shape_dist = (
        '<div class="cols2">'
        '<div><h3>奇偶比（奇数:偶数）</h3>'
        + _dist_html(shape["odd_dist"], lambda k: f"{k}:{6 - k}", total)
        + "</div><div><h3>大小比（小 1-16 : 大 17-33）</h3>"
        + _dist_html(shape["big_dist"], lambda k: f"{k}:{6 - k}", total)
        + "</div><div><h3>三区分布（一区:二区:三区，最常见的 8 种）</h3>"
        + _dist_html(shape["zone_dist"], lambda k: str(k), total, top_n=8)
        + "</div><div><h3>与上期重号个数</h3>"
        + _dist_html(shape["repeat_dist"], lambda k: f"{k} 个", shape["total_pairs"])
        + "</div></div>"
    )

    recent_html = "".join(
        f'<div class="ticket"><span class="idx">{i}</span>'
        + "".join(f'<span class="ball sm red">{r:02d}</span>' for r in draw["reds"])
        + f'<span class="sep">+</span><span class="ball sm blue">{draw["blue"]:02d}</span>'
        + f'<span class="meta">期号 {html.escape(str(draw["code"]))} · {html.escape(str(draw["date"]))} · 和值 {sum(draw["reds"])}</span></div>'
        for i, draw in enumerate(draws[:10], 1)
    )
    sections = [
        f'<section><h2>数据概览</h2><p class="note">共 {total} 期，按开奖期号倒序统计。</p><div class="meta-grid">{meta_html}</div></section>',
        f'<section><h2>最近 10 期开奖记录</h2><p class="note">按最新在前排列，可用于核对下方频次与遗漏统计。</p>{recent_html}</section>',
        f'<section><h2>号码出现频次</h2><p class="note">柱长按近 200 期出现次数缩放到最大值；括号内为出现期数占比；灰字为近 100 / 近 50 期出现次数。</p>{freq_html}</section>',
        f'<section><h2>当前遗漏与历史最大遗漏</h2><p class="note">遗漏 = 连续未开出的期数，0 表示最新一期刚开出；历史最大遗漏统计自本数据窗口。橙色卡片表示当前遗漏已达到窗口内历史最大值。</p>{omission_html}</section>',
        f'<section><h2>整体形态统计</h2><p class="note">基于全部 {total} 期；重号个数对比的是相邻两期，共 {shape["total_pairs"]} 对。</p><div class="stats-grid">{shape_cards}</div>{shape_dist}</section>',
        f'<section><h2>推荐 5 注 <span class="tag pick">评分加权 + 约束筛选</span></h2><p class="note">按评分加权随机抽样生成候选，再筛掉不满足形态约束的组合：奇偶比 2:4~4:2、和值在 {shape["sum_low"]}~{shape["sum_high"]}、三区不扎堆、不含 4 连号、5 注互不相同。约束不提高任何中奖概率。</p>{_ticket_html(bundle["recommended"], "pick", "统计推荐")}</section>',
        f'<section><h2>随机对照 5 注 <span class="tag ctrl">secrets 纯随机</span></h2><p class="note">用 Python secrets 模块直接从号码池随机抽取，概率与推荐号完全相同，方便直观对比。</p>{_ticket_html(bundle["random_tickets"], "ctrl", "随机对照")}</section>',
    ]

    return (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>双色球选号分析（统计 + 娱乐）</title>"
        f"<style>{CSS}</style>"
        '</head><body><div class="wrap">'
        '<header><h1>双色球选号分析 <span class="tag pick">统计 + 娱乐</span></h1>'
        f'<p class="sub">数据期号 {html.escape(str(earliest["code"]))} ~ {html.escape(str(latest["code"]))}，共 {total} 期 · 仅供娱乐，不构成任何投注建议</p></header>'
        f'<p class="disclaimer">{sentence}</p>'
        + "".join(sections)
        + f'<footer><p class="disclaimer">{sentence}</p></footer>'
        + "</div></body></html>"
    )
