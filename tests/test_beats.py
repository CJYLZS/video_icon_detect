"""BPM 节拍量化：倍速推导、补长方向、重叠与边界约束。

这些用例锁住的核心不变量：
1. 倍速由 BPM 精确推导，不是手写常量；
2. 量化后每段源长度都是 base_sec 的整数倍（=> 输出长度是拍组整数倍）；
3. 补长只吃相邻片段之间的空隙，量化后任意两段源区间不重叠；
4. 补长不越过尾段起点 / 视频开头。
"""

from __future__ import annotations

import pytest

from icon_detect.montage.beats import (
    BeatGrid,
    QuantizeStats,
    quantize_isolated,
    quantize_sequence,
    resolve_base_sec,
)
from icon_detect.montage.planner import LabeledTimeRange


def _r(start: float, end: float, type_: str = "knockdown") -> LabeledTimeRange:
    return LabeledTimeRange(start, end, type_)


class TestSpeedDerivation:
    def test_speed_is_derived_from_bpm(self) -> None:
        """speed = base_sec * bpm / (beats * 60)，不是常量。"""
        grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        assert grid.quantum_sec == pytest.approx(4 * 60 / 124.46)
        assert grid.speed == pytest.approx(2.8 / (4 * 60 / 124.46))
        assert grid.speed == pytest.approx(2.8 * 124.46 / 240)

    def test_matches_the_old_hardcoded_speed(self) -> None:
        """历史常量 1.45 就是这个式子在 127bpm*0.98 / 4 拍 / 2.8s 下的近似。"""
        grid = BeatGrid(bpm=127 * 0.98, beats=4, base_sec=2.8)
        assert grid.speed == pytest.approx(1.452033, abs=1e-6)
        assert abs(grid.speed - 1.45) < 0.003

    def test_base_sec_change_changes_speed(self) -> None:
        """base_sec 是参数：同样的 BPM 下，base 变了倍速必须跟着变。"""
        a = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        b = BeatGrid(bpm=124.46, beats=4, base_sec=3.2)
        assert b.speed == pytest.approx(a.speed * 3.2 / 2.8)
        assert b.speed != pytest.approx(a.speed)

    def test_bpm_change_changes_speed(self) -> None:
        a = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        b = BeatGrid(bpm=128.0, beats=4, base_sec=2.8)
        assert a.speed != pytest.approx(b.speed)

    def test_quantum_count_and_target(self) -> None:
        grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        assert grid.quantum_count(2.8) == 1
        assert grid.quantum_count(4.9) == 2
        assert grid.quantum_count(0.5) == 1
        assert grid.target_sec(4.9) == pytest.approx(5.6)
        assert grid.is_aligned(5.6)
        assert not grid.is_aligned(4.9)

    @pytest.mark.parametrize(
        "kwargs",
        [{"bpm": 0.0}, {"bpm": -1.0}, {"bpm": 120.0, "beats": 0}, {"bpm": 120.0, "base_sec": 0.0}],
    )
    def test_invalid_params_rejected(self, kwargs) -> None:
        with pytest.raises(ValueError):
            BeatGrid(**kwargs)


class TestResolveBaseSec:
    def test_explicit_wins(self) -> None:
        assert resolve_base_sec(base_sec=3.1, fixed_duration_frames=168, output_fps=60) == 3.1

    def test_falls_back_to_fixed_duration(self) -> None:
        """缺省取固定时长段长，保证"最常见片段正好一个拍组"。"""
        assert resolve_base_sec(
            base_sec=None, fixed_duration_frames=168, output_fps=60
        ) == pytest.approx(2.8)

    def test_falls_back_to_2_8_without_fixed_duration(self) -> None:
        assert resolve_base_sec(
            base_sec=None, fixed_duration_frames=0, output_fps=60
        ) == pytest.approx(2.8)


