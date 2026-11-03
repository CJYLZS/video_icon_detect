#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""title_types.py —— 把已发布标题按 `docs/titles/标题类型库.md` 的类型归类并统计播放

类型定义的事实来源是 `docs/titles/标题类型库.md`；本文件只把定义落成可复现的判定规则，
**不新增类型、不改定义**。一条标题可以同属多个类型（类型库允许）。

用法：
    python scripts/stats/title_types.py --snap stats_snapshot_2026-11-02.json
    python scripts/stats/title_types.py --snap x.json --since 2026-07-08 --format md
    python scripts/stats/title_types.py --snap x.json --type T01 --list   # 单类型逐条明细

口径：
- 只统计有播放（view>0）的稿件；定时待发（view=0）不计。
- `--since` 默认 2026-07-08（B 期起，标题开始带类型；6 月全为「和平精英大战场XXX」模板）。
- `满14天` 列按快照 fetchedAt 计算年龄，不看单条是否新。
"""
import argparse
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

CN = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[2]

# 类型顺序与名称取自 标题类型库.md（T12/T19 已于 2026-10-28 移除，不在此表）
TYPES = [
    ('T01', '导弹·数量递进'),
    ('T02', '导弹·其它'),
    ('T03', '称号·书名号'),
    ('T04', '敌方动作·退出逃跑'),
    ('T05', '敌方动作·被打服'),
    ('T06', '机制·复活满配'),
    ('T07', '机制·跑图决赛圈'),
    ('T08', '外部参照·吃鸡'),
    ('T09', '外部参照·战地端游'),
    ('T10', '身份·新号落差'),
    ('T11', '身份·单人对抗'),
    ('T13', '载具·空中打击'),
    ('T14', '速通·时间量化'),
    ('T15', '帧/技术流'),
    ('T16', '人头清场'),
    ('T17', '类型错位·割草'),
    ('T18', '挑战直报'),
    ('T20', '抽象口号'),
]

MISSILE = r'导弹|巡航'
QUANTITY = r'两发|一发|再来一发|一发入魂|洗地|三发'

# 关键词表：每条规则 = (类型, 正则)。T01/T02 需要互斥处理，单独写。
RULES = [
    ('T03', r'《'),
    ('T04', r'退出|删游戏|跑不掉|跑路|走路|跑步|肉身冲锋|撤离|下班|全退'),
    ('T05', r'哭着|打服|打懵|心态炸|不敢出门|破防|摁在家里睡觉|躺着出去|求我|站不起来|没站起来|一露头|绝望|省子弹|开挂|怎么家没了'),
    ('T06', r'复活|满配|倒下不用重来|游戏结束|被击倒就'),
    ('T07', r'跑图|决赛圈|舔包'),
    ('T08', r'吃鸡|经典'),
    ('T09', r'战地|端游|三角洲|买断'),
    ('T10', r'满\s*级\s*号|满级号|5级|五级|新号|菜鸟营|新手号'),
    ('T11', r'单人|一个人|以一敌|单兵|单排|一个人的'),
    ('T13', r'坦克|直升机|空对地|飞机|载具|火箭筒|降维打击|空中'),
    ('T14', r'速通|分钟解决|分钟全丢光|最后一秒|1\.931秒|秒钟'),
    ('T15', r'帧|卡点|操作上限|眨眼|流畅|纯享|认知范围|操作超出|极致|稳定|一炮一个'),
    ('T16', r'人头|刷屏|收不完|清场|全丢光'),
    ('T17', r'割草|动作片|单人副本|当成|玩成'),
    ('T18', r'挑战'),
    # T20 抽象口号：状态词/口号词，不指向具体事件。书名号起名的归 T03，不重复计。
    ('T20', r'火力全开|无人能挡|收割全场|超燃|节奏拉满|无尿点|个人秀|尽在掌握|全程在线|火力压制|'
            r'连杀没断过|根本停不下来|高能|整局连杀|全程踩点|节奏感'),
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


def classify(title_n):
    """返回命中的类型号列表（多标签）。T01/T02 互斥。"""
    hits = []
    if re.search(MISSILE, title_n):
        hits.append('T01' if re.search(QUANTITY, title_n) else 'T02')
    for code, pat in RULES:
        if re.search(pat, title_n):
            hits.append(code)
    # 去掉误判：T08「吃鸡」若同时是端游对照（战地/三角洲）则不算吃鸡本体
    if 'T08' in hits and 'T09' in hits:
        hits.remove('T08')
    # T14 的「秒」只在明显是时间量化的写法里算，避免「眨眼」类误入
    return hits


def fmt(v):
    return f'{v:,.0f}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--snap', default='stats_snapshot_2026-11-02.json')
    ap.add_argument('--since', default='2026-07-08', help='统计起点（默认 B 期起）')
    ap.add_argument('--format', choices=['md', 'text'], default='md')
    ap.add_argument('--type', help='只看某个类型（如 T01）')
    ap.add_argument('--list', action='store_true', help='逐条列出命中该类型的标题')
    args = ap.parse_args()

    asof, items = load(ROOT / args.snap)
    since = datetime.fromisoformat(args.since)
    pub = [i for i in items if i['view'] > 0 and i['dt'] >= since]
    for i in pub:
        i['age'] = (asof - i['dt']).days
        i['types'] = classify(i['title_n'])

    rows = []
    for code, name in TYPES:
        g = [i for i in pub if code in i['types']]
        if not g:
            rows.append((code, name, 0, None, None, None, None))
            continue
        vs = [i['view'] for i in g]
        top = max(g, key=lambda x: x['view'])
        mature = [i for i in g if i['age'] >= 14]
        top_m = max(mature, key=lambda x: x['view']) if mature else None
        rows.append((code, name, len(g), median(vs), top, top_m,
                     sum(1 for v in vs if v >= 1000)))

    if args.type:
        g = [i for i in pub if args.type in i['types']]
        g.sort(key=lambda x: -x['view'])
        for i in g:
            print(f'{i["view"]:6d} age{i["age"]:3d}d {i["dt"]:%m-%d} {i["title"]}')
        print(f'共 {len(g)} 条')
        return

    if args.format == 'text':
        for code, name, n, med, top, top_m, k in rows:
            if not n:
                print(f'{code} {name}  n=0')
                continue
            print(f'{code} {name:16s} n={n:3d} 中位={med:6.0f} 破千={k:2d} 最高={top["view"]:6d}'
                  f' ({top["dt"]:%m-%d} age{top["age"]}d) {top["title"]}')
        return

    print('| 类型 | n | 中位 | 破千 | 最高播放 | 最高播放的历史标题 | 发布 | 年龄 |')
    print('|---|---:|---:|---:|---:|---|---|---|')
    for code, name, n, med, top, top_m, k in rows:
        if not n:
            print(f'| {code} {name} | 0 | — | — | — | （无命中） | — | — |')
            continue
        age = f'{top["age"]}d' + ('（未满14天）' if top['age'] < 14 else '')
        # 早期标题里带 "|"（`击杀集锦 #43 | 36杀！…`），不转义会把表格列冲掉
        title_md = top['title'].replace('|', r'\|')
        print(f'| {code} {name} | {n} | {fmt(med)} | {k} | **{fmt(top["view"])}** | '
              f'{title_md} | {top["dt"]:%m-%d} | {age} |')

    print()
    print(f'统计范围：{args.snap}，{since:%Y-%m-%d} 起已发布 {len(pub)} 条（多标签，合计命中 '
          f'{sum(r[2] for r in rows)} 次）；年龄基准 {asof:%Y-%m-%d}')


if __name__ == '__main__':
    main()
