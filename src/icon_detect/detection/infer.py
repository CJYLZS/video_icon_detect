"""击倒图标检测流水线（读帧 + 模板/分类器）。"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np

from ..constants import DEFAULT_CLS_THRESH, DEFAULT_MATCH_THRESH
from ..utils.progress import create_pbar, print_step
from ..video.source import (
    FFmpegSource,
    FrameSource,
    RoiPipeSource,
    StackedRegions,
    resolve_media_source,
)
from .classifier import CLASSIFIER_BATCH, classifier_probs, load_classifier
from .missile import detect_missile_roi, detect_missile_text, missile_roi_rect
from .roi import (
    crop_detect_roi,
    detect_roi,
    detect_roi_rect,
    draw_detection,
    even_rect,
    load_template,
    load_template_meta,
)

# 导弹 OCR 每帧 ~5.3ms，一次攒一批丢给线程池（实测 4 线程 2.84ms/帧、8 线程 2.47ms）；
# 取 4 是因为判定循环同时还在解码，线程再多只是和 ffmpeg 抢核。
MISSILE_OCR_BATCH = 32
MISSILE_OCR_WORKERS = 4


@dataclass
class InferConfig:
    video: Path
    indices: list[int]
    fps: float
    image_dir: Path | None = None
    match_thresh: float = DEFAULT_MATCH_THRESH
    use_classifier: bool = False
    cls_only: bool = False
    cls_thresh: float = DEFAULT_CLS_THRESH
    roi_only: bool = False
    with_missile_roi: bool = False


@dataclass
class FrameDetection:
    frame_index: int
    time_sec: float
    frame: np.ndarray | None
    detection: dict
    cls_prob: float | None
    knockdown_roi: np.ndarray | None = None
    missile_roi: np.ndarray | None = None


@dataclass
class InferResult:
    detections: list[FrameDetection]
    skipped: int


def detection_regions(
    frame_shape: tuple[int, ...],
    *,
    with_missile: bool,
) -> StackedRegions:
    """判定需要的 ROI：击倒图标，外加（可选）导弹绿字。"""
    rects = [even_rect(detect_roi_rect(frame_shape), frame_shape)]
    if with_missile:
        rects.append(even_rect(missile_roi_rect(frame_shape), frame_shape))
    return StackedRegions(tuple(rects))


def _load_classifier_bundle(use_classifier: bool, *, cls_only: bool = False):
    if not use_classifier and not cls_only:
        return None, None
    bundle = load_classifier()
    if not bundle:
        raise FileNotFoundError("分类器不存在，请先 python main.py train ...")
    return bundle


def _missile_hit(item: FrameDetection) -> bool:
    if item.missile_roi is not None:
        return detect_missile_roi(item.missile_roi)
    if item.frame is None:
        return False
    return detect_missile_text(item.frame)


def _iter_with_source(
    config: InferConfig,
    src: FrameSource | FFmpegSource | RoiPipeSource,
) -> Iterator[FrameDetection | None]:
    if config.cls_only:
        tpl_bin = tpl_gray = tpl_mask = None
        meta = load_template_meta()
    else:
        tpl_bin, tpl_gray, tpl_mask, meta = load_template()
    cls_model, cls_device = _load_classifier_bundle(
        config.use_classifier, cls_only=config.cls_only
    )

    regions = getattr(src, "regions", None)
    strip_offset = regions.offsets()[0] if regions is not None else (0, 0)

    # 待判定的一批：None 表示该帧读不出来（要原样占位，保持输出顺序）
    pending: list[tuple[int, np.ndarray, tuple[int, int], np.ndarray | None, np.ndarray | None] | None] = []

    def flush() -> Iterator[FrameDetection | None]:
        rois = [entry[1] for entry in pending if entry is not None]
        probs = (
            classifier_probs(rois, cls_model, cls_device)
            if cls_model is not None and rois
            else []
        )
        prob_iter = iter(probs)
        for entry in pending:
            if entry is None:
                yield None
                continue
            idx, kd_roi, offset, frame, missile_roi = entry
            cls_p = next(prob_iter) if cls_model is not None else None
            det = detect_roi(
                kd_roi,
                tpl_bin,
                tpl_gray,
                tpl_mask,
                meta,
                offset=offset,
                match_thresh=config.match_thresh,
                cls_prob=cls_p,
                cls_thresh=config.cls_thresh,
                require_classifier=config.use_classifier and not config.cls_only,
                cls_only=config.cls_only,
            )
            t_sec = idx / config.fps if config.fps else 0.0
            yield FrameDetection(
                frame_index=idx,
                time_sec=t_sec,
                frame=frame,
                detection=det,
                cls_prob=cls_p,
                knockdown_roi=kd_roi,
                missile_roi=missile_roi,
            )

    for idx in config.indices:
        raw = src.load(idx)
        if raw is None:
            if pending:
                yield from flush()
                pending.clear()
            yield None
            continue

        if regions is not None:
            kd_roi, *rest = src.split(raw)
            pending.append((idx, kd_roi, strip_offset, None, rest[0] if rest else None))
        else:
            frame = raw
            kd_roi, offset = crop_detect_roi(frame)
            pending.append((idx, kd_roi, offset, frame, None))

        if len(pending) >= CLASSIFIER_BATCH:
            yield from flush()
            pending.clear()

    if pending:
        yield from flush()
        pending.clear()


def iter_detections(
    config: InferConfig,
    *,
    frame_src: FrameSource | FFmpegSource | RoiPipeSource | None = None,
) -> Iterator[FrameDetection | None]:
    if frame_src is not None:
        yield from _iter_with_source(config, frame_src)
        return
    det_video, det_image_dir = resolve_media_source(config.video, config.image_dir)
    if det_video is not None:
        from ..video.index import load_or_build_index as _vi_load

        pts_index = _vi_load(det_video)
        if config.roi_only:
            with_missile = config.with_missile_roi
            src: FrameSource | FFmpegSource | RoiPipeSource = RoiPipeSource(
                det_video,
                lambda shape: detection_regions(shape, with_missile=with_missile),
                pts_index,
            )
        else:
            src = FFmpegSource(det_video, pts_index)
        with src:
            yield from _iter_with_source(config, src)
    else:
        with FrameSource(det_video, det_image_dir) as src:
            yield from _iter_with_source(config, src)


def run_infer(config: InferConfig) -> InferResult:
    hits: list[FrameDetection] = []
    skipped = 0
    for item in iter_detections(config):
        if item is None:
            skipped += 1
        elif item.detection["present"]:
            hits.append(item)
    return InferResult(detections=hits, skipped=skipped)


def collect_hit_frame_indices(
    config: InferConfig,
    *,
    show_progress: bool = False,
) -> list[int]:
    total = len(config.indices)
    hits: list[int] = []
    pbar = create_pbar(total, desc="检测") if show_progress else None
    for n, item in enumerate(iter_detections(config), start=1):
        if item is not None and item.detection["present"]:
            hits.append(item.frame_index)
        if pbar:
            pbar.set_postfix(hits=len(hits))
            pbar.update(1)
    if pbar:
        pbar.close()
    return hits


def collect_combined(
    config: InferConfig,
    *,
    enable_missile: bool = False,
    show_progress: bool = False,
    ocr_workers: int | None = None,
) -> tuple[list[int], list[int]]:
    total = len(config.indices)
    hits: list[int] = []
    missiles: list[int] = []
    pbar = create_pbar(total, desc="检测") if show_progress else None
    pool: ThreadPoolExecutor | None = None
    pending: list[tuple[int, FrameDetection]] = []

    def flush_missiles() -> None:
        nonlocal pool
        if not pending:
            return
        if pool is None:
            workers = ocr_workers or min(MISSILE_OCR_WORKERS, os.cpu_count() or 1)
            pool = ThreadPoolExecutor(max_workers=workers)
        items = [item for _, item in pending]
        for (idx, _), hit in zip(pending, pool.map(_missile_hit, items)):
            if hit:
                missiles.append(idx)
        pending.clear()

    try:
        for n, item in enumerate(iter_detections(config), start=1):
            if item is None:
                if pending:
                    flush_missiles()
                if pbar:
                    pbar.update(1)
                continue
            if item.detection["present"]:
                hits.append(item.frame_index)
            elif enable_missile:
                pending.append((item.frame_index, item))
                if len(pending) >= MISSILE_OCR_BATCH:
                    flush_missiles()
            if pbar:
                detail = f"击倒 {len(hits)}"
                if enable_missile:
                    detail += f" 导弹 {len(missiles) + len(pending)}"
                pbar.set_postfix_str(detail)
                pbar.update(1)
        if pending:
            flush_missiles()
    finally:
        if pool is not None:
            pool.shutdown()
    if pbar:
        pbar.close()
    return hits, missiles


def save_detection_image(output_dir: Path, item: FrameDetection) -> None:
    if item.frame is None:
        raise ValueError("ROI 模式下没有整帧，无法导出标注图")
    out = output_dir / f"frame_{item.frame_index:05d}_icon.jpg"
    cv2.imwrite(str(out), draw_detection(item.frame, item.detection))
