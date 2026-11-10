"""巡航导弹文字 OCR 检测（浅绿色"后自动引爆"计时器）。"""

from __future__ import annotations

import logging

import cv2
import numpy as np

from ..constants import (
    MIN_WHITE_PIXELS,
    MISSILE_KEYWORD,
    MISSILE_PAD_AFTER,
    MISSILE_PAD_BEFORE,
    MISSILE_ROI_X1,
    MISSILE_ROI_X2,
    MISSILE_ROI_Y1,
    MISSILE_ROI_Y2,
)

_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import RapidOCR

        _ocr_engine = RapidOCR(
            params={
                "Global.use_det": False,
                "Global.use_cls": False,
            }
        )
        _logger = logging.getLogger("RapidOCR")
        _logger.setLevel(logging.ERROR)
        for _h in _logger.handlers:
            _h.setLevel(logging.ERROR)
    return _ocr_engine


def warmup_missile_ocr() -> None:
    dummy = np.zeros((100, 100, 3), dtype=np.uint8)
    _get_ocr()(dummy)


def missile_roi_rect(frame_shape: tuple[int, ...]) -> tuple[int, int, int, int]:
    """导弹绿字 ROI 的 (x0, y0, x1, y1) 像素矩形。"""
    h, w = frame_shape[:2]
    return (
        int(w * MISSILE_ROI_X1),
        int(h * MISSILE_ROI_Y1),
        int(w * MISSILE_ROI_X2),
        int(h * MISSILE_ROI_Y2),
    )


def _crop_roi(frame: np.ndarray):
    x1, y1, x2, y2 = missile_roi_rect(frame.shape)
    return frame[y1:y2, x1:x2]


def _binarize_green(roi: np.ndarray):
    g = roi[:, :, 1].astype(float)
    r = roi[:, :, 2].astype(float)
    b = roi[:, :, 0].astype(float)
    mask = ((g - r) > 20) & ((g - b) > 20) & (g > 120)
    binary = np.zeros((roi.shape[0], roi.shape[1], 3), dtype=np.uint8)
    binary[mask] = 255
    return binary, mask.sum()


def detect_missile_roi(roi: np.ndarray) -> bool:
    """判定一块已经裁好的导弹绿字 ROI。"""
    binary, white_count = _binarize_green(roi)
    if white_count < MIN_WHITE_PIXELS:
        return False
    engine = _get_ocr()
    output = engine(binary)
    if not output or not output.txts:
        return False
    for text in output.txts:
        if MISSILE_KEYWORD in text:
            return True
    return False


def detect_missile_text(frame: np.ndarray) -> bool:
    return detect_missile_roi(_crop_roi(frame))
