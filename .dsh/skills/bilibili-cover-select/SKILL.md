---
name: bilibili-cover-select
description: Use when selecting a cover image for a Bilibili Peacekeeper Elite (和平精英) gameplay montage from cover_candidates, scheduling monthly cover batches with Stride-3 waves, reviewing clustered contact sheets, expanding top action clusters at 20fps, comparing neighboring covers, or saving 封面.jpg next to a video.
whenToUse: 挑选封面时协调者先用 cover_review.py schedule 生成每周导弹封面日与错位分波队列、只派发与汇总，每期一个子 agent 实际读图（动作簇总览、双向邻日对照、入围簇 20fps 逐帧放大、首选原图）；先于标题执行、不依赖 标题.txt，回报封面主体供后续定题；每个自然周指定一期必须是巡航导弹飞行画面（周六 > 周五 > 周日 > 周四 > 周三 > 周二 > 周一，导弹日用 --missile-flight 硬护栏），按视觉审美与 ChatGPT 4:3 美化适配标准选出原图并保存为同级 封面.jpg。
---

# 和平精英集锦封面选取

## 范围与事实来源

本技能负责“排波调度 → 动作簇总览 → 双向邻日查重 → 入围簇逐帧放大 → 原图核对与保存 → 用户审查”。**手动触发，不接入 clip / clip-batch，不自动美化、投稿或改标题。**

完整生产顺序为：`clip` / `clip-batch` → **选封面（`bilibili-cover-select`）** → **定标题（`bilibili-title-cover`）** → **美化封面（`bilibili-cover-polish` 或 `pipeline.mjs`）** → **投稿（`pipeline.mjs`）**。选封面不依赖、不读取 `标题.txt`，直接回报封面主体标签供后续定题。仅当用户明确声明“已有标题不改，按现有标题换封面”且同级存在 `标题.txt` 时，才把已有标题作为可选软参考（构图质量相当时优先不与标题冲突，不为迁就标题选次优图，也不压过导弹封面日规则）。

