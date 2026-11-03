#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""refresh_stats_public.py —— 无登录态刷新播放数（第三条取数通道）

背景：`fetch_stats.mjs` 需要 Edge profile（沙箱下不可写），`fetch_stats_cookie.mjs`
需要解 Edge 的 v10 cookie（新版 Edge 已改用 v20，解不出）。本脚本改走**公开稿件接口**
`https://api.bilibili.com/x/web-interface/view?bvid=<BV>`，不需要任何 cookie。

适用性限制（实测，2026-11-02）：
- 该接口的 `stat.view` 与稿件管理页完全同源（抽查 7 条，老稿差值恒为 0）；
- 它**只能取已知 BVID**，不能列稿件列表；所以本脚本的作用是把一份既有快照
  「原地刷新」，新发布但不在快照里的稿件要用 `--extra-bvid` 补。
- 未发布的定时稿返回 `code=62003`（等待发布中），保留 view=0。

用法：
    python scripts/stats/refresh_stats_public.py --base stats_snapshot_2026-10-31.json \
        --out stats_snapshot_2026-11-02.json
    python scripts/stats/refresh_stats_public.py --base x.json --out y.json \
        --extra-bvid BV1xxxx --extra-bvid BV1yyyy
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# Windows 控制台默认 GBK，打印 ✓/中文全角标点会 UnicodeEncodeError（本脚本踩过一次）
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0')
HEADERS = {'User-Agent': UA, 'Referer': 'https://www.bilibili.com/'}
VIEW_API = 'https://api.bilibili.com/x/web-interface/view?bvid='
CODE_PENDING = 62003  # 稿件已审核通过，等待发布中


def bj(epoch):
    if not epoch:
        return ''
    return datetime.fromtimestamp(epoch + 8 * 3600, timezone.utc).strftime('%Y-%m-%d %H:%M')


def query(bvid, retries=4):
    last = None
    for k in range(retries):
        try:
            req = urllib.request.Request(VIEW_API + bvid, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            time.sleep(2 + 2 * k)
    raise SystemExit('查询 %s 连续失败：%s' % (bvid, last))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', required=True, help='既有快照（提供 BVID 列表与标题）')
    ap.add_argument('--out', required=True, help='输出快照路径（相对工作区根目录）')
    ap.add_argument('--extra-bvid', action='append', default=[], help='快照里没有的新稿件，可重复')
    ap.add_argument('--sleep', type=float, default=1.1, help='请求间隔秒（默认 1.1，防止 -799）')
    args = ap.parse_args()

    with open(args.base, encoding='utf-8') as f:
        base = json.load(f)
    items = {i['bvid']: dict(i) for i in base['items']}
    for b in args.extra_bvid:
        items.setdefault(b, {'bvid': b, 'title': '', 'pubtime': 0, 'pubtimeBj': '', 'state': 0,
                             'stateDesc': '', 'view': 0, 'like': 0, 'coin': 0, 'favorite': 0,
                             'reply': 0, 'danmaku': 0, 'share': 0})

    pending, failed, moved = [], [], []
    for n, (bvid, it) in enumerate(sorted(items.items()), 1):
        j = query(bvid)
        code = j.get('code')
        if code == CODE_PENDING:
            pending.append(bvid)
            it['view'] = 0
        elif code != 0 or not j.get('data'):
            failed.append((bvid, code, j.get('message')))
            continue
        else:
            d = j['data']
            s = d.get('stat') or {}
            was_zero = it['view'] == 0
            it['title'] = d.get('title') or it['title']
            it['pubtime'] = d.get('pubdate') or it['pubtime']
            it['pubtimeBj'] = bj(it['pubtime'])
            it['view'] = s.get('view', it['view'])
            it['like'] = s.get('like', it.get('like', 0))
            it['coin'] = s.get('coin', it.get('coin', 0))
            it['favorite'] = s.get('favorite', it.get('favorite', 0))
            it['reply'] = s.get('reply', it.get('reply', 0))
            it['danmaku'] = s.get('danmaku', it.get('danmaku', 0))
            it['share'] = s.get('share', it.get('share', 0))
            if was_zero:
                moved.append(it)
        if n % 20 == 0:
            print('  %d/%d …' % (n, len(items)), file=sys.stderr, flush=True)
        time.sleep(args.sleep)

    out = {
        'fetchedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z'),
        'count': len(items),
        'source': 'public web-interface/view (refresh of %s)' % args.base,
        'items': sorted(items.values(), key=lambda x: x['pubtime']),
    }
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print('✓ 已写入 %s：共 %d 条，有播放 %d 条'
          % (args.out, len(items), sum(1 for i in items.values() if i['view'] > 0)))
    print('  仍在等待发布 %d 条：%s' % (len(pending), ', '.join(pending) or '—'))
    if moved:
        print('  本轮由 0 变为有播放 %d 条：%s'
              % (len(moved), ', '.join('%s=%d' % (m['bvid'], m['view']) for m in moved)))
    if failed:
        print('  ⚠ 取数失败 %d 条：%s' % (len(failed), failed))


if __name__ == '__main__':
    main()
