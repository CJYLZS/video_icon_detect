# 文档索引

本仓库的文档分三块：视频检测/剪辑（见根目录 [README.md](../README.md)、[AGENTS.md](../AGENTS.md)）、标题命名、发布。

## 标题

配套技能：`bilibili-title-cover`（工作区技能，位于 `.dsh/skills/bilibili-title-cover/SKILL.md`）。
技能正文是规则的事实来源，下列文档是它读取的资料。

标题的产出：不读视频画面（零额外视频成本），每期按本地结构化信号（`<MMDD>.json` 导弹信息、`战局统计.txt` 淘汰与摧毁载具数、`封面.jpg` 主视觉、`<MMDD>_bgm.mp4` 时长）四路分流，从 `基础标题库.md` 挑选真人口语精品母句（45 天以上可循环复用），过 14 天防撞查重后加前缀与集数写入 `标题.txt`。仅在某类确有缺口时按需补句：`python scripts/titles/gen_library.py --type T01`（单类型 3 轮 × 5 条，同会话串行；提示词在 `scripts/titles/prompt_lib.md`）或 `python scripts/titles/gen_titles.py`（多风格各一次，同会话串行；提示词在 `scripts/titles/prompt_all.md`），默认不做模型初筛，审核通过的句子用 `python scripts/titles/add_titles.py` 追加进 `基础标题库.md`。调用会收费，先 `--dry-run` 看请求。接口调用都走共享的 `src/icon_detect/llm/`：脚本只传 messages，模块不注入提示词；换接口或模型只改 `AMR_BASE_URL` / `AMR_MODEL`（环境变量或仓库根目录 `.env`），脚本不用动。

- [基础标题库](titles/基础标题库.md)：每期标题的唯一精品母句池，按类型分组，只存短句（可按 45 天以上周期循环复用）
- [反向标题库](titles/反向标题库.md)：六类禁用文案硬伤与反例
- [标题类型库](titles/标题类型库.md)：全号类型号（`T01`–`T20`）定义与历史真实样本，供统计脚本与入库脚本校验
- [历史标题](titles/历史标题.md)：已发布、定时与本地定稿记录（发布时间均为北京时间 GMT+8）

## 播放量分析

- [播放量分析（现状）](analytics/播放量分析.md)：当前水位、标题形态与类型口径，数据基准 2026-11-16
- [2026-11-16 播放量复核](analytics/reports/2026-11-16.md)：当次脚本原始输出

`analytics/reports/` 下每个文件是一次运行的原始输出，只对应它自己那份快照。

取数与分析脚本：`node scripts/stats/fetch_stats.mjs`（Edge 自动化 profile，`/x/web/archives` 全量分页）
把完整快照写到工作区根目录 `stats_snapshot*.json`；无登录态时用
`python scripts/stats/refresh_stats_public.py --base <旧快照> --out <新快照>` 走公开 `web-interface/view`
接口原地刷新已知 BVID（新稿用 `--extra-bvid` 补）。分析用
`python scripts/stats/analyze_stats.py --cur <快照> --prev <基线>`；类型归属与各类型最高播放用
`python scripts/stats/title_types.py --snap <快照>`；`播放量分析.md` 里其余口径（现行格式分位、
形态变量、周度、类型补列、具体动作归类、题材族、互动）用
`python scripts/stats/supplement_stats.py --snap <快照> --prev <基线>`。
`fetch_stats_cookie.mjs` + `dump_cookie_key.py` 只对 v10 cookie 有效，新版 Edge（v20）解不出。快照不默认入库。

不同日期快照的播放数不可混作同一天；播放量只用于找表达底稿，不能宣称某词必然带来高播放。

## 发布与封面

- [发布流水线说明](publishing.md)：AGY 封面美化（`bilibili-cover-polish` + `tools/cover_polish.py`）、ChatGPT 网页兜底美化与 B 站投稿（`node scripts/pipeline.mjs`）
- [候选封面说明](cover-candidates.md)：`clip` / `clip-batch` 的 JEV 候选扫描
- [封面选取工具与用法](cover-selection.md)：`bilibili-cover-select` 技能配套的总览拼图、前两天对照、入围放大与安全保存原图（`tools/cover_review.py`）

投稿工具把同级 `标题.txt` 当作**外部输入**（见 `scripts/bili_upload.mjs`），标题由上面的技能生成。

## 素材根目录（不在本仓库内）

视频素材、定稿 `标题.txt` 与投稿成片都留在素材盘，本仓库只存文档与脚本，避免与投稿源分叉：

```
F:\video_edit\final_backup\<年.月>\<MMDD>\
    ├── <MMDD>.mp4            # 第一阶段成片（集锦）
    ├── <MMDD>_bgm.mp4        # 第二阶段成片（投稿用）
    ├── <MMDD>.json           # auto-cut 片段清单
    ├── 战局统计.txt           # 结算界面提取
    ├── 标题.txt              # 本地定稿标题
    └── cover_candidates/     # JEV 候选封面
```

技能做 14 天查重时要遍历该根目录下**所有**日期目录的 `标题.txt`，不能只读 `docs/titles/历史标题.md`。

## 历史标题同步

`scripts/update_history.mjs`（Playwright，需本机 Edge 自动化 profile）比对 B 站稿件管理与 `docs/titles/历史标题.md`：

```powershell
node scripts/update_history.mjs           # 只检查（默认无头）
node scripts/update_history.mjs --fix     # 回写，写入前备份 历史标题.md.bak
node scripts/update_history.mjs --fix --debug
node scripts/update_history.mjs --headed  # 首次登录 B 站用
```

脚本从自身位置解析工作区根目录，因此必须在 `scripts/` 下运行；`--wait-login 0` 可在未登录时立即退出而不等待 180 秒。
