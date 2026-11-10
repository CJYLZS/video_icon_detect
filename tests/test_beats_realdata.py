"""用 11 月真实清单验证节拍量化的可行性（数据驱动回归）。

这些用例直接读 `F:\\video_edit\\final_backup\\2026.11` 的清单，素材盘不存在时自动跳过
（仓库本身不含素材）。它们锁的是"真实数据上算法成立"这个结论，不是合成用例：
  - 每个"单元"（本段 + 借来的垫片）都是 base_sec 整数倍 => 输出边界精确落在拍组上；
  - 借来的垫片紧贴下一段起点（播放上连续），且不与任何已用画面重叠；
  - 不越过尾段起点、不出现负起点；
  - 补长只加长不缩短（总量不减少）；
  - 两种策略下本段自身起止都不动；默认 borrow 在真实数据上确实触发借补。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from icon_detect.montage.beats import (
    LEAD_TYPE,
    BeatGrid,
    QuantizeStats,
    quantize_sequence,
)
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


def _natural_manifests() -> list[Path]:
    """还没有 `beat` 段的清单：1101-1107（用途最直接）。"""
    return [p for p in _manifests() if "beat" not in json.loads(p.read_text(encoding="utf-8"))]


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
    # 垫片（type="lead"）是前一段的补长，不属于正文区间：它紧跟在本段之后、
    # 源区间却贴着下一段起点，混进正文会让"按源时间排序"把它排到片头去。
    segs = [s for s in data["segments"] if s.get("type") not in ("tail", "lead")]

    # 开头的导弹副本按播放序排在最前、源起点与正文里的导弹段相同（量化后长度可能
    # 不同，旧清单里两段区间甚至完全一致）；尾部越界的导弹有几段就有几个副本。
    # 不排除就会把"故意的重复播放"当成量化引入的重叠。
    while segs and segs[0].get("type") == "missile":
        first_start = float(segs[0]["source"]["start_sec"])
        if not any(
            abs(float(s["source"]["start_sec"]) - first_start) < 1e-3 for s in segs[1:]
        ):
            break
        segs = segs[1:]

    body = list(segs)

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


def _units(out: list) -> list[tuple[LabeledTimeRange, list]]:
    units: list[tuple[LabeledTimeRange, list]] = []
    for r in out:
        if r.type == LEAD_TYPE:
            units[-1][1].append(r)
        else:
            units.append((r, []))
    return units


def _unit_duration(unit: tuple[LabeledTimeRange, list]) -> float:
    body, leads = unit
    return body.duration_sec + sum(x.duration_sec for x in leads)


def _spans(out: list) -> list[tuple[float, float]]:
    spans = [(b.start_sec, b.end_sec) for b, _ in _units(out)]
    spans += [(x.start_sec, x.end_sec) for _, leads in _units(out) for x in leads]
    return sorted(spans)


class TestNovemberRealData:
    def test_manifests_present(self) -> None:
        """素材盘在的情况下必须有 30 份清单，否则下面的用例等于空跑。"""
        assert len(_manifests()) >= 30

    def test_every_unit_lands_on_grid(self) -> None:
        """全部 30 期：量化后每个单元（含借来的垫片）都是 base_sec 整数倍。"""
        total = 0
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            for unit in _units(out):
                dur = _unit_duration(unit)
                assert GRID.is_aligned(dur), (
                    f"{path.parent.name}: {unit[0]} 单元未对齐 "
                    f"(d={dur:.6f}, k={dur / GRID.base_sec:.6f})"
                )
            total += len(out)
        assert total > 1000, f"正文片段数异常偏少: {total}"

    def test_no_overlap_after_quantize(self) -> None:
        """量化不得让任何两段播放用的源区间重叠（否则同一段画面播两遍）。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            spans = _spans(out)
            for a, b in zip(spans, spans[1:]):
                assert b[0] >= a[1] - 1e-6, (
                    f"{path.parent.name}: {a} 与 {b} 重叠 {a[1] - b[0]:.6f}s"
                )

    def test_stays_inside_bounds(self) -> None:
        """正文与垫片都不得越过尾段起点，也不得出现负起点。"""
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

    @pytest.mark.parametrize("policy", ["borrow", "tail"])
    def test_body_start_never_moves(self, policy: str) -> None:
        """两种策略都不动本段的起点（借补也一样：起点=击杀位置，不能漂）。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges,
                grid=GRID,
                left_bound=0.0,
                right_bound=tail_start,
                policy=policy,
            )
            originals = {round(r.start_sec, 6) for r in ranges}
            for body, _ in _units(out):
                assert round(body.start_sec, 6) in originals, (
                    f"{path.parent.name}: 起点被移动 {body.start_sec:.6f}（{policy}）"
                )

    def test_borrow_never_adds_or_drops_a_segment(self) -> None:
        """借补只是"在本段之后多切一刀"，不新增/不吞掉任何一段集锦。

        段数只应因合并而减少：`len(正文段) == len(原区间) - 合并次数`。
        这也是"多出来的时长记在前一段名下、不影响下一段"的量化表达。
        """
        for path in _natural_manifests():
            ranges, tail_start, _ = _body_ranges(path)
            stats = QuantizeStats()
            out = quantize_sequence(
                ranges,
                grid=GRID,
                left_bound=0.0,
                right_bound=tail_start,
                stats=stats,
            )
            bodies = [r for r in out if r.type != LEAD_TYPE]
            assert len(bodies) == len(ranges) - stats.merged, (
                f"{path.parent.name}: 正文段数 {len(bodies)} != "
                f"原区间 {len(ranges)} - 合并 {stats.merged}"
            )

    def test_borrowed_spans_sit_right_before_next_start(self) -> None:
        """借来的垫片必须紧贴下一段起点：这是"补长变成下一击铺垫"的实现前提。"""
        units = borrowed = 0
        for path in _natural_manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            grouped = _units(out)
            for (body, leads), nxt in zip(grouped, grouped[1:]):
                for lead in leads:
                    borrowed += 1
                    assert abs(lead.end_sec - nxt[0].start_sec) < 1e-3, (
                        f"{path.parent.name}: 垫片没有贴住下一段起点 "
                        f"{lead.end_sec:.3f} != {nxt[0].start_sec:.3f}"
                    )
                    assert lead.start_sec >= body.end_sec - 1e-6, (
                        f"{path.parent.name}: 垫片与本段重叠 {body} / {lead}"
                    )
            units += len(grouped)
        assert borrowed > 20, f"未量化清单上借补次数异常偏少: {borrowed}"

    def test_quantize_never_shrinks_total_duration(self) -> None:
        """量化只加长：总时长不会比自然区间之和更短（不许为了对齐砍内容）。"""
        for path in _manifests():
            ranges, tail_start, _ = _body_ranges(path)
            out = quantize_sequence(
                ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
            )
            natural = sum(r.duration_sec for r in ranges)
            quantized = sum(_unit_duration(u) for u in _units(out))
            assert quantized >= natural - 1e-6, (
                f"{path.parent.name}: 量化后反而变短 {natural:.3f} -> {quantized:.3f}"
            )

    def test_old_speed_would_drift_but_derived_speed_does_not(self) -> None:
        """对比旧常量 1.45 与推导倍速：前者每段累积偏移，后者精确为 0。"""
        path = _manifests()[0]
        ranges, tail_start, _ = _body_ranges(path)
        out = quantize_sequence(
            ranges, grid=GRID, left_bound=0.0, right_bound=tail_start
        )
        # 量化后段长都是拍组整数倍，用推导倍速的累计边界必然精确落在拍组上
        acc = 0.0
        for unit in _units(out):
            acc += _unit_duration(unit) / GRID.speed
            k = acc / GRID.quantum_sec
            assert abs(k - round(k)) < 1e-6

        # 同样的段长若用旧的 1.45 倍速，每段会差 0.0014 个拍组并持续累积
        acc_old = 0.0
        for unit in _units(out):
            acc_old += _unit_duration(unit) / 1.45
        k_old = acc_old / GRID.quantum_sec
        assert abs(k_old - round(k_old)) > 1e-3, "旧倍速理应产生可见偏移"
