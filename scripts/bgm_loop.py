"""把一首 BGM 按拍长拼成够长的版本：原曲播完 → 尾部补静音凑满小节 → 从头再接。

为什么不是「在曲中间剪一刀再接」：那样会把结尾切掉，而且接缝落在乐句中间。
正确做法是让原曲自然收尾，只把**最后那个没唱满的小节**用数字静音补齐，
于是每段的长度都是整数拍（整数小节），下一段开头正好落在小节线上，拍点不漂；
听感上是「一首放完、静音补齐、下一首开始」。

响度同时对齐到 --target-lufs（默认 -13.8 LUFS，与本项目旧 BGM 一致），
否则换曲子后混音里音乐和枪声的比例会变。

用法：
    python scripts/bgm_loop.py                       # data/bgm_src.wav -> data/bgm.wav
    python scripts/bgm_loop.py --bpm 90 --copies 3 --target-lufs -13.8
    python scripts/bgm_loop.py --dry-run             # 只算长度和小节，不写文件
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from icon_detect.constants import FFMPEG  # noqa: E402

# 抗爆音的短淡入：曲首样本通常不是 0，静音后直接接会「咔」一下
DEFAULT_FADE_IN_MS = 5.0
# TPDF 抖动幅度（1 LSB 的一半，量化前加入），固定种子保证可复现
DEFAULT_DITHER_SEED = 11


def read_wav(path: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(path), "rb") as w:
        channels, sr, width = w.getnchannels(), w.getframerate(), w.getsampwidth()
        if width != 2:
            raise SystemExit(f"{path} 不是 16 bit PCM（getsampwidth={width}）")
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return frames.astype(np.float32).reshape(-1, channels) / 32768.0, sr, channels


def write_wav(path: Path, data: np.ndarray, sr: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(data.shape[1])
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def bar_padding(frames: int, bar_samples: int) -> int:
    """把帧数补到整小节所需的静音帧数（已经是整小节就是 0）。"""
    return (-frames) % bar_samples


def measure_loudness(path: Path) -> tuple[float, float]:
    """返回 (整体响度 LUFS, 真峰 dBFS)。"""
    proc = subprocess.run(
        [str(FFMPEG), "-hide_banner", "-nostats", "-i", str(path),
         "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace",
    )
    text = proc.stderr
    lufs = re.findall(r"I:\s+(-?\d+\.\d+) LUFS", text)
    peak = re.findall(r"Peak:\s+(-?\d+\.\d+) dBFS", text)
    if not lufs or not peak:
        raise SystemExit(f"读不出响度：{path}\n{text[-1500:]}")
    return float(lufs[-1]), float(peak[-1])


def build(
    src: Path,
    out: Path,
    bpm: float,
    beats: int,
    copies: int,
    target_lufs: float,
    fade_in_ms: float,
    dither_seed: int,
    dry_run: bool,
) -> dict:
    audio, sr, channels = read_wav(src)
    beat_samples = 60.0 / bpm * sr
    bar_samples = round(beat_samples * beats)
    # 拍长在采样点上必须整数，否则拼 N 段后会累积相位误差
    if abs(beat_samples - round(beat_samples)) > 1e-6:
        raise SystemExit(f"{bpm} bpm @ {sr} Hz 的拍长不是整数样本（{beat_samples:.3f}）")
    beat_samples = round(beat_samples)
    bar_samples = beat_samples * beats

    frames = len(audio)
    pad = bar_padding(frames, bar_samples)
    segment = frames + pad
    total = segment * copies
    info = {
        "src": str(src),
        "src_sec": frames / sr,
        "src_beats": frames / beat_samples,
        "src_bars": frames / bar_samples,
        "pad_sec": pad / sr,
        "segment_sec": segment / sr,
        "segment_bars": segment / bar_samples,
        "total_sec": total / sr,
        "total_beats": total / beat_samples,
        "total_bars": total / bar_samples,
        "sample_rate": sr,
        "channels": channels,
        "bpm": bpm,
        "beats": beats,
        "copies": copies,
    }

    if dry_run:
        info["written"] = False
        return info

    head = audio.copy()
    fade = int(round(fade_in_ms / 1000.0 * sr))
    if fade > 0:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade, dtype=np.float32))
        head[:fade] *= ramp[:, None]

    one = np.concatenate([head, np.zeros((pad, channels), dtype=np.float32)], axis=0)
    looped = np.tile(one, (copies, 1))

    # 先写 unity 版本量响度，再按目标响度定增益（两遍量测，避免猜）
    tmp = out.with_suffix(".unity.tmp.wav")
    write_wav(tmp, looped, sr)
    loudness, true_peak = measure_loudness(tmp)
    tmp.unlink(missing_ok=True)
    gain_db = target_lufs - loudness

    rng = np.random.default_rng(dither_seed)
    dither = (rng.random(looped.shape, dtype=np.float32) - rng.random(looped.shape, dtype=np.float32))
    out_data = looped * (10.0 ** (gain_db / 20.0)) + dither / 32767.0 * 0.5
    write_wav(out, out_data, sr)

    final_lufs, final_peak = measure_loudness(out)
    info.update({
        "written": True,
        "unity_lufs": loudness,
        "unity_true_peak": true_peak,
        "gain_db": gain_db,
        "lufs": final_lufs,
        "true_peak": final_peak,
        "bytes": out.stat().st_size,
    })
    return info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按拍长把 BGM 拼长：尾部补静音凑满小节后从头再接")
    parser.add_argument("--src", type=Path, default=ROOT / "data" / "bgm_src.wav",
                        help="原始 BGM（默认 data/bgm_src.wav）")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bgm.wav",
                        help="输出（默认 data/bgm.wav，即流水线读取的文件）")
    parser.add_argument("--bpm", type=float, default=90.0, help="原曲实测速度，默认 90")
    parser.add_argument("--beats", type=int, default=4, help="一小节的拍数，默认 4")
    parser.add_argument("--copies", type=int, default=3, help="拼几段，默认 3")
    parser.add_argument("--target-lufs", type=float, default=-13.8, help="整体响度目标，默认 -13.8 LUFS")
    parser.add_argument("--fade-in-ms", type=float, default=DEFAULT_FADE_IN_MS,
                        help=f"每段开头的余弦淡入，默认 {DEFAULT_FADE_IN_MS} ms")
    parser.add_argument("--dither-seed", type=int, default=DEFAULT_DITHER_SEED)
    parser.add_argument("--dry-run", action="store_true", help="只打印长度/小节换算，不写文件")
    args = parser.parse_args(argv)

    if not args.src.exists():
        raise SystemExit(f"找不到 {args.src}")
    if args.copies < 1:
        raise SystemExit("--copies 至少 1")

    info = build(
        src=args.src, out=args.out, bpm=args.bpm, beats=args.beats, copies=args.copies,
        target_lufs=args.target_lufs, fade_in_ms=args.fade_in_ms,
        dither_seed=args.dither_seed, dry_run=args.dry_run,
    )
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
