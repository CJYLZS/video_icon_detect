"""BPM 节拍量化：倍速推导、补长方向、重叠与边界约束。

这些用例锁住的核心不变量：
1. 倍速由 BPM 精确推导，不是手写常量；
2. 量化后每段"单元"（本段 + 借来的垫片）的源长度是 base_sec 的整数倍
   （=> 输出长度是拍组整数倍）；
3. 默认（borrow）借"下一段起点之前的那一截"接在本段之后：本段自身起止不动，
   借来的垫片紧贴下一段起点；空档不够借就并入下一段（可连锁）；
   `tail` 保留旧行为（直接把补长接在本段结尾后面）做回滚；
4. 补长用到的源区间互不重叠，也不越过尾段起点 / 视频开头 / 不越过下一段起点。
"""

from __future__ import annotations

import pytest

from icon_detect.montage.beats import (
    LEAD_TYPE,
    PAD_POLICIES,
    BeatGrid,
    QuantizeStats,
    quantize_isolated,
    quantize_sequence,
    resolve_base_sec,
)
from icon_detect.montage.planner import LabeledTimeRange


def _r(start: float, end: float, type_: str = "knockdown") -> LabeledTimeRange:
    return LabeledTimeRange(start, end, type_)


def _units(out: list) -> list[tuple[LabeledTimeRange, list]]:
    """按"单元"分组：本段 + 紧跟其后的借来垫片（可能没有）。"""
    units: list[tuple[LabeledTimeRange, list]] = []
    for r in out:
        if r.type == LEAD_TYPE:
            units[-1][1].append(r)
        else:
            units.append((r, []))
    return units


def _unit_spans(out: list) -> list[tuple[float, float]]:
    """所有实际播放的源区间，按源时间排序。"""
    spans = [(b.start_sec, b.end_sec) for b, _ in _units(out)]
    spans += [(x.start_sec, x.end_sec) for _, leads in _units(out) for x in leads]
    return sorted(spans)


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


