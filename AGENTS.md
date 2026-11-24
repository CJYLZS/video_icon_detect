# AGENTS.md — 和平精英击倒图标检测

## Environment

- **Python 3.11** (`.python-version`). Use `uv` to manage the virtual environment and dependencies:
  ```
  uv venv .venv --python 3.11
  uv pip install -r requirements.txt
  ```
- **Windows-only**. Paths use `\` separators. Shell is PowerShell.
- **Bundled FFmpeg** at `tools/ffmpeg-8.1.1-essentials_build/bin/` (`src/icon_detect/constants.py`). Do not rely on system ffmpeg/ffprobe.

## 文档规则（强制）

**所有文档只描述现状，不描述历史。** 覆盖本文件、`README.md`、`docs/**/*.md`，以及代码注释与 docstring。

- 写**现在是什么**：当前实现、当前规则、当前口径、当前数据。读者照文档做事，得到的就是当前行为。
- 不写"过去是什么、现在改成了什么"：不出现 `以前 / 原来 / 之前 / 曾经 / 旧实现 / 旧方案 / 已改为 / 现在改成 / 本轮 / 上一轮 / 回滚` 这类叙述，不写变更日志、版本演进、事故复盘、轮次对比、迁移记录。
- 需要防回退时写**禁令 + 后果**，不写故事：
  - 不写"旧实现用亮度比找切镜会退化，所以改成了 OCR"；
  - 写"落地切镜只用 OCR 文字消失判定；改用亮度比会在落地后的多次切镜处失配，BGM 迟到约 3.9s"。
- 数据类文档只给**当前口径下的读数**，注明快照文件与基准日；不给"上次多少、这次多少"。
- 例外只有一种：`docs/analytics/reports/<日期>.md` 是按日期命名的运行留档，只放当次脚本原始输出与口径，不写叙述、不写与前一轮的差异、不与其他留档互相引用。
- 改到哪一段就把那一段写成现状：既不新增历史叙述，也不保留旧的。

## Entrypoint

Single CLI: `python main.py <subcommand>`

| Command | Purpose |
|---|---|
| `extract` | Export frames from video |
| `export-icons` | Re-export frames listed in `*_icon.jpg` outputs |
| `template` | Build binary template from a full-frame screenshot |
| `train` | Train optional CNN classifier |
| `infer` | Run detection on video or frame directory |
| `clip` | Detect kills → montage → **auto-cut + BGM synth（默认开启）**，每视频一个输出目录 |
| `clip-batch` | Batch the full pipeline across all videos in a dir |
| `auto-cut` | Auto speed-ramp edit + BGM synth from a clip manifest JSON (`src/icon_detect/autocut/`) |
| `classify-dir` | CLS-only classification on a directory of images (`tools/classify_dir.py`) |

## Project structure

```
video_icon_detect/
├── main.py                          # Thin CLI entrypoint (adds src/ to sys.path)
├── src/icon_detect/                 # Main package
│   ├── constants.py                 # All path/algorithm constants (merged from paths.py + scatter)
│   ├── llm/                         # 共享 LLM 调用层：端点配置（config）+ chat 客户端（client）
│   ├── detection/                   # Detection core
│   │   ├── roi.py                   # ROI crop, binarize, template match (ZNCC + binary similarity)
│   │   ├── classifier.py            # CNN binary classifier (ConvNet on binarized ROIs)
│   │   ├── infer.py                 # Detection pipeline loop + InferConfig/FrameDetection dataclasses
│   │   └── missile.py               # Cruise missile OCR (RapidOCR on green text region)
│   ├── video/                       # Video I/O
│   │   ├── source.py                # FFmpegSource (pipe decode) + FrameSource (OpenCV) + load_bgr
│   │   ├── index.py                 # ffprobe PTS index builder/cache (VideoPtsIndex)
│   │   ├── sampling.py              # Frame-sampling plan from time ranges and FPS targets
│   │   └── extract.py               # Frame export to disk (ffmpeg or FFmpegSource)
│   ├── montage/                     # Highlight montage
│   │   ├── planner.py               # Hit grouping, interval merging, ClipPlan, save_ranges_json/save_clip_manifest
│   │   ├── beats.py                 # BPM 拍组网格：倍速推导 + 片段补长量化（不重叠/不越界）
│   │   ├── exporter.py              # ffmpeg segment extraction, concat export, run_clip orchestration
│   │   └── layout.py                # 主流程输出布局（每视频一个目录三件套）+ 缓存判断纯函数
│   ├── autocut/                     # auto-cut：变速剪辑 + BGM 合成
│   │   ├── manifest.py              # 同名 JSON 清单解析 + ffprobe 媒体信息（fps/采样率）
│   │   ├── cut_button.py            # 尾部"返回大厅(N秒)"倒数 OCR 截断点检测
│   │   ├── landing.py               # 导弹落地切镜检测（"后自动引爆"文字消失的第一帧，未检出回退片段结尾）
│   │   ├── summary.py               # 结算界面战局统计提取（积分/淘汰 + 不定字段 -> 战局统计.txt）
│   │   ├── render.py                # filter_complex 构造（帧号/样本坐标）+ ffmpeg 执行
│   │   └── pipeline.py              # AutoCutPlan 编排（检测 -> 计划 -> 渲染）
│   ├── cli/                         # CLI layer
│   │   ├── parser.py                # argparse builder (build_parser + _add_* helpers)
│   │   └── handlers.py              # All cmd_* command handlers + main() entrypoint
│   └── utils/                       # Utilities
│       ├── progress.py              # Terminal progress bar
│       └── preview.py               # ROI preview export (cropped + binarized debug images)
├── tools/                           # Standalone utility scripts (add src/ to sys.path)
│   ├── classify_dir.py
│   ├── cover_review.py              # 封面候选总览拼图/入围放大/安全保存（入选源）
│   ├── profile_infer.py
│   └── visualize_thresholds.py
├── tests/                           # pytest test suite
│   ├── conftest.py                  # sys.path setup
│   └── test_cli_modes.py            # CLI mode flag tests (16 tests)
├── scripts/                         # 发布/封面/标题同步（Node，手动触发）
│   ├── pipeline.mjs                 # 补封面 -> 投稿 组合入口
│   ├── chatgpt_cover.mjs            # ChatGPT 网页版美化封面
│   ├── bili_upload.mjs              # B 站投稿（读同级 标题.txt，缺失即失败）
│   ├── update_history.mjs           # 拉取 B 站稿件管理，回写 docs/titles/历史标题.md
│   ├── stats/                       # 播放量取数与分析
│   │   ├── fetch_stats.mjs          # Edge/CDP 拉全部稿件统计 -> stats_snapshot*.json
│   │   ├── fetch_stats_cookie.mjs   # 降级通道（解 profile cookie 直连接口，仅 v10 cookie 有效）
│   │   ├── dump_cookie_key.py       # 解 Local State 的 DPAPI 密钥（配合上一个）
│   │   ├── refresh_stats_public.py  # 无登录态：公开 view 接口原地刷新既有快照（+ --extra-bvid 补新稿）
│   │   ├── title_types.py           # 18 个标题类型归属 + 各类型最高播放标题（读 标题类型库.md 的定义）
│   │   ├── supplement_stats.py      # 补报表：现行格式分位/形态变量/周度/类型补列/动作归类/题材族/互动
│   │   └── analyze_stats.py         # 分期/成熟度/闸门/档位/题材族报表（快照与基准日参数化）
│   ├── bgm_loop.py                  # 换曲子时把 BGM 拼长（尾部补静音凑满小节 + 响度对齐）
│   └── titles/                      # 标题库扩库（Python，手动触发）
│       ├── gen_titles.py            # 五型扩库出句：prompt_all.md 五种各一次（`--ban` 填禁用词行，`--review` 才加初筛；产物只进库）
│       ├── gen_library.py           # 单类型扩库出句：单个类型 3 轮 × 5 条，同会话串行；只出候选、不写库
│       ├── add_titles.py            # 审核通过后把短句追加进 基础标题库.md（归一化去重、拒绝超长）
│       ├── prompt_all.md            # 五型扩库提示词库（按 `# 类型名` 分段）
│       └── prompt_lib.md            # 建库提示词库（按 `# T01 类型名` 分段，一次一种）
├── docs/                            # 说明与标题资料（索引见 docs/README.md）
│   ├── publishing.md                # 封面生成 + 投稿流水线
│   ├── cover-candidates.md          # JEV 候选封面扫描
│   ├── titles/                      # 标题类型库 / 基础标题库 / 反向标题库 / 历史标题
│   └── analytics/                   # 播放量分析 + reports/
├── .dsh/skills/bilibili-title-cover/SKILL.md   # 标题命名技能（工作区技能）
└── template/                        # Template & classifier resources
    ├── knockdown_bin.png / knockdown_gray.png / knockdown_color.jpg
    ├── knockdown_meta.json
    └── icon_classifier.pt           # Trained CNN weights (gitignored)
