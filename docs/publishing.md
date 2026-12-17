# 封面生成与 B 站投稿流水线

封面美化与 B 站投稿工具组：

- `tools/cover_polish.py`（配合工作区技能 `.dsh/skills/bilibili-cover-polish/SKILL.md`）：使用 AGY 内置生图（串行单并发、通用 v5 规范、支持 503 断点续跑）扫描待美化目录，校对分辨率并按 4:3 居中裁切原子落盘为 `封面_polished.png`，同时生成前后对比拼图。
- `scripts/chatgpt_cover.mjs`：使用 ChatGPT 网页版生成美化封面（浏览器兜底通道，支持登录态复用、多账号额度轮换、断点续跑）。
- `scripts/bili_upload.mjs`：使用独立 Edge profile 打开 B 站投稿页，填写标题、封面、分区、声明和定时发布时间。
- `scripts/pipeline.mjs`：组合「补封面 → 投稿」两个阶段；目录已存在 `封面_polished.png` / `封面_chatgpt.png` / UUID PNG 时自动跳过阶段 1，默认只校验素材，不会真正投稿。

## 依赖

先安装 Node 依赖：

```powershell
npm install
```

首次使用前复制配置模板并填写本机 ChatGPT profile：

```powershell
Copy-Item config\cg_profiles.example.json cg_profiles.json
```

真实的 `cg_profiles.json`、浏览器 profile、登录态和运行状态不会加入 Git。

## 从候选封面继续

`clip` 完成后，候选图位于：

`<月份目录>\<日期>\cover_candidates\`

人工挑选一张复制到视频同级目录，并固定命名为：

`封面.jpg`

发布工具读取优先级为：

1. 美化产物 `封面_polished.png`、ChatGPT 生成的 `封面_chatgpt.png` 或 UUID PNG（同档多张取 mtime 最新的一张）；
2. 同级目录的选定原图 `封面.jpg`；
3. 原始 `封面.png`（仅使用 `--allow-raw-cover` 时允许作为投稿兜底）。

视频使用同级的 `<目录名>_bgm.mp4`，标题使用同级的 `标题.txt`。

## AGY 自动美化封面（`tools/cover_polish.py`）

推荐配合 `bilibili-cover-polish` 技能串行生成 4:3 美化封面 `封面_polished.png`（跳过浏览器 ChatGPT 阶段），常用辅助命令：

```powershell
# 扫描待美化目录（自动跳过已有 封面_polished.png / 封面_chatgpt.png / UUID PNG 的目录）
.venv\Scripts\python.exe tools\cover_polish.py scan "F:\video_edit\final_backup\2027.02" --dates 0201-0210

# 校验尺寸与 4:3 居中裁切，原子落盘为 封面_polished.png
.venv\Scripts\python.exe tools\cover_polish.py finalize "F:\video_edit\final_backup\2027.02\0201" --source "<generated_image>"

# 生成并排对比拼图（原图 vs 美化图）
.venv\Scripts\python.exe tools\cover_polish.py compare "F:\video_edit\final_backup\2027.02" --dates 0201-0210
```

## 使用流水线

先只看计划，不启动实际投稿：

```powershell
node scripts/pipeline.mjs --root "F:\video_edit\final_backup\2026.10" --dirs 1018-1024 --plan
```

只生成 ChatGPT 美化封面：

```powershell
node scripts/pipeline.mjs --root "F:\video_edit\final_backup\2026.10" --dirs 1018-1024 --cover-only
```

只校验投稿素材：

```powershell
node scripts/pipeline.mjs --root "F:\video_edit\final_backup\2026.10" --dirs 1018-1024 --upload-only
```

确认标题、封面、视频和发布时间无误后，明确添加 `--submit` 才会点击 B 站的投稿按钮：

```powershell
node scripts/pipeline.mjs --root "F:\video_edit\final_backup\2026.10" --dirs 1018-1024 --submit --topic "和平精英激战金秋"
```

常用选项：

- `--force`：忽略已投稿日期，允许重投。
- `--allow-raw-cover`：封面美化失败时允许使用原始封面；默认不允许。
- `--profile acct1`：指定 ChatGPT 账号。
- `--bili-port 9235`：指定 B 站自动化 Edge 的 CDP 端口。
- `--time 19:00`：设置定时发布时间。

流水线会查询 B 站已有稿件，默认跳过已占用的发布日期；查询失败时会停止投稿阶段，避免重复投稿。

## 标签

投稿时写入固定的一组标签：`和平精英` `大战场` `游戏日常` `精彩集锦` `原创`（`bili_upload.mjs` 的 `DEFAULT_TAGS`）。

- 标签区里已有的标签，凡是不在这组里的先删掉（B 站自动填的 `BGM` `音乐` `记录` 就属于这一类），再补齐缺的；
  重跑同一条命令是幂等的，不会越加越多。
- 标签先于「参与话题」执行；话题名本身也在保留项里。话题选中的 chip 落在同一个
  `.tag-pre-wrp` 里，**顺序不能倒**：先选话题再整理标签，会把刚选中的话题当成多余标签删掉。
- 单个标签加不上只告警不中断投稿（视频已经传了几百 MB，为一条标签重来不划算），
  投稿前的「投稿信息核对」会列出实际标签并标出缺哪个，草稿里手动补即可。
- `--tags "和平精英,原创"` 覆盖默认组；`--tags none` 完全不碰标签区。
- 只想给已经打开的那张投稿页（草稿）整理标签、不重传视频：
  `node scripts/bili_upload.mjs --tags-only`（只改标签，不提交、不动其他字段）。

## 简介

投稿时写入固定文案（`bili_upload.mjs` 的 `DEFAULT_DESCRIPTION_LINES`）：

```
怎么进入这个模式？
和平精英->创意工坊->大战场->突破模式（荣都/沙漠绿洲/海湾基地）

