# 封面选取：批量排波、动作簇总览、簇内逐帧放大与原图保存

工作区技能 [`bilibili-cover-select`](../.dsh/skills/bilibili-cover-select/SKILL.md) 是选图标准、视觉排雷与执行流程的事实来源。本页说明配套工具；上游扫描见 [候选封面说明](cover-candidates.md)，后续定题见 [`bilibili-title-cover`](../.dsh/skills/bilibili-title-cover/SKILL.md)，美化与投稿见 [发布流水线说明](publishing.md)。选图工具不调用模型，不自动判审美，不接入剪辑或发布。

## 环境与输入

在仓库根目录执行，依赖 Python 3.11 和 Pillow（已在 `requirements.txt` 中）：

```powershell
.venv\Scripts\python.exe tools\cover_review.py --help
$videoDir = 'F:\video_edit\final_backup\2027.02\0201'
```

输入必须是视频同级目录，工具读取其 `cover_candidates/`，候选命名为 `cover_<排名>_p<概率>_<采样秒数>s.jpg`。排名只是 JEV 判定概率顺序，不是封面质量顺序。非图片扫描 JSON 不参与；坏图、图片命名异常、空目录会报错，不静默漏图。

同级存在 `<MMDD>.json` 清单时，工具自动读取其 `segments[]`，为落在巡航导弹飞行窗口（`output.start_sec` → `missile_ocr_end_sec`）的候选标注 `[M-FLY]`（亮青色文字），为落地后段标注 `[M-HIT]`（橙红文字）；清单缺失时静默跳过标注，清单 JSON 损坏时报错。

选封面先于定标题执行，工具与技能均不依赖 `标题.txt`；选定封面后由 `bilibili-title-cover` 读取同级 `封面.jpg` 进行定题。

## 分工：一期一个子 agent，协调者不读图

选图过程要看完动作簇总览拼图、展开 3–5 个入围簇逐帧对比、再读首选原图，图片量大且只对当期有效。所以执行时按素材期切开：

- **协调者（主 agent）** 只做文本工作：运行 `schedule` 规划每周导弹日与错位波次、按波派发、控制并发、收回报、用 `Get-FileHash -Algorithm SHA256` 核对落盘文件、把结果和图片链接交给用户。不打开 `overview_*.jpg`、`shortlist_*.jpg`、`history.jpg`、候选原图或 `封面.jpg`，也不自己跑 overview/shortlist 复核。
- **子 agent（每期一个）** 承担该期全部读图与选图，并**自行决定后直接落盘**，独占自己的 run 目录和上下文；不跨期、不再派子 agent。
- **按波执行 + 并发上限 3**：同一波次内同时在跑的子 agent 不超过 3 个，每波内任意两期日距 `≥ 3` 天；当前波次全部落盘后再派发下一波，保证任意 `±2 天` 邻日 100% 互相避让。

回报是键值文本（日期、候选数与动作簇数、展开范围、定稿排名/簇号/时间/概率、封面主体标签、`dest`、`dimensions`、`sha256`、理由、与邻日差异、阻塞项），不含图片。协调者展示封面用 Markdown 图片嵌入绝对路径，嵌入不等于读图。

## 1. 整月排波与每周导弹日规划（`schedule`）

```powershell
.venv\Scripts\python.exe tools\cover_review.py schedule "F:\video_edit\final_backup\2027.02"
# 仅调度指定日期子集
.venv\Scripts\python.exe tools\cover_review.py schedule "F:\video_edit\final_backup\2027.02" --dates 0202 0203 0204 0205
```

纯文本命令，不读取任何图像，输出 JSON 包含：

- **`weeks`**：按自然周（周一–周日）跨月查找兄弟月份目录，按 `周六 > 周五 > 周日 > 周四 > 周三 > 周二 > 周一` 锁定每周首个含 `type == "missile"` 段的日期、飞行窗口、窗口内候选数，以及本周是否仍有更高优先级日期尚未生成素材（`week_incomplete`、`pending_higher_priority_days`）。
- **`waves`**：按 **Wave 0（导弹日）→ Wave 1–3（剩余待选按 `day % 3` 错位分波）** 组织的并发队列，确保同波任意两期日距 `≥ 3` 天。每项给出推荐 `overview_cmd`（导弹日自动带 `--missile-flight`）、`allow_missing_recent`（同批后续波次的预期空位）与 `missing_external_recent`（批次之外的真实前两天断档）。
- **`skipped`**：已有原封面或无候选图的日期清单。

## 2. 动作簇总览与双向邻日封面（`overview`）

```powershell
# 常规封面日
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir
# 导弹封面日（仅保留 M-FLY 飞行窗口内的候选参与聚类与拼图）
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --missile-flight
```

工具按采样时间排序后执行动作簇聚类：相邻帧时间间隔 `≤ 0.5s`（`--cluster-gap`）且距簇首帧跨度 `≤ 1.0s`（`--cluster-max-span`）归入同一动作簇，每簇展示簇内 JEV 概率最高的代表帧。默认布局为每页 **20 张、4 列、每格宽 480 像素**，标签为 `C02 | R1 | 8.95s (6f)`（命中导弹段时追加 `[M-FLY]` 或 `[M-HIT]`）。图片等比缩放、保留完整画幅，空白处填充深色。命令打印本次输出目录：

```
.dsh/tmp/cover_review/2027-02-01/run_<时间>_<唯一ID>/
    overview_001.jpg ...     # 动作簇代表帧拼图（必须逐页查看）
    index.json               # 全部候选：rank/time/probability/source/cluster/segment_tag
    history.jpg              # 3x3 双向邻日原封面：D-1..D-7（前两天黄框 RECENT）+ D+1/D+2（已落盘黄框 NEXT）
    review.json              # 模式、页路径、总数、导弹飞行窗口、动作簇摘要、history/future、前两天缺失项
```