```

## Architecture notes

- **Package-based project** — all core logic lives in `src/icon_detect/`. The root `main.py` is a thin entrypoint that adds `src/` to `sys.path` and calls `icon_detect.cli.handlers.main()`.
- **Detection pipeline**: `video/sampling.py` (frame plan) → `detection/infer.py` (loop) → `detection/roi.py` (template match) + `detection/classifier.py` (CNN). Three modes:
  1. **Classifier-only** (default, `cls_only=True`)
  2. **Template + Classifier** (`--use-classifier`, both must pass)
  3. **Template-only** (`--template-only`)
- **ROI constants** in `constants.py`: the icon is expected at 50% X, 55.5% Y of frame, ~4%×3% of frame size. Binary threshold is **205**.
- Default match threshold: **0.75**, default classifier threshold: **0.8**.
- **Video seeking** relies on `video/index.py` — builds an ffprobe PTS index cached to `output/video_index/` keyed by file path + mtime + size. Stale cache = wrong results if video file changes but index isn't rebuilt.
- **Frame source** (`video/source.py`) 有两条管道，都按帧号顺序读、跳过中间帧：
  - `FFmpegSource`：搬整帧（bgr24），只在需要整帧的地方用（`infer` 画框/导出命中帧、`tools/profile_infer.py`）。
  - `RoiPipeSource`：`-filter_complex` 把判定要用的 ROI 竖直拼成一条窄带（击倒图标，`--missile` 时再加导弹绿字），管道里没有整帧。主流程（`clip`/`clip-batch`）走这条：一期 500s 素材的判定阶段由此从 ~300s 降到 ~85s。
  - **判定阶段不要改回整帧管道**：2360×1640@60fps 的源每解码帧 11.6MB，全帧管道一期要搬 340GB 以上，管道带宽（实测 1.28GB/s）成为瓶颈，比解码本身慢 4~5 倍（实测整帧 37.3s vs ROI 10.1s / 60s 窗口）。ROI 窄带每帧 0.1~0.2MB，此时才落在解码地板上。
  - ROI 矩形取 `roi.even_rect`（把 `detect_roi_rect` 对齐到偶数并夹在画面内）：yuv420p 上 ffmpeg 的 `crop` 会自己把奇数偏移挪到偶数，画面静默平移 1px。整帧路径的 `crop_detect_roi` 用同一个函数，所以两条路径判定的是同一块像素。
  - 管道内的帧号与 `config.indices` 一一对应（顺序读、按帧号跳过），`--fps` 只影响采样帧数；判定命中帧的帧号直接来自清单，不需要按管道输出顺序反推。
  - **主流程默认 `--fps 60`**（`constants.DEFAULT_SAMPLE_FPS`）：解码成本按解码帧算、与采样率无关，采样只增加逐帧计算（500s 素材整片判定：10fps 77s、30fps 81s、60fps 95s），换来击倒图标起点误差 ≤16.7ms（源为 60fps，即逐帧覆盖）。**不要为了省时间降采样**：降采样会让击倒起点和导弹文字的起止帧都变粗。
  - **分类器按批前向**（`classifier.classifier_probs`，`CLASSIFIER_BATCH=32`）：逐帧单样本前向的时间几乎全花在调用开销上（实测 0.53ms/帧 vs 批量 32 张 0.15ms/帧），判定循环先攒够一批再算，判定口径与逐帧完全相同（单测比对概率差 <1e-5）。
  - **导弹 OCR 走线程池**（`MISSILE_OCR_BATCH=32`、`MISSILE_OCR_WORKERS=4`）：OCR 单帧 ~5.3ms，4 线程 2.84ms/帧；**每帧都判定，不跳帧**——降采样会让"后自动引爆"的起止帧漏掉，落地切镜锚点（`missile_ocr_end_sec`）跟着漂。
  - 判定顺序与 `config.indices` 一致：批处理只是把同一批的 `FrameDetection` 攒齐再吐，读不出来的帧仍原位返回 `None`。
- **Frame source 的方向**: `FrameSource`（OpenCV）只用于抽帧目录与需要定位的零散帧；`CAP_PROP_ORIENTATION_META` 只在这条路径上处理。
- **Missile text OCR** (`detection/missile.py`) runs RapidOCR on a green-tinted ROI looking for "后自动引爆".

## auto-cut

`python main.py auto-cut --video <clip.mp4>` — needs the clip manifest JSON (same stem, `.json`) written by `clip`; test assets: `data/output_with_missile_start.{mp4,json}`, `data/output_without_missile_start.{mp4,json}`, `data/0911.{mp4,json}`.

Behavior (spec: `auto-cut.md`):
1. Splits video at the JSON `tail` segment start (fallback: last 20s). Front part plays at `--speed`, tail at original speed.
   - **Speed is normally derived, not passed.** When the manifest carries a `beat` block (written by stage 1 from `--bpm`), `plan_autocut` uses `beat.speed` and ignores the default; `speed=None` in the signature means "prefer the manifest". Resolution order: explicit `--speed` → `manifest.beat.speed` → `DEFAULT_SPEED` (1.45, kept only for old manifests without a `beat` block). See `## 节拍量化` below for why.
