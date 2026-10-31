#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze_stats.py —— 播放量复核（2026-10-23 重写：快照与基准日全部参数化）

用法：
    python scripts/stats/analyze_stats.py                     # 全部小节
    python scripts/stats/analyze_stats.py --section seg,gate   # 指定小节
    python scripts/stats/analyze_stats.py --cur stats_snapshot_x.json --prev stats_snapshot.json

与旧版（2026-10-12 之前）的区别：不再把 9-01 / 9-14 / 10-08 写死在脚本里，
CUR/PREV 由命令行给定，成熟度基准日取当前快照的 fetchedAt（北京时间）。
依赖：仅标准库。
"""
import argparse
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median

CN = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[2]

# 分期边界按标题模板换代（北京时间，左闭右开）
PERIODS = [
    ('A 早期', '2026-06-03', '2026-07-08'),
    ('B 中期', '2026-07-08', '2026-07-23'),
    ('C 后期', '2026-07-23', '2026-08-21'),
    ('D1 新后缀', '2026-08-21', '2026-09-14'),
    ('D2 9月中', '2026-09-14', '2026-09-28'),
    ('D3 10月前', '2026-09-28', '2026-10-12'),
    ('D4 10月中', '2026-10-12', '2026-12-31'),
]

# 标题库条目（2026-10-23 版）→ 实测归因。只收库内文本（归一化后），变体一律记"库外"。
ENTRY_MAP = [
    ('这不比你玩的吃鸡燃', '2', 'A1-1'),
    ('吃鸡里藏了个战地', '4', 'A1-1'),
    ('不用跑图舔包', '5', 'A1-1'),
    ('没有决赛圈', '8', 'A1-1'),
    ('全程都是决赛圈', '8', 'A1-1'),
    ('半局时间都在跑图', '9', 'A1-1'),
    ('手机上居然能玩到战地的感觉', '12', 'A1-2'),
    ('不用买断', '13', 'A1-2'),
    ('三角洲的全面战场', '14', 'A1-2'),
    ('手机上也能体验端游大战场', '15', 'A1-2'),
    ('载具不无解', '16', 'A1-2'),
    ('5级新手号给对面的满编队上了一课', '18b', 'A2'),
    ('一局的击杀数顶别人十局', '23', 'A3'),
    ('单人匹配碾压满编队', '24', 'A3'),
    ('一个人的击杀数超过对面一队人', '26', 'A3'),
    ('1.931秒', '27', 'C'),
    ('无倍镜火箭筒打直升机', '28', 'A4'),
    ('一发巡航导弹能改变一局的走向', '29', 'A4'),
    ('手机上开坦克是什么体验', '30', 'A4'),
    ('哭着说别打了', '31', 'B'),
    ('分钟速通', '32', 'B'),
    ('纷纷退出游戏', '33', 'B'),
    ('全退出了', '33', 'B'),
    ('找退出按钮', '33', 'B'),
    ('一个人就是满编队', '34', 'B'),
    ('敌方终极恶梦', '35', 'C'),
    ('帧帧致命', '36', 'C'),
    ('一帧一个受害者', '37', 'C'),
    ('操作上限超出对手认知范围', '38', 'C'),
    ('节奏感拉满', '39', 'C'),
    ('单人带飞全场', '40', 'C'),
    ('一秒不停战斗到爽', '41', 'C'),
    ('全程无尿点', '42', 'C'),
    ('连杀卡点纯享', '43', 'C'),
    ('超燃连续击杀', '44', 'C'),
    ('单人在大战场全图乱杀', '45', 'C'),
]

# 题材族（用于句式/题材层面的观察，不是随机实验分组）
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
    with open(path, encoding='utf-8') as f:
        j = json.load(f)
    fetched = datetime.fromisoformat(j['fetchedAt'].replace('Z', '+00:00')).astimezone(CN).replace(tzinfo=None)
    items = []
    for it in j['items']:
        it = dict(it)
        it['dt'] = datetime.fromtimestamp(it['pubtime'], CN).replace(tzinfo=None)
        it['title_n'] = norm(it['title'])
        items.append(it)
    return fetched, items


def quant(seq, q):
    if not seq:
        return 0
    s = sorted(seq)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def desc(vs, label=''):
    if not vs:
        return (label + ' n=0').strip()
    return (f'{label} n={len(vs):2d} 中位={median(vs):6.0f} 均值={mean(vs):6.1f} '
            f'p25={quant(vs, .25):5.0f} p75={quant(vs, .75):5.0f} 最大={max(vs):6d}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cur', default='stats_snapshot_2026-10-23.json')
    ap.add_argument('--prev', default='stats_snapshot_2026-10-08.json')
    ap.add_argument('--section', default='head,seg,maturity,gate,tail,entry,family')
    args = ap.parse_args()
    sections = {s.strip() for s in args.section.split(',') if s.strip()}

    cur_at, cur = load(ROOT / args.cur)
    prev_at, prev = load(ROOT / args.prev)
    asof = cur_at
    pub = [i for i in cur if i['view'] > 0]
    for i in cur:
        i['age'] = (asof - i['dt']).days
    pprev = {i['bvid']: i for i in prev if i['view'] > 0}
    print(f'# 当前快照 {args.cur} fetchedAt={cur_at:%Y-%m-%d %H:%M}（北京时间）')
    print(f'# 基线快照 {args.prev} fetchedAt={prev_at:%Y-%m-%d %H:%M}；'
          f'{len(cur)} 条 / 已发布 {len(pub)} 条；最新已发布 {max(i["dt"] for i in pub):%Y-%m-%d}')
    print(f'# 年龄基准日 = {asof:%Y-%m-%d}')

    if 'head' in sections:
        vs = [i['view'] for i in pub]
        top = max(pub, key=lambda x: x['view'])
        rest = [v for v in vs if v != top['view']]
        dated = sorted(pub, key=lambda x: x['dt'])
        print(f'\n## 总体\n  总播放 {sum(vs)}；最高 {top["view"]}（{top["dt"]:%m-%d} {top["title"][:26]}）'
              f' 占 {top["view"] / sum(vs):.1%}；剔除后均值 {mean(rest):.0f}')
        print(f'  破千 {sum(1 for v in vs if v >= 1000)} 条；破 500 {sum(1 for v in vs if v >= 500)} 条；'
              f'<300 {sum(1 for v in vs if v < 300)} 条')

    if 'seg' in sections:
        print('\n## 分期（全部 / 满14天）')
        for name, a, b in PERIODS:
            g = [i for i in pub if datetime.fromisoformat(a) <= i['dt'] < datetime.fromisoformat(b)]
            if not g:
                continue
            mature = [i['view'] for i in g if i['age'] >= 14]
            print('  ' + desc([i['view'] for i in g], f'{name:9s}'))
            print('  ' + desc(mature, f'{"":9s} 满14天'))
            print(f'  {"":9s} 破千 {sum(1 for x in g if x["view"] >= 1000)}/{len(g)}')

        print('\n## 月度（全部 / 满14天）')
        bym = {}
        for i in pub:
            bym.setdefault(f'{i["dt"]:%Y-%m}', []).append(i)
        for m in sorted(bym):
            g = bym[m]
            print('  ' + desc([x['view'] for x in g], m))
            print('  ' + desc([x['view'] for x in g if x['age'] >= 14], '         满14天'))

        print('\n## 近两周细目（9.14 起）')
        for i in sorted([x for x in pub if x['dt'] >= datetime(2026, 9, 14)], key=lambda x: x['dt']):
            flag = '满14' if i['age'] >= 14 else f'age{i["age"]}d'
            print(f'  {i["dt"]:%m-%d} {i["view"]:6d} {flag:6s} 赞{i["like"]:3d} {i["title_n"][:44]}')

    if 'maturity' in sections:
        print(f'\n## 成熟度换算：{prev_at:%m-%d} → {asof:%m-%d} 的涨幅（按基线时的 age 分桶）')
        buckets = {}
        for i in pub:
            p = pprev.get(i['bvid'])
            if not p:
                continue
            age0 = (prev_at - p['dt']).days
            ratio = i['view'] / p['view']
            b = '0-2d' if age0 <= 2 else '3-4d' if age0 <= 4 else '5-7d' if age0 <= 7 \
                else '8-13d' if age0 <= 13 else '14-30d' if age0 <= 30 else '30d+'
            buckets.setdefault(b, []).append((ratio, p, i))
        for b in ['0-2d', '3-4d', '5-7d', '8-13d', '14-30d', '30d+']:
            rows = buckets.get(b)
            if not rows:
                continue
            rs = [r[0] for r in rows]
            print(f'  age {b:6s} n={len(rows):2d} 涨幅中位 ×{median(rs):.2f} 区间 ×{min(rs):.2f}~×{max(rs):.2f}')
        new = [i for i in pub if i['bvid'] not in pprev]
        print(f'  本轮新发布 {len(new)} 条（基线里没有）；其中满 14 天 {sum(1 for x in new if x["age"] >= 14)} 条')
        for i in sorted(new, key=lambda x: -x['view'])[:8]:
            print(f'    {i["dt"]:%m-%d} {i["view"]:6d} age{i["age"]:2d}d {i["title_n"][:40]}')

        print(f'\n## 两级成熟度对照：9月批次从 {prev_at:%m-%d} 到今天')
        sep = [i for i in pub if datetime(2026, 9, 1) <= i['dt'] < datetime(2026, 10, 1)]
        m0 = median([pprev[i['bvid']]['view'] for i in sep if i['bvid'] in pprev])
        m1 = median([i['view'] for i in sep])
        print(f'  9月 n={len(sep)} 中位 {m0:.0f} → {m1:.0f}（×{m1 / m0:.2f}）')

    if 'gate' in sections:
        print('\n## 闸门二：相对阈值（同期中位 × 0.8），仅满 14 天稿件')
        for name, a, b in PERIODS[2:]:
            g = [i for i in pub if datetime.fromisoformat(a) <= i['dt'] < datetime.fromisoformat(b) and i['age'] >= 14]
            if len(g) < 3:
                continue
            vs = [i['view'] for i in g]
            m = median(vs)
            fail = [i for i in g if i['view'] < m * 0.8]
            print(f'  {name:9s} n={len(g):2d} 中位={m:5.0f} 线={m * .8:5.0f} 判失败 {len(fail)}/{len(g)}'
                  f' = {len(fail) / len(g):.0%}')
            for i in sorted(fail, key=lambda x: x['view']):
                print(f'      {i["view"]:5d}  {i["dt"]:%m-%d}  {i["title_n"][:42]}')
        print('\n## 绝对 500 线（仅作参考，不作判定）')
        for name, a, b in PERIODS[2:]:
            g = [i['view'] for i in pub
                 if datetime.fromisoformat(a) <= i['dt'] < datetime.fromisoformat(b) and i['age'] >= 14]
            if len(g) < 3:
                continue
            print(f'  {name:9s} n={len(g):2d} <500 {sum(1 for v in g if v < 500)}/{len(g)}'
                  f' = {sum(1 for v in g if v < 500) / len(g):.0%}')
        print('\n## 基线监控（满14天中位；连两期 <400 才算渠道级问题）')
        for name, a, b in PERIODS[2:]:
            g = [i['view'] for i in pub
                 if datetime.fromisoformat(a) <= i['dt'] < datetime.fromisoformat(b) and i['age'] >= 14]
            if len(g) >= 3:
                print(f'  {name:9s} n={len(g):2d} 中位={median(g):5.0f}')

    if 'tail' in sections:
        print(f'\n## 长尾：{prev_at:%m-%d} → {asof:%m-%d} 增量前 12')
        rows = []
        for i in pub:
            p = pprev.get(i['bvid'])
            if not p:
                continue
            rows.append((i['view'] - p['view'], i['view'], p['view'], i['dt'], i['title_n']))
        rows.sort(reverse=True)
        for d, v1, v0, dt, t in rows[:12]:
            print(f'  +{d:5d}  {v0:6d} → {v1:6d}  ({dt:%m-%d}) {t[:36]}')
        tot = sum(r[0] for r in rows)
        print(f'  同批稿件共涨 {tot}；前 12 条占 {sum(r[0] for r in rows[:12]) / tot:.0%}')
        big = [r for r in rows if r[2] >= 1000]
        print(f'  基线 ≥1000 的 {len(big)} 条共涨 {sum(r[0] for r in big)}')

    if 'entry' in sections:
        print('\n## 标题库归因（7.23 起，库内文本 vs 库外）')
        rows = []
        for i in pub:
            if i['dt'] < datetime(2026, 7, 23):
                continue
            no, tier = None, '库外'
            for frag, eno, etier in ENTRY_MAP:
                if frag in i['title_n']:
                    no, tier = eno, etier
                    break
            rows.append((no, tier, i))
        byt = {}
        for no, tier, i in rows:
            byt.setdefault(tier, []).append(i['view'])
        for t in sorted(byt, key=lambda x: -len(byt[x])):
            print('  ' + desc(byt[t], t))
        print('\n  库内条目（按档位，含实测）：')
        for no, tier, i in sorted([r for r in rows if r[0]], key=lambda r: (r[1], r[0])):
            print(f'    {tier:5s} 条目{no:3s} {i["dt"]:%m-%d} {i["view"]:6d} age{i["age"]:3d}d {i["title_n"][:34]}')

    if 'family' in sections:
        print('\n## 题材族（8.21 起 D 期；满 14 天单独列出）')
        d = [i for i in pub if i['dt'] >= datetime(2026, 8, 21)]
        used = set()
        for name, pat in FAMILIES:
            g = [i for i in d if re.search(pat, i['title_n'])]
            if not g:
                continue
            used.update(i['bvid'] for i in g)
            print('  ' + desc([i['view'] for i in g], f'{name:8s}'))
            print('  ' + desc([i['view'] for i in g if i['age'] >= 14], f'{"":8s} 满14天'))
            print('  ' + '  · ' + ' / '.join(f'{i["dt"]:%m-%d}={i["view"]}' for i in sorted(g, key=lambda x: x['dt'])))
        rest = [i for i in d if i['bvid'] not in used]
        print('  ' + desc([i['view'] for i in rest], '其他     '))
        print('  ' + desc([i['view'] for i in rest if i['age'] >= 14], '         满14天'))


if __name__ == '__main__':
    main()
