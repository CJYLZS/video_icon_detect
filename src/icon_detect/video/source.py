"""从视频或抽帧目录按帧号读取判定所需的像素。"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from ..constants import FFMPEG


def load_bgr(path: Path) -> np.ndarray:
    frame = cv2.imread(str(path))
    if frame is None:
        raise FileNotFoundError(f"无法读取图片: {path}")
    return frame


def open_video(video_path: Path) -> tuple[cv2.VideoCapture, int, float]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频: {video_path}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    return cap, total, fps


def _normalize_orientation_deg(value: float) -> int:
    deg = int(round(value)) % 360
    candidates = (0, 90, 180, 270)
    nearest = min(candidates, key=lambda x: abs(x - deg))
    if abs(nearest - deg) <= 2:
        return nearest
    return 0


def _apply_orientation(frame: np.ndarray, orientation_deg: float) -> np.ndarray:
    deg = _normalize_orientation_deg(orientation_deg)
    if deg == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if deg == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if deg == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame


def _get_capture_orientation(cap: cv2.VideoCapture) -> float:
    prop = getattr(cv2, "CAP_PROP_ORIENTATION_META", None)
    if prop is None:
        return 0.0
    return float(cap.get(prop))


def _resolve_orientation_for_manual_apply(cap: cv2.VideoCapture) -> float:
    orientation_deg = _get_capture_orientation(cap)
    auto_prop = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", None)
    if auto_prop is None:
        return orientation_deg
    cap.set(auto_prop, 0)
    if cap.get(auto_prop) >= 0.5:
        return 0.0
    return orientation_deg


def find_frame_image_path(image_dir: Path, idx: int) -> Path | None:
    for ext in (".jpg", ".png"):
        plain = image_dir / f"frame_{idx:05d}{ext}"
        if plain.is_file():
            return plain
    for ext in (".jpg", ".png"):
        tagged = sorted(
            p
            for p in image_dir.glob(f"frame_{idx:05d}_*{ext}")
            if "_icon" not in p.stem
        )
        if tagged:
            return tagged[0]
    return None


def parse_frame_index_from_path(path: Path) -> int | None:
    stem = path.stem
    if not stem.startswith("frame_"):
        return None
    frame_str = stem[6:].split("_", 1)[0]
    if frame_str.isdigit():
        return int(frame_str)
    return None


def resolve_media_source(video: Path, image_dir: Path | None) -> tuple[Path | None, Path | None]:
    if image_dir and image_dir.is_dir():
        return None, image_dir
    if video.is_file():
        return video, None
    return None, image_dir


def _read_video_frame_at(
    cap: cv2.VideoCapture,
    idx: int,
    orientation_deg: float,
) -> np.ndarray | None:
    if not cap.set(cv2.CAP_PROP_POS_FRAMES, idx):
        return None
    ok, frame = cap.read()
    if not ok:
        return None
    return _apply_orientation(frame, orientation_deg)


class FrameSource:
    def __init__(self, video_path: Path | None, image_dir: Path | None) -> None:
        self._video_path = video_path
        self._image_dir = image_dir
        self._cap: cv2.VideoCapture | None = None
        self._orientation_deg = 0.0
        self._next_frame: int | None = None

    def __enter__(self) -> FrameSource:
        if self._video_path is not None and self._image_dir is None:
            cap = cv2.VideoCapture(str(self._video_path))
            if not cap.isOpened():
                raise RuntimeError(f"无法打开视频: {self._video_path}")
            self._cap = cap
            self._orientation_deg = _resolve_orientation_for_manual_apply(cap)
        return self

    def __exit__(self, *args: object) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self._next_frame = None

    def _load_video(self, idx: int) -> np.ndarray | None:
        assert self._cap is not None
        cap = self._cap
        orient = self._orientation_deg

        if self._next_frame is None or idx < self._next_frame:
            frame = _read_video_frame_at(cap, idx, orient)
            if frame is not None:
                self._next_frame = idx + 1
            return frame

        frame = None
        for _ in range(idx - self._next_frame + 1):
            ok, raw = cap.read()
            if not ok:
                self._next_frame = None
                return None
            frame = raw
        self._next_frame = idx + 1
        return _apply_orientation(frame, orient)

    def load(self, idx: int) -> np.ndarray | None:
        if self._image_dir is not None:
            path = find_frame_image_path(self._image_dir, idx)
            if path is None:
                return None
            return cv2.imread(str(path))
        if self._cap is None:
            return None
        return self._load_video(idx)

    def position_msec(self) -> float:
        if self._cap is None:
            return 0.0
        return float(self._cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)


def probe_frame_size(video_path: Path) -> tuple[int, int]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频: {video_path}")
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()


@dataclass(frozen=True)
class StackedRegions:
    """把若干 ROI 按行竖直拼成一条窄带输出：宽度取最大者，其余补 pad。

    这样单次解码只需要搬判定真正用到的那几块像素，不必把整帧过管道。
    """

    rects: tuple[tuple[int, int, int, int], ...]

    @property
    def strip_w(self) -> int:
        return max(r[2] for r in self.rects)

    @property
    def strip_h(self) -> int:
        return sum(r[3] for r in self.rects)

    @property
    def shape(self) -> tuple[int, int, int]:
        return self.strip_h, self.strip_w, 3

    def offsets(self) -> tuple[tuple[int, int], ...]:
        return tuple((r[0], r[1]) for r in self.rects)

    def filter_expr(self) -> str:
        max_w = self.strip_w
        parts: list[str] = []
        for i, (x, y, w, h) in enumerate(self.rects):
            pad = f",pad={max_w}:{h}:0:0" if w != max_w else ""
            parts.append(f"[0:v]crop={w}:{h}:{x}:{y}{pad}[r{i}]")
        labels = "".join(f"[r{i}]" for i in range(len(self.rects)))
        if len(self.rects) > 1:
            parts.append(f"{labels}vstack=inputs={len(self.rects)}[out]")
        else:
            parts.append(f"{labels}null[out]")
        return ";".join(parts)

    def split(self, strip: np.ndarray) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        y = 0
        for _x, _y, w, h in self.rects:
            out.append(np.ascontiguousarray(strip[y : y + h, :w]))
            y += h
        return out


class _FfmpegPipe:
    """ffmpeg 管道取帧：顺序读、按帧号跳过。子类决定管道里搬什么像素。"""

    def __init__(self, video_path: Path, pts_index=None) -> None:
        self._video_path = video_path
        self._pts_index = pts_index
        self._proc: subprocess.Popen | None = None
        self._out_w = 0
        self._out_h = 0
        self._frame_bytes = 0
        self._next_idx = 0

    # --- 子类钩子 ---------------------------------------------------
    def _configure(self, source_shape: tuple[int, int, int]) -> None:
        self._out_h, self._out_w = source_shape[:2]

    def _output_args(self) -> list[str]:
        return []

    # --- 公共实现 ---------------------------------------------------
    def __enter__(self):
        w, h = probe_frame_size(self._video_path)
        self._configure((h, w, 3))
        self._frame_bytes = self._out_w * self._out_h * 3
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._proc:
            try:
                self._proc.stdout.close()
            except Exception:
                pass
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except Exception:
                self._proc.kill()
            self._proc = None

    def load(self, idx: int) -> np.ndarray | None:
        if self._proc is None:
            start_sec = 0.0
            if self._pts_index and 0 <= idx < len(self._pts_index.pts_sec):
                start_sec = self._pts_index.pts_sec[idx]
            self._start(start_sec)
            self._next_idx = idx

        if idx < self._next_idx:
            return None

        while self._next_idx < idx:
            self._proc.stdout.read(self._frame_bytes)
            self._next_idx += 1

        raw = self._proc.stdout.read(self._frame_bytes)
        if len(raw) != self._frame_bytes:
            return None
        self._next_idx = idx + 1
        return np.frombuffer(raw, np.uint8).reshape((self._out_h, self._out_w, 3))

    def position_msec(self) -> float:
        if self._pts_index and self._next_idx > 0:
            i = min(self._next_idx - 1, len(self._pts_index.pts_sec) - 1)
            return self._pts_index.pts_sec[i] * 1000.0
        return 0.0

    def _start(self, start_sec: float) -> None:
        self.close()
        cmd = [
            str(FFMPEG),
            "-ss",
            f"{start_sec:.6f}",
            "-i",
            str(self._video_path),
        ]
        cmd += self._output_args()
        cmd += [
            "-vsync",
            "0",
            "-pix_fmt",
            "bgr24",
            "-f",
            "rawvideo",
            "-an",
            "-nostats",
            "-loglevel",
            "error",
            "pipe:",
        ]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


class FFmpegSource(_FfmpegPipe):
    """整帧管道：需要画框、导出命中帧时才用。"""


class RoiPipeSource(_FfmpegPipe):
    """只搬 ROI 的管道：判定阶段用，管道里没有整帧。"""

    def __init__(
        self,
        video_path: Path,
        regions_for_shape: Callable[[tuple[int, int, int]], StackedRegions],
        pts_index=None,
    ) -> None:
        super().__init__(video_path, pts_index)
        self._regions_for_shape = regions_for_shape
        self.regions: StackedRegions | None = None

    def _configure(self, source_shape: tuple[int, int, int]) -> None:
        self.regions = self._regions_for_shape(source_shape)
        self._out_w = self.regions.strip_w
        self._out_h = self.regions.strip_h

    def _output_args(self) -> list[str]:
        assert self.regions is not None
        return ["-filter_complex", self.regions.filter_expr(), "-map", "[out]"]

    def split(self, strip: np.ndarray) -> list[np.ndarray]:
        assert self.regions is not None
        return self.regions.split(strip)


def load_frame(video_path: Path | None, image_dir: Path | None, idx: int) -> np.ndarray | None:
    if video_path is not None and image_dir is None:
        with FFmpegSource(video_path) as src:
            return src.load(idx)
    with FrameSource(video_path, image_dir) as src:
        return src.load(idx)
