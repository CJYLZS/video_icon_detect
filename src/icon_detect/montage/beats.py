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

  base_sec 与 bpm 都是参数，倍速只作为推导结果存在，不要手写。
  兜底常量 `DEFAULT_SPEED`(1.45) 只给没有 `beat` 段的旧清单用；当前 BGM
  （90 bpm、4 拍组、base_sec 2.8）由公式得 1.05。
- 每个正文片段变速后的长度必须是 `beats` 的**整数倍**。不是整数倍的，把源区间
  补长到最近的整数倍。
- **尾段**（源视频最后 `TAIL_APPEND_SEC` 秒，原速播放）不参与约束。
- 量化后任意两个片段的**源区间不得重叠**：补长只能用还没被占用的画面，
  不能覆盖别人的（那会导致同一段画面播两遍）。

## 补长方向：借"下一段开头之前的那一截"（默认 `policy="borrow"`）

一段自然长 3.80s、要补到 5.60s，差 1.80s。这 1.80s 从哪来：

1. **借下一段起点之前的 1.80s**，接在本段之后播：`[本段] + [下一段起点-1.8, 下一段起点]`。
   借来的那截正好紧贴下一段，播放上是连续的——观众看到的是"上一击打完 → 切入下一击的
   走位/开镜 → 下一击"，多出来的时长变成了**下一击的铺垫**；
2. 若本段末尾到下一段起点之间的空档 **< 1.80s**，借不到（再往前就撞上本段自己的画面），
   就把下一段**并进来**重新算，再和再下一段做同样的事（可以连锁）；
3. 没有下一段（正文最后一段）就借不到 -> 保持原长标 `unfilled`，由调用方把尾段起点
   后移、让出空间后重试；这时尾段变短、这一段的结尾补上那 `need` 秒（末段唯一可行的补法）。

**下一段是导弹片段时例外**：不从导弹的开头借，改回"接在本段结尾之后"（与
`policy="tail"` 同一条路径，计入 `padded_before_missile`）。导弹片段的开头是
发射瞬间之前的走位/开镜，属于这一段自己的起手；把这截借给前一段，等于把导弹的
起手剪掉、让它在拍点上直接落地，画面和落地点都对不上。空档不够补时仍按第 2 条
并入下一段。

**导弹接导弹时一律不补长**（本段是导弹、下一段也是导弹，计入 `missile_run_unpadded`）：
既不往后补、也不向下一段借，保持自然长度。往后补吃的是"这一枚炸完之后"的画面，
和本段内容重复；向下一段借吃的又是另一枚导弹的起手。两枚导弹连排本身就是连续
飞行画面，硬凑拍组只会在两枚之间插进不相干的一截，不如让它脱拍。

**不是"接在本段结尾往后补"**（那正是要改掉的旧做法，仍可用 `policy="tail"` 复现）：
紧接本段结尾的那 1.8s 是击杀之后的空镜（收枪、跑位），一半以上的时长停在动作之后。

**也不是"本段起点前移"**：往本段前面扩会吃掉上一击打完到本击之间的画面，而且击杀在
段内的位置会从 2.0s 漂到 2.0~4.4s——两类问题都落在"击杀之后没有内容"的反面，属于
把好画面挪到了击杀之前（试过一版，已废弃）。

真实数据（`F:\\video_edit\\final_backup\\2026.11` 里唯一未量化过的 1101-1107，282 段正文）：

| 指标 | 全尾补（旧） | 借下一段开头（新） |
|---|---|---|
| 天然对齐 | 230 | 230 |
| 需要补长 | 43 | 43（41 借下一段开头 + 2 段末段往右补） |
| 合并（两段并成一段） | 9 | 9 |
| 补长合计 | 47.70s | 47.70s |
| 单段补长最大 | 2.50s | 2.50s |
| 补出来的画面 | 击杀之后的空镜 | 下一击之前的走位/开镜 |

两种写法吃的**是同一段空档**（所以段数、合并次数、补长秒数完全一样），区别只在取空档
的哪一侧：紧贴本段结尾那一截，还是紧贴下一段起点那一截。