2. OCR-scans the tail for the "返回大厅(N秒)" countdown button; the first frame showing `--cut-value` (113) and everything after it are cut. Countdown start value varies per video (~111–120), so the target is matched by value, not by position. Confirmation = **3 consecutive frames** reading `<= target` (`STABLE_RUN`), searched forward up to `REFINE_HORIZON_SEC` (15s) from the coarse hit — coarse hits can be fade-in misreads (real case: "120秒" fade-in read as "1"/"20"), and the true 113 may appear seconds later. **Never fall back to the coarse-hit frame when no stable run is found** — falling back cuts six seconds early at 120 (measured on 0901/0911/0916/1002/1013/1025). Audit note: trim end is exclusive, so a correct cut's LAST visible frame shows the previous second's value (usually 114, sometimes tail of 115 in a 1.5s window) — values 115–120 or fragments like "20" at the end mean an early cut.
3. BGM (`data/bgm.wav`, replace with `--bgm none`) aligns to frame 0, or to the missile-landing camera cut when segments[0] is a missile segment. 入场点在本阶段扫描成片得出（清单里的 `missile_landing_sec` 是第一阶段的读数：在片头那段的编码副本上按同一判据量出来的落地，只为定片头垫片；本阶段在整条成片上再量一次，两者差 >0.2s 会打日志，以成片为准）。 **落地切镜 == "后自动引爆"文字消失的第一帧**（`landing.py`，`method="ocr-vanish"`）：导弹飞行时顶部一直挂着绿色倒计时，落地切到第三人称时这行字消失，所以这是因果同源的信号，不是代理特征。扫描窗口 = `[锚点 - LOOKBACK_SEC(1.5s), 锚点 + pad_after]`，锚点 = 清单里的末次 OCR 命中（`missile_ocr_end_sec`）；判据 = **连续 `OCR_ABSENT_CONFIRM`(8) 帧无文字**，取该连续段的第一帧（OCR 漏检真实存在，1204 实测 `T.T.TTTT...T.....` 有孤立漏检；**段内连续漏检最长 5 帧**——1113/1119/1125/1129 实测，判据取 3 会在这类漏检处提前 4~61 帧触发，BGM 早进 0.07~0.68s，取 8 全部吃掉）。窗口内根本没见到文字时放宽到整个导弹片段重扫一次；见过文字但一直到末尾都还在（真没切镜）则回退到窗口末尾（`method="suffix-end"`）。
   - **不要退回暗角比 + 帧差那一套**（“四角/中心亮度比”判瞄准镜视图 + 连续 3 帧退出 + 帧差峰值精化），两个致命问题：①**落地后还会连续切好几次镜**（1203 输出里 7.5/9.7/11.6/12.3s 各一次，1204 五次），从后往前或按“任意一次低→高跳变”去找，先撞上的一定是后面那几次，BGM 会迟到约 3.9s；②阈值型状态机在光照/烟雾下会漂，需要 PERSIST/预滚一堆补丁。
   - 实测（成片轴 → 输出轴，对比最终成片里暗角消失的真实位置）：1202 11.050s→7.610s（真值 7.700）、1203 10.900s→7.507s（真值 7.500）、1204 11.584s→7.978s（真值 8.100）、1201 11.184s→7.702s、1205 10.884s→7.495s。
   - **窗口不能锚在片段末尾**：节拍量化会改片段长度（默认在段后插一段"下一击的铺垫"垫片、必要时并入后一段；末段还会把尾段起点后移），窗口跟着末尾走就会把真正的切镜推出窗口（1202 真实切镜在段内 4.9s；按全尾补算，窗口起点会被推到 11.8s）。锚点用末次 OCR 命中才与量化解耦。
4. Original audio is kept at its loudness (`amix normalize=0`, `alimiter` only for peak safety); BGM fades out over the last `--fade-sec` (15s). The suffix value travels through the manifest so stage 2 matches stage 1's configured pads: `save_clip_manifest` writes `missile_pad_after_sec` (only when `--missile` is on), `load_manifest` reads it back (**do not drop this line**: without it `--missile-pad-after` silently has no effect on stage 2, since `plan_autocut` only ever sees `None` and falls back), and `plan_autocut` resolves it as manifest value → explicit param → `constants.MISSILE_PAD_AFTER` (old manifests lack the field). A value that is missing, non-numeric, or `<= 0` stays `None` and falls back. `has_audio` (source has an audio track) and `has_bgm` (a second `-i` input exists) are **independent** flags in `build_filter_graph`: `--bgm none` on a video with audio keeps the original audio unmixed (`[fa]anull[aout]`) and must never emit `[1:a]`, or ffmpeg aborts with "Invalid file index 1 in filtergraph description".

Rendering performance & fade (learned from real renders — do not regress):
- Encoding defaults to `h264_nvenc -preset p5 -cq 18` + `-hwaccel cuda` when nvenc is available (RTX cards: 109s source → 77s 成片实测 36.3s wall，p7 要 47.5s 而两份成片帧数/时长完全一致、互相 PSNR 48.8dB；libx264 同片会打满 CPU 数分钟)。`--cpu` forces libx264, `--gpu` errors if nvenc is missing. 档位选择与实测见 `montage/exporter.py`、`## 主流程`：**不要退回 p7**。
- Fade-out is NOT `afade` alone: built-in curves fail perceptually (`tri` linear drops only -5dB at midpoint — inaudible for the first half; `exp` hits silence at ~2/3 of the window). Actual shape = dB-linear ramp via `volume=volume='if(lt(t\,ST)\,1\,pow(10\,-RATE*(t-ST)/20))':eval=frame` (60dB over the fade window, constant -4dB/s at 15s) + `afade=t=out:st=end-1:d=1` for the final digital-zero ramp. Fade window always ends at output end and clamps to the full clip when the clip is shorter than `--fade-sec`.

Coordinate-system rules (learned from real renders — do not regress):
- Source mp4s are multi-segment AAC stream-copy concatenations. Video is trimmed by **frame index** (`trim=start_frame/end_frame`); audio is **resynced to container pts first** (`aresample=SR:first_pts=0`) and only then trimmed by **sample count** (`atrim=start_sample/end_sample`).
  - **Never use `asetpts=N/SR/TB` on the source audio.** Each concat boundary carries a truncated packet duration marking that segment's AAC priming/padding samples as discardable. Container pts is the authority and matches video (0831.mp4: container audio 215.723s vs video 215.700s, 23ms apart), but the decoder emits all 1024 samples/frame (217.223s, 1.4995s more). `asetpts=N/SR/TB` rebuilds the timeline from decoded frame ordinals, keeping those discardable samples, so audio falls progressively behind as boundaries accumulate — 0831.mp4 had 91 truncated packets (66126 samples) and measured **1.36s of A/V drift at the end**, in sync at the start. `aresample`'s resync drops/pads to container pts; measured drift is zero across 20 probe points. Treat container pts as the authority: assuming it drifts is exactly what produces the 1.36s offset.
- `afade` st and BGM `atrim` end must use the **output** timeline (front segment shrinks by 1/speed); BGM delay = landing_sec / speed.


## 主流程（clip / clip-batch）

`clip` / `clip-batch` 已集成 auto-cut，默认开启，全流程一条命令：

```
python main.py clip --video <raw.mp4>                    # 默认采样 60fps，输出 output/clips/<stem>/
python main.py clip-batch --input-dir data/test/input --output-dir data/test/output
```

