"""批处理/并行判定的等价性：结果必须与逐帧完全一致。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from icon_detect.constants import CLASSIFIER_PATH
from icon_detect.detection import infer as infer_mod
from icon_detect.detection.classifier import classifier_prob, classifier_probs, load_classifier
from icon_detect.detection.infer import (
    FrameDetection,
    InferConfig,
    collect_combined,
    iter_detections,
)
from icon_detect.detection.missile import detect_missile_roi, missile_roi_rect
from icon_detect.detection.roi import detect_roi_rect, even_rect
from icon_detect.video.source import StackedRegions

ROOT = Path(__file__).resolve().parent.parent
MISSILE_VIDEO = ROOT / "data" / "output_with_missile_start.mp4"
SHAPE = (1640, 2360, 3)


def _rois(n: int) -> list[np.ndarray]:
    x, y, w, h = even_rect(detect_roi_rect(SHAPE), SHAPE)
    rng = np.random.default_rng(7)
    return [rng.integers(0, 255, (h, w, 3), dtype=np.uint8) for _ in range(n)]


class _FakeSource:
    """按帧号返回整帧或 None 的假管道，用来验证批处理不改输出顺序。"""

    def __init__(self, frames: dict[int, np.ndarray | None]) -> None:
        self._frames = frames
        self.regions: StackedRegions | None = None

    def load(self, idx: int) -> np.ndarray | None:
        return self._frames.get(idx)


class TestClassifierBatching:
    def test_batched_probs_match_single_frame(self) -> None:
        if not CLASSIFIER_PATH.is_file():
            pytest.skip("分类器权重缺失")
        model, device = load_classifier()
        rois = _rois(40)
        single = [classifier_prob(r, model, device) for r in rois]
        batched = classifier_probs(rois, model, device)
        assert len(batched) == len(single)
        assert max(abs(a - b) for a, b in zip(single, batched)) < 1e-5

    def test_batch_size_boundaries(self) -> None:
        if not CLASSIFIER_PATH.is_file():
            pytest.skip("分类器权重缺失")
        model, device = load_classifier()
        for n in (1, 31, 32, 33, 64):
            assert len(classifier_probs(_rois(n), model, device)) == n


class TestDetectionOrder:
    def test_unreadable_frames_keep_their_position(self) -> None:
        if not CLASSIFIER_PATH.is_file():
            pytest.skip("分类器权重缺失")
        frames = {i: np.zeros(SHAPE, np.uint8) for i in range(70)}
        frames[10] = None
        frames[40] = None
        cfg = InferConfig(video=Path("unused.mp4"), indices=list(range(70)), fps=30.0, cls_only=True)
        out = list(iter_detections(cfg, frame_src=_FakeSource(frames)))
        assert len(out) == 70
        assert [item is None for item in out] == [i in {10, 40} for i in range(70)]
        assert [item.frame_index for item in out if item is not None] == [
            i for i in range(70) if i not in {10, 40}
        ]


def _fake_detections(n: int):
    """5 帧一次击倒，其余帧等待导弹判定。"""
    for i in range(n):
        yield FrameDetection(
            frame_index=i,
            time_sec=i / 30.0,
            frame=None,
            detection={"present": i % 5 == 0, "score": 0.0},
            cls_prob=0.0,
        )


class TestMissileOcrBatch:
    def test_batched_ocr_matches_sequential(self, monkeypatch) -> None:
        monkeypatch.setattr(infer_mod, "iter_detections", lambda cfg: _fake_detections(200))
        monkeypatch.setattr(infer_mod, "_missile_hit", lambda item: item.frame_index % 3 == 0)
        cfg = InferConfig(video=Path("unused.mp4"), indices=list(range(200)), fps=30.0, cls_only=True)

        hits, missiles_serial = collect_combined(cfg, enable_missile=True, ocr_workers=1)
        hits2, missiles_par = collect_combined(cfg, enable_missile=True, ocr_workers=4)

        assert hits2 == hits
        assert missiles_par == missiles_serial
        # 击倒帧不参与导弹判定（elif 分支），顺序与采样顺序一致
        assert missiles_serial == [i for i in range(200) if i % 5 != 0 and i % 3 == 0]

    def test_concurrent_ocr_agrees_with_sequential(self) -> None:
        if not MISSILE_VIDEO.is_file():
            pytest.skip("本地素材缺失")
        from icon_detect.video.index import load_or_build_index
        from icon_detect.video.source import FFmpegSource

        index = load_or_build_index(MISSILE_VIDEO)
        x0, y0, x1, y1 = missile_roi_rect(SHAPE)
        rois: list[np.ndarray] = []
        with FFmpegSource(MISSILE_VIDEO, index) as src:
            for k in range(0, 900, 3):
                frame = src.load(k)
                if frame is None:
                    break
                if frame.shape[:2] != SHAPE[:2]:
                    pytest.skip("素材尺寸与常量不符")
                rois.append(frame[y0:y1, x0:x1].copy())
        assert rois, "没有取到帧"

        seq = [detect_missile_roi(r) for r in rois]
        with ThreadPoolExecutor(max_workers=4) as pool:
            par = list(pool.map(detect_missile_roi, rois))
        assert par == seq
        assert any(seq), "素材里应至少有一帧识别出导弹文字"
