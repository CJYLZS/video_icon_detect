"""集锦导出：ffmpeg 裁剪、拼接、run_clip 编排。"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from ..constants import (
    BGM_BEATS_PER_BAR,
    BGM_DOWNBEAT_SEC,
    DEFAULT_FIXED_DURATION_FRAMES,
    FIXED_DURATION_ACCEPT_MAX,
    FIXED_DURATION_ACCEPT_MIN,
    FFMPEG,
)
from ..detection.infer import InferConfig, collect_combined, collect_hit_frame_indices
from ..detection.missile import warmup_missile_ocr
from ..utils.progress import print_step
from ..video.index import load_or_build_index
from .beats import grid_breaks
from .planner import (
    ClipPlan,
    LabeledTimeRange,
    TimeRange,
    _fmt_range,
    apply_head_phase_pad,
    build_clip_plan,
    save_clip_manifest,
    save_ranges_json,
)

# 分段并行导出的路数。显卡有 2 个 NVENC 编码引擎（驱动允许 8 个并发会话），
# 4 路能把两个引擎和 CPU 侧的取帧拷贝都喂满：实测 41 段 / 277.6s 源，nvenc p5 下
# 2 路 54.9s、4 路 44.5s、6 路 42.9s（更少路数来不及占满引擎，更多路数收益趋平）。
EXPORT_WORKERS = 4


def _worker_count(use_cuda: bool, n_clips: int) -> int:
    """并行导出的进程数。libx264 每个进程已经吃满 CPU 线程，并行只会互相抢核，固定串行。"""
    return max(1, min(EXPORT_WORKERS if use_cuda else 1, n_clips))


def _export_order(clips: list[LabeledTimeRange]) -> list[int]:
    """分发顺序：长的段先发，避免收尾只剩一段长活在单线程上跑。"""
    return sorted(range(len(clips)), key=lambda i: -clips[i].duration_sec)


def _extract_segment(
    video: Path, out: Path, seg: TimeRange, *, source_fps: float, use_cuda: bool = False
) -> None:
    if not FFMPEG.is_file():
        raise FileNotFoundError(f"ffmpeg 不存在: {FFMPEG}")
    cmd = [str(FFMPEG), "-y"]
    if use_cuda:
        cmd += ["-hwaccel", "cuda"]
    cmd += ["-ss", f"{seg.start_sec:.3f}", "-i", str(video)]
    cmd += ["-t", f"{seg.duration_sec:.3f}"]
    # nvenc 档位取 p5：p7 在本项目素材上慢 1.7 倍而画质无差别（同段 30.75s@cq18：
    # p7 16.8s / PSNR 47.06 / SSIM 0.9920，p5 9.8s / 47.40 / 0.9925，p4 7.1s / 47.17 / 0.9920）。
    if use_cuda:
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "18"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]
    cmd += ["-r", str(round(source_fps)), "-fps_mode", "cfr"]
    cmd += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ffmpeg 切片失败: {err}")


def _make_export_tmp(output_path: Path) -> Path:
    """在输出区创建临时目录存放分段切片（不用系统临时区：同盘拷贝更快，
    且受限环境通常禁写平台 temp）。注意不要用 tempfile.mkdtemp：
    其 0o700 权限会让子进程（ffmpeg）打开该目录内文件被拒。调用方负责 rmtree。"""
    import uuid

    from ..constants import OUTPUT_DIR

    base = OUTPUT_DIR / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    tmp_dir = base / f"kill_clips_{output_path.stem}_{uuid.uuid4().hex[:12]}"
    tmp_dir.mkdir()
    return tmp_dir


def _export_parts(
    video: Path,
    clips: list[LabeledTimeRange],
    tmp_dir: Path,
    *,
    source_fps: float,
    use_cuda: bool,
    workers: int,
    segments_dir: Path | None,
    show_progress: bool,
) -> list[Path]:
    """把每段切到临时目录，返回按 clips 顺序排好的片段路径。

    分段之间没有依赖（源区间互不重叠），切一段就是一个独立 ffmpeg 进程，
    所以直接线程池并发：subprocess 在等待子进程时不占 GIL，并发跑的是真进程。
    """
    import sys
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from tqdm import tqdm

    parts: list[Path | None] = [None] * len(clips)
    pbar = (
        tqdm(total=len(clips), desc="导出", unit="段", ncols=100, file=sys.stdout)
        if show_progress
        else None
    )

    def job(i: int) -> tuple[int, Path]:
        part = tmp_dir / f"part_{i:03d}.mp4"
        _extract_segment(video, part, clips[i], source_fps=source_fps, use_cuda=use_cuda)
        if segments_dir is not None:
            segments_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(part, segments_dir / f"segment_{i:03d}.mp4")
        return i, part

    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        futures = [pool.submit(job, i) for i in _export_order(clips)]
        try:
            for fut in as_completed(futures):
                i, part = fut.result()
                parts[i] = part
                if pbar:
                    pbar.set_postfix_str(_fmt_range(clips[i]))
                    pbar.update(1)
        except BaseException:
            # 有一段失败就不要再等剩下的：取消未开始的，已启动的 ffmpeg 自己会退出
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    finally:
        pool.shutdown(wait=True)
        if pbar:
            pbar.close()

    if any(p is None for p in parts):
        raise RuntimeError("导出未产出全部片段")
    return [p for p in parts if p is not None]


def export_highlight_video(
    video: Path,
    clips: list[LabeledTimeRange],
    output_path: Path,
    *,
    segments_dir: Path | None = None,
    show_progress: bool = True,
    use_cuda: bool = False,
    source_fps: float = 30.0,
) -> Path:
    import sys
    from tqdm import tqdm

    if not clips:
        raise ValueError("无剪辑区间")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    n = len(clips)

    if n == 1:
        if show_progress:
            tqdm.write(f"  导出: {_fmt_range(clips[0])}")
        _extract_segment(video, output_path, clips[0], source_fps=source_fps, use_cuda=use_cuda)
        return output_path

    tmp_dir = _make_export_tmp(output_path)
    try:
        parts = _export_parts(
            video,
            clips,
            tmp_dir,
            source_fps=source_fps,
            use_cuda=use_cuda,
            workers=_worker_count(use_cuda, n),
            segments_dir=segments_dir,
            show_progress=show_progress,
        )

        if show_progress:
            tqdm.write("  拼接中...")

        list_file = tmp_dir / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in parts),
            encoding="utf-8",
        )
        cmd = [
            str(FFMPEG),
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            str(output_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"ffmpeg 拼接失败: {err}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return output_path


def _estimate_missile_landing(plan: ClipPlan, *, source_fps: float) -> float | None:
    """兜底估落地切镜在拍组轴（变速前）上的位置：末次导弹 OCR 命中 + 1 帧。

    只在该段编码副本扫不出来时用（见 `_scan_head_landing`）：它拿的是检测阶段
    ROI 窄带管道的命中原点，和成片上的整帧 OCR 不是同一条像素路径，末次命中
    可能多算 5 帧（0103 实测 ROI 侧 743 帧、成片整帧侧 738 帧），对应拍组上 83ms
    的相位差。

    返回 None 表示片头没有可用的导弹锚点（没有导弹片段 / 老清单），此时不补垫片。
    """
    # **只看播放序第一段**：BGM 就是从片头那一段的落地切镜进场的。后面（正文里）
    # 还有导弹时不能拿它们的落地当入场点——那会让 BGM 在片头就按第二枚的相位进。
    if not plan.clips:
        return None
    first = plan.clips[0]
    anchor = getattr(first, "ocr_end_sec", None)
    if first.type != "missile" or anchor is None:
        return None
    return max(0.0, (anchor - first.start_sec) + 1.0 / source_fps)


def _probe_frame_rate(source_fps: float) -> float:
    """探测副本的整数帧率：`_extract_segment` 用 `-r round(source_fps)` 出片。

    源的实际平均帧率常是个零头（0103 实测 59.8038），切片按 round 出来是 60fps，
    扫描必须用同一个整数帧率：拿 59.8038 当扫描帧率会把第 739 帧算成 12.357s，
    而成片（60fps）里它是 12.317s，40ms 的相位差白修。
    """
    return float(max(1, int(round(source_fps))))


def _scan_head_landing(
    video: Path,
    clip: LabeledTimeRange,
    *,
    source_fps: float,
    use_cuda: bool,
    suffix_sec: float,
) -> float | None:
    """把片头那一段按导出的同一套参数切一份，在它上面扫落地切镜。

    第二阶段就是在成片上扫"后自动引爆"文字消失（`landing.detect_missile_landing`）；
    第一阶段直接在**编码后的像素**上用同一个函数量一遍，两边读数才一致——拿源视频
    重扫不行，源是长片，`FrameSource` 的定位与成片差 60 帧量级（0101 实测源上
    10.48s、成片上 11.19s）。

    切出来的这一份和正式导出时 `part_000.mp4` 是同一个 ffmpeg 命令、同一段源区间，
    像素一致，所以量出来的值可以当权威值直接用来定片头垫片。量不到（文字一直挂到
    片段末尾、没有切镜）返回 None，由调用方退回 `_estimate_missile_landing`。
    """
    from ..autocut.landing import detect_missile_landing

    tmp_dir = _make_export_tmp(Path("head_probe.mp4"))
    try:
        probe = tmp_dir / "head.mp4"
        _extract_segment(video, probe, clip, source_fps=source_fps, use_cuda=use_cuda)
        frame_rate = _probe_frame_rate(source_fps)
        frames = max(1, int(round(clip.duration_sec * frame_rate)))
        result = detect_missile_landing(
            probe,
            start_frame=0,
            end_frame=frames - 1,
            fps=frame_rate,
            suffix_sec=suffix_sec,
            anchor_sec=getattr(clip, "ocr_end_sec", None),
            show_progress=False,
        )
        return result.t_sec if result.method == "ocr-vanish" else None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_clip(
    config: InferConfig,
    *,
    output_path: Path,
    segments_dir: Path | None = None,
    meta_path: Path | None = None,
    pad_before: float = 2,
    pad_after: float = 0.5,
    max_hit_gap: float = 2.0,
    merge_gap: float = 2.0,
    show_progress: bool = True,
    enable_missile: bool = False,
    missile_pad_before: float = 5.0,
    missile_pad_after: float = 5.0,
    missile_prefix: bool = True,
    use_cuda: bool = False,
    output_fps: float = 60,
    fixed_duration_frames: int = DEFAULT_FIXED_DURATION_FRAMES,
    fixed_duration_accept_min: float = FIXED_DURATION_ACCEPT_MIN,
    fixed_duration_accept_max: float = FIXED_DURATION_ACCEPT_MAX,
    beat_bpm: float | None = None,
    beat_beats: int = 4,
    beat_base_sec: float | None = None,
    beat_pad: str = "borrow",
) -> ClipPlan:
    if show_progress:
        mode_tag = "检测" if not enable_missile else "击倒 + 导弹检测"
        print_step(1, 3, f"建立时间索引并{mode_tag}（{len(config.indices)} 帧）...")

    config = replace(config, roi_only=True, with_missile_roi=enable_missile)

    index = load_or_build_index(config.video)

    if enable_missile:
        warmup_missile_ocr()
        hit_frames, missile_frames = collect_combined(
            config, enable_missile=True, show_progress=show_progress
        )
    else:
        hit_frames = collect_hit_frame_indices(config, show_progress=show_progress)
        missile_frames = []

    if not hit_frames and not missile_frames:
        raise SystemExit("未检测到任何事件，无法生成集锦")

    plan = build_clip_plan(
        hit_frames,
        index,
        pad_before=pad_before,
        pad_after=pad_after,
        max_hit_gap=max_hit_gap,
        merge_gap=merge_gap,
        missile_frames=missile_frames if missile_frames else None,
        missile_pad_before=missile_pad_before,
        missile_pad_after=missile_pad_after,
        missile_prefix=missile_prefix,
        fixed_duration_frames=fixed_duration_frames,
        fixed_duration_fps=output_fps,
        fixed_duration_accept_min=fixed_duration_accept_min,
        fixed_duration_accept_max=fixed_duration_accept_max,
        beat_bpm=beat_bpm,
        beat_beats=beat_beats,
        beat_base_sec=beat_base_sec,
        beat_pad=beat_pad,
    )

    # ---- 片头相位垫片：让击杀踩 BGM 重拍 ----
    # 落地切镜是 BGM 的入场点，也就是重拍网格的原点；片头（导弹副本）比一个拍组
    # 多出多少，整条网格就偏多少。这里先量出落地时刻，再决定片头要补多长——
    # 片头之后那段垫片是该期唯一会变长的内容，正文各段分毫不动。
    if plan.beat_grid is not None:
        landing: float | None
        if enable_missile and plan.head_count > 0:
            # 在片头那段的编码副本上量（与第二阶段同一判据、同一像素）；量不到
            # （文字挂到片段末尾、没有切镜）才退回 ROI 管道的命中原点。
            landing = _scan_head_landing(
                config.video,
                plan.clips[0],
                source_fps=output_fps,
                use_cuda=use_cuda,
                suffix_sec=missile_pad_after,
            )
            if landing is None:
                landing = _estimate_missile_landing(plan, source_fps=config.fps)
        else:
            # 没有导弹：BGM 从片头 0s 进场，网格原点就是 0，垫片补在最前面。
            landing = 0.0
        if landing is not None:
            plan = apply_head_phase_pad(
                plan,
                landing_sec=landing,
                kill_offset_sec=pad_before,
                downbeat_sec=BGM_DOWNBEAT_SEC,
                beats_per_bar=BGM_BEATS_PER_BAR,
                video_duration=index.duration_sec,
            )

    if show_progress:
        print_step(2, 3, "规划剪辑区间...")
        print(f"      {plan.summary_line()}")
        if plan.kill_merged_count:
            print(f"      （相邻图标时段按 {merge_gap}s 合并了 {plan.kill_merged_count} 段）")
        if fixed_duration_frames:
            print(
                f"      （固定时长模式：目标 {fixed_duration_frames} 帧 "
                f"({fixed_duration_frames / output_fps:.1f}s@{output_fps:.0f}fps)，"
                f"已归一 {plan.fixed_duration_normalized} 段，"
                f"接受范围 [{fixed_duration_accept_min:.1f}s, {fixed_duration_accept_max:.1f}s]）"
            )
        if plan.missile_event_count:
            print(f"      （导弹区间前 {missile_pad_before}s 后 {missile_pad_after}s）")
        if missile_prefix and plan.missile_event_count:
            print(f"      （导弹片段已复制到集锦开头，共 {plan.missile_event_count} 段）")
        if plan.tail_trimmed_segments:
            print(
                f"      （与尾段重叠的 {plan.tail_trimmed_segments} 段已截到尾段起点，"
                f"避免重复播放 {plan.tail_trimmed_sec:.2f}s）"
            )
        if plan.tail_dropped_missiles:
            print(
                f"      （与尾段重叠的 {plan.tail_dropped_missiles} 段导弹已整段丢弃，"
                "片头副本同样丢弃，避免重复播放）"
            )
        if plan.beat_summary_line:
            print(f"      {plan.beat_summary_line}")
        if plan.beat_grid is not None:
            # 网格校验：正文里若出现"导弹连排不补 / 补不齐"，从那段起整条节奏会漂，
            # 片头相位垫片修不了，必须在这里报出来（否则一路静默偏拍）。
            breaks = [
                (i, d) for i, d in grid_breaks(plan.clips[plan.head_count :], plan.beat_grid)
            ]
            if breaks:
                head = "、".join(f"第 {i + plan.head_count + 1} 段偏 {d * 1000:.0f}ms" for i, d in breaks[:3])
                print(
                    f"      警告: 有 {len(breaks)} 处片段起点脱离拍组网格（{head}…）——"
                    "后续击杀不再踩重拍，检查导弹连排/补不齐"
                )
        if plan.align_sec is not None:
            where = "落地切镜" if plan.head_count > 0 else "无导弹，BGM 从片头 0s 进场"
            if plan.head_pad_sec > 0:
                print(
                    f"      重拍对齐: {where} {plan.align_sec:.3f}s，片头补 {plan.head_pad_sec:.3f}s "
                    f"-> 击杀落在 BGM 重拍（{BGM_BEATS_PER_BAR} 拍/小节，重拍相位 {BGM_DOWNBEAT_SEC:.4f}s）"
                )
            else:
                print(
                    f"      重拍对齐: {where} {plan.align_sec:.3f}s，片头无需补长（击杀已经踩重拍）"
                )
        if plan.clip_merged_count:
            print(f"      （集锦区间重叠合并了 {plan.clip_merged_count} 段）")
        elif plan.clip_count == (plan.icon_event_count + plan.missile_event_count):
            print("      （每段事件对应一段集锦；未再合并时后两项相同）")
        print(
            "      说明: 图标时段由采样命中合并得到，间隔小于阈值的相邻段会算作同一段，"
            "可能少于或多于真实击倒次数"
        )
    if meta_path is not None:
        save_ranges_json(meta_path, plan, merge_gap=merge_gap)
        if show_progress:
            print(f"      区间 JSON: {meta_path}")

    manifest_path = output_path.with_suffix(".json")
    save_clip_manifest(
        manifest_path,
        plan.clips,
        index,
        source_fps=output_fps,
        source_video=config.video,
        missile_pad_after=missile_pad_after if enable_missile else None,
        beat_grid=plan.beat_grid,
        beat_pad=plan.beat_pad,
        missile_landing_sec=plan.align_sec if plan.head_count > 0 else None,
        head_pad_sec=plan.head_pad_sec if plan.beat_grid is not None else None,
    )
    if show_progress:
        print(f"      片段清单: {manifest_path}")

    if show_progress:
        total_dur = sum(c.duration_sec for c in plan.clips)
        fps_note = f"@{output_fps:.0f}fps" if output_fps != config.fps else ""
        print_step(3, 3, f"ffmpeg 导出 {plan.clip_count} 段（总时长约 {total_dur:.1f}s{fps_note}）...")

    export_highlight_video(
        config.video,
        plan.clips,
        output_path,
        segments_dir=segments_dir,
        show_progress=show_progress,
        use_cuda=use_cuda,
        source_fps=output_fps,
    )
    return plan