**为什么不会影响下一段**：这 `need` 秒记在**前一段**名下（清单里 `type="lead"`、`clip_count`
不计它），下一段的源区间、长度、以及击杀在段内的位置（2.8s 片段恒为段首后 2.0s、占 71%）
全都不变，下一段的起点照样落在拍组边界上。垫片与下一段在源时间上连续，播放上没有接缝——
多出来的时长实际上就是"下一段开头"的画面，只是记账在前一段。

**切点落在哪**：本段结尾那个切点（本段 → 垫片）是单元内部的切点，它落在拍点之前——因为
本段的自然长度本来就不是整数拍组，这正是要补长的原因；单元之间的切点（也就是下一段的起点）
仍然精确落在拍组上。换句话说，代价只是"跳进下一击铺垫的那一刀提前了 `need` 秒"，而不是
"节奏错位"。

**前置导弹副本**（片头播的那一份）单独走 `quantize_isolated`：它的播放序下一项是正文第一段，
所以借的是"正文第一段起点之前"的那一截，而不是源时间上离它最近的那块画面（导弹通常在片尾、
正文在片头，按源时间去借会借到片尾的结算界面）。借不到就地往后补；播放序下一项也是导弹时
同样不补长。

## 两种补长策略（`policy` 参数）

- `borrow`（默认）：见上，借下一段开头之前的一截；下一段是导弹片段时退回 `tail`，
  接在本段结尾之后（见上「下一段是导弹片段时例外」）；导弹接导弹时两样都不做，
  整段保持自然长度（见上「导弹接导弹时一律不补长」）。
- `tail`：旧行为，接在本段结尾往后补，空档不够就并下一段。回滚与对照用。

## 为什么补长必须发生在第一阶段

第二阶段（auto-cut）拿到的是已经拼好的成片，片段之间是紧邻的，中间没有源画面可取。
要把某段补长，必须回到源视频重新取帧，所以量化只能在 `build_clip_plan` 里做——
这也正是 `base_sec` 用源时间轴定义的原因。

补长之后每个片段（含借来的垫片）的源长度都是 `base_sec` 的整数倍，乘上同一个 `speed`，
输出长度就都是 `quantum` 的整数倍，第二阶段仍然只需要一个全局倍速，不必逐段变速。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# 浮点比较容差：源时间轴以秒计，1e-6 秒远小于一帧（240fps 下约 0.004s），
# 但足以吸收 round(3) 带来的误差。
_EPS = 1e-6

# 补长策略，见模块 docstring「两种补长策略」。
PAD_POLICIES = ("borrow", "tail")
DEFAULT_PAD_POLICY = "borrow"

# 借来的垫片类型。它不是一个独立事件，而是前一段补长的一部分：紧跟在前一段之后
# 播放、源区间紧贴后一段的开头。导出/清单把它当成独立的一段（因为源区间不连续，
# 必须单独切一次），但记账时不算成一段集锦（见 ClipPlan.clip_count）。
LEAD_TYPE = "lead"

# 导弹片段（planner 里 type="missile"）。它的开头是发射瞬间之前的走位/开镜，
# 不从它身上借补长，见模块 docstring「下一段是导弹片段时例外」。
MISSILE_TYPE = "missile"


def _validate_policy(policy: str) -> str:
    if policy not in PAD_POLICIES:
        raise ValueError(f"未知补长策略: {policy!r}（可选 {', '.join(PAD_POLICIES)}）")
    return policy