class TestBorrowPolicy:
    """默认策略：借"下一段起点之前的那一截"接在本段之后。"""

    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    def test_borrows_the_span_right_before_the_next_segment(self) -> None:
        """4.9s 要补 0.7s：借的是 39.3~40.0（下一段起点前的一截），不是 14.9~15.6。"""
        rs = [_r(10.0, 14.9), _r(40.0, 42.8)]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert [r.type for r in out] == ["knockdown", LEAD_TYPE, "knockdown"]
        body, lead, nxt = out
        assert body.start_sec == pytest.approx(10.0)  # 本段起止不动
        assert body.end_sec == pytest.approx(14.9)
        assert lead.start_sec == pytest.approx(39.3)
        assert lead.end_sec == pytest.approx(40.0)  # 紧贴下一段起点
        assert nxt.start_sec == pytest.approx(40.0)  # 下一段自己不动
        assert stats.borrowed == 1
        assert stats.added_sec == pytest.approx(0.7)
        assert stats.padded_tail == 0

    def test_next_segment_is_left_completely_untouched(self) -> None:
        """借补只往本段之后加垫片：本段与下一段的源区间、长度都不变。

        这正是这个改法的关键——补出来的时长记在前一段名下，所以下一段仍然是
        整数拍组、起点仍落在拍组边界上，击杀在段内的位置（2.0s / 71%）也不变。
        """
        rs = [_r(10.0, 14.9), _r(40.0, 44.9), _r(60.0, 62.8)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        bodies = [(r.start_sec, r.end_sec) for r in out if r.type != LEAD_TYPE]
        assert bodies == [(10.0, 14.9), (40.0, 44.9), (60.0, 62.8)]
        # 垫片分别记在前两段名下，且紧贴各自下一段的起点
        leads = [(r.start_sec, r.end_sec) for r in out if r.type == LEAD_TYPE]
        assert leads == [pytest.approx((39.3, 40.0)), pytest.approx((59.3, 60.0))]

    def test_borrowed_span_never_moves_the_body(self) -> None:
        """击杀在段内的位置不变（起点不动），补出来的时长全在段尾之后。"""
        rs = [_r(10.0, 21.0), _r(50.0, 52.8)]  # 11.0s -> 11.2s，借 0.2s
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(21.0)
        assert out[1].start_sec == pytest.approx(49.8)
        assert out[1].end_sec == pytest.approx(50.0)

    def test_merged_unit_borrows_after_the_merge(self) -> None:
        """空档不够借时先并下一段；并完还差就继续借再下一段开头的那一截。"""
        rs = [_r(10.0, 14.9), _r(15.2, 18.0), _r(40.0, 42.8)]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        # 10.0~18.0 = 8.0s -> 8.4s：并段后差 0.4s，借 39.6~40.0
        assert stats.merged == 1
        assert stats.borrowed == 1
        assert len(out) == 3  # 合并后的段 + 垫片 + 40~42.8
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(18.0)
        assert out[1].start_sec == pytest.approx(39.6)
        assert out[1].end_sec == pytest.approx(40.0)

    def test_merges_through_dense_kills(self) -> None:
        """连续密集击杀：借不到就一路并段，直到某一段能借到。"""
        rs = [_r(10.0, 12.0), _r(12.1, 13.0), _r(13.1, 14.0), _r(30.0, 32.8)]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.merged >= 2
        assert stats.unfilled == 0
        for body, leads in _units(out):
            dur = body.duration_sec + sum(x.duration_sec for x in leads)
            assert self.grid.is_aligned(dur)

    def test_last_segment_cannot_borrow(self) -> None:
        """末段后面没有下一段：借不到 -> 不截短、保持原长并标记 unfilled。"""
        rs = [_r(10.0, 21.0)]  # 11.0s -> 11.2s，但没有下一段可借
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=21.0, stats=stats
        )
        assert len(out) == 1
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(21.0)
        assert stats.unfilled == 1
        assert stats.borrowed == 0

    def test_does_not_borrow_across_right_bound(self) -> None:
        """右边界（尾段起点）封顶：够不到就不借，也不许靠并段越过它。"""
        rs = [_r(10.0, 14.9), _r(20.0, 22.8)]  # 第二段整段在右边界之外（正常情况下已被截掉）
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=15.2, stats=stats)
        # 到下一段起点只剩 0.3s 的空间（右边界封顶）；并段会把整段拉到 22.8 -> 禁用
        assert stats.borrowed == 0
        assert stats.merged == 0
        assert stats.unfilled == 1
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(14.9)

    def test_does_not_borrow_past_the_next_start(self) -> None:
        """借来的垫片绝不越过下一段起点（否则会和下一段重叠播两遍）。"""
        rs = [_r(10.0, 14.9), _r(40.0, 44.9), _r(60.0, 62.8)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0)
        for (body, leads), nxt in zip(_units(out), _units(out)[1:]):
            for lead in leads:
                assert lead.end_sec <= nxt[0].start_sec + 1e-9
                assert lead.start_sec >= body.end_sec - 1e-9

    def test_does_not_borrow_from_a_missile_segment(self) -> None:
        """下一段是导弹：不借它的开头（那是导弹的起手），改接在本段结尾之后。"""
        rs = [_r(10.0, 14.9), _r(40.0, 42.8, "missile")]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert [r.type for r in out] == ["knockdown", "missile"]
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(15.6)  # 4.9 -> 5.6，补在本段结尾
        assert out[1].start_sec == pytest.approx(40.0)  # 导弹自己整段不动
        assert out[1].end_sec == pytest.approx(42.8)
        assert stats.borrowed == 0
        assert stats.padded_before_missile == 1
        assert stats.padded_tail == 0

    def test_missile_next_without_room_still_merges(self) -> None:
        """下一段是导弹且空档不够：仍按"并入下一段"处理，不额外开分支。"""
        rs = [_r(10.0, 14.9), _r(15.2, 18.0, "missile")]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.merged == 1
        assert len(out) == 1
        assert out[0].type == "missile"  # 合并后类型取导弹
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(18.4)  # 8.0s -> 8.4s

    def test_missile_then_missile_takes_no_pad(self) -> None:
        """导弹接导弹：既不借下一段的开头，也不往后补，保持自然长度（宁可脱拍）。"""
        rs = [_r(10.0, 24.9, "missile"), _r(40.0, 45.6, "missile")]
        stats = QuantizeStats()
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert [r.type for r in out] == ["missile", "missile"]
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(24.9)  # 14.9s 不动：差 1.9s 也不补
        assert out[1].end_sec == pytest.approx(45.6)  # 第二段本来就对齐，不参与
        assert stats.missile_run_unpadded == 1
        assert stats.borrowed == 0
        assert stats.padded_before_missile == 0
        assert stats.padded_tail == 0
        assert stats.added_sec == 0.0

    def test_stats_accounting(self) -> None:
        rs = [_r(10.0, 14.9), _r(40.0, 42.8)]
        stats = QuantizeStats()
        quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.segments == 2
        assert stats.aligned == 1
        assert stats.borrowed == 1
        assert stats.padded_tail == 0
        assert stats.added_sec == pytest.approx(0.7)

    def test_last_segment_counts_as_tail_pad(self) -> None:
        """末段借不到，只能往右补（吃掉尾段开头）：统计上记成尾补。"""
        rs = [_r(10.0, 12.8), _r(40.0, 44.9)]
        stats = QuantizeStats()
        quantize_sequence(rs, grid=self.grid, right_bound=100.0, stats=stats)
        assert stats.aligned == 1
        assert stats.borrowed == 0
        assert stats.padded_tail == 1
        assert stats.added_sec == pytest.approx(0.7)

    def test_empty_input(self) -> None:
        assert quantize_sequence([], grid=self.grid, right_bound=10.0) == []

    def test_unknown_policy_rejected(self) -> None:
        with pytest.raises(ValueError):
            quantize_sequence([_r(10.0, 14.9)], grid=self.grid, right_bound=10.0, policy="x")