输出布局（`montage/layout.py`）—— 每个输入视频一个独立目录，内含视频、清单、统计与候选封面：
- `<stem>.mp4` 第一阶段成片（击杀集锦，自动剪辑前）
- `<stem>_bgm.mp4` 第二阶段成片（按 BPM 拍组变速 + 尾部倒数截断 + BGM 合成）
- `<stem>.json` 片段清单（auto-cut 的同名 JSON）
- `战局统计.txt` 结算界面提取的模式/结果/积分/淘汰/不定字段
- `cover_candidates/` 对同名主成片执行 JEV 筛选得到的候选帧；JEV 未启动时提示并跳过。人工挑选一张放到视频同级目录命名为 `封面.jpg` 后，可手动运行 `scripts/pipeline.mjs` 做 ChatGPT 美化/投稿

关键规则（不要回退）：
- **缓存默认开启**：第一阶段成片+清单同时存在才跳过检测导出（只 mp4 无 json 视为不完整，会重跑）。`--force` 忽略全部缓存强制重做。候选扫描独立缓存，源文件或配置变化后自动重扫；旧结果完成替换时归档。
- **第二阶段缓存看渲染配方标记，不只看文件存在**（`montage/layout.py`）：成片渲染时把 `autocut-v<N>;speed=..;[bpm=..;beats=..;base=..;]cut=..;fade=..` 写进 mp4 的 `comment` metadata（`-metadata comment=`），`autocut_cached` 用 ffprobe 读回比对，不一致就自动重做。
  - `AUTOCUT_RECIPE_VERSION` 是手工维护的常量：**滤镜语义或片段长度规则每次实质变更都要 +1**，否则旧成片会被误判为可复用。当前 v10；v1~v9 的成片一律判为过期。
  - v10 的实质变更：第一阶段补「片头相位垫片」让击杀踩 BGM 重拍，且清单里新增 `missile_landing_sec`（第一阶段在片头编码副本上量的落地时刻，用于定片头垫片；BGM 入场仍在成片上重扫）。
  - 参数部分覆盖 `--speed`/`--cut-value`/`--fade-sec` 变更；**有 `beat` 段时还要覆盖 `bpm`/`beats`/`base`**——三者决定第一阶段量化出的片段长度，speed 只是它们的推导结果，只比 speed 无法区分"换了 BPM 但倍速碰巧相同"。补长策略只认清单里的 `beat.pad`（`pad=…`），写入侧 `AutoCutPlan.recipe` 与比对侧 `handlers._stage_recipe` 必须同源；清单没有这个字段（v7 之前的清单）就两边都不写，**不要拿本次命令行的默认值顶上**——旧垫片内容会被标成新策略，缓存从此一直命中。`--beat-pad` 要生效必须先重跑第一阶段（`--force`）让清单写下新的 `pad`。
  - 主流程侧走 `handlers._stage_recipe(vo)`：倍速按该视频的清单算（无节拍信息回退 `DEFAULT_SPEED`），cut_value/fade_sec 用 `inspect` 取 `plan_autocut` 的签名默认值，**不要在别处硬编码**（改了默认值而比对仍用旧值 = 静默失配）。
  - 无标记的历史成片 `read_recipe_tag` 返回 `None`，一律视为过期。
  - **还要求成片不比集锦旧**（`cut.stat().st_mtime < clip.stat().st_mtime` 即重做）。配方标记只描述渲染参数，第一阶段重跑会按新的检测/量化结果重写 `<stem>.mp4`，标记却可能分毫不动（bpm/pad/speed 都没变）。只比标记的话，"挪走清单强制重检测"这类操作会让二阶段静默留在旧集锦剪出来的成片上；比 mtime 能兜住所有"一阶段重跑了"的路径，不必手动删 `_bgm.mp4`。
- **容错**：批量模式下单视频第一阶段失败不中断后续视频；第二阶段失败只告警，保留已生成的集锦。
- 编码加速对两阶段统一生效：`--gpu`/`--cpu` 三态覆盖（互斥），默认自动检测 nvenc → `h264_nvenc` + `-hwaccel cuda`。
- **分段导出按段并行**（`montage/exporter.py`，`EXPORT_WORKERS=4`）：段与段的源区间互不重叠、彼此无依赖，一段就是一个独立 ffmpeg 进程，线程池直接并发跑（等子进程不占 GIL）；分发按段长从长到短，避免收尾只剩一段长活在单路上。nvenc 走 4 路（显卡 2 个编码引擎、驱动允许 8 个并发会话），**libx264 固定串行**（每进程已吃满 CPU 线程，多开只会抢核）。实测 41 段 / 277.6s 源（1125）：p5 下单路之外 2 路 54.9s、4 路 44.5s、6 路 42.9s，比串行 p7（151.7s）快 3.4 倍。切片编码档位是 **p5**（不是 p7）：同段 30.75s@cq18 实测 p7 16.8s / PSNR 47.06 / SSIM 0.9920、p6 9.8s / 47.03、p5 9.8s / 47.40 / 0.9925、p4 7.1s / 47.17 / 0.9920——档位之间画质差在噪声内，p7 只是慢 1.7 倍；`-rc-lookahead 0`/`-multipass` 关不关都不变（ffmpeg 里 multipass 默认就是 disabled），瓶颈是 p7 自带的分析工具。
  - 并发数只跟编码器有关（`_worker_count`）：nvenc 4 路、libx264 1 路。**不要为了省内存把并发调到 1**，那等于回到串行。
  - 切片仍按 `-r <fps> -fps_mode cfr` 输出：实测与 `-fps_mode passthrough` 帧数/时长完全一致（1628/1845 帧两段都相同）、速度也无差别，保留 cfr 保证成片是恒定帧率。
  - 拼接仍是 `-c copy` + concat 列表，**不要改成重新编码**：分段已经是目标编码、帧率、分辨率，重编只会多一遍全片编解码。
- `-o/--output` 与 batch 的 `--output-dir` 现在是**根目录**语义（其下建 `<stem>/` 子目录）；`--meta-json`/`--meta-dir`、`--segments-dir` 仍可选叠加。
- **尾段去重（导弹区间盖住片尾时不要回退）**：尾段 = 源视频最后 `TAIL_APPEND_SEC`(20s)，由 `append_video_tail` 唯一承载。`build_clip_plan` 的顺序是：**先丢弃越界导弹**（`drop_missiles_overlapping_tail`）→ **再截击倒段**（`trim_ranges_overlapping_tail` 截到尾段起点，整段落在尾段内的直接删掉）→ **再节拍量化** → **最后追加尾段**。不这么做的话，同一段源画面会在前段（倍速）和尾段（原速）各播一次，表现为前段刚播完画面又倒回重放（实测导弹区间盖住片尾时倒回近 20s）。
  - 导弹与击倒的处理不同：导弹**整段丢弃**（截出来的半截导弹没内容），击倒**截到尾段起点**（裁剪不丢画面，被裁掉的部分正好由尾段覆盖）。
  - **击倒图标与导弹重叠时，合并后的类型取导弹**（`merged_range_type`，不是 `mixed`）。现实来源基本只有一个：导弹落地那一下正好打出击倒（实测 1118：击倒 824.000~824.300 落在导弹 819.6~823.6 + 4s 后垫内，飞弹补的击杀）。图标就在导弹段画面里，不需要为它单独留一段；标成 `mixed` 会漏过上面的丢弃逻辑（只认 `missile`）、被 trim 成半截并补不齐拍组。`merge_overlapping_clip_ranges` 与 `quantize_sequence` 的合并分支共用这个判定。
  - **开头的前置导弹副本只在"不越界"时不参与裁剪**：auto-cut 靠清单首段区间（`manifest.missile_span`）找落地切镜，截断它会让 BGM 对齐退化成 `suffix-end`。击倒裁剪只作用于"原位"片段（合并后的正文），前置副本在裁剪之后才拼上；但**尾段去重要对它同样生效**——副本越界时也会像正文那份一样整段丢弃（见下条），两份都丢，否则只丢一份照样重复播放。
  - 量化把尾段起点后移时，`append_video_tail` 必须用**实际**尾段长度（`index.duration_sec - tail_start`），否则缩短不会生效。
  - 统计口径：`ClipPlan.tail_trimmed_segments`/`tail_trimmed_sec`、`tail_dropped_missiles`、`tail_shortened_sec`、`tail_start_sec`，写入 `--meta-json` 的 `summary.tail_overlap_trimmed_segments`/`tail_overlap_trimmed_sec`，并在规划阶段打印。