@dataclass(frozen=True)
class BeatGrid:
    """一个 BPM 拍格。

    bpm       BGM 的实际速度（拍/分）。注意是【实际听到的速度】，不是母带速度：
              素材若被变速过，这里要传变速后的速度（当前 BGM 是 90 bpm，未变速）。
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
    borrowed: int = 0  # 默认策略：从下一段开头之前借来补长
    padded_tail: int = 0  # tail 策略：接在本段结尾往后补
    padded_before_missile: int = 0  # borrow 策略下下一段是导弹：退回接在本段结尾之后
    missile_run_unpadded: int = 0  # 导弹接导弹：两样都不补，保持自然长度
    merged: int = 0  # 空档不够借，并入下一段一起补
    unfilled: int = 0  # 借不到又没下一段可并（只可能是末段），交给调用方处理
    added_sec: float = 0.0  # 补长共引入的源时长
    head_phase_pad_sec: float = 0.0  # 片头相位垫片补进的源秒数（0 = 本来就踩重拍）
    head_phase_pad_pieces: int = 0  # 片头相位垫片由几段源区间拼成（够用时恒为 1）

    def summary_line(self, grid: BeatGrid) -> str:
        parts = [
            f"节拍量化: {self.segments} 段 -> 已对齐 {self.aligned}",
            f"借补 {self.borrowed}",
        ]
        if self.padded_tail:
            parts.append(f"尾补 {self.padded_tail}")
        if self.padded_before_missile:
            parts.append(f"导弹前尾补 {self.padded_before_missile}")
        if self.missile_run_unpadded:
            parts.append(f"导弹连排不补 {self.missile_run_unpadded}")
        if self.merged:
            parts.append(f"合并 {self.merged}")
        if self.unfilled:
            parts.append(f"末段待让出尾段空间 {self.unfilled}")
        parts.append(f"共补 {self.added_sec:.2f}s")
        if self.head_phase_pad_sec > 0 or self.head_phase_pad_pieces:
            parts.append(
                f"片头相位垫片 {self.head_phase_pad_sec:.2f}s"
                + (f"（{self.head_phase_pad_pieces} 段）" if self.head_phase_pad_pieces > 1 else "")
            )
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


def _lead(range_cls, start: float, end: float):
    """一个借来的垫片（紧贴下一段开头，紧跟在本段之后播放）。"""
    return range_cls(start_sec=start, end_sec=end, type=LEAD_TYPE)


def _newest_anchor(a: float | None, b: float | None) -> float | None:
    anchors = [x for x in (a, b) if x is not None]
    return max(anchors) if anchors else None


def quantize_sequence(
    ranges: list,
    *,
    grid: BeatGrid,
    left_bound: float = 0.0,
    right_bound: float,
    stats: QuantizeStats | None = None,
    policy: str = DEFAULT_PAD_POLICY,
) -> list:
    """把一串【按源时间排序且互不重叠】的区间补长到拍组整数倍。

    ## 默认方向：借下一段开头之前的一截（`policy="borrow"`）

    1. 需要补 `need` 秒时，从**下一段起点之前**取出 `[下一段起点-need, 下一段起点]`，
       作为一段垫片接在本段之后播放（源区间不连续，导出时多切一刀）；
    2. 本段末尾到下一段起点的空档不足 `need` 时借不到（再往前会撞上本段自己的画面），
       把**下一段并进来**重新量化，再和再下一段做同样的事（可连锁）；
    3. 没有下一段（正文最后一段）就借不到：保持原长并计入 `unfilled`（不截短），
       由调用方把尾段起点后移后再跑一遍——那时它的右边界变宽，这 `need` 秒从尾段
       开头让出来、接在本段结尾（尾段相应变短），这是末段唯一可行的补法。

    `policy="tail"` 是旧行为：把 `need` 秒直接接在本段结尾之后（击杀之后是空镜）。

    导弹接导弹（本段与下一段都是 `missile`）不补长：两种补法都会吃到不该吃的画面，
    整段保持自然长度并计入 `missile_run_unpadded`。

    `left_bound` 只用于语义完整（本实现不会向左扩，补长永远往右/往后取），
    `right_bound` 是硬右边界（通常是尾段起点）。借来的垫片不会越过 right_bound，
    也不会与任何片段重叠。
    """
    stats = stats if stats is not None else QuantizeStats()
    policy = _validate_policy(policy)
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
        if kind == LEAD_TYPE:
            # 已经量化过的垫片（重试时可能出现）：原样透传，不重复计数。
            out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
            i += 1
            continue
        dur = end - start
        stats.segments += 1

        add = grid.target_sec(dur) - dur
        if add <= _EPS:
            out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
            stats.aligned += 1
            i += 1
            continue

        nxt = work[i + 1] if i + 1 < len(work) else None
        if (
            policy == "borrow"
            and kind == MISSILE_TYPE
            and nxt is not None
            and nxt[2] == MISSILE_TYPE
        ):
            # 导弹接导弹：往后补吃的是这一枚炸完之后的画面（和本段重复），向下一段借
            # 吃的是另一枚的起手（见模块 docstring「下一段是导弹片段时例外」）。两样
            # 都不做，保持自然长度，宁可脱拍。
            out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
            stats.missile_run_unpadded += 1
            i += 1
            continue
        # 补长的空间：本段终点到"下一段起点（或右边界）"之间的空档。
        # 两种策略用的是同一段空档，区别只在取哪一侧：
        #   borrow -> 取紧贴下一段起点的那一截（下一击的铺垫）
        #   tail   -> 取紧贴本段终点的那一截（击杀之后的空镜）
        limit = min(nxt[0], right_bound) if nxt is not None else right_bound
        room = max(0.0, limit - end)

        if room >= add - _EPS:
            stats.added_sec += add
            borrow = policy == "borrow" and nxt is not None
            if borrow and nxt[2] == MISSILE_TYPE:
                # 下一段是导弹：它开头那截是发射前的走位/开镜，属于导弹自己的起手，
                # 借给前一段等于把它剪掉；退回"接在本段结尾之后"。
                borrow = False
                stats.padded_before_missile += 1
            if borrow:
                out.append(LabeledTimeRange(start, end, kind, ocr_end_sec=anchor))
                out.append(_lead(LabeledTimeRange, limit - add, limit))
                stats.borrowed += 1
            else:
                # tail 策略、"下一段是导弹"、以及"没有下一段"的末段：只能把 need
                # 直接接在本段结尾之后。末段吞掉的是尾段的开头，调用方随后把尾段
                # 起点后移、尾段变短。
                out.append(LabeledTimeRange(start, end + add, kind, ocr_end_sec=anchor))
                if nxt is None or policy == "tail":
                    stats.padded_tail += 1
            i += 1
            continue

        # 空档不够借：并入下一段，整段重新量化（起点沿用第一段的起点）。
        # 并进来会越过右边界时不并（越界比脱拍更糟），退回 unfilled 让调用方让位。
        if nxt is not None and max(end, nxt[1]) <= right_bound + _EPS:
            work[i : i + 2] = [
                [
                    start,
                    max(end, nxt[1]),
                    merged_range_type(kind, nxt[2]),
                    _newest_anchor(anchor, nxt[3]),
                ]
            ]
            stats.merged += 1
            continue

        # 末尾且没有下一段可借：**不截短**（对齐只能加长，截短只允许发生在单段归一化里）。
        # 保持原长并标记，由调用方把尾段起点后移、让出空间后重试。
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
    policy: str = DEFAULT_PAD_POLICY,
    next_start: float | None = None,
    next_type: str | None = None,
) -> list:
    """对单个区间量化，返回 [本段] 或 [本段, 借来的垫片]。

    用于开头的前置导弹副本：它和正文是同一段源画面，但不与正文相邻，
    补长空间要按"其他所有区间"算（`obstacles`），不能按源时间的邻居算。

    副本在**播放序上的下一项**由调用方用 `next_start` 给出（通常 = 正文第一段的
    起点）：导弹一般落在片尾、正文却从片头开始，源时间顺序和播放序无关。
    默认策略下这 `need` 秒取 `[next_start - need, next_start]`——与下一段源时间
    连续、播放上无缝，和其它片段借"下一段开头"的规则一致。
    `next_type` 是同一项的类型：是导弹（片头连续两份副本时）就整段不补长——
    既不借它的开头、也不往后补，保持自然长度（见模块 docstring「导弹接导弹时
    一律不补长」）。

    **不要**在没给 `next_start` 时退回"源时间上最近的障碍 / 视频末尾"去找空间：
    1115 实测那样会借到片尾的结算界面（`[490.24, 491.04]`，胜利战绩 + 返回大厅
    倒数），把 0.8s 结算画面剪进片头、还和尾段重复播一遍。

    借不到（没有下一段 / 那一截被别人占着 / 会越过视频开头）时就地往后补
    （导弹后面通常还是导弹画面）；就地也会压到别人身上时保持原长并标 `unfilled`
    ——副本没有合并分支（并进来会把别人的画面收进片头），它又是 BGM 落地对齐的
    锚点，所以宁可脱拍也不动它的起点、不截短。
    """
    stats = stats if stats is not None else QuantizeStats()
    policy = _validate_policy(policy)
    stats.segments += 1

    start, end = r.start_sec, r.end_sec
    dur = end - start
    add = grid.target_sec(dur) - dur
    if add <= _EPS:
        stats.aligned += 1
        return [r]

    from .planner import LabeledTimeRange

    def _free(a: float, b: float) -> bool:
        """[a, b] 是否落在边界内，且不与任何区间（**含本段自己**）重叠。

        含本段自己是为了挡住"垫片其实是本段自己的画面"：那种重叠等于同一段
        画面紧接着再播一遍，和往后补长没有区别。
        """
        if a < left_bound - _EPS or b > right_bound + _EPS:
            return False
        return not any(
            o.start_sec < b - _EPS and o.end_sec > a + _EPS for o in obstacles
        )

    borrow_blocked_by_missile = (
        policy == "borrow" and next_start is not None and next_type == MISSILE_TYPE
    )
    if borrow_blocked_by_missile and r.type == MISSILE_TYPE:
        # 播放序下一项也是导弹：不借、也不往后补，保持自然长度（见模块 docstring
        # 「导弹接导弹时一律不补长」）。往右扩会压到正文那份导弹的源区间，
        # 等于把同一段飞行画面再播一遍。
        stats.missile_run_unpadded += 1
        return [r]
    if policy == "borrow" and next_start is not None and not borrow_blocked_by_missile:
        lead_start = next_start - add
        if _free(lead_start, next_start):
            stats.added_sec += add
            stats.borrowed += 1
            return [_rebuilt(r), _lead(LabeledTimeRange, lead_start, next_start)]

    if _free(end, end + add):
        stats.added_sec += add
        if borrow_blocked_by_missile:
            # 播放序的下一项是导弹：它的开头是起手，不借；就地往后补。
            stats.padded_before_missile += 1
        else:
            stats.padded_tail += 1
        return [_rebuilt(r, end=end + add)]

    stats.unfilled += 1
    return [r]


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


# ---------------------------------------------------------------------------
# 片头相位垫片：把整条拍组网格平移到"击杀踩 BGM 重拍"的相位上
# ---------------------------------------------------------------------------


def bar_sec(grid: BeatGrid, beats_per_bar: int) -> float:
    """BGM 一小节在输出时间轴上的长度（秒）。"""
    return beats_per_bar * grid.beat_sec


def grid_matches_bar(grid: BeatGrid, beats_per_bar: int) -> bool:
    """拍组长度是否是 BGM 小节的正整数倍。

    只有满足这一条，"补一次片头、后面每段的击杀都踩重拍"才成立：击杀按拍组间隔
    重复，拍组不是小节整数倍时相位每次漂一小节的一部分。当前配置（4 拍拍组、
    4 拍小节的 90bpm BGM）恒为 True。
    """
    bar = bar_sec(grid, beats_per_bar)
    if bar <= _EPS:
        return False
    k = grid.quantum_sec / bar
    return abs(k - round(k)) < 1e-6 and round(k) >= 1


def head_phase_pad(
    head_sec: float,
    *,
    landing_sec: float,
    grid: BeatGrid,
    kill_offset_sec: float,
    downbeat_sec: float,
    beats_per_bar: int,
) -> float:
    """片头需要补的源秒数，使每个拍组里的击杀落在 BGM 重拍上。

    三个输入都在**拍组轴（1x，变速前）**上：
    - `head_sec`：片头长度（播放序开头的导弹副本及其垫片）；
    - `landing_sec`：落地切镜在这条轴上的位置（BGM 从这里进入，所以重拍网格的
      原点是它）；
    - `kill_offset_sec`：击杀在每段里的固定位置（`--pad-before`，默认 2.0s）。

    推导（都换到输出轴）：击杀 = 片头 + 击杀偏移，重拍 = 落地 + 重拍相位 + k×小节；
    片头补 `p` 后要求 `(片头+p+击杀偏移)/speed ≡ (落地/speed + 重拍相位) (mod 小节)`。
    取 0 ≤ p < 一小节（多补一整小节只是白看一段画面）。

    返回补长秒数（源时间轴）；已经踩上时返回 0.0。
    """
    if beats_per_bar <= 0 or landing_sec is None:
        return 0.0
    speed = grid.speed
    bar_out = bar_sec(grid, beats_per_bar)
    kill_out = kill_offset_sec / speed
    target_out = (landing_sec / speed + downbeat_sec - kill_out) % bar_out
    pad_out = (target_out - head_sec / speed) % bar_out
    # 两端各自吸收浮点误差：差一小节的量级等于没差。
    if pad_out < 1e-4 or bar_out - pad_out < 1e-4:
        return 0.0
    return pad_out * speed


def free_span_ending_at(
    point: float, occupied: list[tuple[float, float]], *, left_bound: float = 0.0
) -> tuple[float, float]:
    """紧贴 `point` 之前、未被占用的连续区间（返回 (start, point)）。

    `point` 被某个占用区间跨过（`a < point < b`）时没有空闲，返回 `(point, point)`。
    """
    start = left_bound
    for a, b in occupied:
        if b <= point + _EPS:
            start = max(start, b)
        elif a < point - _EPS:
            return point, point
    if start >= point - _EPS:
        return point, point
    return start, point


def free_intervals(
    occupied: list[tuple[float, float]], *, left_bound: float, right_bound: float
) -> list[tuple[float, float]]:
    """边界内所有未被占用的连续区间（按起点排序）。"""
    spans = sorted((max(left_bound, a), min(right_bound, b)) for a, b in occupied)
    out: list[tuple[float, float]] = []
    cursor = left_bound
    for a, b in spans:
        if b <= a + _EPS:
            continue
        if a > cursor + _EPS:
            out.append((cursor, min(a, right_bound)))
        cursor = max(cursor, b)
    if cursor < right_bound - _EPS:
        out.append((cursor, right_bound))
    return [(a, b) for a, b in out if b - a > _EPS]


def head_pad_pieces(
    pad_sec: float,
    *,
    occupied: list[tuple[float, float]],
    points: list[float],
    left_bound: float = 0.0,
    right_bound: float,
) -> list[tuple[float, float]]:
    """凑出 `pad_sec` 秒垫片的源区间，返回 [(start, end), ...]（按播放顺序）。

    优先序按"贴着谁补"：先紧贴 `points[0]`（正文第一段的起点）往前取——补出来的
    画面就是第一击的铺垫，播放上无缝；不够再紧贴 `points[1]`、`points[2]`…往前取；
    还不够才动剩下的最长空闲区。取过的区间立刻记为占用，所以多段拼起来也不会重叠。

    调用方负责在拿够之前把片头之后的每一段起点都放进 `points`；返回总长可能
    短于 `pad_sec`（源视频里确实凑不出这么多空闲），由调用方如实记账。
    """
    remaining = pad_sec
    pieces: list[tuple[float, float]] = []
    used = list(occupied)
    for point in points:
        if remaining <= _EPS:
            break
        start, end = free_span_ending_at(point, used, left_bound=left_bound)
        take = min(remaining, end - start)
        if take > _EPS:
            pieces.append((end - take, end))
            used.append((end - take, end))
            remaining -= take
    if remaining > _EPS:
        for start, end in sorted(
            free_intervals(used, left_bound=left_bound, right_bound=right_bound),
            key=lambda t: -(t[1] - t[0]),
        ):
            if remaining <= _EPS:
                break
            take = min(remaining, end - start)
            if take > _EPS:
                pieces.append((start, start + take))
                used.append((start, start + take))
                remaining -= take
    return pieces


def grid_breaks(pieces: list, grid: BeatGrid) -> list[tuple[int, float]]:
    """返回起点脱离拍组网格的正文段（段索引, 偏差秒数）。

    每个单元都补成 `base_sec` 的整数倍时，累计起点一定落在网格上；出现偏差说明
    中间有单元**没补成**——导弹接导弹整段不补（`missile_run_unpadded`）、或补不
    齐（`unfilled`）——从那里开始整条节奏都会漂。片头垫片只平移相位，修不了这种
    漂移，所以要在规划阶段把它查出来。

    `pieces` 只传**正文**片段（片头导弹副本不在网格上，传进来会误报）。
    """
    units = [
        i
        for i, p in enumerate(pieces)
        if getattr(p, "type", "") not in (LEAD_TYPE, "tail")
    ]
    if not units:
        return []
    g0 = pieces[units[0]].start_sec
    out: list[tuple[int, float]] = []
    for i in units:
        off = (pieces[i].start_sec - g0) % grid.base_sec
        drift = min(off, grid.base_sec - off)
        if drift > 1e-3:
            out.append((i, drift))
    return out
