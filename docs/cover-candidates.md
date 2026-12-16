# JEV 候选封面扫描

`clip` / `clip-batch` 默认在剪辑、BGM 和战局统计之后执行候选封面扫描。输入为输出目录中的同名主成片（`<stem>.mp4`），不是原录像或 `_bgm` 成片。`--no-autocut` 不关闭候选阶段；`--no-cover-candidates` 才关闭。

## 配置

- `--cover-fps`：精扫目标采样率，默认 `20`（独立于击倒检测 `--fps`）。
- `--cover-coarse-fps`：第一轮粗扫采样率，默认 `5`；传 `0` 关闭两级精捞，直接按 `--cover-fps` 单轮扫描。
- `--cover-coarse-thresh`：粗扫触发高密精捞的 `noul` 概率阈值，默认 `0.45`。
- `--cover-refine-window`：粗扫命中时刻前后扩展精捞的半径秒数，默认 `0.20`（粗扫 5fps 步长为 0.20s，该半径无缝覆盖相邻粗扫格之间的全部 20fps 间隙帧）。
- `--cover-thresh`：最终候选判定阈值，默认 `0.6`；单帧 `noul` 概率 `>=` 该值才收集为候选。
- `--jev-url`：默认 `http://127.0.0.1:8000/v1/systemone`（`d1-3B` 专用决策接口，不是 OpenAI Chat Completions）。
- `--jev-model`：默认 `jev-d1-3B`。
- JEV 服务须由用户预先启动，本工具不启动服务、不下载模型。探测 `/v1/models`，未启动或不可访问时提示并跳过，不影响剪辑和后续视频。
- 使用仓库 bundled FFmpeg；Python 图像预处理依赖 Pillow，不需要在本仓库安装 VLM 权重或 Transformers。

## 扫描区间与两级精捞

- **清单区间聚焦**：扫描读取同级片段清单 `<stem>.json`，只扫 `knockdown` 片段与按源时间去重后的 `missile` 片段（同源导弹重叠 >50% 仅保留输出时长最长的一份）；跳过 `tail` 结算界面、`lead` 相位垫片与正文重复的导弹副本。无可用清单时回退全片扫描。
- **两级粗扫精捞**：
  1. 第一轮在允许区间内按 `--cover-coarse-fps`（5fps）粗扫，所有索引统一映射到 `--cover-fps`（20fps）精细网格坐标系。
  2. 对第一轮中 `p_yes >= --cover-coarse-thresh`（0.45）的时刻，在前后 `±--cover-refine-window`（±0.20s）合并窗口与允许区间交集内，用单次顺序 FFmpeg 细网格解码流式跳过冷区、仅对窗口内未测帧做 JEV 精判，保证与全局 `fps` 网格帧号严格对齐。
- **并发**：本地 `jev-d1-3B` 为单图串行推理（满载约 10.9 帧/秒），客户端固定 `workers=2` 隐藏往返开销；调大 `workers` 不会提高吞吐。

## 筛选与原图导出

- 判定提示词要求单帧本身直接呈现正在发生的战斗动作，爆炸须见黄/橙/白高亮火焰或闪光核心，射击须见枪口火焰、弹道或撞击火花；只有黑烟灰烟、远景载具冒烟、得分/击杀 HUD 与字幕提示一律判否。
- 单帧 `noul` 概率 `>= --cover-thresh` 即收集，不做去重或数量裁剪。时间是采样网格时间，不声称为源帧真实 PTS。
- **自适应原分辨率导出**：
  - 候选数 `<= 80` 张时，使用 4 线程按时间点 `-ss <t> -i video -frames:v 1` 并行 fast-seek 导出原分辨率 JPG；
  - 候选数 `> 80` 张时，使用单次顺序 FFmpeg `fps + select` 导出（按 `index` 升序与导出图片一一配对重命名）。
  - **禁止使用连续扁平 `eq(n,INDEX)` 相加**：超过 ~150 项会触发 FFmpeg 表达式解析深度限制并报 `Cannot allocate memory`；`_selection_expression` 必须构造平衡括号树。
  - **禁止使用分簇 `select` 并发导出大量候选**：多路并发 seek + `select` 会在长 GOP 视频上退化至百秒以上。

## 产物与缓存

每个视频输出 `cover_candidates/`，含候选 JPG、`scan_summary.json`、`scan_results.json` 和 `yes_results.json`。全 `no` 也属于完整扫描。

### 候选文件命名

```
cover_<置信度排名>_p<置信度>_<采样时间>s.jpg
cover_001_p0.8355_8.950s.jpg
```

- 首字段为按 `p_yes` 降序的置信度排名（`001` 最高；零宽按候选总数自适应，最少 3 位），资源管理器按名称升序即置信度由高到低。
- 末位为精细网格采样时间。
- 命名格式属于产物契约：`candidates_cached` 按 `yes` 记录重算期望文件名并逐张比对，不匹配或缺失即判定过期重扫。

### 断点与缓存校验

- `.cover_candidates_work/` 保存运行锁（`running.lock`）、配置（`config.json`）与逐帧断点（`checkpoint.jsonl`，以精细网格 `index` 为键，两轮共享）。失败保留断点，不发布半成品；重跑仅补失败与未评估帧。
- 缓存版本 `config.version = 7`；完整扫描缓存校验源文件路径、大小、mtime、采样与精捞参数（`fps`、`threshold`、`coarse_fps`、`coarse_threshold`、`refine_window_sec`）、`scan_intervals`、模型/URL、提示词及候选文件完整性。配置变化或 `--force` 时重新判定并归档旧 checkpoint；新结果完成后原子替换 `cover_candidates/` 并归档至 `previous_output_*`，不覆盖人工选定的 `封面.jpg`。
- 强制终止后若残留 `running.lock`，先确认进程已结束再人工移走锁。

## 手动后续步骤

候选较多时使用工作区技能 `bilibili-cover-select` 与 `tools/cover_review.py` 做分页拼图、前七天原封面对照、入围放大与原图安全保存，完整用法见 [封面选取说明](cover-selection.md)。人工选定并保存同级 `封面.jpg` 后，使用 `scripts/pipeline.mjs` 执行封面美化与 B 站投稿，见 [发布流水线说明](publishing.md)。
