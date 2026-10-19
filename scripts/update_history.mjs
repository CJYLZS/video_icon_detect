#!/usr/bin/env node
/**
 * update_history.mjs —— 基于 Playwright 的 历史标题.md 更新脚本（不再依赖 opencli）
 *
 * 原理：
 *   1. 浏览器会话：优先 connectOverCDP 附加到已在运行的自动化专用 Edge（CDP :9235，同 bili_upload.mjs）；
 *      失败则 launchPersistentContext 按专用 user-data-dir 启动（channel:'msedge' 复用系统 Edge，
 *      登录态由浏览器自己持久化 —— 首次使用需登录一次，之后零手动操作、零扫码）。
 *   2. 登录态：context.cookies() 原生读取（httpOnly 的 SESSDATA 同样可读），无需填 cookie。
 *   3. 数据：打开创作中心「稿件管理」页，捕获页面自身发出的 /x/web/archives 请求拿到权威参数
 *      （status/ps/coop/interactive），再按 pn 分页在页面上下文里重放同名请求
 *      （同源、自动带 cookie、真实浏览器指纹，有效规避 WAF 412）。
 *   4. 时间一律转成北京时间 GMT+8（opencli 显示的是 UTC），并把表格里的旧 UTC 时间自动迁移。
 *   5. 与 历史标题.md 逐行比对：标题不一致 / 状态标注过期 / 旧 UTC 时间 / 新增稿件缺失。
 *      默认只报告；加 --fix 才回写（写入前自动备份 .bak）。
 *
 * 用法：
 *   node update_history.mjs                 # 检查模式（默认无头，不弹任何窗口）
 *   node update_history.mjs --fix           # 检查 + 回写
 *   node update_history.mjs --headed        # 有头模式（仅首次登录需要：无头下无法登录）
 *   node update_history.mjs --fix --debug   # 附加调试输出
 *   node update_history.mjs --wait-login 0  # 未登录时不等待（默认等 180 秒）
 *
 * 依赖：playwright-core（npm i playwright-core，v1.62 已验证；channel:'msedge' 无需下载浏览器）。
 *       若运行环境禁止拉起浏览器（如本机沙箱），需提权执行本脚本；connect 模式无此限制。
 */