- `--no-autocut` 只关闭 BGM 自动剪辑，统计和候选扫描仍执行；`--no-cover-candidates` 关闭候选扫描。标题生成、网页 ChatGPT 美化和上传均保持手动触发；发布工具优先读取同级 `封面.jpg`。组合入口和安全投稿规则见 `docs/publishing.md`。
- **战局统计提取**（`autocut/summary.py`，独立于 auto-cut 阶段、有自己的缓存）：在尾段 0.5s 粗扫结算界面。识别特征 = 左上角含"模式"（如"突破模式—荣都战场"）+ 左下角 logo 模糊命中（美术字 OCR 常读作"平精美"，按 和平/平精/精英 双字匹配，举报/GAME 兜底）。统计块 ROI 约x[0.20,0.52] y[0.24,0.66]，按 OCR 几何行分组 + x 邻近配对解析；固定字段 积分/淘汰 的值在标签下一行，不定字段标签值同行。**必须解析出 积分/淘汰 之一才接受该帧**——结算流程有统计页→战绩表格页多页，表格页同样带模式/logo 特征，会误触发。已知限制：rec 偶发丢数字（"0点"读作"点"），放大也救不回，如实输出。值格里混进被读成数字的图标时按空白切段取数字最多的一段（骷髅图标读作"3"、整格"3 87"→87）；输出的是屏幕读数，不猜真值。
- **地图白名单纠错**：`summary.KNOWN_MAPS`（当前：荣都战场/沙漠绿洲/海湾基地，新图追加即可）。模式串按连字符（`-—－一`，OCR 常把 — 读作一）切出地图名，difflib 相似度对齐到白名单最近项（实测"茶都战场"→"荣都战场"）；相似度 <0.4 视为未知地图保留原样。
- **OCR 引擎陷阱（不要回退）**：`detection.missile._get_ocr()` 是 `Global.use_det=False` 的**纯识别**引擎，只适合单行文本（倒数按钮/模式名/logo 单行 ROI）。多行文本块必须用 `autocut/summary._get_stats_engine()`（det+rec 完整管线），否则整图返回空。
- 集锦导出的分段临时目录固定在 `output/tmp/kill_clips_*`（同盘 + 受限环境通常禁写平台 temp）。**不要用 `tempfile.mkdtemp`/`TemporaryDirectory`**：其 0o700 权限会让子进程 ffmpeg 打开目录内文件被拒（Permission denied）；用普通 `mkdir` + uuid 目录名，用完 `rmtree`。


## 节拍量化（BPM 拍组，`montage/beats.py`）

画面切换踩不上拍子，是因为片段长度来自检测（2.8s / 4.9s / 15.7s…），和 BGM 的拍点无关。这里把每段量化成**整数个拍组**，倍速由 BPM 精确推导。

**基本公式**（`--bpm` / `--beats` / `--beat-base` 三个参数，全部有默认值）：

```
quantum(输出) = beats * 60 / bpm           # 一个拍组的输出长度
base_sec(源)  = 一个拍组对应的源片段长度     # 缺省取 --fixed-duration-frames/--output-fps = 2.8s
speed         = base_sec / quantum = base_sec * bpm / (beats * 60)
```

