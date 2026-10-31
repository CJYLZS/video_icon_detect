#!/usr/bin/env node
/**
 * fetch_stats_cookie.mjs —— fetch_stats.mjs 的降级通道：不启动浏览器，直接调用接口
 *
 * 背景：fetch_stats.mjs 依赖 Edge（launchPersistentContext / CDP）。在受限环境下
 * Chromium 起不来（沙箱禁止 mojo 命名管道与 profile 写入）时，用本脚本取同样字段：
 *
 *   1. python scripts/stats/dump_cookie_key.py
 *      （解 DPAPI → AES key，写到 %TEMP%\bili_aes_key.b64）
 *   2. node scripts/stats/fetch_stats_cookie.mjs --out stats_snapshot_2026-10-23.json
 *
 * 原理：Edge 的 v10 cookie = AES-256-GCM(nonce12 + ciphertext + tag16)，密钥在
 * `Local State` 的 os_crypt.encrypted_key（DPAPI 保护）；明文 = 32 字节绑定头 + cookie 值。
 * 只在受控本机运行，读取的是自己的自动化专用 profile，不写回任何东西。
 */
import { DatabaseSync } from 'node:sqlite';
import { createDecipheriv } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const WORKSPACE_DIR = path.resolve(path.dirname(new URL(import.meta.url).pathname).replace(/^\/([A-Za-z]:)/, '$1'), '..', '..');
const ARGS = process.argv.slice(2);
const argOf = (k, d) => { const i = ARGS.indexOf(k); return i >= 0 ? ARGS[i + 1] : d; };
const OUT = path.resolve(WORKSPACE_DIR, argOf('--out', 'stats_snapshot.json'));
const KEY_FILE = argOf('--key-file', path.join(os.tmpdir(), 'bili_aes_key.b64'));
const PROFILE = argOf('--profile', path.join(process.env.LOCALAPPDATA ?? '.', 'bili-automation-profile'));
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0';

const die = (m) => { console.error('✗ ' + m); process.exit(1); };
const bj = (epoch) => new Date((epoch + 8 * 3600) * 1000).toISOString().slice(0, 16).replace('T', ' ');

if (!fs.existsSync(KEY_FILE)) die('缺少密钥文件 ' + KEY_FILE + '（先运行 python scripts/stats/dump_cookie_key.py）');
const KEY = Buffer.from(fs.readFileSync(KEY_FILE, 'utf8').trim(), 'base64');
if (KEY.length !== 32) die('密钥长度不是 32 字节');

const dbPath = path.join(PROFILE, 'Default', 'Network', 'Cookies');
if (!fs.existsSync(dbPath)) die('找不到 cookie 库 ' + dbPath);
const tmpDb = path.join(os.tmpdir(), 'bili_cookies_snapshot.db');
fs.copyFileSync(dbPath, tmpDb);
const db = new DatabaseSync(tmpDb, { readOnly: true });

function decrypt(enc, plain) {
  if (plain != null && String(plain).length) return String(plain);
  const buf = Buffer.from(enc ?? []);
  if (buf.subarray(0, 3).toString() !== 'v10') return '';
  const nonce = buf.subarray(3, 15);
  const ct = buf.subarray(15, buf.length - 16);
  const tag = buf.subarray(buf.length - 16);
  try {
    const d = createDecipheriv('aes-256-gcm', KEY, nonce);
    d.setAuthTag(tag);
    const pt = Buffer.concat([d.update(ct), d.final()]);
    return pt.subarray(32).toString('latin1'); // 32 字节绑定头之后才是 cookie 值
  } catch {
    return '';
  }
}

const rows = db.prepare("select host_key,name,value,encrypted_value from cookies where host_key like '%bilibili%'").all();
const usable = [];
for (const r of rows) {
  if (r.host_key !== '.bilibili.com' && r.host_key !== 'member.bilibili.com') continue;
  const v = decrypt(r.encrypted_value, r.value);
  if (!/^[\x20-\x7e]+$/.test(v)) continue;
  usable.push(r.name + '=' + v);
}
const cookieHeader = usable.join('; ');
if (!cookieHeader.includes('SESSDATA=')) die('未解出 SESSDATA，登录态可能已失效（用 --headed 重登 fetch_stats.mjs）');
console.log('✓ 解出 cookie ' + usable.length + ' 条（含 SESSDATA）');

const H = {
  'User-Agent': UA,
  Referer: 'https://member.bilibili.com/platform/upload-manager/article',
  Origin: 'https://member.bilibili.com',
  Cookie: cookieHeader,
};

const nav = await fetch('https://api.bilibili.com/x/web-interface/nav', { headers: H }).then((r) => r.json());
console.log('  nav isLogin=' + nav?.data?.isLogin + ' uname=' + (nav?.data?.uname ?? ''));
if (!nav?.data?.isLogin) die('接口判定未登录');

const items = [];
let total = 0;
for (let pn = 1; pn <= 20; pn++) {
  const url = 'https://member.bilibili.com/x/web/archives?status=' + encodeURIComponent('is_pubing,pubed,not_pubed') + '&pn=' + pn + '&ps=50&coop=1&interactive=1';
  const r = await fetch(url, { headers: H });
  const t = await r.text();
  let j;
  try { j = JSON.parse(t); } catch { die('HTTP ' + r.status + ' 非 JSON: ' + t.slice(0, 200)); }
  if (j.code !== 0) die('接口错误: ' + (j.message ?? '') + ' (code ' + j.code + ')');
  const more = j.data?.arc_audits ?? [];
  if (pn === 1) total = j.data?.page?.count ?? 0;
  items.push(...more);
  console.log('  pn=' + pn + ' +' + more.length + '（累计 ' + items.length + '/' + total + '）');
  if (more.length < 50) break;
  if (total && items.length >= total) break;
  await new Promise((res) => setTimeout(res, 800));
}

const arcs = items
  .filter((it) => it?.Archive?.bvid)
  .map((it) => {
    const a = it.Archive, s = it.stat ?? {};
    const epoch = a.dtime || a.ptime || 0;
    return {
      bvid: a.bvid, title: a.title ?? '', pubtime: epoch, pubtimeBj: epoch ? bj(epoch) : '',
      state: a.state ?? 0, stateDesc: a.state_desc ?? '',
      view: s.view ?? 0, like: s.like ?? 0, coin: s.coin ?? 0, favorite: s.favorite ?? 0,
      reply: s.reply ?? 0, danmaku: s.danmaku ?? 0, share: s.share ?? 0,
    };
  })
  .sort((x, y) => x.pubtime - y.pubtime);
if (!arcs.length) die('未拉到任何稿件');

fs.writeFileSync(OUT, JSON.stringify({ fetchedAt: new Date().toISOString(), count: arcs.length, items: arcs }, null, 2), 'utf8');
console.log('✓ 已写入 ' + OUT + '（' + arcs.length + ' 条）');
