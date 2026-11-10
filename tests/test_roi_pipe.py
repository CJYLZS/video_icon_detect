"""ROI 管道的地���/切片/与整帧路径的一致性。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest

from icon_detect.constants import CLASSIFIER_PATH, MIN_WHITE_PIXELS
from icon_detect.detection import missile as missile_mod
from icon_detect.detection.infer import (
    InferConfig,
    collect_hit_frame_indices,
    detection_regions,
)
from icon_detect.detection.missile import (
    detect_missile_roi,
    detect_missile_text,
    missile_roi_rect,
)
from icon_detect.detection.roi import (
    crop_detect_roi,
    detect_frame,
    detect_roi,
    detect_roi_rect,
    even_rect,
    load_template,
)
from icon_detect.video.source import RoiPipeSource, StackedRegions

ROOT = Path(__file__).resolve().parent.parent
LANDSCAPE = (1640, 2360, 3)
PORTRAIT = (2360, 1640, 3)


def _strip_from(frame: np.ndarray, regions: StackedRegions) -> np.ndarray:
    strip = np.zeros(regions.shape, np.uint8)
    y = 0
    for x0, y0, w, h in regions.rects:
        strip[y : y + h, :w] = frame[y0 : y0 + h, x0 : x0 + w]
        y += h
    return strip


class TestEvenRect:
    def test_expands_odd_size_to_even(self) -> None:
        # 65x70 的击倒 ROI 在 yuv420p 上会被 ffmpeg 悄悄挪 1px，先在 Python 里对齐
        assert even_rect((788, 1274, 853, 1344), PORTRAIT) == (788, 1274, 66, 70)

    def test_odd_offset_snaps_down(self) -> None:
        x, y, w, h = even_rect((11, 7, 41, 27), PORTRAIT)
        assert (x, y) == (10, 6)
        assert (w, h) == (32, 22)

    def test_clamps_at_frame_edge(self) -> None:
        x, y, w, h = even_rect((1630, 2350, 1640, 2360), PORTRAIT)
        assert x + w <= PORTRAIT[1]
        assert y + h <= PORTRAIT[0]
        assert w % 2 == 0 and h % 2 == 0

    def test_keeps_minimum_size(self) -> None:
        assert even_rect((0, 0, 0, 0), PORTRAIT)[2:] == (2, 2)


class TestStackedRegions:
    def test_geometry(self) -> None:
        r = StackedRegions(((788, 1274, 66, 70), (656, 306, 328, 166)))
        assert r.strip_w == 328
        assert r.strip_h == 236
        assert r.shape == (236, 328, 3)
        assert r.offsets() == ((788, 1274), (656, 306))

    def test_single_region_filter(self) -> None:
        expr = StackedRegions(((788, 1274, 66, 70),)).filter_expr()
        assert expr == "[0:v]crop=66:70:788:1274[r0];[r0]null[out]"

    def test_two_region_filter_pads_to_same_width(self) -> None:
        expr = StackedRegions(((788, 1274, 66, 70), (656, 306, 328, 166))).filter_expr()
        assert "[0:v]crop=66:70:788:1274,pad=328:70:0:0[r0]" in expr
        assert "[0:v]crop=328:166:656:306[r1]" in expr
        assert expr.endswith("[r0][r1]vstack=inputs=2[out]")

    def test_split_returns_each_region(self) -> None:
        regions = StackedRegions(((788, 1274, 66, 70), (656, 306, 328, 166)))
        frame = np.random.default_rng(0).integers(0, 255, PORTRAIT, dtype=np.uint8)
        kd, missile = regions.split(_strip_from(frame, regions))
        assert np.array_equal(kd, frame[1274:1344, 788:854])
        assert np.array_equal(missile, frame[306:472, 656:984])
        assert kd.flags["C_CONTIGUOUS"] and missile.flags["C_CONTIGUOUS"]


class TestDetectionRegions:
    def test_matches_the_crop_used_by_the_full_frame_path(self) -> None:
        for shape in (LANDSCAPE, PORTRAIT):
            frame = np.zeros(shape, np.uint8)
            roi, offset = crop_detect_roi(frame)
            rect = detection_regions(shape, with_missile=False).rects[0]
            assert offset == (rect[0], rect[1])
            assert roi.shape[:2] == (rect[3], rect[2])

    def test_missile_roi_is_appended_when_asked(self) -> None:
        assert len(detection_regions(LANDSCAPE, with_missile=False).rects) == 1
        regions = detection_regions(LANDSCAPE, with_missile=True)
        assert len(regions.rects) == 2
        x1, y1, x2, y2 = missile_roi_rect(LANDSCAPE)
        assert regions.rects[1] == even_rect((x1, y1, x2, y2), LANDSCAPE)


class TestRoiPipeSourceGeometry:
    def test_output_args_carry_the_filter(self) -> None:
        src = RoiPipeSource(
            Path("unused.mp4"),
            lambda shape: detection_regions(shape, with_missile=True),
        )
        src._configure(LANDSCAPE)
        args = src._output_args()
        assert args[0] == "-filter_complex"
        assert args[1] == src.regions.filter_expr()
        assert args[2:] == ["-map", "[out]"]
        assert (src._out_w, src._out_h) == (src.regions.strip_w, src.regions.strip_h)

    def test_frame_bytes_follow_the_strip_not_the_frame(self) -> None:
        src = RoiPipeSource(
            Path("unused.mp4"),
            lambda shape: detection_regions(shape, with_missile=True),
        )
        src._configure(LANDSCAPE)
        strip = src.regions.shape
        assert strip[0] * strip[1] * 3 * 20 < 2360 * 1640 * 3


class TestDetectRoiEquivalence:
    def test_roi_and_frame_paths_agree_on_a_pasted_icon(self) -> None:
        tpl_bin, tpl_gray, tpl_mask, meta = load_template()
        icon = cv2.imread(str(ROOT / "template" / "knockdown_color.jpg"))
        assert icon is not None
        frame = np.zeros(LANDSCAPE, np.uint8)
        kd = detection_regions(LANDSCAPE, with_missile=False).rects[0]
        frame[kd[1] : kd[1] + icon.shape[0], kd[0] : kd[0] + icon.shape[1]] = icon

        by_frame = detect_frame(frame, tpl_bin, tpl_gray, tpl_mask, meta)
        roi, offset = crop_detect_roi(frame)
        by_roi = detect_roi(roi, tpl_bin, tpl_gray, tpl_mask, meta, offset=offset)

        assert by_frame["present"] is True
        assert by_roi["present"] is True
        assert abs(by_frame["score"] - by_roi["score"]) < 1e-6

    def test_blank_frame_is_a_miss_in_both_paths(self) -> None:
        tpl_bin, tpl_gray, tpl_mask, meta = load_template()
        frame = np.zeros(LANDSCAPE, np.uint8)
        roi, offset = crop_detect_roi(frame)
        assert detect_frame(frame, tpl_bin, tpl_gray, tpl_mask, meta)["present"] is False
        assert (
            detect_roi(roi, tpl_bin, tpl_gray, tpl_mask, meta, offset=offset)["present"]
            is False
        )


class _StubOcr:
    txts: tuple[str, ...]

    def __init__(self, texts: tuple[str, ...]) -> None:
        self.txts = texts

    def __call__(self, _img) -> "_StubOcr":
        return self


class TestMissileRoi:
    def test_roi_path_matches_frame_path(self, monkeypatch) -> None:
        monkeypatch.setattr(missile_mod, "_ocr_engine", _StubOcr(("后自动引爆",)))
        frame = np.zeros(LANDSCAPE, np.uint8)
        x1, y1, x2, y2 = missile_roi_rect(LANDSCAPE)
        side = int(MIN_WHITE_PIXELS**0.5) + 8
        frame[y1 + 8 : y1 + 8 + side, x1 + 8 : x1 + 8 + side] = (40, 220, 40)  # 绿字

        assert detect_missile_text(frame) is True
        assert detect_missile_roi(frame[y1:y2, x1:x2]) is True

    def test_empty_roi_is_a_miss(self) -> None:
        assert detect_missile_text(np.zeros(LANDSCAPE, np.uint8)) is False
        x1, y1, x2, y2 = missile_roi_rect(LANDSCAPE)
        assert detect_missile_roi(np.zeros(LANDSCAPE, np.uint8)[y1:y2, x1:x2]) is False


@pytest.fixture
def real_video() -> Path:
    video = ROOT / "data" / "0911.mp4"
    if not video.is_file() or not CLASSIFIER_PATH.is_file():
        pytest.skip("本地素材或分类器缺失")
    return video


class TestRoiPipeMatchesFullFrame:
    def test_same_hits_over_a_short_window(self, real_video: Path) -> None:
        from icon_detect.video.index import load_or_build_index

        index = load_or_build_index(real_video)
        fps = len(index.frame_indices) / index.duration_sec
        i0 = index.locate_first_at_or_after(60.0)
        i1 = index.locate_last_at_or_before(66.0)
        indices = list(range(i0, i1 + 1, max(1, int(round(fps / 10.0)))))

        base = InferConfig(video=real_video, indices=indices, fps=fps, cls_only=True)
        by_frame = collect_hit_frame_indices(base)
        by_roi = collect_hit_frame_indices(replace(base, roi_only=True))
        assert by_roi == by_frame