class TestQuantizeSequence:
    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    def test_aligned_segments_untouched(self) -> None:
        rs = [_r(0.0, 2.8), _r(10.0, 12.8)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        assert out == rs

    def test_pads_forward_when_room(self) -> None:
        """默认方向：向后补，起点不动（击杀瞬间在段内偏移不变）。"""
        rs = [_r(10.0, 14.9), _r(40.0, 42.8)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        assert out[0].start_sec == 10.0
        assert out[0].end_sec == pytest.approx(15.6)
        assert self.grid.is_aligned(out[0].duration_sec)

    def test_pads_backward_when_no_forward_room(self) -> None:
        """向后空间不足时并入下一段，而不是向前扩。

        起点是硬约束：向前扩会让同类击杀在段内的位置不一致。
        """
        rs = [_r(10.0, 14.9), _r(15.2, 18.0)]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.merged == 1
        assert out[0].start_sec == pytest.approx(10.0)  # 起点未动
        assert out[0].end_sec >= 18.0  # 覆盖了被并入的下一段
        assert self.grid.is_aligned(out[0].duration_sec)

    def test_never_pads_forward(self) -> None:
        """任何情况下起点都不前移（含前后都有空间的情形）。"""
        rs = [_r(10.0, 14.9), _r(40.0, 42.8)]
        out = quantize_sequence(rs, grid=self.grid, left_bound=0.0, right_bound=100.0)
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(15.6)
        assert out[1].start_sec == pytest.approx(40.0)

    def test_never_truncates_at_the_end(self) -> None:
        """最后一段且后面无空间：**不截短**，保持原长并标记 unfilled。

        对齐只允许加长；这一段的处理权交给 build_clip_plan（后移尾段起点让空间）。
        """
        rs = [_r(10.0, 21.0)]  # 11.0s -> 目标 11.2，但右边界只到 21.0
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=21.0, stats=stats
        )
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(21.0)  # 一点没截
        assert stats.unfilled == 1
        assert stats.padded_end == 0

    def test_never_truncates_isolated(self) -> None:
        """前置副本同样不截短：补不齐就原样返回并标记。"""
        from icon_detect.montage.beats import quantize_isolated

        prefix = _r(10.0, 21.0, "missile")
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=[prefix, _r(21.5, 25.0)],
            left_bound=0.0,
            right_bound=21.0,
            stats=stats,
        )
        assert out.start_sec == pytest.approx(10.0)
        assert out.end_sec == pytest.approx(21.0)
        assert stats.unfilled == 1

    def test_headroom_present_is_still_not_used(self) -> None:
        """前面有充裕空隙也不用：只向后。"""
        rs = [_r(50.0, 54.9)]
        out = quantize_sequence(rs, grid=self.grid, left_bound=0.0, right_bound=100.0)
        assert out[0].start_sec == pytest.approx(50.0)
        assert out[0].end_sec == pytest.approx(55.6)

    def test_merges_repeatedly_when_needed(self) -> None:
        """连续多段空隙都不足时，逐段并入直到补得齐。"""
        rs = [_r(10.0, 12.0), _r(12.1, 13.0), _r(13.1, 14.0), _r(30.0, 32.8)]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.merged >= 2
        assert out[0].start_sec == pytest.approx(10.0)
        for r in out:
            assert self.grid.is_aligned(r.duration_sec)
        for a, b in zip(out, out[1:]):
            assert b.start_sec >= a.end_sec - 1e-9

    def test_merges_when_no_room_at_all(self) -> None:
        """前后空隙窄到补不齐一个拍组时合并，避免越界或重叠。"""
        rs = [_r(0.0, 12.0), _r(12.1, 13.0), _r(30.0, 32.8)]
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=100.0, stats=stats
        )
        assert stats.merged >= 1
        assert len(out) < len(rs)
        for r in out:
            assert self.grid.is_aligned(r.duration_sec)
        for a, b in zip(out, out[1:]):
            assert b.start_sec >= a.end_sec - 1e-9

    def test_never_crosses_right_bound(self) -> None:
        """尾段起点是硬边界：正文补长不得越过它。"""
        rs = [_r(80.0, 84.9)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=85.5)
        assert out[0].end_sec <= 85.5 + 1e-9

    def test_never_negative_start(self) -> None:
        rs = [_r(0.3, 4.0)]
        out = quantize_sequence(rs, grid=self.grid, left_bound=0.0, right_bound=100.0)
        assert out[0].start_sec >= -1e-9

    def test_no_overlap_invariants_on_dense_sequence(self) -> None:
        """高密度序列下只要量化成功，就不允许出现任何重叠或负起点。"""
        rs = [
            _r(5.0, 9.9),
            _r(10.0, 14.9),
            _r(15.0, 17.8),
            _r(20.0, 26.0),
            _r(26.05, 28.0),
            _r(40.0, 42.8),
        ]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        for r in out:
            assert self.grid.is_aligned(r.duration_sec)
            assert r.start_sec >= -1e-9
            assert r.end_sec <= 100.0 + 1e-9
        for a, b in zip(out, out[1:]):
            assert b.start_sec >= a.end_sec - 1e-9, f"重叠: {a} / {b}"

    def test_stats_accounting(self) -> None:
        rs = [_r(10.0, 12.8), _r(40.0, 44.9)]
        stats = QuantizeStats()
        quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.segments == 2
        assert stats.aligned == 1
        assert stats.padded_end == 1
        assert stats.added_sec == pytest.approx(0.7)

    def test_empty_input(self) -> None:
        assert quantize_sequence([], grid=self.grid, right_bound=10.0) == []


class TestQuantizeIsolated:
    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    def test_uses_obstacles_not_play_order(self) -> None:
        """开头的导弹副本不在播放序里相邻，补长空间要按其他所有区间算。

        这里后方只有 0.3s（到 15.2 为止），补不齐 0.7s -> 不截短、原样保留。
        """
        prefix = _r(10.0, 14.9, "missile")
        body = [_r(9.0, 9.5), _r(15.2, 18.0)]
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=[prefix, *body],
            left_bound=0.0,
            right_bound=100.0,
            stats=stats,
        )
        assert stats.unfilled == 1
        assert out.start_sec == pytest.approx(10.0)
        assert out.end_sec == pytest.approx(14.9)  # 不越过障碍，也不截短
        assert out.end_sec <= 15.2 + 1e-9

    def test_grows_forward_when_obstacle_allows(self) -> None:
        """后方空间足够时正常向后补到整拍组。"""
        prefix = _r(10.0, 14.9, "missile")
        obstacles = [prefix, _r(40.0, 42.8)]
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=obstacles,
            left_bound=0.0,
            right_bound=100.0,
            stats=stats,
        )
        assert stats.padded_end == 1
        assert out.start_sec == pytest.approx(10.0)
        assert out.end_sec == pytest.approx(15.6)
        assert self.grid.is_aligned(out.duration_sec)

    def test_never_overlaps_obstacles(self) -> None:
        prefix = _r(10.0, 14.9, "missile")
        obstacles = [prefix, _r(6.0, 9.9), _r(15.0, 20.0)]
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=obstacles,
            left_bound=0.0,
            right_bound=100.0,
            stats=QuantizeStats(),
        )
        assert out.end_sec <= 15.0 + 1e-9
        assert out.start_sec >= 9.9 - 1e-9