class TestTailPolicy:
    """`tail` 保留旧行为（补长直接接在本段结尾后面），供回滚与对照。"""

    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    def test_pads_forward_when_room(self) -> None:
        rs = [_r(10.0, 14.9), _r(40.0, 42.8)]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, policy="tail")
        assert out[0].start_sec == 10.0
        assert out[0].end_sec == pytest.approx(15.6)
        assert self.grid.is_aligned(out[0].duration_sec)

    def test_merges_when_no_forward_room(self) -> None:
        rs = [_r(10.0, 14.9), _r(15.2, 18.0)]
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, right_bound=100.0, stats=stats, policy="tail"
        )
        assert stats.merged == 1
        assert out[0].start_sec == pytest.approx(10.0)  # 起点未动
        assert out[0].end_sec >= 18.0
        assert self.grid.is_aligned(out[0].duration_sec)

    def test_never_truncates_at_the_end(self) -> None:
        """最后一段且后面无空间：**不截短**，保持原长并标记 unfilled。"""
        rs = [_r(10.0, 21.0)]
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=21.0, stats=stats, policy="tail"
        )
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(21.0)
        assert stats.unfilled == 1
        assert stats.padded_tail == 0

    def test_does_not_pad_partially(self) -> None:
        """空档放不下整个补长量时不做"补一半"：那会让这一段仍脱拍。"""
        rs = [_r(10.0, 14.9)]
        stats = QuantizeStats()
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=15.2, stats=stats, policy="tail"
        )
        assert out[0].end_sec == pytest.approx(14.9)
        assert stats.unfilled == 1


class TestInvariants:
    """两种策略都必须成立的结构性约束。"""

    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    @pytest.mark.parametrize("policy", PAD_POLICIES)
    def test_units_aligned_and_spans_disjoint(self, policy: str) -> None:
        rs = [
            _r(5.0, 9.9),
            _r(10.0, 14.9),
            _r(15.0, 17.8),
            _r(20.0, 26.0),
            _r(26.05, 28.0),
            _r(40.0, 42.8),
        ]
        out = quantize_sequence(rs, grid=self.grid, right_bound=100.0, policy=policy)
        for body, leads in _units(out):
            dur = body.duration_sec + sum(x.duration_sec for x in leads)
            assert self.grid.is_aligned(dur), f"{body} 单元未对齐（{policy}）"
        for r in out:
            assert r.start_sec >= -1e-9
            assert r.end_sec <= 100.0 + 1e-9
        for (a0, a1), (b0, b1) in zip(_unit_spans(out), _unit_spans(out)[1:]):
            assert b0 >= a1 - 1e-9, f"重叠: {a0}~{a1} / {b0}~{b1}"

    @pytest.mark.parametrize("policy", PAD_POLICIES)
    def test_first_segment_never_before_left_bound(self, policy: str) -> None:
        rs = [_r(0.3, 4.0)]
        out = quantize_sequence(
            rs, grid=self.grid, left_bound=0.0, right_bound=100.0, policy=policy
        )
        for r in out:
            assert r.start_sec >= -1e-9