- 默认 `--bpm 90`（`data/bgm.wav` 实测 90.00 bpm，全程恒定）；`--beats 4`、`base_sec 2.8` -> `speed = 1.05`，一个拍组 2.666667s。倍速只作为推导结果存在，**不要手写**；`DEFAULT_SPEED`(1.45) 只在没有 `beat` 段的清单上兜底。
- **BGM 素材**（`data/bgm.wav`）：44.1 kHz / 16 bit / 立体声，472.000s = 708 拍 = 177 小节。拼法 = 原曲（`data/bgm_src.wav`，90.00 bpm、155.504s = 58.314 小节）原样播完，尾部补 **1.829s 数字静音**凑满最后一个小节（每段 157.333s = 236 拍 = 59 小节），再从头接一遍，共 3 段。接缝前 1.83s 是 100% 全零、接缝前 50ms 的 |Δx| 为 0，接缝后 50ms 最大 0.148（低于全局 p99.9 的 0.290），无爆音；段长是整数拍、整数小节，拍相位不漂。原曲首样本非零（+0.137/-0.104），每段开头加 5ms 余弦淡入。整体响度 **-15.30 LUFS**、真峰 -4.70 dBFS（增益 -5.40 dB）。比 `data/bgm_old.wav` 的 -13.8 LUFS 低 1.5 dB：这首被压得更狠（30–60Hz 能量占比约 47%，旧曲约 24%；1–5kHz 也存在感翻倍），同 LUFS 下听感明显更满、成片混音真峰会冲到 +1.4 dBFS，降 1.5 dB 后落在 0 dBFS 以内。成片时长超过 472s 才会出现 BGM 放完，`render.py` 用 `apad,atrim` 裁到输出时长，不循环。
- `base_sec` 不能写死：它跟 `--fixed-duration-frames` 联动，改了固定时长倍速必须跟着变。`--bpm 0` 关闭量化。
- **重拍对齐（片头相位垫片，`planner.apply_head_phase_pad`）**：切点落在拍组边界、击杀落在段首后 2.0s（= 2.857 拍），两者只有一个是"踩在重拍上"的那个，要踩重拍的是**击杀**。做法是不动 BGM 入场点（导弹落地那一刻），只在**片头末尾**补一段垫片，把整条拍组网格平移到"击杀 ≡ 重拍"的相位上。
  - 重拍网格原点 = 落地切镜（BGM 从这里进场）+ `BGM_DOWNBEAT_SEC`（0.6527s，`data/bgm.wav` 第一个重拍在素材内的位置），周期 = `BGM_BEATS_PER_BAR`(4) × 一拍 = 一小节 = 2.666667s，**与拍组等长**，所以补一次、后面每段的击杀都在重拍上；拍组不是小节整数倍时（`grid_matches_bar` 为假）只有第一次击杀踩得上。换 BGM 必须重测这两个常量。
  - 垫片长度由 `head_phase_pad(...)` 解：`(片头+垫片+击杀偏移)/speed ≡ 落地/speed + 重拍相位 (mod 一小节)`，取 `0 ≤ p < 一小节`。0101 实测补 **0.302s**（片头 31.933s、第一阶段估的落地 11.150s、第二阶段成片重扫 11.167s），38 个量化单元的击杀相对重拍偏差 **≤16ms**；切点因此落在第 2 拍后 0.079s。
  - 垫片源区间按"先紧贴 `anchor`（片头里与正文第一段连续那串画面的起点）往前、不够再紧贴后面各段起点往前、最后用最长空闲区"的顺序取（`beats.head_pad_pieces`），取过的区间立刻记为占用，所以多段拼接也不重叠、不压到任何一段上；源里凑不够就如实少补（`ClipPlan.head_pad_sec` 小于需要的量）。
  - **垫片插在 `anchor` 那一串之前**：取点就是这串的起点，垫片结尾正好接上它，画面上"铺垫 → 击杀"一路连贯。**不要插在这一串之后**（正文第一段之前）：那样先播完这一串、再倒回垫片起点重播一遍，同一段铺垫放两次（0102 实测倒回 1.55s、0101 倒回 0.30s）。插点也不越过片头最后一份导弹副本——清单首段必须还是导弹，否则落地锚点废掉；紧跟的那串只补那次相位，事后核对成片帧序：片头段（副本之后的垫片串）源时间必须单调递增。
  - 只动这一处边界：正文各段的源区间、长度、击杀在段内的位置全部不变，BGM 入场点也不变；垫片是 `type="lead"`，不计入 `clip_count`。
  - **正文里的导弹片段靠量化自己回正，不靠片头垫片**：导弹段不补（自然长度），它的零头由紧跟其后的那段 `lead` 尾补吃掉，于是**下一个单元的起点仍落在拍组网格上**——1201–1231 与 0101 共 31 份清单实测，非垫片正文段起点脱离网格 0 处。片头垫片只负责把整条网格平移一次相位。
  - **两种会让网格从中间断开的情况**（片头垫片修不了，只能报警）：导弹接导弹整段不补（`missile_run_unpadded`）、某段补不齐（`unfilled`）。`run_clip` 用 `beats.grid_breaks` 逐段核对起点相位，出现漂移会打印「有 N 处片段起点脱离拍组网格」并把前几处点名——看到就得查那一期。
  - **导弹落地那一下不踩重拍**：只有击倒击杀按 `pad_before` 的固定偏移踩重拍；导弹段保持自然长度，它的落地切镜落在小节里的哪个位置不受控。
  - 落地切镜在**第一阶段**量：把片头那段按导出的同一套参数切成一份编码副本，在上面跑第二阶段那个函数（`exporter._scan_head_landing` → `landing.detect_missile_landing`，判据同样是"连续 8 帧无文字的第一帧"）。量不到（文字挂到片段末尾、没切镜）才退回解析值"末次导弹 OCR 命中 + 1 帧"（`exporter._estimate_missile_landing`）。值写进清单 `missile_landing_sec`（成片时间轴），既用来定垫片长度，也供第二阶段比对。
    - **必须在编码副本上量**：检测阶段的 ROI 窄带管道和成片上的整帧 OCR 不是同一条像素路径，末次命中会多算 5 帧（0103 实测 ROI 侧 743 帧、成片侧 738 帧），落到拍组上是 83ms 相位差。0103 改量副本后击杀偏差 79ms → 16ms。
    - **扫描帧率取整数**（`_probe_frame_rate` = `round(source_fps)`，切片就是 `-r round(source_fps)`）：源的实际平均帧率常是个零头（0103 实测 59.8038），拿它当扫描帧率会把第 739 帧算成 12.357s，而 60fps 成片里是 12.317s——又是 40ms 相位差。
    - 第二阶段仍在成片上重扫"文字消失"当权威值；两边同一条判据、同一段编码像素，读数差 ≤1 帧，`missile_landing_sec` 与实测差 >0.2s 的告警基本不再出现。
  - **没有导弹的期也补垫片**（`ClipPlan.head_count == 0`）：BGM 从片头 0s 进场，`landing_sec` 传 0，垫片插在整条集锦最前面，网格原点就是 0。不补的话击杀恒定位在 `kill_offset/speed`（1.905s）处，一小节里踩不到任何一拍——0106/0109/0110/0111/0120/0125 实测偏 1252ms。
  - **不要在源视频上重扫落地切镜**：源片段长，`FrameSource` 在长片上的定位与成片不一致——0103 实测成片第 730 帧对应源帧 25477，而按清单 `start_frame` 推应该是 25537（差 60 帧），扫出来的就是"文字早没了"的错帧。0101 同理：源上扫出 10.48s、成片上扫出 11.19s，而 ffmpeg 抽帧核对视觉真值是"525.30s 还有文字、525.70s 已切镜"，落在成片那一侧；用源上那个值会让 BGM 早进 0.68s。第一阶段量落地时切的是**片头那一段**的编码副本（17s 左右、cfr），不是整条源。
- **量化必须发生在第一阶段**（`build_clip_plan`，`trim_ranges_overlapping_tail` 之后、`append_video_tail` 之前）。第二阶段拿到的是拼好的成片，段间紧邻、没有源画面可取，补长只能在源视频上重新取帧。
- **默认借"下一段开头之前的那一截"（`--beat-pad borrow`）**：某段差 `need` 秒时，从**下一段起点之前**取出 `[下一段起点-need, 下一段起点]`，作为一段垫片接在**本段之后**播放。本段自身起止都不动（击杀位置不变），借来的那截紧贴下一段——播放上是连续的，于是补出来的时长变成**下一击的走位/开镜**，而不是击杀之后盯着空镜。
  - 空档（本段末尾 → 下一段起点）不足 `need` 时借不到（再往前会撞上本段自己的画面）-> **并入下一段**重新量化，再和再下一段做同样的事（可以连锁），这就是"合并两个片段成一个、继续往下算"；
  - **下一段是导弹片段时不借**：改回"接在本段结尾之后"（与 `tail` 同一条路径，统计记 `导弹前尾补`）。导弹片段的开头是发射前的走位/开镜、属于它自己的起手，借给前一段等于把导弹的起手剪掉；片头那份副本（`quantize_isolated`）的 `next_type` 是导弹时同理。空档连尾补也不够时仍按上一条并入下一段；
  - **导弹接导弹时两样都不补**（本段与下一段都是导弹，统计记 `导弹连排不补`）：既不往后补、也不向下一段借，整段保持自然长度并脱拍。往后补吃的是这一枚炸完之后的画面（和本段重复），向下一段借吃的又是另一枚的起手；两枚导弹连排本身就是连续飞行画面，硬凑拍组只会在中间插进不相干的一截。片头导弹副本 + 正文第一段是导弹就属于这一类（`quantize_isolated` 直接原样返回）；
  - **垫片不是独立一段**（清单里 `type="lead"`，`ClipPlan.clip_count` 不计它）：源区间与本段不连续，导出时必须单独切一刀，但记账上属于前一段的补长；
  - **为什么不会影响下一段**：这 `need` 秒记在前一段名下，下一段的源区间、长度、击杀在段内的位置（2.8s 片段恒为段首后 2.0s / 71%）全都不变，起点照样落在拍组边界上；垫片与下一段源时间连续、播放无缝，所以多出来的时长实际上就是"下一段开头"的画面。**不要**为了省这一刀把垫片并进下一段的区间（那会把下一段撑成非整数拍组，节奏才真的错位）；
  - **切点**：本段结尾（本段 → 垫片）是单元内切点，落在拍点之前——本段自然长度本来就不是整数拍组，这正是要补的原因；单元之间（下一段起点）仍精确落在拍组上。代价只是"跳进下一击铺垫的那一刀提前了 `need` 秒"；
  - 末段没有下一段可借 -> 只能把这 `need` 秒接在本段结尾（吞掉尾段开头），随后**尾段起点后移、尾段变短**（`ClipPlan.tail_shortened_sec`）；这也解释了统计里的"尾补"只剩末段那 2 段；
  - `--beat-pad tail`：把补长直接接在本段结尾后面、击杀之后是空镜，只作对照；
  - **不要**把补长做成本段起点前移（会吃掉上一击打完到本击之间的画面，且击杀在段内位置从 2.0s 漂到 2.0~4.4s），也**不要**让垫片越过下一段起点（那会和下一段重复播同一段画面）。