路径相对工作区根目录，不相对技能目录。当前仓库为 `D:\code\video_icon_detect`；素材通常在 `F:\video_edit\final_backup\<YYYY.MM>\<MMDD>\`（或 `<YYYY.M>`），不复制进仓库。

- 工具：`tools/cover_review.py`，Python 3.11 + Pillow，使用 `.venv\Scripts\python.exe`。
- 参数与产物：`docs/cover-selection.md`。
- 上游候选/JEV：`docs/cover-candidates.md`。候选文件名带排名、概率与采样时间；**JEV 概率是战斗画面判定置信度，不是封面审美分或点击率预测**。时间属于主成片采样网格，不是原录像或 BGM 成片时间。

## 每周巡航导弹封面与批量错位分波（协调者先跑 `schedule`）

每个自然周（**周一–周日**）必须有一期封面是**巡航导弹飞行画面**，由协调者在派发前指定，子 agent 不自行改判：

- **判断顺序**：周六 > 周五 > 周日 > 周四 > 周三 > 周二 > 周一。取该周内顺序最靠前、且同级 `<MMDD>.json` 含 `type == "missile"` 至少 1 段的日子；更靠前的日子不具备条件才顺延。
- **飞行画面窗口**：导弹段的 `output.start_sec` → `missile_ocr_end_sec`（顶部绿色「后自动引爆」文字消失即落地）。画面必须能看到导弹在飞（弹体 / 尾焰 / 第一人称俯冲视角 / 顶部倒计时），**不得用落地爆炸或发射前走位凑数**。
- **跨月/未齐周**：跨月/跨年周按自然日查找兄弟月份目录；该周仍有更高优先级日期尚未生成素材时，只用已存在日期判断并在回报中标明。一周内所有日子都没有导弹段则本周不指定，不顺延到邻周。存量已有封面的日子不回填。

批量处理整月或多日目录时，协调者先运行纯文本调度命令（零读图）：

```powershell
.venv\Scripts\python.exe tools\cover_review.py schedule "F:\video_edit\final_backup\2027.02"
# 只调度部分日期时追加 --dates
.venv\Scripts\python.exe tools\cover_review.py schedule "F:\video_edit\final_backup\2027.02" --dates 0202 0203 0204 0205
```

`schedule` 自动完成每周导弹日判定，并输出保证**同波任意两期日距 `≥ 3` 天**的并发队列：
- **Wave 0（`missile` / 必要时 `missile-2`）**：本周指定的待选导弹封面日优先落盘，让邻日可直接避让；
- **Wave 1 → Wave 3（`stride-1` .. `stride-3`）**：剩余待选日期按 `day % 3` 分波，每波内任意两期互不在 `±2 天` 查重窗口内，满血跑并发 3；任意相距 1–2 天的两期一定落入不同波次，后跑一期通过 `history.jpg` 的 `±2 天` 窗口必然看见先落盘的一期并避让。
- 每条任务自带 `overview_cmd`（导弹日自动带 `--missile-flight`）、`allow_missing_recent`（同批后续波次的预期空位，协调者写入派发提示词直接放行，不触发阻塞）与 `missing_external_recent`（不在本批计划内的真实历史断档，需转达用户确认）。

## 角色分工：协调者不读图，每期一个子 agent

| 角色 | 职责 | 明确不做 |
|---|---|---|
| 协调者（主 agent） | 运行 `schedule` 确定每周导弹日与波次、按波派发、控制并发、收回结构化回报、核对落盘文件与哈希、把结果和图片链接交给用户 | 不打开任何图像，不自己跑 overview/shortlist 复核，不替子 agent 判断画面，不退回重审已落盘的图 |
| 子 agent（一期一个） | 该期的全部读图与选图：动作簇总览、双向邻日对照、入围簇逐帧放大、首选原图核对、**自行决定并直接落盘** | 不跨期、不再派子 agent、不改标题、不美化、不上传、不重扫上游候选 |

- **按波执行 + 并发上限 3**：同一波次内同时在跑的子 agent 不超过 3 个；当前波次全部落盘后，再派发下一波（确保下一波跑 `overview` 时能读到上一波刚落盘的邻日 `封面.jpg`）。
- **子 agent 自己落盘，不回传待审**：选完直接执行 `select` 存成同级 `封面.jpg`，回报写明 `saved: yes` + `sha256`。协调者只核对文件存在、尺寸、哈希与回报一致，不重审画面、不要求重跑。
- 唯一需要停下等用户的情况：目录里已有封面（工具拒绝覆盖且不得绕过）、候选为空/坏图/排名歧义、导弹日飞行窗口内无候选、或存在**非同批计划内**的前两天真实历史断档（`missing_external_recent`）且协调者未预先授权跳过。其余一律自行判断后落盘。
- 协调者要读的只有文本：`schedule` JSON、`review.json`、`index.json`、`shortlist.json`、终端 JSON、文件大小与哈希。图片文件即使就在手边也不打开。

## 选图审美、排雷与 4:3 美化适配标准

下游封面美化（`bilibili-cover-polish` 或兜底 `scripts/chatgpt_cover.mjs`）会执行**去操作按键 + AAA 级光影/爆炸/冲击感重绘 + 不加文字**，并在落盘后**按 4:3 居中裁剪**（2360×1640 裁成 4:3 时左右各切约 3.7%）。选图必须优先挑构图骨架扎实、美化上限高的原帧：

### 正分维度（按权重从高到低）
1. **主体完整与 4:3 安全区**：核心主角（武装直升机、坦克、巡航导弹弹体、近景持枪人物）轮廓清晰完整、一眼可辨；主角与主炸点优先落在画面**中央 85% 区域**，不紧贴左右或顶部边缘以免被 4:3 裁剪切掉头尾。
2. **20fps 爆发峰值与双元素叙事**：在簇内 0.05s 连续帧里选火球/枪口焰/尾焰/碎屑刚炸开且核心锐利高亮的瞬间（优于尚未起火的平淡帧或只剩漫天灰烟的衰变帧）；有“主体 + 敌方目标/爆炸”双元素冲突优于单调独照。
3. **小图可读层次**：前景主体与背景战场明暗/景深分离（俯瞰立体视角、低机位仰拍、斜向动势），缩小到 B 站手机端封面尺寸仍轮廓分明。
4. **双向 ±2 天邻日区分**：与 `history.jpg` 中所有已落盘的黄框邻日（`D-2, D-1, D+1, D+2`）在主体（载具/步兵/直升机/导弹）、视角或主色调上拉开差异，不连着 2–3 天撞近似构图。

### 明确雷区（优先淘汰）
- **主体被遮挡或糊屏**：黑烟/火球/准星直接盖住主角，或整屏白闪、剧烈镜头甩动导致严重运动模糊。
- **画面中心干扰文字**：角落常规操作按键（摇杆/开火/切枪键）会被 ChatGPT 自动抹除，**不必扣分**；但画面中央/中上部的大块系统提示弹窗、倒地/淘汰大横幅、右下角大段提示条容易被美化器改歪或残留乱码，优先避开。
- **低信息或裁断帧**：切枪过渡、空旷跑路、纯倍镜黑框、只剩残烟不见目标、载具或人物被画幅边缘裁断。

### 导弹封面日专项标准
- 必须清晰看到导弹在飞（弹体轮廓、清晰尾焰、俯冲视角或顶部倒计时框），优先选**弹体与地面目标/海面战场同框、有纵深俯冲感**的瞬间；不用刚起飞纯天空、黑屏切镜或落地大爆炸顶替。

## 子 agent 的执行口径（每期一次）

### 读图预算（控制为 3 轮看图）
1. **第 1 轮**：`history.jpg` + 全部 `overview_*.jpg`（通常 1–3 页动作簇代表帧）。
2. **第 2 轮**：`shortlist --clusters ...` 展开 **3–5 个动作簇**（总计不超过约 24 帧 / 4 页；若某大簇帧数过多，改用 `--ranks` 取代表帧前后关键帧）。
3. **第 3 轮**：仅打开 **1 张首选原图**做最终复核（纠结时最多加看 1 张备选原图）。

禁止无目的运行 `--all` 全量平铺或反复多轮重跑 `shortlist`。

### 1. 检查输入与派发参数

确认目录、已有封面状态（已有 `封面.jpg/.jpeg/.png` 时不覆盖、不删除，立即停下回报）、封面类型（`normal` 或 `missile-flight`）以及协调者传入的 `allow_missing_recent`。

常规选封面不读 `标题.txt`；`战局统计.txt` 仅作背景参考。仅当派发明确说明“保留现有标题、按标题软参考换封面”时，才读同级 `标题.txt`。

日期默认从 `YYYY.MM/MMDD`（或 `YYYY.M/MMDD`）推断，非常规目录传 `--date YYYY-MM-DD`。历史比较以自然日原封面为准，不拿 ChatGPT 美化图替代原图对照。

### 2. 生成并查看动作簇总览与双向邻日封面

```powershell
# 常规封面日
.venv\Scripts\python.exe tools\cover_review.py overview "F:\video_edit\final_backup\2027.02\0201"
# 导弹封面日（硬护栏：仅保留 M-FLY 飞行窗口内的候选）
.venv\Scripts\python.exe tools\cover_review.py overview "F:\video_edit\final_backup\2027.02\0205" --missile-flight
```

工具自动读取同级 `<MMDD>.json` 标注 `[M-FLY]`（亮青色，导弹飞行窗口）与 `[M-HIT]`（橙红，导弹落地后段），按相邻间隔 `≤ 0.5s` 且单簇跨度 `≤ 1.0s` 聚类，每簇取 JEV 概率最高代表帧，默认 **20 张/页、4 列、480px 宽** 拼图（标签 `C02 | R1 | 8.95s (6f)`）。同时生成 `history.jpg`（3×3 网格含 `D-1..D-7` 及 `D+1/D+2`：已落盘的 `D-2/D-1/D+1/D+2` 均带黄框高亮，尚未落盘的 `D+1/D+2` 显示 `NOT YET` 且不触发阻塞）。

读取 `review.json` 与 `index.json`，用图像工具查看 `history.jpg` 与**每一张**动作簇总览拼图。仅当 `missing_previous_two_days` 中包含**不在 `allow_missing_recent` 内**的日期时停下回报阻塞。

### 3. 展开入围动作簇（20fps 逐帧精挑）与原图核对

总览锁定最佳动作簇，放大在簇内挑出 0.05s 级巅峰单帧：

```powershell
# 常规封面日
.venv\Scripts\python.exe tools\cover_review.py shortlist "F:\video_edit\final_backup\2027.02\0201" --clusters C02 C04 C07
# 导弹封面日（必须同步带 --missile-flight，保证簇号与 overview 一致并屏蔽窗口外帧）
.venv\Scripts\python.exe tools\cover_review.py shortlist "F:\video_edit\final_backup\2027.02\0205" --clusters C01 C03 --missile-flight
```

`shortlist` 生成 2 列、6 张/页、860×600/格的高分辨率对比图（可叠加 `--ranks` 补充零散帧）。查看全部入围拼图后，直接查看**首选原图**（纠结时最多加看 1 张备选），按上述审美与排雷标准核对清晰度、4:3 安全区、干扰文字与邻日差异。不要把拼图截图、缩略图或重新编码的图用作最终封面。

### 4. 原图落盘（子 agent 自行执行，不回传待审）

选定后**直接落盘**，不要只回报候选等批准；用户要求“只推荐、先别写”时才例外：

```powershell
.venv\Scripts\python.exe tools\cover_review.py select "F:\video_edit\final_backup\2027.02\0201" --rank 18
```

工具校验 JPEG 完整性，拒绝已存在的原封面，用原始字节复制并核验 SHA256。禁止绕过拒绝覆盖保护，不得改候选、裁剪或美化。落盘后把终端 JSON 的 `dest` / `dimensions` / `sha256` 原样写进回报。

## 替换已有封面（协调者执行，用户点名后）

工具不提供覆盖开关，替换靠「先移走、再重选」，全程不删除、不覆盖任何原文件：

1. 把该目录的 `封面.jpg` / `封面.jpeg` / `封面.png` 与美化产物 `封面_polished.png`、`封面_chatgpt.png`、`封面_chatgpt_raw.png`、UUID 命名 PNG **移动**到 `F:\video_edit\final_backup\.cover_backup\<YYYY.MM>\<MMDD>\`（不存在就新建）。
2. 美化产物必须一起移走：`pipeline.mjs` 的 `polishedCover()` 与 `bili_upload.mjs` 的封面池对 `封面_polished.png` / `封面_chatgpt.png` / UUID PNG 的优先级都高于 `封面.jpg`，留着会继续复用旧美化图。
3. 目录里没有 `封面*` 之后，再派子 agent 按常规流程 `select`（`history.jpg` 会自动同时对照 `D-2/D-1` 与 `D+1/D+2`，避免与前后两天撞图）。
4. 协调者核对新 `封面.jpg` 的 SHA256，并确认目录里没有旧 `封面*` 残留；`cover_candidates\`、视频、清单、`战局统计.txt` 一律不动。

若该期已有 `标题.txt`，换封面后是否重挑标题由用户决定，本技能不改标题。

## 回报格式（子 agent → 协调者）

纯文本键值块，一次一期；不要贴图片、不要贴候选全表、不要复述拼图页路径。

```
date: 2027-02-01
dir: F:\video_edit\final_backup\2027.02\0201
candidates: <候选总数>；clusters: <动作簇数>；overview_pages: <页数>；history: ok | 缺 <日期…>
shortlisted: <展开的簇与/或排名，如 C02 C04 C07 (共15帧)>
pick: rank <n> / <簇号> / <秒数>s / p=<概率> / <候选文件名>
cover_type: missile-flight | normal
subject: <封面主视觉标签，如 巡航导弹飞行 / 武装直升机空战 / 坦克炮火 / 近战火拼 / 据点爆炸，供后续定题参考>
flight_window: <命中哪个窗口，如“段1 0.0–11.13s”，普通封面写 none>
missile_evidence: <画面里怎么看出导弹在飞，普通封面写 n/a>
dest: <绝对路径，未落盘写 NONE>
dimensions: <宽>x<高>
sha256: <落盘后哈希，未落盘写 NONE>
saved: yes | no(<原因：已有封面 / 用户只要求推荐 / …>)
reasons: <2–3 条，具体到画面证据、簇内峰值对比、4:3 安全区与无遮挡>
vs_neighbors: <与已落盘的 D-2/D-1/D+1/D+2 邻日差异，历史缺失则写明>
blockers: <需要用户决定的事，没有写 none>
```

## 协调者的复核与交付

1. **只核对文本与哈希**：`dest` 存在、文件大小与 `dimensions` 与回报一致，`sha256` 用 `Get-FileHash -Algorithm SHA256 <dest>` 复算后逐字比对。不一致时如实报告该期状态，不自行打开图判断，也不重审已落盘的画面。
2. **展示不读图**：回复里用正斜杠 `file:///` Markdown 图片嵌入绝对路径，例如 `![0201 封面](file:///F:/video_edit/final_backup/2027.02/0201/封面.jpg)`，并给出可打开的完整路径。嵌入由界面渲染，协调者不需要也不得先读该文件。
3. **汇报内容**：每期一行（日期、定稿排名/簇号/时间/概率、封面主体标签、一两条理由、与邻日差异），末尾统一列出路径与哈希一致的说明。汇报是交付不是逐期审批请求。
4. **待确认项原样转达**：已有封面、外部真实历史缺失、候选为空、导弹日窗口无候选、排名歧义不由协调者拍板；这些期标为 blocked，其余继续推进。
5. **追问同类视觉问题**（“再看另一张”“这两张对比一下”“换成更近的炸点”）同样派子 agent，窄范围只给指定 2–3 张或指定动作簇；协调者仍然不读图。
6. **每周核对导弹封面**：汇报里写明本周指定日（含星期）、依据的 `type == "missile"` 段数、飞行窗口与窗口内候选数；该期回报必须是 `cover_type: missile-flight`，否则按 `saved: no` 处理并把阻塞原因转达用户。