import { chromium } from 'playwright-core';
import { existsSync, copyFileSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

// ───────────────────────── 配置 ─────────────────────────
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WORKSPACE_DIR = path.resolve(__dirname, '..');
const MD_PATH = path.join(WORKSPACE_DIR, 'docs', 'titles', '历史标题.md');
const CDP_URL = 'http://127.0.0.1:9235'; // bili 自动化 Edge 的默认端口（和 bili_upload.mjs 一致）
const PROFILE_DIR = path.join(process.env.LOCALAPPDATA ?? '.', 'bili-automation-profile');
const MEMBER_PAGE = 'https://member.bilibili.com/platform/upload-manager/article';
const ARCHIVES_API = 'https://member.bilibili.com/x/web/archives';

const args = process.argv.slice(2);
const FIX = args.includes('--fix');
const DEBUG = args.includes('--debug');
const HEADLESS = !args.includes('--headed'); // 默认无头（不弹窗）；首次登录用 --headed
const wl = args.indexOf('--wait-login');
const WAIT_LOGIN = wl >= 0 ? Number(args[wl + 1] ?? 180) : 180; // 秒

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const die = (msg) => { console.error('✗ ' + msg); process.exit(1); };

// B 站接口给 epoch 秒；北京时间 = epoch + 8h 后按 UTC 格式化，结果与机器时区无关
const bj = (epoch) => new Date((epoch + 8 * 3600) * 1000).toISOString().slice(0, 16).replace('T', ' ');
const utc = (epoch) => new Date(epoch * 1000).toISOString().slice(0, 16).replace('T', ' '); // opencli 旧格式
const esc = (s) => String(s).replace(/\|/g, '&#124;'); // markdown 表格内的 | 转义
const STATE_TEXT = { 0: '开放浏览', '-4': '通过审核，等待发布', '-6': '审核中' };
const stateText = (a) => (a.stateDesc || STATE_TEXT[String(a.state)]) ?? `状态${a.state}`;

// ───────────────────────── 1. 浏览器会话 ─────────────────────────
// 优先附加已运行的自动化浏览器（零提权）；否则按指定用户配置启动新实例（登录态持久化）
async function getSession() {
  try {
    const browser = await chromium.connectOverCDP(CDP_URL);
    const context = browser.contexts()[0];
    if (!context) throw new Error('无浏览器上下文');
    console.log(`✓ 已附加到运行中的自动化浏览器（${CDP_URL}）`);
    return { browser, context, launched: false };
  } catch { /* 未在运行，转入启动 */ }
  console.log(`→ 未发现运行中的自动化浏览器，按指定用户配置启动新实例…`);
  console.log(`  配置目录: ${PROFILE_DIR}（${HEADLESS ? '无头模式，不弹窗' : '有头模式'}）`);
  let context;
  try {
    context = await chromium.launchPersistentContext(PROFILE_DIR, {
      channel: 'msedge',
      headless: HEADLESS,
      viewport: null, // 保留窗口原生尺寸
      args: ['--no-first-run', '--no-default-browser-check'],
    });
  } catch (e) {
    die(`启动失败：${String(e).split('\n')[0]}\n  可能原因：1) 仍有窗口占用 bili-automation-profile 配置（先关闭）；` +
      `2) 当前环境禁止拉起浏览器（需提权运行，或先手动双击 start-bili-edge.cmd 再改为 connect 模式）。`);
  }
  console.log(`✓ 浏览器已启动（${HEADLESS ? '无头模式：登录态持久化后无需任何窗口' : '有头模式'}）`);
  return { browser: context.browser(), context, launched: true };
}

// ───────────────────────── 2. 登录态（httpOnly 可读） ─────────────────────────
async function waitLoginCookie(context) {
  const read = async () => (await context.cookies('https://member.bilibili.com')).filter((c) => c.name === 'SESSDATA');
  if ((await read()).length) return true;
  if (HEADLESS) die('无头模式下未检测到登录态（SESSDATA）：请先运行 `node update_history.mjs --headed` 弹出窗口登录 B 站一次，登录态持久化后即可无头运行。');
  console.log('✗ 专用浏览器里还没有 B 站登录态（SESSDATA）。');
  console.log(`  请在打开的窗口中登录 B 站（只此一次），脚本将等待最多 ${WAIT_LOGIN} 秒…`);
  const deadline = Date.now() + WAIT_LOGIN * 1000;
  while (Date.now() < deadline) {
    await sleep(3000);
    if ((await read()).length) { console.log('✓ 检测到登录成功'); return true; }
  }
  die(`等待登录超时（${WAIT_LOGIN}s）。登录后重跑本脚本即可。`);
}

// ───────────────────────── 3. 稿件接口：捕获 → 分页重放 ─────────────────────────
async function fetchAllArchives(context) {
  let page = context.pages().find((p) => p.url().startsWith('https://member.bilibili.com'))
    ?? context.pages()[0]
    ?? await context.newPage();
  if (!page.url().startsWith('https://member.bilibili.com')) {
    await page.goto(MEMBER_PAGE, { waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {});
  }

  // 3a. 捕获页面自身发出的稿件请求，取其权威参数
  const waitResp = page.waitForResponse((r) => r.url().includes('/x/web/archives'), { timeout: 15000 }).catch(() => null);
  await page.goto(MEMBER_PAGE, { waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {});
  const resp = await waitResp;
  const params = { status: 'is_pubing,pubed,not_pubed', ps: '50', coop: '1', interactive: '1' };
  if (resp) {
    const u = new URL(resp.url());
    for (const k of Object.keys(params)) if (u.searchParams.get(k)) params[k] = u.searchParams.get(k);
    console.log(`✓ 捕获到页面自身的稿件请求: ${u.pathname}${u.search.slice(0, 90)}`);
  } else {
    console.log('⚠ 15s 内未捕获到页面自身的稿件请求，改用内置参数（与稿件管理页一致）');
  }

  // 3b. 重放：同一页面上下文、同源、自动带 cookie、真实浏览器指纹
  const items = [];
  let total = 0;
  for (let pn = 1; pn <= 20; pn++) {
    const url = `${ARCHIVES_API}?status=${encodeURIComponent(params.status)}&pn=${pn}&ps=${params.ps}&coop=${params.coop}&interactive=${params.interactive}`;
    const j = await page.evaluate(async (u) => {
      const r = await fetch(u, { credentials: 'include' });
      const t = await r.text();
      try { return JSON.parse(t); } catch { return { _http: r.status, _html: t.slice(0, 300) }; }
    }, url);
    if (j._http) die(`页内请求被拦（HTTP ${j._http}）: ${j._html}\n  请在打开的浏览器中刷新页面并完成可能出现的滑块验证后重跑；或关闭专用浏览器重开（重置风控）后重新登录一次。`);
    if (j.code === -101 || j.code === -111 || j.code === -403) die('登录态无效：请在专用浏览器中重新登录后重跑');
    if (j.code !== 0) die(`接口错误: ${j.message ?? ''} (code ${j.code})`);
    const more = j.data?.arc_audits ?? [];
    if (pn === 1) total = j.data?.page?.count ?? 0;
    items.push(...more);
    if (DEBUG) console.log(`[debug] pn=${pn} +${more.length} (累计 ${items.length}/${total})`);
    if (more.length < Number(params.ps)) break;
    if (total && items.length >= total) break;
    await sleep(800);
  }
  return items
    .map((it) => it?.Archive ?? {})
    .filter((a) => a.bvid)
    .map((a) => ({
      bvid: a.bvid,
      title: a.title ?? '',
      pubtime: a.dtime || a.ptime || 0, // 定时发布取 dtime（计划时间），否则取 ptime
      state: a.state ?? 0,
      stateDesc: a.state_desc ?? '',
    }))
    .filter((a) => a.pubtime > 0);
}

// ───────────────────────── 4. 历史标题.md ─────────────────────────
// 行结构：| 时间 | 标题 | 简介 |  → split('|') 安全（标题里的 | 已写成 &#124;）
function loadRows() {
  const lines = readFileSync(MD_PATH, 'utf8').split(/\r?\n/);
  const rows = [];
  lines.forEach((line, idx) => {
    if (!/^\|(.+)\|\s*$/.test(line)) return;
    const cells = line.split('|').slice(1, -1).map((c) => c.trim());
    if (cells.length < 3) return;
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(cells[0])) rows.push({ idx, cells, kind: 'published' });
    else if (/^(待投稿|待发布)/.test(cells[0])) rows.push({ idx, cells, kind: 'local' });
  });
  return { lines, rows };
}

// ───────────────────────── 主流程 ─────────────────────────
const { browser, context, launched } = await getSession();
await waitLoginCookie(context);

const arcs = await fetchAllArchives(context);
console.log(`✓ 拉取投稿 ${arcs.length} 条，时间已按 GMT+8 渲染`);
if (arcs.length === 0) die('未拉到任何稿件，请确认专用浏览器登录的账号');
if (!existsSync(MD_PATH)) die('找不到 ' + MD_PATH);

const { lines, rows: mdRows } = loadRows();
const byBj = new Map(), byUtc = new Map();
for (const a of arcs) { byBj.set(bj(a.pubtime), a); byUtc.set(utc(a.pubtime), a); }

const diffs = [];
const matched = new Set();
for (const row of mdRows) {
  if (row.kind !== 'published') continue;
  const [timeS, titleS, descS] = row.cells;
  const a = byBj.get(timeS) ?? byUtc.get(timeS);
  if (!a) continue;
  matched.add(a);
  const titleInMd = titleS.replace(/&#124;/g, '|');
  if (titleInMd !== a.title) diffs.push({ row, type: 'TITLE', a, old: titleInMd });
  if (timeS !== bj(a.pubtime)) diffs.push({ row, type: 'LEGACY_UTC', a, old: timeS });
  const ann = (descS.match(/（([^）]+)）\s*$/) ?? [])[1] ?? '';
  const expectAnn = a.stateDesc === '开放浏览' ? '' : a.stateDesc; // 状态由接口自带的 state_desc 给出
  if (expectAnn !== null && ann !== expectAnn) diffs.push({ row, type: 'STATE', a, old: ann });
}
const toAppend = arcs.filter((a) => !matched.has(a)).sort((x, y) => x.pubtime - y.pubtime);
const orphan = mdRows.filter((r) => r.kind === 'published' && !byBj.get(r.cells[0]) && !byUtc.get(r.cells[0]));

// ── 报告 ──
const pubCount = mdRows.filter((r) => r.kind === 'published').length;
console.log('\n───────── 比对报告 ─────────');
console.log(`表格已发布行 ${pubCount} | 接口稿件 ${arcs.length} | 差异 ${diffs.length} | 表格缺失 ${toAppend.length} | 表格多余 ${orphan.length}`);
for (const d of diffs) {
  if (d.type === 'TITLE') console.log(`[标题不符 ${bj(d.a.pubtime)}]\n  表格: ${d.old}\n  实际: ${d.a.title} [${stateText(d.a)}]`);
  else if (d.type === 'LEGACY_UTC') console.log(`[UTC 旧时间 ${d.old} → ${bj(d.a.pubtime)}] ${d.a.title}`);
  else if (d.type === 'STATE') console.log(`[状态标注 ${bj(d.a.pubtime)}] 「${d.old}」→「${d.a.stateDesc === '开放浏览' ? '(无标注)' : `（${d.a.stateDesc}）`}」`);
}
for (const a of toAppend) console.log(`[表格缺失 ${bj(a.pubtime)}] ${a.title} [${stateText(a)}]`);
for (const r of orphan) console.log(`[接口无此时间 ${r.cells[0]}] ${r.cells[1]}`);

// ── 回写 ──
if (FIX && (diffs.length || toAppend.length)) {
  copyFileSync(MD_PATH, MD_PATH + '.bak');
  const touched = new Map();
  for (const d of diffs) {
    const r = d.row;
    if (d.type === 'TITLE') r.cells[1] = esc(d.a.title);
    if (d.type === 'LEGACY_UTC') r.cells[0] = bj(d.a.pubtime);
    if (d.type === 'STATE') {
      const base = r.cells[2].replace(/（[^）]+）\s*$/, '').trim();
      r.cells[2] = d.a.stateDesc === '开放浏览' ? base : `${base}（${d.a.stateDesc}）`;
    }
    touched.set(r.idx, r);
  }
  for (const [idx, r] of touched) lines[idx] = `| ${r.cells.join(' | ')} |`;
  if (toAppend.length) {
    let lastIdx = Math.max(...mdRows.map((r) => r.idx));
    for (const a of toAppend) lines[++lastIdx] = `| ${bj(a.pubtime)} | ${esc(a.title)} |  |`;
  }
  writeFileSync(MD_PATH, lines.join('\n'), 'utf8');
  console.log(`\n✓ 已回写 ${MD_PATH}（备份: 历史标题.md.bak）`);
} else if (FIX) {
  console.log('\n✓ 无需修改。');
} else {
  console.log('\n（检查模式：如需应用以上修正请加 --fix）');
}

if (launched) await context.close(); // 关掉我们启动的浏览器；connect 模式保持原窗口不动