class TestQuantizeIsolated:
    def setup_method(self) -> None:
        self.grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)

    def test_borrows_before_the_next_playback_item(self) -> None:
        """默认策略：借"播放序下一项"起点之前的那一截。"""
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
            next_start=40.0,
        )
        assert stats.borrowed == 1
        assert len(out) == 2
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(14.9)
        assert out[1].type == LEAD_TYPE
        assert out[1].start_sec == pytest.approx(39.3)
        assert out[1].end_sec == pytest.approx(40.0)

    def test_borrows_before_the_first_body_segment_not_the_video_end(self) -> None:
        """1115 实测：导弹副本在片尾、正文从片头开始，借的是正文第一段之前那一截。

        按源时间找"最近的空档"会一路找到视频末尾，把结算界面（胜利战绩 +
        返回大厅倒数）的 0.8s 剪进片头，所以补长方向必须按播放序。
        """
        prefix = _r(423.697, 439.697, "missile")  # 16.0s -> 要补 0.8s
        first_body = _r(51.398, 54.198)
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=[prefix, first_body, _r(60.997, 63.797)],
            left_bound=0.0,
            right_bound=491.043,
            stats=stats,
            next_start=first_body.start_sec,
        )
        assert stats.borrowed == 1
        assert [r.type for r in out] == ["missile", LEAD_TYPE]
        # 垫片紧贴正文第一段起点，播放上和它无缝
        assert out[1].start_sec == pytest.approx(50.598)
        assert out[1].end_sec == pytest.approx(first_body.start_sec)
        # 单元回到 6 个拍组，且没有取到片尾的结算界面
        assert sum(r.duration_sec for r in out) == pytest.approx(16.8)
        assert self.grid.is_aligned(sum(r.duration_sec for r in out))
        assert out[1].start_sec < 400.0

    def test_pads_in_place_when_there_is_no_successor(self) -> None:
        """没有下一段（末尾只有一个副本）：就地往后补。"""
        prefix = _r(10.0, 14.9, "missile")
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=[prefix, _r(6.0, 9.9)],
            left_bound=0.0,
            right_bound=100.0,
            stats=stats,
        )
        assert stats.padded_tail == 1
        assert len(out) == 1
        assert out[0].end_sec == pytest.approx(15.6)

    def test_unfilled_when_neither_side_is_free(self) -> None:
        """借不到、就地也压到别人身上：保持原长并标记，副本没有合并分支。"""
        prefix = _r(10.0, 14.9, "missile")
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=[prefix, _r(9.0, 9.9), _r(15.0, 18.0)],
            left_bound=0.0,
            right_bound=100.0,
            stats=stats,
        )
        assert stats.unfilled == 1
        assert len(out) == 1
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(14.9)

    def test_grows_forward_under_tail_policy(self) -> None:
        """`tail` 策略：后方空间足够时正常向后补到整拍组。"""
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
            policy="tail",
            next_start=40.0,
        )
        assert stats.padded_tail == 1
        assert len(out) == 1
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(15.6)

    def test_does_not_pad_when_next_item_is_a_missile(self) -> None:
        """播放序下一项也是导弹：不借它的开头，也不往后补，整段保持原长。"""
        prefix = _r(10.0, 14.9, "missile")
        obstacles = [prefix, _r(40.0, 44.9, "missile")]
        stats = QuantizeStats()
        out = quantize_isolated(
            prefix,
            grid=self.grid,
            obstacles=obstacles,
            left_bound=0.0,
            right_bound=100.0,
            stats=stats,
            next_start=40.0,
            next_type="missile",
        )
        assert stats.borrowed == 0
        assert stats.padded_before_missile == 0
        assert stats.missile_run_unpadded == 1
        assert len(out) == 1
        assert out[0].start_sec == pytest.approx(10.0)
        assert out[0].end_sec == pytest.approx(14.9)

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
            next_start=15.0,
        )
        for r in out:
            assert r.end_sec <= 15.0 + 1e-9
            assert r.start_sec >= 9.9 - 1e-9
