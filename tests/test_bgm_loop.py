"""scripts/bgm_loop.py 的纯函数与长度换算测试（不写大盘、不实际渲染）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bgm_loop as bl  # noqa: E402

SRC = ROOT / "data" / "bgm_src.wav"
BEAT_90 = 29400          # 90 bpm @ 44.1 kHz
BAR_90 = BEAT_90 * 4     # 117600


def test_bar_padding_is_zero_when_already_whole_bars():
    assert bl.bar_padding(BAR_90 * 58, BAR_90) == 0


def test_bar_padding_rounds_up_to_next_bar():
    assert bl.bar_padding(BAR_90 * 58 + 1, BAR_90) == BAR_90 - 1
    assert bl.bar_padding(BAR_90 * 58 + BAR_90 - 1, BAR_90) == 1


def test_bar_padding_is_never_negative_and_below_one_bar():
    for frames in (0, 1, 12345, BAR_90 * 3 + 7):
        pad = bl.bar_padding(frames, BAR_90)
        assert 0 <= pad < BAR_90
        assert (frames + pad) % BAR_90 == 0


def test_non_integer_beat_is_rejected():
    """拍长不是整数样本时拼多段会累积相位误差，必须拒绝。"""
    with pytest.raises(SystemExit):
        bl.build(
            src=SRC, out=ROOT / "data" / "_never_written.wav",
            bpm=124.46, beats=4, copies=2, target_lufs=-13.8,
            fade_in_ms=5.0, dither_seed=1, dry_run=True,
        )


@pytest.mark.skipif(not SRC.exists(), reason="data/bgm_src.wav 不在（素材目录不入库）")
def test_dry_run_reports_whole_bars_and_expected_padding():
    info = bl.build(
        src=SRC, out=ROOT / "data" / "_never_written.wav",
        bpm=90.0, beats=4, copies=3, target_lufs=-13.8,
        fade_in_ms=5.0, dither_seed=1, dry_run=True,
    )
    assert info["written"] is False
    assert info["sample_rate"] == 44100
    # 原曲 155.504s = 58.314 小节，补到 59 小节，拼 3 段 = 177 小节
    assert info["segment_bars"] == pytest.approx(59.0)
    assert info["total_bars"] == pytest.approx(177.0)
    assert info["total_beats"] == pytest.approx(708.0)
    assert info["pad_sec"] == pytest.approx(1.829297, abs=1e-5)
    assert info["total_sec"] == pytest.approx(472.0, abs=1e-6)
