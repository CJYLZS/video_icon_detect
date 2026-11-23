"""同名 JSON 清单解析 + 输入视频媒体信息探测。"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..constants import FFPROBE


@dataclass(frozen=True)
class MediaInfo:
    """ffprobe 实测的输入视频基本信息。"""

    width: int
    height: int
    fps: float
    duration_sec: float
    has_audio: bool
    sample_rate: int = 0  # 音频采样率（无音频流时为 0）


@dataclass(frozen=True)
class ManifestInfo:
    """同名 clip 清单中 auto-cut 需要的信息（全部为输入视频时间轴）。"""

    path: Path | None
    tail_start_sec: float | None
    missile_span: tuple[float, float] | None  # (start_sec, end_sec)，仅当首段为导弹
    missile_pad_after_sec: float | None = None  # 清单记录的导弹片段后延秒数（落地切镜搜索后缀）
    missile_ocr_end_sec: float | None = None  # 末次导弹 OCR 命中（落地切镜搜索锚点）
    missile_landing_sec: float | None = None  # 落地切镜位置（第一阶段算好，免重扫）
    beat_speed: float | None = None  # 第一阶段按 BPM 推导出的精确倍速
    beat_bpm: float | None = None
    beat_beats: int | None = None
    beat_base_sec: float | None = None
    beat_pad: str | None = None  # 第一阶段补长策略（borrow / tail）


def probe_media_info(video_path: Path) -> MediaInfo:
    """用 ffprobe 读取宽度/高度/帧率/时长/是否有音频流。"""
    if not FFPROBE.is_file():
        raise FileNotFoundError(f"ffprobe 不存在: {FFPROBE}")
    cmd = [
        str(FFPROBE),
        "-v", "error",
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate,codec_type,sample_rate:format=duration",
        "-of", "json",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {(proc.stderr or proc.stdout or '').strip()}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise RuntimeError(f"ffprobe 未返回流信息: {video_path}")

    v = next((s for s in streams if s.get("codec_type") == "video"), streams[0])
    width = int(v.get("width", 0))
    height = int(v.get("height", 0))
    fps = _parse_rate(v.get("avg_frame_rate")) or _parse_rate(v.get("r_frame_rate")) or 30.0
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration", 0.0) or 0.0)
    if duration <= 0:
        duration = float(v.get("duration", 0.0) or 0.0)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    sample_rate = 0
    if has_audio:
        a = next(s for s in streams if s.get("codec_type") == "audio")
        sample_rate = int(a.get("sample_rate", 0) or 0)
        if sample_rate <= 0:
            raise RuntimeError(f"ffprobe 未返回音频采样率: {video_path}")
    if width <= 0 or height <= 0 or duration <= 0:
        raise RuntimeError(f"ffprobe 返回的媒体信息不完整: {video_path}")
    return MediaInfo(
        width=width,
        height=height,
        fps=fps,
        duration_sec=duration,
        has_audio=has_audio,
        sample_rate=sample_rate,
    )


def _parse_rate(text: str | None) -> float | None:
    if not text:
        return None
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else None
        return float(text)
    except (TypeError, ValueError):
        return None


def load_manifest(video_path: Path, json_path: Path | None = None) -> ManifestInfo:
    """读取与视频同名的 clip 清单 JSON；不存在时返回空信息。"""
    if json_path is None:
        json_path = video_path.with_suffix(".json")
    if not json_path.is_file():
        return ManifestInfo(
            path=None, tail_start_sec=None, missile_span=None, missile_ocr_end_sec=None
        )

    data = json.loads(json_path.read_text(encoding="utf-8"))
    segments = data.get("segments") or []

    tail_start: float | None = None
    for seg in reversed(segments):
        if seg.get("type") == "tail":
            out = seg.get("output") or {}
            start = out.get("start_sec")
            if start is not None:
                tail_start = float(start)
            break

    # 锚点与 missile_span 同在**输出时间轴**（清单里所有时间都是输出轴）。
    # landing 用 index.locate_* 把它映射回输入视频帧号，两种时间轴不能混用。
    missile_span: tuple[float, float] | None = None
    missile_ocr_end: float | None = None
    if segments:
        first = segments[0]
        if first.get("type") == "missile":
            out = first.get("output") or {}
            s, e = out.get("start_sec"), out.get("end_sec")
            if s is not None and e is not None and float(e) > float(s):
                missile_span = (float(s), float(e))
            raw_ocr = first.get("missile_ocr_end_sec")
            if raw_ocr is not None and missile_span is not None:
                try:
                    value = float(raw_ocr)
                except (TypeError, ValueError):
                    value = 0.0
                # 只接受落在片段区间内的值：越界的锚点说明清单被改坏过，
                # 用它当窗口会把搜索区推到画面之外。
                if missile_span[0] <= value <= missile_span[1]:
                    missile_ocr_end = value

    # 落地切镜位置：第一阶段在源视频上按同一套"文字消失"判据算出来写进清单，
    # 第二阶段直接采用（省一次逐帧 OCR，且与第一阶段补片头垫片用的是同一个值）。
    # 只接受落在片头导弹片段区间内的值，越界说明清单被改坏过，退回自检。
    landing: float | None = None
    raw_landing = data.get("missile_landing_sec")
    if raw_landing is not None and missile_span is not None:
        try:
            value = float(raw_landing)
        except (TypeError, ValueError):
            value = -1.0
        if 0.0 <= value <= missile_span[1] + 1e-6:
            landing = value

    # 落地切镜搜索后缀：save_clip_manifest 仅在 --missile 开启时写入。
    # 老清单没有该字段、或值非法/非正（会让搜索窗口塌成 1s 预滚）时一律留空，
    # 交给 plan_autocut 回退到显式参数 -> constants.MISSILE_PAD_AFTER。
    pad_after: float | None = None
    raw_pad = data.get("missile_pad_after_sec")
    if raw_pad is not None:
        try:
            value = float(raw_pad)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            pad_after = value

    # 节拍参数：第一阶段按 BPM 量化并算出精确倍速，写进 beat 段。
    # 第二阶段优先采用它（同一份清单=同一条渲染配方），缺失时回退到 --speed。
    beat_speed = beat_bpm = beat_beats = beat_base_sec = None
    raw_beat = data.get("beat")
    if isinstance(raw_beat, dict):
        try:
            sp = float(raw_beat["speed"])
            if sp > 0:
                beat_speed = sp
        except (KeyError, TypeError, ValueError):
            pass
        try:
            bp = float(raw_beat["bpm"])
            if bp > 0:
                beat_bpm = bp
        except (KeyError, TypeError, ValueError):
            pass
        try:
            bs = int(raw_beat["beats"])
            if bs > 0:
                beat_beats = bs
        except (KeyError, TypeError, ValueError):
            pass
        try:
            bb = float(raw_beat["base_sec"])
            if bb > 0:
                beat_base_sec = bb
        except (KeyError, TypeError, ValueError):
            pass

    # 补长策略：只留在清单里供追溯，第二阶段不据此改滤镜；缺失/非法即为 None。
    beat_pad: str | None = None
    if isinstance(raw_beat, dict):
        raw_pad_name = raw_beat.get("pad")
        if isinstance(raw_pad_name, str) and raw_pad_name.strip():
            beat_pad = raw_pad_name.strip()

    return ManifestInfo(
        path=json_path,
        tail_start_sec=tail_start,
        missile_span=missile_span,
        missile_pad_after_sec=pad_after,
        missile_ocr_end_sec=missile_ocr_end,
        missile_landing_sec=landing,
        beat_speed=beat_speed,
        beat_bpm=beat_bpm,
        beat_beats=beat_beats,
        beat_base_sec=beat_base_sec,
        beat_pad=beat_pad,
    )
