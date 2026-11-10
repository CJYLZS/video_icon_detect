#!/usr/bin/env node
/**
 * fetch_stats.mjs —— 只读：拉取全部稿件的标题 + 播放/互动数据，输出 JSON 快照
 *
 * 与 update_history.mjs 共用会话与取数方式（CDP 附加 → 页内重放 /x/web/archives），
 * 区别只在于本脚本保留 stat.* 字段并且**不写** 历史标题.md。
 *
 * 用途：给历史标题做「实测播放」归因（哪条短句对应多少播放），也是标题 14 天查重里
 * 「已发布 / 定时」那部分的数据源。
 *
 * 用法：
 *   node scripts/stats/fetch_stats.mjs   # 默认无头，快照写到工作区根目录 stats_snapshot.json
 *   node scripts/stats/fetch_stats.mjs --headed  # 有头（仅首次登录需要）
 *   node scripts/stats/fetch_stats.mjs --out x.json # 自定义输出路径（相对工作区根目录）
 *
 * 依赖：playwright-core（与 update_history.mjs 相同）。
 */

import { chromium } from 'playwright-core';
import { writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WORKSPACE_DIR = path.resolve(__dirname, '..', '..');
const CDP_URL = 'http://127.0.0.1:9235';
const PROFILE_DIR = path.join(process.env.LOCALAPPDATA ?? '.', 'bili-automation-profile');
const MEMBER_PAGE = 'https://member.bilibili.com/platform/upload-manager/article';
const ARCHIVES_API = 'https://member.bilibili.com/x/web/archives';

const args = process.argv.slice(2);
const HEADLESS = !args.includes('--headed');
const outIdx = args.indexOf('--out');
const OUT_PATH = path.resolve(WORKSPACE_DIR, outIdx >= 0 ? args[outIdx + 1] : 'stats_snapshot.json');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const die = (msg) => { console.error('✗ ' + msg); process.exit(1); };
const bj = (epoch) => new Date((epoch + 8 * 3600) * 1000).toISOString().slice(0, 16).replace('T', ' ');

async function getSession() {
  try {
    const browser = await chromium.connectOverCDP(CDP_URL);
    const context = browser.contexts()[0];
    if (!context) throw new Error('无浏览器上下文');
    console.log(`✓ 已附加到运行中的自动化浏览器（${CDP_URL}）`);
    return { context, launched: false };
  } catch { /* 未在运行，转入启动 */ }
  console.log(`→ 未发现运行中的自动化浏览器，按专用配置启动（${HEADLESS ? '无头' : '有头'}）…`);
  try {
    const context = await chromium.launchPersistentContext(PROFILE_DIR, {
      channel: 'msedge',
      headless: HEADLESS,
      viewport: null,
      args: ['--no-first-run', '--no-default-browser-check'],
    });
    return { context, launched: true };
  } catch (e) {
    die(`启动失败：${String(e).split('\n')[0]}`);
  }
}

async function fetchAll(context) {
  let page = context.pages().find((p) => p.url().startsWith('https://member.bilibili.com'))
    ?? context.pages()[0]
    ?? await context.newPage();

  const waitResp = page.waitForResponse((r) => r.url().includes('/x/web/archives'), { timeout: 15000 }).catch(() => null);
  await page.goto(MEMBER_PAGE, { waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {});
  const resp = await waitResp;
  const params = { status: 'is_pubing,pubed,not_pubed', ps: '50', coop: '1', interactive: '1' };
  if (resp) {
    const u = new URL(resp.url());
    for (const k of Object.keys(params)) if (u.searchParams.get(k)) params[k] = u.searchParams.get(k);
    console.log(`✓ 捕获页面自身请求参数: ${u.pathname}`);
  } else {
    console.log('⚠ 未捕获到页面请求，改用内置参数');
  }

  const items = [];
  let total = 0;
  for (let pn = 1; pn <= 20; pn++) {
    const url = `${ARCHIVES_API}?status=${encodeURIComponent(params.status)}&pn=${pn}&ps=${params.ps}&coop=${params.coop}&interactive=${params.interactive}`;
    const j = await page.evaluate(async (u) => {
      const r = await fetch(u, { credentials: 'include' });
      const t = await r.text();
      try { return JSON.parse(t); } catch { return { _http: r.status, _html: t.slice(0, 300) }; }
    }, url);
    if (j._http) die(`页内请求被拦（HTTP ${j._http}）: ${j._html}`);
    if (j.code !== 0) die(`接口错误: ${j.message ?? ''} (code ${j.code})`);
    const more = j.data?.arc_audits ?? [];
    if (pn === 1) total = j.data?.page?.count ?? 0;
    items.push(...more);
    console.log(`  pn=${pn} +${more.length}（累计 ${items.length}/${total}）`);
    if (more.length < Number(params.ps)) break;
    if (total && items.length >= total) break;
    await sleep(800);
  }

  return items
    .filter((it) => it?.Archive?.bvid)
    .map((it) => {
      const a = it.Archive, s = it.stat ?? {};
      const epoch = a.dtime || a.ptime || 0;
      return {
        bvid: a.bvid,
        title: a.title ?? '',
        pubtime: epoch,
        pubtimeBj: epoch ? bj(epoch) : '',
        state: a.state ?? 0,
        stateDesc: a.state_desc ?? '',
        view: s.view ?? 0,
        like: s.like ?? 0,
        coin: s.coin ?? 0,
        favorite: s.favorite ?? 0,
        reply: s.reply ?? 0,
        danmaku: s.danmaku ?? 0,
        share: s.share ?? 0,
      };
    })
    .sort((x, y) => x.pubtime - y.pubtime);
}

const { context } = await getSession();
const cookies = (await context.cookies('https://member.bilibili.com')).filter((c) => c.name === 'SESSDATA');
if (!cookies.length) die('未检测到登录态（SESSDATA）：先运行 `node fetch_stats.mjs --headed` 登录一次');

const arcs = await fetchAll(context);
if (!arcs.length) die('未拉到任何稿件');

writeFileSync(OUT_PATH, JSON.stringify({ fetchedAt: new Date().toISOString(), count: arcs.length, items: arcs }, null, 2), 'utf8');
console.log(`✓ 已写入 ${OUT_PATH}（${arcs.length} 条）`);
process.exit(0);