- **对齐只许加长，绝不截短**（唯一例外是单段 2.8s 归一化）。补不齐就保持原长并标记 `unfilled`，由调用方处理；**不要**为了对齐去砍片段尾部——导弹的看点是落地那一下，砍掉等于没内容。
- **末段补不齐时缩短尾段**：把尾段起点后移 `need` 秒、从没有倍速的尾段里让出空间，让这一段留在倍速段落内（`ClipPlan.tail_shortened_sec`）。`need` 按"当前长度离下一个拍点的差"算。让出量恒小于一个拍组（最大一档 2.8s），尾段不会缩没。
  - 实现细节：末段先被标成 `unfilled`（借不到），调用方把尾段起点后移后**从头重跑一遍量化**（用 `pre_quant` 副本，避免把已插进去的垫片当成新片段）；第二遍右边界变宽，末段才会往右补上这 `need` 秒。
- **与尾段重叠的导弹片段整段丢弃**（`drop_missiles_overlapping_tail`），不像击倒片段那样截到尾段起点——截出来的半截导弹基本没内容。内容不丢：片头的**前置导弹副本**来自 `m_clips`、不参与这个丢弃，仍在片头以倍速播一次，同时承担 auto-cut 的落地对齐锚点。
  - **顺序不能反**：先丢弃（看原始 `end` 是否越过尾段起点）、再截击倒段、再量化。若先截断，导弹的 `end` 就等于尾段起点、不再"越界"，丢弃逻辑永远触发不了。
- 2.8s 固定时长归一化（`normalize_clip_to_fixed_duration`）**保持只动尾部**：起点 = `kill.start_sec - pad_before` 恒定，偏短延长尾垫、偏长削减尾垫；尾垫削到 0 仍偏长就保留自然长度（**宁可不对齐也不动起点、不截断击杀**）。这是刻意的例外——那 0.3s 在 2.5s 段上是"少看 0.3s 空镜"，挪到头部等于削前垫画面。
- 约束（`quantize_sequence` 保证）：补长只用相邻片段之间的空隙，**量化后任意两段源区间不得重叠**（否则同一段画面播两遍）；正文不越过尾段起点。
- **尾段不参与约束**：它原速播放。开头的**前置导弹副本**用 `quantize_isolated`，补长空间按"其他所有区间"算（垫片不得与任何区间重叠，含副本自己）。补长方向同样是"借下一段开头"，但副本在**播放序**上的下一项是正文第一段：导弹一般落在片尾、正文却从片头开始，源时间顺序和播放序无关，所以借的是 `[正文第一段起点-need, 正文第一段起点]`，播放上与正文第一段无缝。
  - **不要**按源时间找邻居、更不要退到"视频末尾"那块空间去借。1115 实测：副本 16.0s 差 0.8s，按源时间取邻居会借到片尾结算界面的 `[490.24, 491.04]`——0.8s 胜利战绩 + 返回大厅倒数被剪进片头，和尾段还重复播一遍。清单里副本是首段、垫片紧随其后，**拼接时不要再按源时间排序**（垫片源区间可能比副本靠前得多，排序会把它挪到片头最前面）。
  - 借不到（没有正文 / 那一截被占 / 会越过片头）就地往后补；播放序下一项也是导弹时既不借也不补，原样返回；就地也压到别人身上才保持原长并标 `unfilled`——副本没有合并分支（并进来会把别人的画面收进片头），它又是 BGM 落地对齐的锚点，宁可脱拍也不动它的起点。
- 量化结果写进清单的 `beat` 段（`bpm`/`beats`/`base_sec`/`quantum_sec`/`speed` + `pad` 策略留痕），第二阶段据此取倍速，所以整条链路只需要一个全局倍速，不必逐段变速。
- 真实数据（`2026.11` 里唯一未量化过的 1101–1107，282 个正文片段；`python output/tmp/beats_probe/validate_manifests.py --natural` 离线复算，不跑检测）：天然对齐 230；需要补长 43 段（补量中位 1.4s、p90 2.1s、最大 2.5s），其中**借下一段开头 41 段 / 末段往右补 2 段**，合并 9 次，补不齐 0；补长合计 47.70s；违规（未对齐/重叠/越界）0；最长单元 22.40s（那本身就是一段 20.9s 的导弹素材，8 拍组）。`tail` 策略与借补的段数、合并数相同——两种写法吃的是同一段空档，区别只在取紧贴本段结尾那一截、还是紧贴下一段起点那一截（前者是击杀后的空镜，后者是下一击的铺垫）。
- **离线验证优先**：这套算法只依赖清单里的源区间，改方向/阈值时用上面那个脚本即可，不需要重新检测、解码视频（一次真实检测约 1.5 分钟/期，纯属浪费）。
- 回归测试：`tests/test_beats.py`（合成用例：`TestBorrowPolicy`（含"下一段是导弹退回尾补""导弹前空档不够仍合并""导弹接导弹两样都不补"）/ `TestTailPolicy` / `TestInvariants` / `TestQuantizeIsolated`（含 `next_type` 是导弹时原样返回不补长））+ `tests/test_beats_realdata.py`（直接读 11 月清单：单元对齐/不重叠/边界/总量不回缩/起点不动/垫片贴住下一段起点，素材盘不在时跳过）+ `TestTailBeatInteraction`（尾段与节拍交互的端到端行为，含"中段借补 + 垫片单独成段"）+ `TestHeadPhasePad`（垫片只补不到一小节、补完击杀与重拍同相位、已对齐时补 0）/ `TestHeadPadPieces`（先贴正文第一段起点往前、不够贴后面各段、多段不重叠、凑不够如实少补）/ `TestApplyHeadPhasePad`（垫片插在片头那串连续画面之前、正文与片头长度不变、击杀踩重拍、插点不越过导弹副本、无导弹时补在最前面、落地未知时不补）。

## 封面选取（手动触发）

工作区技能 `.dsh/skills/bilibili-cover-select/SKILL.md`（`bilibili-cover-select`）是选图规则的事实来源，不要在这里复制规则。工具 `tools/cover_review.py` 提供 `overview`（全部候选拼图＋前七日原封面，突出前两天）、`shortlist`（指定排名放大）、`select`（JPEG 原字节复制＋SHA256，拒绝覆盖任何已有原封面）。完整命令与产物见 `docs/cover-selection.md`。

