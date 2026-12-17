---
name: bilibili-cover-polish
description: Use when polishing selected raw Peacekeeper Elite (封面.jpg) covers into 4:3 AAA key-art 封面_polished.png using AGY's built-in image-generator, scanning pending monthly cover directories, finalizing/cropping generated images, or building before/after comparison sheets.
whenToUse: 在选完原图（封面.jpg）后、投稿前，用内置 image-generator 串行批量美化封面并落盘为 封面_polished.png，跳过 ChatGPT 网页自动化；每期强制先读原图再按通用高点击率 v5 视觉规范写具象英文 UE5 电影海报提示词，单轮直出，遇 503 立即记录并支持幂等续跑。
---

# 和平精英集锦封面美化（AGY 生图）

## 范围与生产顺序

本技能负责“待美化扫描 → 串行单并发读图重绘 → 4:3 校验落盘（`封面_polished.png`）→ 前后对比交付”。**不修改原始 `封面.jpg`，不改 `标题.txt`，不执行投稿。**

完整生产顺序：`clip` / `clip-batch` → 选封面（`bilibili-cover-select`）→ 定标题（`bilibili-title-cover`）→ **美化封面（`bilibili-cover-polish`）** → `scripts/pipeline.mjs`（识别 `封面_polished.png` 后自动跳过 ChatGPT 阶段直接投稿）。

路径相对工作区根目录 `D:\code\video_icon_detect`，素材保留在外部素材盘（如 `F:\video_edit\final_backup\<YYYY.MM>\<MMDD>\`），不复制进仓库。

## 配套工具（`tools/cover_polish.py`）

使用工作区虚拟环境 `.venv\Scripts\python.exe`：

```powershell
# 1. 扫描待美化目录（自动跳过已有 封面_polished.png / 封面_chatgpt.png / UUID PNG 的目录）
.venv\Scripts\python.exe tools\cover_polish.py scan "F:\video_edit\final_backup\2027.02"
.venv\Scripts\python.exe tools\cover_polish.py scan "F:\video_edit\final_backup\2027.02" --dates 0201-0210
# 仅认 封面_polished.png（要把只有 ChatGPT 封面的目录也纳入重绘）时加：
.venv\Scripts\python.exe tools\cover_polish.py scan "F:\video_edit\final_backup\2026.12" --include-chatgpt

# 2. 校验分辨率、按 4:3 居中裁切并原子落盘为 封面_polished.png（默认拒绝覆盖，重跑加 --force）
.venv\Scripts\python.exe tools\cover_polish.py finalize "F:\video_edit\final_backup\2027.02\0201" --source "<generated_path>"

