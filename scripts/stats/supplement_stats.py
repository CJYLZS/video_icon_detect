#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""supplement_stats.py —— 补 `analyze_stats.py` / `title_types.py` 不直接给出的口径

用于 `docs/analytics/播放量分析.md` 里这些表与清单：

- 现行格式（07-23 起）的分位、分布、失败线，以及 08-21 起现后缀子集；
- 形态变量（击杀数前缀 / 栏目后缀 / 短句长 / 书名号 / 问号 / 星期 / 发布小时）；
- 周度与月度（仅满 14 天）、07-08 起基线中位与 p75；
- 类型表补列：过 p75、满 14 天条数与中位（类型定义仍以 `title_types.py` 为准）；
- 「敌方受苦」两种写法：具体动作 / 抽象状态（互斥归类，逐条清单在输出里）；
- 题材族、空指代「这个模式」、抽象口号清单；
- 头部集中度、成熟度涨幅 ≥ ×1.10 的条目、9 月批次两级对照、<500 清单。

用法：
    python scripts/stats/supplement_stats.py --snap stats_snapshot_2026-11-16.json \
        --prev stats_snapshot_2026-11-09.json

依赖：仅标准库；`title_types.py` 必须在同目录（类型规则不在这里重复定义）。
"""
import argparse
import importlib.util
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median, mean

CN = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[2]

FORMAT_START = datetime(2026, 7, 23)   # 现行后缀口径起点
SUFFIX_START = datetime(2026, 8, 21)   # 「和平精英大战场集锦」后缀起点
BASE_START = datetime(2026, 7, 8)      # 类型与题材族统计起点
TAIL_START = datetime(2026, 8, 21)     # 题材族起点（D 期）
WEEK_FROM = datetime(2026, 8, 24)      # 周度表起点（周一起）

# 「敌方受苦」两种写法：显式归类，标题按 #NNN 编号定位。
# 互斥：命中具体动作就不再计入抽象状态。新增标题按同一原则归类后加进对应列表。
ACTION = [43, 44, 45, 48, 49, 50, 51, 53, 54, 67, 84, 97, 135, 137, 141, 166, 169, 170, 172]
STATE = [46, 47, 55, 57, 62, 70, 83, 102, 116, 118, 120, 122, 125, 126, 133, 134, 138, 148, 152, 159, 162, 163]

FAMILIES = [
    ('巡航导弹族', r'导弹|巡航'),
    ('速通族', r'速通|分钟解决战斗|一分钟'),
    ('吃鸡/端游对照', r'吃鸡|战地|端游|经典'),
    ('数字挑战直报', r'挑战|淘汰\d+|击杀\d+人'),
    ('身份/落差', r'5级|新手号|满级号|开挂|举报'),
    ('个人秀/抽象', r'个人秀|火力全开|破防专家|割草|收割'),
]


def norm(s):
    s = unicodedata.normalize('NFKC', s)
    return re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])', '', s)


def load(path):
    with open(ROOT / path, encoding='utf-8') as f:
        j = json.load(f)
    at = datetime.fromisoformat(j['fetchedAt'].replace('Z', '+00:00')).astimezone(CN).replace(tzinfo=None)
    items = []
    for it in j['items']:
        it = dict(it)
        it['dt'] = datetime.fromtimestamp(it['pubtime'], CN).replace(tzinfo=None)
        it['t'] = norm(it['title'])
        it['age'] = (at - it['dt']).days
        items.append(it)
    return at, items


def q(seq, p):
    s = sorted(seq)
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def desc(vs):
    return (f'n={len(vs):3d} 中位={median(vs):6.0f} 均值={mean(vs):6.0f} '
            f'p10={q(vs, .1):5.0f} p25={q(vs, .25):5.0f} p75={q(vs, .75):5.0f} '
            f'p90={q(vs, .9):5.0f} 最大={max(vs):5d}')


def fmt_no(t):
    m = re.search(r'#(\d+)', t)
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--snap', default='stats_snapshot_2026-11-16.json')
    ap.add_argument('--prev', default='stats_snapshot_2026-11-09.json')
    args = ap.parse_args()

    spec = importlib.util.spec_from_file_location('tt', ROOT / 'scripts/stats/title_types.py')
    tt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tt)

    asof, cur = load(args.snap)
    prev_at, prev = load(args.prev)
    pub = [i for i in cur if i['view'] > 0]
    pp = {i['bvid']: i for i in prev if i['view'] > 0}

    print(f'# 快照 {args.snap} fetchedAt={asof:%Y-%m-%d %H:%M}（北京时间）')
    print(f'# 基线 {args.prev} fetchedAt={prev_at:%Y-%m-%d %H:%M}；'
          f'{len(cur)} 条 / 已发布 {len(pub)} / 待发 {len(cur) - len(pub)}；'
          f'最新已发布 {max(i["dt"] for i in pub):%Y-%m-%d}')

    # ── 大盘 ──
    vs_all = [i['view'] for i in pub]
    top = max(pub, key=lambda x: x['view'])
    srt = sorted(vs_all, reverse=True)
    print('\n## 大盘')
    print(f'  总播放 {sum(vs_all)}；中位 {median(vs_all):.0f}；均值 {mean(vs_all):.0f}；'
          f'剔除最高后均值 {(sum(vs_all) - top["view"]) / (len(vs_all) - 1):.0f}')
    print(f'  破千 {sum(1 for v in vs_all if v >= 1000)}；破 500 {sum(1 for v in vs_all if v >= 500)}；'
          f'<300 {sum(1 for v in vs_all if v < 300)}')
    print(f'  最高 {top["view"]}（{top["dt"]:%m-%d}）占 {top["view"] / sum(vs_all):.1%}；'
          f'前 5 占 {sum(srt[:5]) / sum(vs_all):.1%}；前 {sum(1 for v in vs_all if v >= 1000)} 条占 '
          f'{sum(v for v in vs_all if v >= 1000) / sum(vs_all):.1%}')

    # ── 现行格式 ──
    fmt = [i for i in pub if i['dt'] >= FORMAT_START]
    fmt14 = [i for i in fmt if i['age'] >= 14]
    fv = [i['view'] for i in fmt]
    f14 = [i['view'] for i in fmt14]
    print('\n## 现行格式（07-23 起）')
    print(f'  全部 {desc(fv)}')
    print(f'  剔最高后均值 {(sum(fv) - max(fv)) / (len(fv) - 1):.0f}')
    print(f'  满14 {desc(f14)}')
    print(f'  满14 分布 <300 {sum(1 for v in f14 if v < 300)} · 300-500 {sum(1 for v in f14 if 300 <= v < 500)} · '
          f'500-800 {sum(1 for v in f14 if 500 <= v < 800)} · >=800 {sum(1 for v in f14 if v >= 800)}'
          f'（>500 占 {sum(1 for v in f14 if v > 500) / len(f14):.0%}）')
    line = median(f14) * .8
    print(f'  满14 中位={median(f14):.0f} 线={line:.0f} 判失败 {sum(1 for v in f14 if v < line)}/{len(f14)}'
          f' = {sum(1 for v in f14 if v < line) / len(f14):.0%}')
    suf14 = [i['view'] for i in fmt14 if i['dt'] >= SUFFIX_START]
    line2 = median(suf14) * .8
    print(f'  08-21 起后缀 满14 n={len(suf14)} 中位={median(suf14):.0f} 线={line2:.0f} '
          f'判失败 {sum(1 for v in suf14 if v < line2)}/{len(suf14)}'
          f' = {sum(1 for v in suf14 if v < line2) / len(suf14):.0%}')

    # ── 形态变量 ──
    pre = re.compile(r'^(\d+)杀!')

    def parts(t):
        m = pre.match(t)
        k = int(m.group(1)) if m else None
        rest = t[m.end():] if m else t
        s = re.search(r'【[^】]*】$', rest)
        return k, (rest[:s.start()] if s else rest), (s.group(0) if s else None)

    rows = [((i,) + parts(i['t'])) for i in fmt]
    print('\n## 形态变量（07-23 起）')
    print(f'  击杀前缀 {sum(1 for r in rows if r[1] is not None)}/{len(rows)}'
          f' = {sum(1 for r in rows if r[1] is not None) / len(rows):.0%}')
    print(f'  栏目后缀 {sum(1 for r in rows if r[3])}/{len(rows)}'
          f' = {sum(1 for r in rows if r[3]) / len(rows):.0%}；'
          f'平均 {mean([len(r[3]) for r in rows if r[3]]):.1f} 字')
    hp = sum(1 for r in rows if '和平精英' in r[0]['t'])
    hp2 = [r for r in rows if r[0]['dt'] >= SUFFIX_START]
    print(f'  含和平精英 {hp}/{len(rows)} = {hp / len(rows):.0%}；08-21 起 '
          f'{sum(1 for r in hp2 if "和平精英" in r[0]["t"])}/{len(hp2)}')
    print(f'  含地图名 {sum(1 for r in rows if re.search("荣都|沙漠绿洲|海湾基地", r[0]["t"]))}')
    sl = [len(r[2]) for r in rows]
    print(f'  短句长 中位={median(sl):.0f} 区间 {min(sl)}~{max(sl)}')

    def blen(n):
        return '0-8' if n <= 8 else '8-12' if n <= 12 else '12-16' if n <= 16 else '16+'

    def bk(k):
        if k is None:
            return '无'
        return '<40' if k < 40 else '40-49' if k < 50 else '50-59' if k < 60 else '60+'

    for name, key, order in [
        ('短句长度', lambda r: blen(len(r[2])), ['0-8', '8-12', '12-16', '16+']),
        ('击杀数前缀', lambda r: bk(r[1]), ['无', '<40', '40-49', '50-59', '60+']),
    ]:
        out = []
        for b in order:
            g = [r[0]['view'] for r in rows if r[0]['age'] >= 14 and key(r) == b]
            out.append(f'{b}: n={len(g)} 中位={median(g) if g else 0:.0f}')
        print(f'  {name}（满14天） ' + ' · '.join(out))
    for name, pat in [('书名号', r'《'), ('问号', r'[?？]')]:
        y = [i['view'] for i in fmt14 if re.search(pat, i['t'])]
        n = [i['view'] for i in fmt14 if not re.search(pat, i['t'])]
        print(f'  {name} 有 n={len(y)} 中位={median(y) if y else 0:.0f} / 无 n={len(n)} 中位={median(n):.0f}')
    wd = ['一', '二', '三', '四', '五', '六', '日']
    wk = {}
    for i in fmt14:
        wk.setdefault(wd[i['dt'].weekday()], []).append(i['view'])
    print('  星期（满14天） ' + ' · '.join(
        f'{k} {median(v):.0f}(n={len(v)})' for k, v in sorted(wk.items(), key=lambda x: wd.index(x[0]))))
    hr = {}
    for i in fmt:
        hr.setdefault(i['dt'].hour, []).append(i['view'])
    print('  发布小时 ' + ' · '.join(f'{k}:00 n={len(v)}' for k, v in sorted(hr.items())))

    # ── 周度 / 月度 / 基线 ──
    print('\n## 周度（满14天，周一起）')
    wkm = {}
    for i in pub:
        if i['age'] < 14:
            continue
        wkm.setdefault((i['dt'] - timedelta(days=i['dt'].weekday())).date(), []).append(i['view'])
    for d in sorted(wkm):
        if d >= WEEK_FROM.date():
            print(f'  {d:%m.%d} 周 n={len(wkm[d])} 中位={median(wkm[d]):.0f}')
    print('\n## 月度（满14天）')
    bym = {}
    for i in pub:
        if i['age'] >= 14:
            bym.setdefault(f'{i["dt"]:%Y-%m}', []).append(i['view'])
    for m in sorted(bym):
        print(f'  {m} n={len(bym[m])} 中位={median(bym[m]):.0f}')
    base = [i for i in pub if i['dt'] >= BASE_START]
    bv = [i['view'] for i in base]
    b14 = [i['view'] for i in base if i['age'] >= 14]
    p75 = q(bv, .75)
    print('\n## 基线（07-08 起已发布）')
    print(f'  n={len(bv)} 中位={median(bv):.0f} p75={p75:.0f}；满14 n={len(b14)} 中位={median(b14):.0f}')

    # ── 类型表补列 ──
    print('\n## 类型表补充（07-08 起，类型定义取 title_types.py）')
    un = [i for i in base if not tt.classify(i['t'])]
    print(f'  多标签命中合计 {sum(len(tt.classify(i["t"])) for i in base)} 次；未归类 {len(un)} 条')
    print('  | 类型 | n | 中位 | 破千 | 过p75 | 满14n | 满14中位 |')
    for code, name in tt.TYPES:
        g = [i for i in base if code in tt.classify(i['t'])]
        if not g:
            continue
        gv = [i['view'] for i in g]
        m14 = [i['view'] for i in g if i['age'] >= 14]
        over = sum(1 for v in gv if v > p75)
        print(f'  | {code} {name} | {len(g)} | {median(gv):.0f} | '
              f'{sum(1 for v in gv if v >= 1000)} | {over}/{len(g)} = {over / len(g):.0%} | '
              f'{len(m14)} | {median(m14) if m14 else 0:.0f} |')

    # ── 具体动作 / 抽象状态 ──
    print('\n## 具体动作 / 抽象状态')
    for nums, name in [(ACTION, '具体动作'), (STATE, '抽象状态')]:
        g = [i for i in base if fmt_no(i['t']) in nums]
        miss = set(nums) - {fmt_no(i['t']) for i in g}
        if miss:
            print(f'  (!) 未匹配 {sorted(miss)}')
        gv = [i['view'] for i in g]
        over = sum(1 for v in gv if v > p75)
        print(f'  {name} n={len(gv)} 中位={median(gv):.0f} 均值={mean(gv):.0f} '
              f'破千={sum(1 for v in gv if v >= 1000)} 过p75 {over}/{len(gv)}'
              f' = {over / len(gv):.0%} 最低={min(gv)}')
        g14 = [i['view'] for i in g if i['age'] >= 14]
        print(f'    满14 n={len(g14)} 中位={median(g14) if g14 else 0:.0f}'
              f' 破千={sum(1 for v in g14 if v >= 1000)}/{len(g14)}')
        for i in sorted(g, key=lambda x: x['view']):
            print(f'    {i["view"]:6d} {i["dt"]:%m-%d} age{i["age"]:3d}d {i["t"][:46]}')

    # ── 题材族 / 空指代 / 抽象口号 ──
    print('\n## 题材族（8.21 起）')
    d = [i for i in pub if i['dt'] >= TAIL_START]
    used = set()
    for name, pat in FAMILIES:
        g = [i for i in d if re.search(pat, i['t'])]
        used.update(i['bvid'] for i in g)
        gv = [i['view'] for i in g]
        m14 = [i['view'] for i in g if i['age'] >= 14]
        print(f'  {name:10s} n={len(g):2d} 中位={median(gv):5.0f} 破千={sum(1 for v in gv if v >= 1000)} '
              f'过p75={sum(1 for v in gv if v > p75):2d} 满14n={len(m14):2d} '
              f'满14中位={median(m14) if m14 else 0:.0f}')
    rest = [i for i in d if i['bvid'] not in used]
    rv = [i['view'] for i in rest]
    rm = [i['view'] for i in rest if i['age'] >= 14]
    print(f'  其他       n={len(rest):2d} 中位={median(rv):5.0f} '
          f'破千={sum(1 for v in rv if v >= 1000)} 过p75={sum(1 for v in rv if v > p75)} '
          f'满14n={len(rm):2d} 满14中位={median(rm) if rm else 0:.0f}')
    print('  逐条：' + ' / '.join(
        f'{name}=' + '<'.join(f'{i["dt"]:%m-%d}:{i["view"]}' for i in sorted(
            [x for x in d if re.search(pat, x['t'])], key=lambda x: x['dt']))
        for name, pat in FAMILIES))

    print('\n## 空指代「这个模式」（07-23 起）')
    for i in sorted([x for x in pub if x['dt'] >= FORMAT_START and '这个模式' in x['t']], key=lambda x: x['dt']):
        print(f'  {i["view"]:5d} {i["dt"]:%m-%d} {i["t"][:44]}')
    print('\n## 抽象口号（07-23 起）')
    for i in sorted([x for x in pub if x['dt'] >= FORMAT_START
                     and re.search('无人能挡|收割全场|火力全开|火力压制', x['t'])], key=lambda x: x['dt']):
        print(f'  {i["view"]:5d} {i["dt"]:%m-%d} {i["t"][:44]}')

    # ── 余量 ──
    print('\n## 成熟度极端项（基线 → 现在，涨幅 ≥ ×1.10）')
    for i in pub:
        p = pp.get(i['bvid'])
        if not p or p['view'] == 0:
            continue
        age0 = (prev_at - p['dt']).days
        b = ('0-2d' if age0 <= 2 else '3-4d' if age0 <= 4 else '5-7d' if age0 <= 7
             else '8-13d' if age0 <= 13 else '14-30d' if age0 <= 30 else '30d+')
        r = i['view'] / p['view']
        if r >= 1.10:
            print(f'  {b:6s} ×{r:.2f} {p["view"]:5d} → {i["view"]:6d} age0={age0}d '
                  f'{i["dt"]:%m-%d} {i["t"][:38]}')
    sep = [i for i in pub if datetime(2026, 9, 1) <= i['dt'] < datetime(2026, 10, 1)]
    if sep:
        m0 = median([pp[i['bvid']]['view'] for i in sep if i['bvid'] in pp])
        m1 = median([i['view'] for i in sep])
        print(f'  9 月批次 n={len(sep)} 中位 {m0:.0f} → {m1:.0f}（×{m1 / m0:.2f}）')

    print('\n## 现行格式满14天 <500')
    low = sorted([i for i in fmt14 if i['view'] < 500], key=lambda x: x['view'])
    for i in low:
        print(f'  {i["view"]:5d} {i["dt"]:%m-%d} {i["t"][:44]}')

    print('\n## 未满 14 天 / 待发')
    for i in sorted([x for x in pub if x['age'] < 14], key=lambda x: x['dt']):
        print(f'  {i["dt"]:%m-%d} {i["view"]:6d} age{i["age"]:2d}d {i["title"]}')
    for i in sorted([x for x in cur if x['view'] == 0], key=lambda x: x['dt']):
        print(f'  待发 {i["dt"]:%m-%d} {i["title"]}')

    # ── 互动 ──
    print('\n## 互动')
    for lo, hi, name in [(0, 300, '0-300'), (300, 500, '300-500'), (500, 800, '500-800'),
                         (800, 1500, '800-1500'), (1500, 10 ** 9, '1500+')]:
        g = [i for i in pub if lo <= i['view'] < hi]
        if g:
            print(f'  {name} n={len(g)} 赞/播 {sum(i["like"] for i in g) / sum(i["view"] for i in g):.2%}')
    tot = {k: sum(i[k] for i in pub) for k in ('view', 'like', 'reply', 'favorite', 'share')}
    print(f'  合计 {tot}')
    print(f'  最高 赞{top["like"]} 评{top["reply"]} 藏{top["favorite"]} 转{top["share"]}')

    xs = [i['view'] for i in pub]
    ys = [i['like'] / i['view'] for i in pub]

    def rank(v):
        order = sorted(range(len(v)), key=lambda k: v[k])
        r = [0] * len(v)
        for pos, k in enumerate(order):
            r[k] = pos
        return r

    rx, ry = rank(xs), rank(ys)
    n = len(xs)
    d2 = sum((rx[k] - ry[k]) ** 2 for k in range(n))
    print(f'  Spearman(赞/播, 播放) = {1 - 6 * d2 / (n * (n * n - 1)):.2f} (n={n})')


if __name__ == '__main__':
    main()