- 仅手动触发，不接 `clip` / `clip-batch`；不自动 JEV 二筛、美化或投稿。
- 一期一个子 agent 承担全部读图并自行落盘，主 agent 只协调（日期、派发、并发不超过 3、哈希核对、展示），不打开任何总览拼图、入围图或原图；分工与回报格式见技能。
- 拼图和索引默认在 `.dsh/tmp/cover_review/` 的唯一 run 目录；素材盘只新增经选定的同级 `封面.jpg`，不改变候选或既有封面。
- 测试：`python -m pytest tests/test_cover_review.py -q -p no:cacheprovider`。

## 标题命名（B站标题）

技能 `.dsh/skills/bilibili-title-cover/SKILL.md`（工作区技能，会话技能目录里名为 `bilibili-title-cover`）是标题规则的事实来源：创作原则、提示词库、14 天查重、编号格式都在技能正文里，**改规则改技能，不要在这里复制一份**。

- 资料在 `docs/titles/`（`标题类型库.md` / `基础标题库.md` / `基础标题库-已打分.md` / `扩展标题库.md` / `反向标题库.md` / `历史标题.md` / `标题打分标准.md`）与 `docs/analytics/播放量分析.md`；索引见 `docs/README.md`。
- 定稿 `标题.txt` 在**工作区之外**的 `F:\video_edit\final_backup\<年.月>\<MMDD>\`，只读不复制。查重必须遍历该根目录所有日期目录的 `标题.txt`，不能只读 `历史标题.md`。
- **每期标题按封面从库挑，没有封面就不定题。** 选题依据只有同级 `封面.jpg`；句子只从 `docs/titles/基础标题库.md` 取，不临场造句、不改写、不把两句拼成一句。该目录里参与标题的是 `封面.jpg`、`标题.txt` 与（仅取「淘汰」数的）`战局统计.txt`；视频、抽帧、`<MMDD>.json`、`cover_candidates/`、`封面_chatgpt*.png`、播放量报表都不读。击杀数、导弹发数、地图、胜负不进短句；成片时长可以进短句，只读 `<MMDD>_bgm.mp4` 的 `format=duration`。
- **库的句子由模型出，不依赖任何素材。** 两个通道都只发提示词正文：`python scripts/titles/gen_library.py --type T01` 按 `scripts/titles/prompt_lib.md` 的单类型在**同一会话串行**发 3 轮、每轮 5 条；`python scripts/titles/gen_titles.py` 把 `scripts/titles/prompt_all.md` 的五种类型在**同一会话里串行**发 5 次（每次 5 条，第 2 轮起自动带「再帮我设计…」与「不要和之前设计的标题重复」）。每型条数只由正文的「设计 5 个」决定，工具只追加一行输出格式（一行一条、不要编号/解释/引号），**不补条数行、也没有命令行开关**；改条数就是改正文，五型一起改。`--ban "词1  词2"`（两个空格分隔）填进每型末尾那行禁用词，不给就整行不发。**默认不做模型审查**：候选原样摆到会话里由用户逐条审，`--review` 才加一步 `deepseek-v4.1-flash` 初筛，且只作参考。产物只进库，不分配给某一期、不写 `标题.txt`；模型固定 `gemini-4-carbon`；候选报告在 `.dsh/tmp/titles/`；每类开跑前把 `--dry-run` 的完整请求给用户审核。调用会收费，没有用户批准不跑真接口（`--dry-run` 只打印请求）。
- **入库**：只有用户逐条通过的句子才用 `python scripts/titles/add_titles.py --type T01 --titles "..."` 追加进 `docs/titles/基础标题库.md`：按类型库顺序建节、归一化去重、拒绝超过 60 字，编号不入库，库句不记播放量、发布时间与来源。
- **接口调用统一走 `src/icon_detect/llm/`**（`LLMClient` / `chat_completion` / `LLMConfig`）：调用方只给 messages，模块不注入任何 system 提示词、不拼历史，单次费用只由调用正文决定。base_url / 模型 / key 按 **显式参数 → 环境变量（`AMR_BASE_URL` / `AMR_MODEL` / `AMR_API_KEY`）→ 仓库根目录 `.env` → 模块默认值** 解析，换端点或换模型不用改调用代码：`LLMClient().with_model("…")`、`LLMConfig.replace(base_url="…")`，或直接改环境变量。
- 标题生成是**手动触发**的，不接在 `clip` / `clip-batch` 里；投稿工具（`scripts/bili_upload.mjs`）把同级 `标题.txt` 当外部输入，缺失即失败。
- `node scripts/update_history.mjs`（`--fix` 回写，写入前备份 `.bak`）从 B 站稿件管理拉取真实标题/状态，同步 `docs/titles/历史标题.md`；时间统一按北京时间 GMT+8。脚本从自身位置解析工作区根目录，须在 `scripts/` 下运行。

## classify-dir

Standalone script: `python tools/classify_dir.py <image_dir>`

Runs cls-only classifier on all images in a directory. Prints per-file probability and summary.

```
python tools/classify_dir.py data/test
python tools/classify_dir.py data/test --thresh 0.9
python tools/classify_dir.py data/test -o output/roi_results --save-roi
```

| Flag | Default | Description |
|---|---|---|
| `image_dir` | (required) | Directory of images to classify |
| `--thresh` | 0.7 | Classification threshold |
| `-o` / `--output-dir` | None | Save ROI crops to this directory |
| `--save-roi` | False | Also save binarized ROI images |
| `--delete-misses` / `--no-delete-misses` | True | Delete all non-knockdown images (default on) |

## Development

- **Tests**: `pytest tests/ -q -p no:cacheprovider` (366 tests: 17 CLI mode（含采样率默认 60fps）+ 17 ROI 管道（整帧/窄带判定等价、几何、filter 构造）+ 5 判定批处理（分类器批量等价、OCR 并发等价、帧序不变）+ 11 分段并行导出（分发顺序、并行路数、命令构造、失败传播、真跑拼接）+ 48 auto-cut (cut-button/filter-graph/recipe/manifest/suffix-resolution/OCR 锚点透传/落地清单估计校验/落地估计只看片头第一段/探测副本帧率) + 81 main-pipeline layout/recipe-cache/stats-parser/map-correction/tail-overlap-dedup/归一化起点/尾段与节拍交互/导弹图标重叠合并/落地 OCR 消失判定 + 64 节拍量化（含片头相位垫片：垫片解算、源区间取法、插入位置与不重叠、无导弹期补片头；网格漂移校验） + 11 节拍真实数据 + 7 cover-candidate + 53 cover-review + 5 BGM 拼接长度换算 + 47 标题工具与 LLM 客户端（配置解析/请求体/usage/重试与鉴权分流，出句、初筛与建库的纯函数，不调接口）; the cache plugin is blocked by the file sandbox).
- **Dependencies**: managed via `uv pip install`. `requirements.txt` lists 6 packages (opencv-python, numpy, torch, rapidocr, onnxruntime, pytest).
- GPU (CUDA) is optional; PyTorch falls back to CPU.
- Template files live in `template/` and are required for detection. `template/icon_classifier.pt` is optional but required for the default classifier-only mode.