每次新建 run 子目录，不覆盖旧拼图；所有 JSON 图片路径为绝对路径。默认输出从脚本位置解析仓库，不随调用目录改变。预览产物在被 Git 忽略的 `.dsh/tmp/`，不进入素材目录或版本库。

需要平铺全部候选帧或调整布局时可使用附加选项：

```powershell
# 全量平铺全部候选帧（跳过簇代表折叠）
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --all
# 调整聚类跨度与拼图尺寸
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --cluster-gap 0.4 --cluster-max-span 1.2 --per-page 12 --columns 3 --cell-width 600
# 自定义产物根目录，仍会在下面新建唯一 run 目录
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --output-dir '.dsh\tmp\cover-experiment'
```

布局范围：`--per-page` 1–120、`--columns` 1–12、`--cell-width` 120–1920；单页不超过 4000 万像素。超限直接报错。

日期默认从 `YYYY.MM/MMDD` 或不补零的 `YYYY.M/MMDD` 推断，邻日按自然日跨月/年查找兄弟月份目录。非常规输入目录可显式指定日期：

```powershell
.venv\Scripts\python.exe tools\cover_review.py overview 'F:\video_edit\final_backup\experiment\sample' --date 2027-02-01
```

历史路径兼容 `<YYYY.MM>/<MMDD>/` 与 `<YYYY.M>/<MMDD>/`，只使用精确名 `封面.jpg` / `封面.jpeg` / `封面.png`（扩展名不区分大小写），忽略 `封面_chatgpt*.png`。同一天有多个原封面会报歧义；缺封面的前七日显示 `MISSING COVER`，尚未选图的 `D+1/D+2` 显示灰字 `NOT YET` 且不计入 `missing_previous_two_days`。

## 3. 动作簇展开与原图复核（`shortlist`）

看完动作簇总览后，从不同动作/视角中挑选 3–5 个最佳动作簇，用 `--clusters` 展开簇内全部 20fps 连续帧（也可只传 `--ranks`，或 `--clusters` 与 `--ranks` 混用；导弹日同步传 `--missile-flight`）：

```powershell
.venv\Scripts\python.exe tools\cover_review.py shortlist $videoDir --clusters C02 C04 C07
# 导弹封面日
.venv\Scripts\python.exe tools\cover_review.py shortlist $videoDir --clusters C01 C03 --missile-flight
# 混合零散排名（已包含在展开簇中的排名自动去重）
.venv\Scripts\python.exe tools\cover_review.py shortlist $videoDir --clusters C02 C04 --ranks 12 25
```

生成新 run 目录，包含 `shortlist_001.jpg`（每页最多 6 张、两列、每格 860×600，标签 `C02 | R1 | 8.95s` 并在导弹段追加 `[M-FLY]`/`[M-HIT]`）和 `shortlist.json`（记录展开簇号、请求排名、最终排名、候选详情及拼图路径）。展开顺序遵循 `--clusters`（簇内保持时间升序）与 `--ranks`，不按分数重排。不存在、非法、重复指定、超出飞行窗口或对应多张文件的簇号/排名均拒绝。

查看全部入围拼图后，再用图像工具直接读取首选原图，检查主体、火光峰值、4:3 安全区、遮挡与清晰度。总览和入围图均只是预览，不得充当最终封面。

## 4. 保存选定原图（`select`）

仅在用户要求选图并保存时执行；只做推荐时展示即可：

```powershell
.venv\Scripts\python.exe tools\cover_review.py select $videoDir --rank 18
```

工具检查候选确为可解码的 JPEG，复制其原始字节到同级 `封面.jpg`，保留分辨率及全部原始数据，不重编码。终端返回 JSON：`source`、`dest`、`dimensions`、`sha256`。写入后再次读取并比对 SHA256。

已有任意原封面（包括 `.png` / `.jpeg`）时拒绝，不提供 `--force`。写入使用独占创建，已有目标不会被截断。

输出图像及路径应展示给用户，附选择的时间、排名、簇号、封面主体标签、具体理由和邻日对比。保存完成不代表授权美化或投稿。

## 经过用户审查的案例

| 日期 | 定稿候选 | 选择依据 |
|---|---|---|
| 1027 | rank 5，34.5s，p=0.8520 | 坦克轮廓完整、前方爆炸；与1025导弹、1026近炮火球有差异 |
| 1028 | rank 58，17.5s，p=0.7058 | 人物近战、左火焰右火花；避免连续载具/中央大火球 |
| 0201 | rank 18，C07，26.75s，p=0.7058 | 双武装直升机立体空战同框＋敌机机头火球峰值，无干扰字样；避开前两天步兵近爆与高空导弹 |

这些是用户已接受的视觉判断样例，不是固定的武器/构图轮换规则。JEV 再筛不是默认步骤；如确有必要，应在独立实验目录保存结果，不动原候选、扫描缓存或既有封面。

## 验证

```powershell
.venv\Scripts\python.exe -m pytest tests\test_cover_review.py -q -p no:cacheprovider
```

测试覆盖动作簇切分（间隔与最大跨度）、默认代表帧总览与 `--all` 全量模式、`shortlist --clusters` 展开与 `--ranks` 混用、清单元信息 `[M-FLY]`/`[M-HIT]` 透传、`--missile-flight` 硬护栏、`schedule` 每周导弹日判定与 Stride-3 错位分波、双向 `D-1..D-7` + `D+1/D+2` 邻日拼图、等比完整画幅、日期跨月/跨年、不补零月份目录、历史缺失、排名/簇号错误与歧义、坏图、拒绝覆盖及原始字节复制。
