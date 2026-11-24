"""剪辑区间规划：hit 分组、区间合并、ClipPlan 构建、元数据导出。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from ..constants import (
    DEFAULT_FIXED_DURATION_FRAMES,
    FIXED_DURATION_ACCEPT_MAX,
    FIXED_DURATION_ACCEPT_MIN,
    TAIL_APPEND_SEC,
)
from ..video.index import VideoPtsIndex
# 借来的垫片类型（见 montage/beats.py）。它不是一个独立事件：紧跟在前一段之后
# 播放、源区间紧贴后一段的开头，记账时不算成一段集锦。
from .beats import LEAD_TYPE, head_pad_pieces, head_phase_pad


@dataclass(frozen=True)
class TimeRange:
    start_sec: float
    end_sec: float

    @property
    def duration_sec(self) -> float:
        return max(0.0, self.end_sec - self.start_sec)


@dataclass(frozen=True)
class LabeledTimeRange(TimeRange):
    type: str = ""
    # 仅导弹片段：末次"后自动引爆"OCR 命中时刻（源时间轴）。
    # 落地切镜必然发生在这之后、missile_pad_after 之内，因此第二阶段
    # 用它当搜索锚点，而不是用片段末尾——片段末尾会被节拍量化向后推，
    # 把真正的切镜推出窗口（1202/1203/1204 实测如此）。
    ocr_end_sec: float | None = None


@dataclass
class ClipPlan:
    hit_frames: list[int]
    kills_before_merge: list[TimeRange]
    kills: list[TimeRange]
    clips_before_overlap: list[LabeledTimeRange]
    clips: list[LabeledTimeRange]
    missile_frames: list[int] | None = None
    missile_kills_before: list[TimeRange] | None = None
    missile_kills: list[TimeRange] | None = None
    fixed_duration_normalized: int = 0
    tail_trimmed_segments: int = 0  # 与尾段重叠、被截到尾段起点的正文段数（去重）
    tail_trimmed_sec: float = 0.0  # 上述裁剪共去掉的重复播放秒数
    tail_dropped_missiles: int = 0  # 与尾段重叠、被整段丢弃的导弹片段数
    tail_shortened_sec: float = 0.0  # 为让末段对齐拍组，尾段起点后移的秒数
    tail_start_sec: float | None = None  # 实际尾段起点（源时间轴）
    beat_grid: object | None = None  # 节拍网格（montage.beats.BeatGrid），未量化时为 None
    beat_stats: object | None = None  # 量化统计（montage.beats.QuantizeStats）
    beat_speed: float | None = None  # 由 BPM 推导出的精确倍速（第二阶段直接使用）
    beat_pad: str | None = None  # 补长策略（montage.beats.PAD_POLICIES），未量化时为 None
    head_count: int = 0  # 播放序开头的导弹副本段数（片头；拍组网格从它之后开始）
    head_pad_sec: float = 0.0  # 片头相位垫片补进的源秒数（0 = 本来就踩重拍）
    align_sec: float | None = None  # 落地切镜在拍组轴（变速前）上的位置，第二阶段直接用

    @property
    def beat_summary_line(self) -> str | None:
        if self.beat_grid is None or self.beat_stats is None:
            return None
        return self.beat_stats.summary_line(self.beat_grid)

    @property
    def hit_count(self) -> int:
        return len(self.hit_frames)

    @property
    def missile_hit_count(self) -> int:
        return len(self.missile_frames) if self.missile_frames is not None else 0

    @property
    def icon_event_count(self) -> int:
        return len(self.kills)

    @property
    def missile_event_count(self) -> int:
        return len(self.missile_kills) if self.missile_kills is not None else 0

    @property
    def knockdown_count(self) -> int:
        return self.icon_event_count

    @property
    def clip_count(self) -> int:
        """集锦段数。借来的垫片不算独立一段（它是前一段补长的一部分）。"""
        return sum(1 for c in self.clips if c.type != LEAD_TYPE)

    @property
    def kill_merged_count(self) -> int:
        return len(self.kills_before_merge) - len(self.kills)

    @property
    def clip_merged_count(self) -> int:
        merged = merge_overlapping_clip_ranges(self.clips_before_overlap)
        return len(self.clips_before_overlap) - len(merged)

    def summary_line(self) -> str:
        base = (
            f"采样命中 {self.hit_count} 次 -> "
            f"图标时段 {self.icon_event_count} 段"
        )
        if self.missile_hit_count:
            base += f"，导弹命中 {self.missile_hit_count} 次 -> {self.missile_event_count} 段"
        base += f" -> 集锦 {self.clip_count} 段"
        return base


def group_hits_to_kill_intervals(
    hit_times: list[float],
    *,
    max_hit_gap: float = 2.0,
) -> list[TimeRange]:
    if not hit_times:
        return []
    times = sorted(hit_times)
    start = end = times[0]
    out: list[TimeRange] = []
    for t in times[1:]:
        if t - end <= max_hit_gap:
            end = t
        else:
            out.append(TimeRange(start, end))
            start = end = t
    out.append(TimeRange(start, end))
    return out


def merge_adjacent_kill_intervals(
    kills: list[TimeRange],
    *,
    gap_sec: float = 2.0,
) -> list[TimeRange]:
    if not kills:
        return []
    merged = [kills[0]]
    for k in kills[1:]:
        prev = merged[-1]
        if k.start_sec - prev.end_sec < gap_sec:
            merged[-1] = TimeRange(prev.start_sec, max(prev.end_sec, k.end_sec))
        else:
            merged.append(k)
    return merged


def kill_intervals_to_clip_ranges(
    kills: list[TimeRange],
    *,
    video_duration: float,
    pad_before: float = 2.0,
    pad_after: float = 0.5,
) -> list[TimeRange]:
    if not kills:
        return []
    clips: list[TimeRange] = []
    for k in kills:
        start = max(0.0, k.start_sec - pad_before)
        end = min(video_duration, k.end_sec + pad_after)
        if end > start:
            clips.append(TimeRange(start, end))
    return clips


def normalize_clip_to_fixed_duration(
    kill: TimeRange,
    video_duration: float,
    target_frames: int,
    output_fps: float,
    *,
    pad_before: float = 2.0,
    pad_after: float = 0.5,
    accept_min_sec: float = FIXED_DURATION_ACCEPT_MIN,
    accept_max_sec: float = FIXED_DURATION_ACCEPT_MAX,
) -> TimeRange | None:
    """把自然长度归一到固定时长，**起点固定不动，只动尾部**。

    起点 = kill.start_sec - pad_before，任何情况下都不前移也不后移：
    它决定了击杀发生在段内第几秒，也决定这一段从哪个画面开始。
    偏短就延长尾垫，偏长就从尾部削减尾垫；尾垫削到 0 仍偏长时，
    保留自然长度（宁可不对齐也不动起点、不截断击杀）。
    """
    natural_dur = kill.duration_sec + pad_before + pad_after
    if natural_dur < accept_min_sec or natural_dur > accept_max_sec:
        return None

    target_sec = target_frames / output_fps
    start = max(0.0, kill.start_sec - pad_before)
    end = start + target_sec

    if end > video_duration:
        # 目标长度会越过视频末尾：保留自然结尾，不为了对齐而缩短起点
        natural_end = min(video_duration, kill.end_sec + pad_after)
        if natural_end <= start:
            return None
        return TimeRange(start, natural_end)

    if end <= start:
        return None
    return TimeRange(start, end)


def append_video_tail(
    clips: list[LabeledTimeRange],
    video_duration: float,
    *,
    tail_sec: float = TAIL_APPEND_SEC,
) -> list[LabeledTimeRange]:
    if video_duration <= 0 or tail_sec <= 0:
        return clips
    tail_start = max(0.0, video_duration - tail_sec)
    tail = LabeledTimeRange(start_sec=tail_start, end_sec=video_duration, type="tail")
    if tail.duration_sec <= 0:
        return clips
    return [*clips, tail]


def trim_ranges_overlapping_tail(
    ranges: list[LabeledTimeRange],
    video_duration: float,
    *,
    tail_sec: float = TAIL_APPEND_SEC,
) -> list[LabeledTimeRange]:
    """把越过尾段起点的区间截到尾段起点；整段落在尾段内的直接去掉。

    尾段 = 源视频最后 tail_sec 秒（append_video_tail 唯一承载）。前面的区间若越过了
    尾段起点，同一段源画面会先在前段以倍速播一次、又在尾段以原速重播一遍
    （导弹区间盖住片尾时最明显：前段刚播完导弹，画面又倒回去重放同样的秒数）。
    裁剪不丢画面——被裁掉的部分正好由尾段覆盖。
    """
    if video_duration <= 0 or tail_sec <= 0:
        return list(ranges)
    tail_start = max(0.0, video_duration - tail_sec)
    out: list[LabeledTimeRange] = []
    for r in ranges:
        if r.start_sec >= tail_start:
            continue  # 完全落在尾段内：尾段已覆盖，去重
        end = min(r.end_sec, tail_start)
        if end > r.start_sec:
            out.append(
                LabeledTimeRange(
                    start_sec=r.start_sec, end_sec=end, type=r.type, ocr_end_sec=r.ocr_end_sec
                )
            )
    return out


def drop_missiles_overlapping_tail(
    ranges: list[LabeledTimeRange],
    video_duration: float,
    *,
    tail_sec: float = TAIL_APPEND_SEC,
) -> tuple[list[LabeledTimeRange], int]:
    """丢弃与尾段重叠的**导弹**片段；击倒片段仍走 trim。

    导弹片段跨越尾段起点时，既不能留在正文（前段倍速播一次、尾段原速再播一次，
    表现为画面倒回重放），也不该像击倒片段那样截到尾段起点——导弹的看点是
    落地那一下，截掉尾部的导弹基本没内容了。所以整段丢弃。

    与导弹重叠的击倒段在合并时已标成 `missile`（`merged_range_type`），
    因此这里一并按导弹处理：那种重叠基本只来自"导弹落地正好打出击倒图标"，
    图标就在导弹段的画面里，不需要为它单独留一段。

    内容不会丢：片头那份是**前置导弹副本**（来自 m_clips），它在不越界时仍会
    以倍速播一次（同时承担 auto-cut 的落地对齐锚点）；一旦它也越过尾段起点，
    就和正文那份一样整段丢弃——否则同一段画面在片头与尾段各播一次，与正文
    重复播放的毛病完全相同（实测 1113：正文已丢，片头副本仍跨 1.316s）。

    返回 (保留下来的区间, 丢弃个数)。
    """
    if video_duration <= 0 or tail_sec <= 0:
        return list(ranges), 0
    tail_start = max(0.0, video_duration - tail_sec)
    kept: list[LabeledTimeRange] = []
    dropped = 0
    for r in ranges:
        # 与导弹重叠合并出来的段已是 missile 类型（见 merged_range_type），
        # 所以这里不需要再单独处理 mixed：命中"击倒图标 + 导弹落地"时，
        # 整段按导弹丢，不留半截。
        if r.type == "missile" and r.end_sec > tail_start + 1e-9:
            dropped += 1
            continue
        kept.append(r)
    return kept, dropped


def merged_range_type(a: str, b: str) -> str:
    """两段不同类型重叠合并后该标什么类型。

    **导弹优先**：击倒图标与巡航导弹重叠时标 `missile`，不标 `mixed`。

    现实里这种重叠几乎只有一个来源：导弹落地那一下正好打出击倒图标。
    导弹段本身已经包含了那段画面的全部内容（含爆炸与图标），再单独强调
    "这里还有个击倒"没有意义；而标成 `mixed` 会带来两个副作用：

    - 尾段去重（`drop_missiles_overlapping_tail`）只认 `missile`，`mixed` 会
      漏到 trim 分支，把一段导弹截成半截留在正文里，既没内容又补不齐拍组；
    - 后续任何按类型分支的逻辑都必须额外考虑第三种类型。

    所以合并后的类型一律取导弹。两个非导弹类型仍回退到 `mixed`（当前
    类型集合里走不到，保留是为了以后新增类型时不至于悄悄错标）。
    """
    if a == b:
        return a
    if "missile" in (a, b):
        return "missile"
    return "mixed"


def merge_overlapping_clip_ranges(ranges: list[LabeledTimeRange]) -> list[LabeledTimeRange]:
    if not ranges:
        return []
    ordered = sorted(ranges, key=lambda r: r.start_sec)
    out = [ordered[0]]
    for r in ordered[1:]:
        prev = out[-1]
        if r.start_sec <= prev.end_sec:
            # OCR 末次命中随导弹侧保留：并进来的是击倒段时不能丢（那是唯一的
            # 落地搜索锚点）；两段都是导弹时取末次命中较晚的那个。
            anchors = [x for x in (prev.ocr_end_sec, r.ocr_end_sec) if x is not None]
            out[-1] = LabeledTimeRange(
                start_sec=prev.start_sec,
                end_sec=max(prev.end_sec, r.end_sec),
                type=merged_range_type(prev.type, r.type),
                ocr_end_sec=max(anchors) if anchors else None,
            )
        else:
            out.append(r)
    return out


def build_clip_plan(
    hit_frames: list[int],
    index: VideoPtsIndex,
    *,
    pad_before: float = 2.0,
    pad_after: float = 0.5,
    max_hit_gap: float = 2.0,
    merge_gap: float = 2.0,
    missile_frames: list[int] | None = None,
    missile_pad_before: float = 5.0,
    missile_pad_after: float = 5.0,
    missile_prefix: bool = True,
    fixed_duration_frames: int = DEFAULT_FIXED_DURATION_FRAMES,
    fixed_duration_fps: float = 60.0,
    fixed_duration_accept_min: float = FIXED_DURATION_ACCEPT_MIN,
    fixed_duration_accept_max: float = FIXED_DURATION_ACCEPT_MAX,
    beat_bpm: float | None = None,
    beat_beats: int = 4,
    beat_base_sec: float | None = None,
    beat_pad: str = "borrow",
) -> ClipPlan:
    hit_times = [index.pts_for_frame(f) for f in sorted(hit_frames)]
    kills_before = group_hits_to_kill_intervals(hit_times, max_hit_gap=max_hit_gap)
    kills = merge_adjacent_kill_intervals(kills_before, gap_sec=merge_gap)

    use_fixed = fixed_duration_frames is not None and fixed_duration_frames > 0
    kd_clips: list[LabeledTimeRange] = []
    normalized = 0
    for kill in kills:
        if use_fixed:
            adjusted = normalize_clip_to_fixed_duration(
                kill,
                video_duration=index.duration_sec,
                target_frames=fixed_duration_frames,
                output_fps=fixed_duration_fps,
                pad_before=pad_before,
                pad_after=pad_after,
                accept_min_sec=fixed_duration_accept_min,
                accept_max_sec=fixed_duration_accept_max,
            )
            if adjusted is not None:
                kd_clips.append(
                    LabeledTimeRange(start_sec=adjusted.start_sec, end_sec=adjusted.end_sec, type="knockdown")
                )
                normalized += 1
                continue
        start = max(0.0, kill.start_sec - pad_before)
        end = min(index.duration_sec, kill.end_sec + pad_after)
        if end > start:
            kd_clips.append(LabeledTimeRange(start_sec=start, end_sec=end, type="knockdown"))

    m_kills_before: list[TimeRange] = []
    m_kills: list[TimeRange] = []
    m_clips: list[LabeledTimeRange] = []
    if missile_frames:
        m_times = [index.pts_for_frame(f) for f in sorted(missile_frames)]
        m_kills_before = group_hits_to_kill_intervals(m_times, max_hit_gap=max_hit_gap)
        m_kills = merge_adjacent_kill_intervals(m_kills_before, gap_sec=merge_gap)
        # 每个导弹区间的末次 OCR 命中：加垫是 [start - pad_before, end + pad_after]，
        # 所以 OCR 末次命中 = end（合并后的击杀区间末尾）。记下来给第二阶段当
        # 落地切镜的搜索锚点（片段末尾会被量化推后，不能当锚点）。
        m_clips = [
            LabeledTimeRange(
                start_sec=r.start_sec,
                end_sec=r.end_sec,
                type="missile",
                ocr_end_sec=c.end_sec,
            )
            for c, r in zip(
                m_kills,
                kill_intervals_to_clip_ranges(
                    m_kills,
                    video_duration=index.duration_sec,
                    pad_before=missile_pad_before,
                    pad_after=missile_pad_after,
                ),
            )
        ]

    all_clips_before = sorted(kd_clips + m_clips, key=lambda r: r.start_sec)
    body = merge_overlapping_clip_ranges(all_clips_before)
    # 去重：正文区间不得越过尾段起点，否则同一段源画面在前段（倍速）与
    # 尾段（原速）各播一次——典型现象是前段刚播完，画面前后倒回重播。
    tail_start = max(0.0, index.duration_sec - TAIL_APPEND_SEC)
    # 导弹片段越过尾段起点时整段丢弃（理由见 drop_missiles_overlapping_tail）；
    # 击倒片段仍按原逻辑截到尾段起点。
    body, tail_dropped_missiles = drop_missiles_overlapping_tail(
        body, index.duration_sec
    )
    # 前置导弹副本是同一段源画面的另一份拷贝，同样受尾段去重约束：
    # 它越过尾段起点时，片头播一次、尾段原速又播一次，重复和正文那份一模一样。
    # 只丢正文那一份会留下这个尾巴（实测 1113：正文丢掉了，片头副本仍跨 1.316s）。
    if missile_prefix and m_clips:
        m_clips, prefix_dropped = drop_missiles_overlapping_tail(m_clips, index.duration_sec)
        tail_dropped_missiles += prefix_dropped
    tail_trimmed_count = sum(1 for r in body if r.end_sec > tail_start)
    trimmed_body = trim_ranges_overlapping_tail(body, index.duration_sec)
    tail_trimmed_sec = sum(r.duration_sec for r in body) - sum(
        r.duration_sec for r in trimmed_body
    )

    # ---- 节拍量化：把正文补长到拍组整数倍（必须在追加尾段之前）----
    # 尾段原速播放、不参与约束；量化只作用于正文，且不得越过尾段起点、
    # 不得让任意两段源区间重叠（否则同一段画面播两遍）。默认借"下一段起点
    # 之前的那一截"（补长变成下一击的铺垫），策略见 montage/beats.py 的 PAD_POLICIES。
    grid = None
    stats = None
    speed = None
    tail_shortened_sec = 0.0
    if beat_bpm:
        from .beats import (
            BeatGrid,
            QuantizeStats,
            quantize_isolated,
            quantize_sequence,
            resolve_base_sec,
        )

        grid = BeatGrid(
            bpm=beat_bpm,
            beats=beat_beats,
            base_sec=resolve_base_sec(
                base_sec=beat_base_sec,
                fixed_duration_frames=fixed_duration_frames,
                output_fps=fixed_duration_fps,
            ),
        )
        stats = QuantizeStats()
        # 重试时从这份"未量化"的副本重跑，避免把已经插进去的垫片当成新片段
        pre_quant = trimmed_body
        trimmed_body = quantize_sequence(
            pre_quant,
            grid=grid,
            left_bound=0.0,
            right_bound=tail_start,
            stats=stats,
            policy=beat_pad,
        )
        speed = grid.speed
        # 末段借不到（没有下一段）：**不从正文截短**（对齐只允许加长），
        # 改为把尾段起点后移、从没有倍速的尾段里让出空间，让这一段留在倍速段落内。
        # need 用"当前长度离下一个拍点的差"算。
        if stats.unfilled and trimmed_body:
            last = next(c for c in reversed(trimmed_body) if c.type != LEAD_TYPE)
            need = grid.target_sec(last.duration_sec) - last.duration_sec
            new_tail_start = tail_start + need
            if new_tail_start < index.duration_sec:
                tail_shortened_sec = need
                tail_start = new_tail_start
                stats = QuantizeStats()
                trimmed_body = quantize_sequence(
                    pre_quant,
                    grid=grid,
                    left_bound=0.0,
                    right_bound=tail_start,
                    stats=stats,
                    policy=beat_pad,
                )
        if missile_prefix and m_clips:
            # 开头的导弹副本与正文重复同一段源画面，补长时把正文区间当障碍，
            # 避免两者扩到互相重叠（那会让同一段画面在成片里播三遍）。
            # 右边界用视频末尾而不是尾段起点：副本位于片头、不属于正文，
            # 不受"正文不得越过尾段起点"的约束；卡在尾段起点会让它补不齐
            # （21s/7.5 拍组），而这段是 BGM 落地对齐的锚点，必须踩在拍上。
            # 补长方向按**播放序**：副本（可能不止一份）之后是正文第一段，所以
            # 借的是"正文第一段起点之前"那一截；按源时间找邻居会借到片尾结算界面
            # （1115 实测：0.8s 胜利战绩被剪进片头，见 beats.quantize_isolated）。
            obstacles = [*trimmed_body, *m_clips]
            successors = [
                (m_clips[i + 1].start_sec if i + 1 < len(m_clips)
                 else (trimmed_body[0].start_sec if trimmed_body else None))
                for i in range(len(m_clips))
            ]
            successor_types = [
                (m_clips[i + 1].type if i + 1 < len(m_clips)
                 else (trimmed_body[0].type if trimmed_body else None))
                for i in range(len(m_clips))
            ]
            m_clips = [
                piece
                for c, nxt, nxt_type in zip(m_clips, successors, successor_types)
                for piece in quantize_isolated(
                    c,
                    grid=grid,
                    obstacles=obstacles,
                    left_bound=0.0,
                    right_bound=index.duration_sec,
                    stats=stats,
                    policy=beat_pad,
                    next_start=nxt,
                    next_type=nxt_type,
                )
            ]

    # 尾段长度 = 视频末尾 - 实际尾段起点；量化把起点后移时尾段相应变短
    tail_sec_used = max(0.0, index.duration_sec - tail_start)
    clips = append_video_tail(trimmed_body, index.duration_sec, tail_sec=tail_sec_used)
    head_count = 0
    if missile_prefix and m_clips:
        # 前置的导弹副本保持完整区间（不参与上面的裁剪）：auto-cut 用清单首段的
        # 导弹区间（manifest.missile_span）定位落地切镜，截断会让 BGM 对齐失效。
        # **不要再按源时间排序**：借来的垫片源区间在下一段之前、可能比副本本身还
        # 靠前（1115：垫片 50.6s、副本 423.7s），排序会把它挪到片头最前面；
        # m_clips 已经是播放序（副本 + 紧跟其后的垫片）。
        clips = m_clips + clips
        head_count = len(m_clips)
    return ClipPlan(
        hit_frames=sorted(hit_frames),
        kills_before_merge=kills_before,
        kills=kills,
        clips_before_overlap=all_clips_before,
        clips=clips,
        missile_frames=sorted(missile_frames) if missile_frames else None,
        missile_kills_before=m_kills_before if missile_frames else None,
        missile_kills=m_kills if missile_frames else None,
        fixed_duration_normalized=normalized,
        tail_trimmed_segments=tail_trimmed_count,
        tail_trimmed_sec=tail_trimmed_sec,
        tail_dropped_missiles=tail_dropped_missiles,
        tail_shortened_sec=tail_shortened_sec,
        tail_start_sec=tail_start,
        beat_grid=grid,
        beat_stats=stats,
        beat_speed=speed,
        beat_pad=beat_pad if grid is not None else None,
        head_count=head_count,
    )


def apply_head_phase_pad(
    plan: ClipPlan,
    *,
    landing_sec: float,
    kill_offset_sec: float,
    downbeat_sec: float,
    beats_per_bar: int,
    video_duration: float,
) -> ClipPlan:
    """在片头末尾插一段"相位垫片"，把整条拍组网格挪到击杀踩重拍的位置。

    只动**片头末尾**这一处边界：片头（导弹副本及其垫片）原样不动，所以 BGM 在落地
    切镜那一刻入场的位置不变；补出来的秒数记在片头名下，正文各段的源区间、长度、
    击杀在段内的位置全部不变。垫片源区间按"先贴 `anchor` 往前、不够再贴后面各段
    起点、最后用最长空闲区"的优先序取（`montage.beats.head_pad_pieces`），取不到
    足够秒数时如实返回（`head_pad_sec` < 需要的量，拍子只能部分纠正）。

    片头可以没有导弹（`head_count == 0`，那一期没打导弹）：这时 BGM 从片头 0s 进场，
    `landing_sec` 传 0.0，垫片插在**整条集锦最前面**，网格原点就是 0。不补的话
    击杀恒定偏一小节——`kill_offset/speed` 落在 1.25s 处，不在任何拍上。

    `anchor` = 片头里与正文第一段连续的那一串内容的起点。量化给导弹补的垫片通常
    紧贴正文第一段起点，所以片头末尾是一串连续画面；垫片插在**这一串之前**——它的
    源区间正好结束在 `anchor`，播放上接着这一串往下看，接缝不跳。**不要把垫片插到
    这一串之后**（即正文第一段之前）：那样画面先播完这一串、再倒回垫片起点重播一遍，
    看着就是同一段铺垫放两次（0102 实测倒回 1.55s、0101 倒回 0.30s）。
    插点不会越过片头最后一份导弹副本（`head_count` 之前那段一定是副本），
    否则清单首段不再是导弹，落地锚点就废了。

    `landing_sec` 是落地切镜在拍组轴（变速前）上的位置，由第一阶段在片头那段的编码
    副本上扫出来（与第二阶段同一个判据），同值写进清单供第二阶段比对。
    """
    grid = plan.beat_grid
    if grid is None or plan.head_count < 0 or plan.head_count > len(plan.clips):
        return replace(plan, align_sec=landing_sec if grid is not None else None)
    body = plan.clips[plan.head_count :]
    if not body:
        return replace(plan, align_sec=landing_sec, head_pad_sec=0.0)
    head_sec = sum(c.duration_sec for c in plan.clips[: plan.head_count])
    need = head_phase_pad(
        head_sec,
        landing_sec=landing_sec,
        grid=grid,
        kill_offset_sec=kill_offset_sec,
        downbeat_sec=downbeat_sec,
        beats_per_bar=beats_per_bar,
    )
    if need <= 0.0:
        return replace(plan, align_sec=landing_sec, head_pad_sec=0.0)
    # 片头末尾与正文第一段连续的那一串（副本之后量化补的垫片）只需要为垫片让出
    # 一个插点：垫片插在它前面，取点就是它的起点；插在它后面会把画面顺序弄乱。
    last_copy = max(
        (i for i in range(plan.head_count) if plan.clips[i].type != LEAD_TYPE),
        default=-1,
    )
    insert_at = plan.head_count
    anchor = body[0].start_sec
    for i in range(plan.head_count - 1, last_copy, -1):
        if abs(plan.clips[i].end_sec - anchor) > 1e-6:
            break
        insert_at = i
        anchor = plan.clips[i].start_sec
    occupied = [(c.start_sec, c.end_sec) for c in plan.clips]
    pieces = head_pad_pieces(
        need,
        occupied=occupied,
        points=[anchor, *[c.start_sec for c in body]],
        left_bound=0.0,
        right_bound=video_duration,
    )
    pads = [
        LabeledTimeRange(start_sec=a, end_sec=b, type=LEAD_TYPE) for a, b in pieces if b > a
    ]
    if len(pads) > 1:
        # 第一段贴着 `anchor`、能接上那一串，排在最后播；其余几段是从后面某一击
        # 之前取的空闲区（接不上），放前面，别打断这处接缝。
        pads = [*pads[1:], pads[0]]
    added = sum(p.duration_sec for p in pads)
    stats = plan.beat_stats
    if stats is not None:
        stats.head_phase_pad_sec += added
        stats.head_phase_pad_pieces += len(pads) if pads else 0
    return replace(
        plan,
        clips=[*plan.clips[:insert_at], *pads, *plan.clips[insert_at:]],
        head_pad_sec=added,
        align_sec=landing_sec,
        beat_stats=stats,
    )


def _fmt_range(r: TimeRange) -> str:
    return f"{r.start_sec:.2f}s ~ {r.end_sec:.2f}s ({r.duration_sec:.2f}s)"


def save_ranges_json(path: Path, plan: ClipPlan, *, merge_gap: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kill_intervals = [asdict(k) for k in plan.kills]
    clip_ranges = [asdict(c) for c in plan.clips]
    payload = {
        "summary": {
            "sample_hits": plan.hit_count,
            "icon_events": plan.icon_event_count,
            "icon_events_before_merge_gap": len(plan.kills_before_merge),
            "highlight_clips": plan.clip_count,
            "merged_by_merge_gap": plan.kill_merged_count,
            "merged_by_overlap": plan.clip_merged_count,
            "fixed_duration_normalized": plan.fixed_duration_normalized,
            "tail_overlap_trimmed_segments": plan.tail_trimmed_segments,
            "tail_overlap_trimmed_sec": round(plan.tail_trimmed_sec, 3),
            "tail_overlap_dropped_missiles": plan.tail_dropped_missiles,
            "merge_gap_sec": merge_gap,
            "note": "icon_events 为 UI 图标连续时段，间隔<merge_gap 的相邻段会合并，不等于真实击倒次数",
            "knockdown_events": plan.icon_event_count,
        },
        "hit_frames": plan.hit_frames,
        "icon_event_intervals": kill_intervals,
        "highlight_clip_ranges": clip_ranges,
        "knockdown_intervals": kill_intervals,
        "kill_intervals": kill_intervals,
        "clip_ranges": clip_ranges,
    }
    if plan.missile_frames is not None:
        payload["summary"]["missile_hits"] = plan.missile_hit_count
        payload["summary"]["missile_events"] = plan.missile_event_count
        payload["missile_frames"] = plan.missile_frames
        if plan.missile_kills_before:
            payload["missile_intervals_before_merge"] = [asdict(k) for k in plan.missile_kills_before]
        if plan.missile_kills:
            payload["missile_intervals"] = [asdict(k) for k in plan.missile_kills]
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def save_clip_manifest(
    output_path: Path,
    clips: list[LabeledTimeRange],
    index: VideoPtsIndex,
    *,
    source_fps: float,
    source_video: Path,
    missile_pad_after: float | None = None,
    beat_grid: object | None = None,
    beat_pad: str | None = None,
    missile_landing_sec: float | None = None,
    head_pad_sec: float | None = None,
) -> None:
    segments: list[dict] = []
    output_offset = 0.0

    for i, clip in enumerate(clips):
        src_start = clip.start_sec
        src_end = clip.end_sec
        src_duration = clip.duration_sec
        src_start_frame = index.frame_for_pts(src_start)
        src_end_frame = index.frame_for_pts(src_end)

        out_start = output_offset
        out_end = output_offset + src_duration

        segment: dict = {
            "segment": i + 1,
            "type": clip.type,
            "source": {
                "start_sec": round(src_start, 3),
                "end_sec": round(src_end, 3),
                "duration_sec": round(src_duration, 3),
                "start_frame": src_start_frame,
                "end_frame": src_end_frame,
            },
            "output": {
                "start_sec": round(out_start, 3),
                "end_sec": round(out_end, 3),
                "duration_sec": round(src_duration, 3),
                "start_frame": int(out_start * source_fps),
                "end_frame": int(out_end * source_fps),
            },
        }
        anchor = getattr(clip, "ocr_end_sec", None)
        if anchor is not None:
            # 末次"后自动引爆"OCR 命中：第二阶段据此定位落地切镜。
            # 不能用片段末尾——节拍量化会把末尾向后推，切镜就被推出窗口。
            # 存成**输出时间轴**（与 missile_span 同一坐标系）：第二阶段在这个
            # 成片上按帧号扫描，段内偏移在变速前后一致，所以用 out_start + 段内偏移。
            segment["missile_ocr_end_sec"] = round(
                out_start + max(0.0, min(float(anchor) - src_start, src_duration)), 3
            )
        segments.append(segment)
        output_offset += src_duration

    payload = {
        "source_video": str(source_video.resolve()),
        "source_duration_sec": round(index.duration_sec, 3),
        "source_fps": source_fps,
        "output_video": str(output_path.resolve()),
        "output_duration_sec": round(output_offset, 3),
        "total_segments": len(segments),
        "segments": segments,
    }
    if missile_pad_after is not None:
        # auto-cut 第二阶段据此确定落地切镜搜索后缀（导弹片段 = 末次 OCR 命中 + 该秒数）
        payload["missile_pad_after_sec"] = round(missile_pad_after, 3)
    if missile_landing_sec is not None:
        # 落地切镜在**输出时间轴**（变速前）上的位置：第一阶段在源视频上按
        # "后自动引爆"文字消失判出来的，第二阶段直接用它当 BGM 入场点，不再重扫。
        payload["missile_landing_sec"] = round(missile_landing_sec, 3)
    if beat_grid is not None:
        # 第二阶段据此推导倍速（不再手写常量），并可在缓存配方里体现节拍参数。
        payload["beat"] = {
            "bpm": beat_grid.bpm,
            "beats": beat_grid.beats,
            "base_sec": beat_grid.base_sec,
            "quantum_sec": round(beat_grid.quantum_sec, 6),
            "speed": round(beat_grid.speed, 6),
        }
        if beat_pad is not None:
            # 补长策略（borrow / tail）：只作留痕与对照，
            # 第二阶段不读它；换成另一套策略重跑时靠它区分两版成片。
            payload["beat"]["pad"] = beat_pad
        if head_pad_sec is not None:
            # 片头相位垫片补进的源秒数：只作留痕（第二阶段靠 missile_landing_sec 定位，
            # 不据此改滤镜），但它解释了片头为什么比导弹副本本身长。
            payload["beat"]["head_pad_sec"] = round(head_pad_sec, 3)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if not segments:
        print("      警告: 无片段数据，清单为空")