匹配不进去怎么办？
大战场模式用微信登录匹配得更快，只要不是特别冷门的时段，三张地图都能匹配进去
如果使用QQ登录，只有海湾基地匹配比较快，荣都匹配比较慢，沙漠绿洲基本匹配不进去
```

- 简介是 Quill 富文本，内容不在 `input.value` 里：编辑器靠 placeholder
  `填写更全面的相关信息…` 定位（同页另一个 Quill 是隐藏的「动态描述」），
  写入方式是在 contenteditable 里逐行 `insertText` + `Enter`，一行一个 `<p>`，空行是只含 `<br>` 的空段落。
- **模板必须先在页面里注入一个视频**：投稿表单在视频上传任务建立之后才渲染，没有视频时页面上连简介编辑器都不存在。
- 已经有了别的简介就先 `Ctrl+A` 清空再整段重填；内容已与目标一致时直接跳过，重跑同一条命令是幂等的。
- 读回校验按段落比对，**不要直接比 `innerText`**：Quill 给空段落会多吐一个换行，比字符串必然误报不一致。
- 写入失败只告警不中断投稿，投稿前的「投稿信息核对」会显示实际行数/字数并标出不一致。
- `--desc "第一行\n第二行"` 覆盖文案（`\n` 或真换行都算换行）；`--desc none` 简介留空。
- 只想给已经打开的那张投稿页（草稿）重填简介、不重传视频：
  `node scripts/bili_upload.mjs --desc-only`（只改简介，不提交、不动其他字段）。

## 排错：生图报「等了 60s 也没有 input[type=file]」

导航后 ChatGPT 的 composer 是分步挂载的：输入框已经可编辑时附件入口 `input[type=file]` 可能还没进 DOM。
`attachImage` 按 300ms 轮询该入口（`--input-timeout` 秒，默认 60；纯等 20s 没出现会先重载一次页面），
**不要改回一次性 `count()`**——那样每次冷启动都会在渲染完成前判定失败。

轮询满预算仍没有，说明页面真的坏了（人机验证页、登录失效、ChatGPT 改版），打开该 profile 的浏览器窗口确认；
`--debug` 会把截图与 DOM 快照写到 `cg_debug/`。

单个目录失败只记为该目录失败、批处理继续跑后面的目录，全部跑完退出码 2；重跑同一条命令即可续跑，
已生成封面的目录加 `--skip-existing` 跳过。

## 排错：注入视频后投稿表单一直不渲染

`DOM.setFileInputFiles` 注入后会立刻派发 `change`，但 B 站页面那侧的上传 SDK 若还没 init，
这次 `change` 会在 handler 里抛错并被静默吞掉（实测 `Cannot read properties of null (reading 'uploader')`
与 `Cannot read properties of undefined (reading 'catch')`）：文件确实挂在 `input.files` 上，
但既不建上传任务、也不发任何上传请求，标题/封面表单永远不出现，看起来就像「视频没注入成功」。

`setVideoFile` 现在不再单发一次然后死等 180 秒，而是「注入 → 轮询上传任务行 → 没出现就补发 change」
（最多 5 次、每次 8 秒）：SDK 就绪后补发的 `change` 能正常建任务。真的起不来才报错，
并把页面异常（`pageerror`）一起写进错误信息，便于判断是竞态还是页面真的坏了。

遇到这个错时不需要刷新或换 profile，重跑同一条命令即可——已投稿的目录有 `.bili_uploaded.json`，会被跳过。