协调者的常见越界：为写汇报先读一张“确认一下”；子 agent 跑完自己跑一遍 overview 复核；把一期的结论套到另一期；因为“只是看一眼缩略图”而破坏分工；为画面好看放过本周的导弹封面日或用落地爆炸顶替飞行画面；未等当前波次落盘就提前派发相邻波次导致同批撞图。以上都算违反本技能。

## 工具异常与可选 JEV 二筛

- 候选为空、命名异常、图片损坏、排名歧义、清单 JSON 损坏：子 agent 停止相应步骤并回报错误，不能静默漏图后宣称全部看过；协调者不得代它补看。
- 默认流程不依赖在线服务，也无需再次 JEV。只有数量特别大或总览难筛时才考虑另写二筛实验；先查看现有接口/提示词约定，不套用 OpenAI API，不启动服务或下载模型。
- 二筛必须与现有候选缓存隔离，保留原候选与逐图可追溯结果；模型只辅助排除，不代替最终视觉复核与邻日比较。未经用户授权不重跑并覆盖 `cover_candidates`。

## 已获用户认可的样例（不是固定模板）

- 1027：`cover_005_p0.8520_34.500s.jpg`。主体完整的第三人称坦克＋前方爆炸，优于排名第 1 但烟火挡住主体的图；与 1025 导弹、1026 近炮火球区分。
- 1028：`cover_058_p0.7058_17.500s.jpg`。人物近景＋左侧火焰＋右侧火花；避开与 1026/1027 相近的载具/中央大火球。
- 0201：`cover_018_p0.7058_26.750s.jpg`（20fps 半步帧）。双武装直升机立体空战同框＋敌机机头锐利火球，机身与尾翼完整在画幅内、画面无干扰提示字样，避开前两天步兵近爆与高空导弹题材。
