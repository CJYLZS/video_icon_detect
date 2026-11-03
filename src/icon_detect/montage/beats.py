"""BPM 节拍网格：把片段长度量化成整数个拍组，并据此精确推导倍速。

## 要解决的问题

成片前段整体按同一个倍速加速，因此"一段画面变速后有多长"完全由它的源长度决定。
源长度是检测出来的自然长度（2.8s / 4.9s / 15.7s……），和 BGM 的拍点毫无关系，
所以画面切换基本踩不到拍子上。

## 规格（本模块实现的唯一规则）

- 以**一个拍组**（默认 4 拍）为原子单位。拍组在【输出】时间轴上的长度
  `quantum = beats * 60 / bpm`，在【源】时间轴上的长度 `base_sec`。
- 倍速由 BPM 精确推导，不是手写常量：

      speed = base_sec / quantum = base_sec * bpm / (beats * 60)

  历史常量 1.45 就是这个式子在 bpm=124.46、beats=4、base_sec=2.8 时的近似值
  （精确值 1.452033）。现在 base_sec 与 bpm 都是参数，倍速只作为推导结果存在。
- 每个正文片段变速后的长度必须是 `beats` 的**整数倍**。不是整数倍的，
  把源区间补长到最近的整数倍：**只向后补**（延长 end_sec），起点永不移动。
  后面没有空间时并入下一段一起补；已是最后一段且后面没空间时**不截短**，
  记为 `unfilled` 交给调用方（缩短尾段腾空间后重试）。
- **尾段**（源视频最后 `TAIL_APPEND_SEC` 秒，原速播放）不参与约束。
- 量化后任意两个片段的**源区间不得重叠**：补长只能用相邻片段之间的空隙，
  不能覆盖别人的画面（那会导致同一段画面播两遍）。

## 为什么起点不能动

一段的起点决定了两件事：这一段的画面从哪个瞬间开始，以及击杀发生在段内第几秒。
只要向前扩，同一类击杀在不同段落里的时间位置就不一致，观感上"每个片段开头的
拖沓程度"会随机变化，节拍也跟着散。所以补长、截短、合并都只动尾部。

## 为什么补长必须发生在第一阶段

第二阶段（auto-cut）拿到的是已经拼好的成片，片段之间是紧邻的，
中间没有源画面可取。要把某段补长，必须回到源视频重新取帧，
所以量化只能在 `build_clip_plan` 里做——这也正是 `base_sec` 用源时间轴定义的原因。

补长之后每个片段的源长度都是 `base_sec` 的整数倍，乘上同一个 `speed`，
输出长度就都是 `quantum` 的整数倍，第二阶段仍然只需要一个全局倍速，
不必逐段变速。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 浮点比较容差：源时间轴以秒计，1e-6 秒远小于一帧（240fps 下约 0.004s），
# 但足以吸收 round(3) 带来的误差。
_EPS = 1e-6


@dataclass(frozen=True)
class BeatGrid:
    """一个 BPM 拍格。

    bpm       BGM 的实际速度（拍/分）。注意是【实际听到的速度】，不是母带速度：
              素材若是 127bpm 的曲子按 0.98 倍速播放，这里应传 127*0.98=124.46。
    beats     一个拍组的拍数（默认 4）。
    base_sec  一个拍组在【源】时间轴上的长度（默认 2.8s，等于当前固定时长）。
    """

    bpm: float
    beats: int = 4
    base_sec: float = 2.8

    def __post_init__(self) -> None:
        if self.bpm <= 0:
            raise ValueError(f"bpm 必须为正数: {self.bpm}")
        if self.beats <= 0:
            raise ValueError(f"beats 必须为正整数: {self.beats}")
        if self.base_sec <= 0:
            raise ValueError(f"base_sec 必须为正数: {self.base_sec}")

    @property
    def beat_sec(self) -> float:
        """一拍在输出时间轴上的长度（秒）。"""
        return 60.0 / self.bpm

    @property
    def quantum_sec(self) -> float:
        """一个拍组在输出时间轴上的长度（秒）。"""
        return self.beats * self.beat_sec

    @property
    def speed(self) -> float:
        """精确倍速：把 base_sec 的源长度压成一个拍组。"""
        return self.base_sec / self.quantum_sec

    def quantum_count(self, duration_sec: float) -> int:
        """该源长度需要几个拍组才能装下（向上取整，至少 1）。"""
        if duration_sec <= 0:
            return 1
        return max(1, math.ceil(duration_sec / self.base_sec - 1e-9))

    def target_sec(self, duration_sec: float) -> float:
        """该源长度应补到的目标长度（base_sec 的整数倍）。"""
        return self.quantum_count(duration_sec) * self.base_sec

    def is_aligned(self, duration_sec: float) -> bool:
        """该源长度是否已经是 base_sec 的整数倍。"""
        k = duration_sec / self.base_sec
        return abs(k - round(k)) < 1e-4

    def describe(self) -> str:
        return (
            f"BPM {self.bpm:g} × {self.beats} 拍 = {self.quantum_sec:.6f}s/拍组；"
            f"源 {self.base_sec:g}s/拍组 -> 倍速 {self.speed:.6f}"
        )


@dataclass
class QuantizeStats:
    """一次量化的统计，用于终端汇报与清单留痕。"""

    segments: int = 0
    aligned: int = 0  # 本来就对齐，无需补长
    padded_end: int = 0  # 向后补（唯一方向）
    merged: int = 0  # 后面没空间，并入下一段一起补
    unfilled: int = 0  # 补不齐又没空间（只可能是最后一段），交给调用方处理
    added_sec: float = 0.0  # 补长共引入的源时长

    def summary_line(self, grid: BeatGrid) -> str:
        parts = [
            f"节拍量化: {self.segments} 段 -> 已对齐 {self.aligned}",
            f"向后补 {self.padded_end}",
        ]
        if self.merged:
            parts.append(f"合并 {self.merged}")
        if self.unfilled:
            parts.append(f"末段待让出尾段空间 {self.unfilled}")
        parts.append(f"共补 {self.added_sec:.2f}s")
        return f"{' | '.join(parts)}（{grid.describe()}）"


def _rebuilt(r, *, start: float | None = None, end: float | None = None):
    """复制一个 LabeledTimeRange，替换起止时间，保留类型与导弹 OCR 锚点。"""
    from .planner import LabeledTimeRange

    return LabeledTimeRange(
        start_sec=start if start is not None else r.start_sec,
        end_sec=end if end is not None else r.end_sec,
        type=r.type,
        ocr_end_sec=getattr(r, "ocr_end_sec", None),
    )


def quantize_sequence(
    ranges: list,
    *,
    grid: BeatGrid,
    left_bound: float = 0.0,
    right_bound: float,
    stats: QuantizeStats | None = None,
) -> list:
    """把一串【按源时间排序且互不重叠】的区间补长到拍组整数倍。

    ## 起点绝对不动（本函数的核心不变量）

    只**向后**补：`end_sec` 变，`start_sec` 永远不变。原因是一段的起点决定
    了"击杀发生在段内第几秒"以及"这一段从画面的哪个瞬间开始"，
    一旦向前扩，同一类击杀在不同段落里的时间位置就会不一致，节奏也踩不准。

    ## 后面没空间时

    1. 先看后一段之前的空隙（以及 right_bound）够不够 -> 直接向后补；
    2. 不够就**并入后一段**，合并后的整段重新按整数拍组向后补；
       两段之间的空隙一并收进画面（这段空隙本来就在同一局里，不会跳戏）；
    3. 已经是最后一段且后面没有空间 -> **保持原长**并计入 unfilled
       （不截短：对齐只允许加长）。调用方会把尾段起点后移、让出空间后重试。

    left_bound 只用于语义完整（起点不会被用到），right_bound 是硬边界
    （通常是尾段起点），补长与合并都不会越过它。
    """
    stats = stats if stats is not None else QuantizeStats()
    if not ranges:
        return []

    from .planner import LabeledTimeRange, merged_range_type

    # 第 4 项是导弹的 OCR 锚点（ocr_end_sec），补长/合并都必须带着它走，
    # 否则第二阶段拿不到落地切镜的真实搜索起点。
    work = [
        [r.start_sec, r.end_sec, r.type, getattr(r, "ocr_end_sec", None)] for r in ranges
    ]
    out: list = []
    i = 0
    while i < len(work):
        start, end, kind, anchor = work[i]
        dur = end - start
        stats.segments += 1

        target = grid.target_sec(dur)
        add = target - dur
        if add <= _EPS:
            out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
            stats.aligned += 1
            i += 1
            continue

        # 向后补的空间：下一段起点（或右边界）与当前 end 之间的空隙
        nxt = work[i + 1] if i + 1 < len(work) else None
        right = min(nxt[0], right_bound) if nxt is not None else right_bound
        room = right - end

        if room >= add - _EPS:
            out.append(LabeledTimeRange(start, end + add, kind, ocr_end_sec=anchor))
            stats.padded_end += 1
            stats.added_sec += add
            i += 1
            continue

        # 后面放不下：并入后一段，整段重新量化（起点仍是最早那段的起点）
        if nxt is not None:
            anchors = [x for x in (anchor, nxt[3]) if x is not None]
            work[i : i + 2] = [
                [
                    start,
                    max(end, nxt[1]),
                    merged_range_type(kind, nxt[2]),
                    max(anchors) if anchors else None,
                ]
            ]
            stats.merged += 1
            continue

        # 末尾且没有空间：**不截短**（对齐只能加长，截短只允许发生在
        # 单段归一化里）。保持原长并标记 unfilled，由调用方把尾段起点前移、
        # 让出空间后重试——否则这一段会因为补不齐而脱离拍点。
        out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
        stats.unfilled += 1
        i += 1

    return out


def quantize_isolated(
    r,
    *,
    grid: BeatGrid,
    obstacles: list,
    left_bound: float = 0.0,
    right_bound: float,
    stats: QuantizeStats | None = None,
):
    """对单个区间量化，向后补；后面被占用时保持原长并标记 unfilled。

    用于开头的前置导弹副本：它和正文是同一段源画面，但不与正文相邻，
    补长空间要按"其他所有区间"来算，不能按播放顺序的邻居算。
    起点同样绝对不动，也不截短（对齐只允许加长）。
    """
    stats = stats if stats is not None else QuantizeStats()
    stats.segments += 1

    start, end = r.start_sec, r.end_sec
    dur = end - start
    target = grid.target_sec(dur)
    add = target - dur
    if add <= _EPS:
        stats.aligned += 1
        return r

    # 向后能用到的最远处：右边界与"起点在当前 end 之后最近的那个障碍"
    right = right_bound
    for o in obstacles:
        if o is r:
            continue
        if o.start_sec >= end - _EPS:
            right = min(right, o.start_sec)
    room = right - end

    if room >= add - _EPS:
        stats.padded_end += 1
        stats.added_sec += add
        return _rebuilt(r, end=end + add)

    # 后面放不下：**不截短**，保持原长并标记（调用方会前移尾段起点后重试）。
    stats.unfilled += 1
    return r


def resolve_base_sec(
    *, base_sec: float | None, fixed_duration_frames: int | None, output_fps: float
) -> float:
    """解析"一个拍组在源时间轴上的长度"。

    不单独指定时沿用固定时长模式的段长（默认 168 帧 @60fps = 2.8s），
    保证"最常见的击杀片段恰好一个拍组"这一前提成立。
    """
    if base_sec is not None:
        if base_sec <= 0:
            raise ValueError(f"beat base 必须为正数: {base_sec}")
        return float(base_sec)
    if fixed_duration_frames and output_fps > 0:
        return fixed_duration_frames / output_fps
    return 2.8
