# 封面选取：拼图、近期对照与原图保存

工作区技能 [`bilibili-cover-select`](../.dsh/skills/bilibili-cover-select/SKILL.md) 是选图标准与执行流程的事实来源。本页说明配套工具；上游扫描见 [候选封面说明](cover-candidates.md)，后续美化/投稿见 [发布流水线说明](publishing.md)。选图工具不调用模型，不自动判审美，不接入剪辑或发布。

## 环境与输入

在仓库根目录执行，依赖 Python 3.11 和 Pillow（已在 `requirements.txt` 中）：

```powershell
.venv\Scripts\python.exe tools\cover_review.py --help
$videoDir = 'F:\video_edit\final_backup\2026.10\1028'
```

输入必须是视频同级目录，工具读取其 `cover_candidates/`，候选命名为 `cover_<排名>_p<概率>_<采样秒数>s.jpg`。排名只是 JEV 判定概率顺序，不是封面质量顺序。非图片扫描 JSON 不参与；坏图、图片命名异常、空目录会报错，不静默漏图。

同级 `标题.txt` 是选图输入：选图前先从中摘 1–2 个画面能兑现的锚点（武器/动作/结果），入围与定稿都要核对，口径见技能。工具本身不读标题，只做拼图和原图保存。

## 分工：一期一个子 agent，协调者不读图

选图过程要逐页看完总览拼图、放大 4–8 张、再读首选原图，图片量大且只对当期有效。所以执行时按素材期切开：

- **协调者（主 agent）** 只做文本工作：确定日期目录、按期派发、控制并发、收回报、用 `Get-FileHash -Algorithm SHA256` 核对落盘文件、把结果和图片链接交给用户。不打开 `overview_*.jpg`、`shortlist_*.jpg`、`history.jpg`、候选原图或 `封面.jpg`，也不自己跑 overview/shortlist 复核。
- **子 agent（每期一个）** 承担该期全部读图与选图，并**自行决定后直接落盘**，独占自己的 run 目录和上下文；不跨期、不再派子 agent。
- **同时在跑的子 agent 不超过 3 个**，由协调者把关：满 3 个后每结束一个才派下一个；未点名的日期不预跑。

回报是键值文本（日期、锚点、候选数、入围排名、定稿排名/时间/概率、`dest`、`dimensions`、`sha256`、理由、与前两天差异、阻塞项），不含图片。协调者展示封面用 Markdown 图片嵌入绝对路径，嵌入不等于读图。

## 1. 全部候选总览与近期封面

```powershell
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir
```

默认每页 30 张、5 列、每格宽 360 像素，按时间排序，标签为排名和采样时间。图片等比缩放、保留完整画幅，空白处填充深色。命令打印本次输出目录：

```
.dsh/tmp/cover_review/2026-10-28/run_<时间>_<唯一ID>/
    overview_001.jpg ...     # 必须逐页查看
    index.json              # 全部候选：rank/time/probability/source
    history.jpg             # 前7个自然日原封面，前两天黄框 RECENT
    review.json             # 页路径、总数、历史、前两天缺失项
```

每次新建 run 子目录，不覆盖旧拼图；所有 JSON 图片路径为绝对路径。默认输出从脚本位置解析仓库，不随调用目录改变。预览产物在被 Git 忽略的 `.dsh/tmp/`，不进入素材目录或版本库。

图太小可少排一些并增大单元格：

```powershell
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --per-page 12 --columns 3 --cell-width 600
# 自定义产物根目录，仍会在下面新建唯一 run 目录
.venv\Scripts\python.exe tools\cover_review.py overview $videoDir --output-dir '.dsh\tmp\cover-experiment'
```

布局范围：`--per-page` 1–120、`--columns` 1–12、`--cell-width` 120–1920；单页不超过 4000 万像素。超限直接报错。

日期默认从 `YYYY.MM/MMDD` 推断，前 7 天按自然日计算，跨月/年查找兄弟月份目录。非常规输入目录可显式指定日期：

```powershell
.venv\Scripts\python.exe tools\cover_review.py overview 'F:\video_edit\final_backup\experiment\sample' --date 2026-10-28
```

历史路径仍按 `<输入目录的祖父目录>/<YYYY.MM>/<MMDD>/` 查找；月份不补零的目录（如 `2027.1`）按 `<YYYY.M>` 再找一次，两种命名都能取到前七日封面。只使用精确名 `封面.jpg` / `封面.jpeg` / `封面.png`（扩展名不区分大小写），忽略 `封面_chatgpt*.png`。同一天有多个原封面会报歧义；缺封面的日期显示 MISSING COVER，并写入 JSON。缺前两天时如实说明查重不完整，不把更早的图充作前两天。

## 2. 入围放大与原图复核

看完全体拼图后，人工或具备视觉能力的助手从不同动作中选 4–8 张；以下是 1028 实测入围排名，仅作命令示例：

```powershell
.venv\Scripts\python.exe tools\cover_review.py shortlist $videoDir --ranks 1 2 4 15 51 58
```

生成新 run 目录，包含 `shortlist_001.jpg`（每页最多 6 张、两列、每格 860×600）和 `shortlist.json`（明确记录排名、源图及拼图路径）。顺序遵循 `--ranks`，不会自行按分数重排。可用 `--output-dir` 指定产物根目录。不存在、重复指定或对应多张文件的排名均拒绝。

查看全部入围拼图后，再用图像工具直接读取首选原图，检查主体、火光、遮挡与清晰度。总览和入围图均只是预览，不得充当最终封面。

## 3. 保存选定原图

仅在用户要求选图并保存时执行；只做推荐时展示即可：

```powershell
.venv\Scripts\python.exe tools\cover_review.py select $videoDir --rank 58
```

工具检查候选确为可解码的 JPEG，复制其原始字节到同级 `封面.jpg`，保留分辨率及全部原始数据，不重编码。终端返回 JSON：`source`、`dest`、`dimensions`、`sha256`。写入后再次读取并比对 SHA256。

已有任意原封面（包括 `.png` / `.jpeg`）时拒绝，不提供 `--force`。写入使用独占创建，已有目标不会被截断。上述 1028 已有用户认可的封面，所以再次执行此示例应返回非零并保持文件原样；不要为验证功能删除它。

输出图像及路径应展示给用户，附选择的时间、排名、具体理由和前两天对比。保存完成不代表授权美化或投稿。

## 经过用户审查的案例

| 日期 | 全部候选 | 入围 | 定稿候选 | 选择依据 |
|---|---:|---:|---|---|
| 1027 | 146 | 6 | rank 5，34.5s，p=0.8520 | 坦克轮廓完整、前方爆炸；与1025导弹、1026近炮火球有差异 |
| 1028 | 101 | 6 | rank 58，17.5s，p=0.7058 | 人物近战、左火焰右火花；避免连续载具/中央大火球 |

这些是用户已接受的视觉判断样例，不是固定的武器/构图轮换规则。JEV 再筛不是默认步骤；如确有必要，应在独立实验目录保存结果，不动原候选、扫描缓存或既有封面。

## 验证

```powershell
.venv\Scripts\python.exe -m pytest tests\test_cover_review.py -q -p no:cacheprovider
```

测试覆盖分页完整性与顺序、等比完整画幅、日期跨月/跨年、历史缺失、排名歧义、坏图、拒绝覆盖及原始字节复制。实际素材验证只执行 overview/shortlist，不替换已审查的 1027/1028 原封面。
