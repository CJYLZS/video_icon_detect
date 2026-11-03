"""用 11 月真实清单验证节拍量化的可行性（数据驱动回归）。

这些用例直接读 `F:\video_edit\final_backup\2026.11` 的清单，素材盘不存在时自动跳过
（仓库本身不含素材）。它们锁的是"真实数据上算法成立"这个结论，不是合成用例：
  - 每段量化后都是 base_sec 整数倍 => 输出边界精确落在拍组上；
  - 任意两段源区间不重叠；
  - 不越过尾段起点、不出现负起点。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from icon_detect.montage.beats import BeatGrid, QuantizeStats, quantize_sequence
from icon_detect.montage.planner import LabeledTimeRange

BACKUP = Path(r"F:\video_edit\final_backup\2026.11")
TAIL_SEC = 20.0

pytestmark = pytest.mark.skipif(
    not BACKUP.is_dir(), reason="素材盘不在（真实清单验证需要 2026.11 备份目录）"
)


def _manifests() -> list[Path]:
    if not BACKUP.is_dir():
        return []
    out: list[Path] = []
    for d in sorted(BACKUP.iterdir()):
        if not d.is_dir():
            continue
        m = d / f"{d.name}.json"
        if m.is_file():
            out.append(m)
    return out


def _body_ranges(path: Path) -> tuple[list[LabeledTimeRange], float, float]:
    """取出正文区间（已丢弃越界导弹、已截到尾段起点），以及尾段起点与源时长。

    开头的导弹副本与正文是同一段源画面（源区间重复），验证重叠时必须排除，
    否则会把"故意的重复播放"当成量化引入的重叠。

    处理顺序必须与 build_clip_plan 一致：**先丢弃越界导弹（看原始 end），
    再截击倒段**。若先截断，导弹的 end 就等于尾段起点、不再"越界"，
    丢弃逻辑永远触发不了——这正是最初版本的测试辅助函数踩到的坑。

    注：清单里存的类型是**旧合并规则**的产物，1118 #55 仍是 `mixed`
    （新规则 `merged_range_type` 会把"击倒图标落在导弹区间内"合并成
    `missile`，见 test_main_pipeline.TestMissileIconOverlapCase1118）。
    历史清单无法反推原始击倒/导弹区间，所以这里只校验量化本身的不变量，
    不校验类型——类型行为由端到端用例覆盖。
    """
    from icon_detect.montage.planner import (
        drop_missiles_overlapping_tail,
        trim_ranges_overlapping_tail,
    )

    data = json.loads(path.read_text(encoding="utf-8"))
    src_dur = float(data["source_duration_sec"])
    tail_start = max(0.0, src_dur - TAIL_SEC)
    segs = [s for s in data["segments"] if s.get("type") != "tail"]

    counts = Counter(
        (s["source"]["start_sec"], s["source"]["end_sec"]) for s in segs
    )
    seen: set[tuple[float, float]] = set()
    body = []
    for s in segs:
        key = (s["source"]["start_sec"], s["source"]["end_sec"])
        if counts[key] > 1 and key not in seen and not body:
            seen.add(key)  # 开头的前置副本
            continue
        body.append(s)

    body.sort(key=lambda s: s["source"]["start_sec"])
    ranges = [
        LabeledTimeRange(
            max(0.0, float(s["source"]["start_sec"])),
            float(s["source"]["end_sec"]),
            s.get("type", "knockdown"),
        )
        for s in body
    ]

    # 顺序必须与 build_clip_plan 一致：先丢越界导弹（看原始 end），再截击倒段。
    # 反过来先 min(end, tail_start) 会让导弹不再"越界"，丢弃逻辑就永远不触发。
    ranges, _ = drop_missiles_overlapping_tail(ranges, src_dur)
    ranges = trim_ranges_overlapping_tail(ranges, src_dur)
    return ranges, tail_start, src_dur


GRID = BeatGrid(bpm=127 * 0.98, beats=4, base_sec=2.8)


class TestNovemberRealData:
    def test_manifests_present(self) -> None:
        """素材盘在的情况下必须有 30 份清单，否则下面的用例等于空跑。"""
        assert len(_manifests()) >= 30

    def test_every_segment_lands_on_grid(self) -> None:
        """全部 30 期、1223 个正文片段：量化后每段都是 base_sec 整数倍。"""
        total = 0
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            for r in out:
                assert GRID.is_aligned(r.duration_sec), (
                    f"{path.parent.name}: {r} 未对齐 "
                    f"(d={r.duration_sec:.6f}, k={r.duration_sec / GRID.base_sec:.6f})"
                )
            total += len(out)
        assert total > 1000, f"正文片段数异常偏少: {total}"

    def test_no_overlap_after_quantize(self) -> None:
        """量化不得让任意两段源区间重叠（否则同一段画面播两遍）。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            for a, b in zip(out, out[1:]):
                assert b.start_sec >= a.end_sec - 1e-6, (
                    f"{path.parent.name}: {a} 与 {b} 重叠 "
                    f"{a.end_sec - b.start_sec:.6f}s"
                )

    def test_stays_inside_bounds(self) -> None:
        """正文不得越过尾段起点，也不得出现负起点。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            for r in out:
                assert r.start_sec >= -1e-6, f"{path.parent.name}: 负起点 {r}"
                assert r.end_sec <= tail_start + 1e-6, (
                    f"{path.parent.name}: 越过尾段起点 {r.end_sec:.6f} > {tail_start:.6f}"
                )

    def test_most_segments_need_no_padding(self) -> None:
        """绝大多数片段天然对齐（固定时长模式的 2.8s 正好一个拍组）。"""
        stats = QuantizeStats()
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start, stats=stats
            )
        assert stats.segments > 1000
        ratio = stats.aligned / stats.segments
        assert ratio > 0.70, f"天然对齐比例偏低: {ratio:.3f}"
        # 末段补不齐是允许的（会被并入尾段），但不能出现"丢了却没统计"的情况
        assert stats.unfilled <= len(_manifests()), f"待并入尾段的段数异常: {stats.unfilled}"

    def test_start_never_moves(self) -> None:
        """量化后每段的起点必须与原起点一致——这是"击杀在段内位置一致"的前提。

        只允许向后补 / 合并 / 尾部截短，起点一律不改。
        """
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            # 合并会把后一段并进来，所以逐段起点必须能对上某个原区间起点
            originals = {round(r.start_sec, 6) for r in ranges}
            for r in out:
                assert round(r.start_sec, 6) in originals, (
                    f"{path.parent.name}: 起点被移动 {r.start_sec:.6f} "
                    f"(原起点集合不含该值)"
                )

    def test_end_never_moves_backwards(self) -> None:
        """终点只允许向后延（补长）或原地不动；唯一例外是末尾截短的段。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            stats = QuantizeStats()
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start, stats=stats
            )
            # 末尾截短至多影响最后一段
            shrink = 0
            for r in out:
                match = [o for o in ranges if round(o.start_sec, 6) == round(r.start_sec, 6)]
                assert match, f"{path.parent.name}: 起点异常 {r.start_sec}"
                original_end = max(o.end_sec for o in match)
                if r.end_sec < original_end - 1e-6:
                    shrink += 1
            assert shrink <= 1, f"{path.parent.name}: 有 {shrink} 段终点回缩（应只有末尾截短）"

    def test_old_speed_would_drift_but_derived_speed_does_not(self) -> None:
        """对比旧常量 1.45 与推导倍速：前者每段累积偏移，后者精确为 0。"""
        path = _manifests()[0]
        ranges, tail_start, _ = _body_ranges(path)
        out = quantize_sequence(
            ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
        )
        # 量化后段长都是拍组整数倍，用推导倍速的累计边界必然精确落在拍组上
        acc = 0.0
        for r in out:
            acc += r.duration_sec / GRID.speed
            k = acc / GRID.quantum_sec
            assert abs(k - round(k)) < 1e-6

        # 同样的段长若用旧的 1.45 倍速，每段会差 0.0014 个拍组并持续累积
        acc_old = 0.0
        for r in out:
            acc_old += r.duration_sec / 1.45
        k_old = acc_old / GRID.quantum_sec
        assert abs(k_old - round(k_old)) > 1e-3, "旧倍速理应产生可见偏移"