# 3. 生成“原图 vs 美化图”4:3 并排对比拼图（每页 6 行，自动分页）
.venv\Scripts\python.exe tools\cover_polish.py compare "F:\video_edit\final_backup\2027.02" --dates 0201-0210
```

## 调度与容错纪律（强制）

1. **串行单并发（concurrency = 1）**：每次只派发 1 个 `image-generator` 子 agent，严格等待返回后再派下一期；禁止并行爆发（多路并发极易触发服务端 `HTTP 503` 容量限流）。
2. **单轮一次出图**：每期只允许调用**一次** `generate_image`（`AspectRatio: "4:3"`，`ImagePaths: ["<raw_cover_path>"]`），禁止追跑投机性二轮微调。
3. **503 止损与幂等续跑**：遇到 `HTTP 503` / `No capacity available` 等服务端容量错误时不循环硬顶，立即记录失败目录并停下向用户回报已完成列表与待重跑目录；容量恢复后重跑 `scan` 会自动跳过已落盘目录，实现幂等续跑。
4. **浏览器兜底通道**：若内置生图长时间不可用，对指定目录使用 `node scripts/pipeline.mjs --root <月目录> --dirs <目录> --cover-only` 走 `scripts/chatgpt_cover.mjs` 兜底补封面。

## 通用高点击率短视频封面再创作规范（v5）

### 强制两步法（先读图，再具象重写英文 Prompt）

派给 `image-generator` 子 agent 的指令**必须**要求它先调用 `read_file` 观察当期 `封面.jpg`，拆解本局真实核心主角、核心动作以及暴露手游感的低模/塑料资产（如方盒房屋、纯色屋顶、平坦空地/马路、玩具设施、呆板俯视/平视机位），再严格按下方 4 条规则现场写成一段具象英文 `UE5 / Battlefield` 电影海报 Prompt 调用 `generate_image`。

**禁止把抽象中文或通用模板原样直接传给 `generate_image`**：抽象直传会让模型退化成图生图锐化，残留手游低模方盒建筑、平直视角与地面小图标。

### 四条视觉规范

1. **全图 AAA 级 CG 重建与 24mm 广角电影构图（绝不保留手游低模感）**：
   - 把原图仅当作题材与主体草图，在英文 Prompt 中点名否定低模塑料资产（`do NOT keep any low-poly mobile-game boxy buildings, toy-like painted roofs, flat clean asphalt, or rigid game-map layout; completely rebuild every structure, vehicle, terrain, and sky from scratch in Unreal Engine 5 / Battlefield blockbuster movie-poster CGI quality`）。
   - 采用极具压迫感的 `24mm wide-angle cinematic camera perspective` 打破呆板手游视角，把核心主角与主爆点放大并稳钉在画面中央 80% 安全区，确保缩小到手机双列缩略图时 0.5 秒一眼看懂。
2. **高饱和炽热黄金光影（绝不发素、绝不发灰）**：
   - 彻底抛弃手游平光与灰白底色，采用高饱和炽热黄金时刻逆光（`Blazing High-Saturation Golden-Hour Backlight, Piercing Volumetric Sunbeams & Rich Cinematic Lens Bloom`）穿透深蓝钢灰战争烟云；
   - 让全图充满炽热橙金/赤红火光反射与冷暗钢蓝阴影的强烈对撞，强烈的暖色轮廓光（Rim Light）和地表火光反射铺满主角与战场。
3. **满屏战场能量与近景冲力**：
   - 原图已有爆炸、火箭尾焰或枪口焰时，放大升级为白热核心体积火球/巨型喷射焰柱、环形空气冲击波、翻滚逆光浓烟与炽热飞溅碎屑；
   - 原图是相对平静的枪战或行进画面时，围绕本局场景自然升级近距超大枪口焰、飞溅黄铜弹壳、弹着点火星与碎石爆裂、近处起火燃烧的战损残骸与火焰墙、密集交错的亮白核心曳光弹与防空火线；
   - 在镜头近景与四周边缘加入高速扑面的炽热拉丝火星、热浪扬尘与轻微径向动感；所有新增元素必须契合本场景物理与逻辑，不得乱贴无关载具或无依据造物。
4. **绝对零 UI、零地图小图标、零文字**：
   - 彻底抹除所有按键、摇杆、准星、状态栏、提示字以及地面/水面上的游戏内绿/蓝/红小图标和箭头，用写实战场细节无缝重绘；
   - 最终成品严禁出现任何文字、字母、数字、标牌、水印或 Logo。

## 落盘、对比与交付

1. **单期落盘**：子 agent 返回生成图片绝对路径后，主控立即运行 `cover_polish.py finalize <episode_dir> --source <generated_path>`，校验尺寸（默认 ≥ `960x720`）、确认 4:3 居中裁切并写入 `封面_polished.png`，核对输出 JSON 中的 `dimensions` 与 `sha256`。
2. **批量对比与交付**：整批完成后运行 `cover_polish.py compare <target_dir> [--dates ...]` 生成前后对比拼图；回复中向用户展示成品和对比图时，所有图片嵌入与文件链接统一使用正斜杠 `file:///` 格式（例如 `![对比图](file:///C:/.../compare_01.jpg)`），Windows 路径不要使用反斜杠尖括号写法，避免界面触发 NTFS alternate data stream 报错。
3. **替换已有美化封面**：重新生成后加 `--force` 覆写 `封面_polished.png`，或按 `bilibili-cover-select` 的替换流程先将旧美化图移入 `.cover_backup\`。
