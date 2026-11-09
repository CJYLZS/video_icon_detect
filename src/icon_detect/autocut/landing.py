"""导弹落地切镜检测：找"后自动引爆"文字**消失的第一帧**。

## 为什么是这个信号

导弹飞行时画面顶部一直挂着绿色倒计时文字（`00:00:16后自动引爆`），
落地瞬间切到第三人称视角，这行文字随之消失。所以：

    文字消失的第一帧 == 落地切镜帧

这是**因果同源**的信号，不是代理特征——文字在，导弹就还在飞；文字没，就已经落地切镜了。

## 为什么不再用暗角比 + 帧差

旧实现用"四角/中心亮度比"识别瞄准镜视图，再靠连续 3 帧越过阈值判定退出，
最后用帧差峰值精化。两个致命问题：

1. **落地后还会连续切好几次镜**（实测 1203 输出里 7.5/9.7/11.6/12.3s 各一次，
   1204 有五次）。从后往前、或按"任意一次低->高跳变"去找，先撞上的一定是
   后面那几次切换，而不是落地那一下。
2. 阈值型状态机在光照变化、烟雾遮挡下会漂移，需要 PERSIST/预滚等一堆补丁。

改为**从锚点正向扫、取第一个"稳定消失"边界**后，落地后切多少次都不影响结果。

## 抗 OCR 抖动

单帧漏检真实存在（1204 实测序列 `T.T.TTTT...T.....`，有孤立漏检帧）。
因此判据是**连续 `OCR_ABSENT_CONFIRM` 帧无文字**才认定消失，取该连续段的
**第一帧**作为切点——用"单帧无文字"会在孤立漏检处提前 7 帧误判。

## 窗口

优先锚定**末次 OCR 命中**（清单里的 `missile_ocr_end_sec`），窗口 =
`[锚点 - LOOKBACK_SEC, 锚点 + pad_after]`。不能用片段末尾：节拍量化会按补长
策略改片段范围（默认借"下一段开头之前"那一截，本段起止不动；`tail` 策略把末尾
后移 1.8~3.0s；末段还会把尾段起点后移），末尾始终不是稳定参照，而末次 OCR
命中与补长方向无关。窗口跟着末尾走时，真正的切镜会被推出窗口（1202/1203/1204 实测）。
没有锚点（老清单）时退回片段末尾，仅扫末尾 `pad_after + LOOKBACK_SEC`。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..constants import MISSILE_PAD_AFTER
from ..detection.missile import detect_missile_text, warmup_missile_ocr
from ..utils.progress import create_pbar
from ..video.source import FrameSource

# 连续多少帧无文字才认定"文字已消失"：吸收 OCR 漏检（1204 实测有孤立漏检）。
# 取 8：11 月 + 12 月全部导弹片段实测，**段内**最长连续漏检是 5 帧
# （1113 在帧 647 漏 4 帧、1119 漏 4 帧、1125 漏 2 帧、1129 漏 5 帧，
# 都还没到最后一次真消失，就触发了 3 帧判据，切点提前 4~13 帧）。
# 提到 8 之后这些漏检全部吃掉，切点一律落在 last_present + 1。
# 别往下调：3 帧在真实素材上会让 BGM 早进 0.07~0.68s。
OCR_ABSENT_CONFIRM = 8

# 锚点前回看多少秒：保证窗口起点落在"文字还在"的区域，才能观察到 T->F 边界。
LOOKBACK_SEC = 1.5


@dataclass(frozen=True)
class AlignResult:
    """BGM 对齐点（输入视频时间轴）。"""

    frame_idx: int
    t_sec: float
    method: str  # "ocr-vanish" | "suffix-end"


def _resolve_window(
    *,
    start_frame: int,
    end_frame: int,
    fps: float,
    suffix_sec: float,
    anchor_sec: float | None,
) -> tuple[int, int]:
    """返回要逐帧 OCR 的 [lo, hi] 帧区间（hi 也是回退点）。"""
    lookback = int(round(LOOKBACK_SEC * fps))
    pad = int(round(suffix_sec * fps))
    if anchor_sec is not None:
        anchor_frame = int(round(anchor_sec * fps))
        # 锚点必须落在片段内，否则说明清单与视频不匹配，退回片段末尾
        if start_frame <= anchor_frame <= end_frame:
            lo = max(start_frame, anchor_frame - lookback)
            hi = min(end_frame, anchor_frame + pad)
            return lo, hi
    lo = max(start_frame, end_frame - pad - lookback)
    return lo, end_frame


def _scan(
    video_path: Path,
    *,
    lo: int,
    hi: int,
    pbar=None,
) -> tuple[int | None, bool]:
    """在 [lo, hi] 逐帧 OCR。

    返回 `(切点帧 | None, 是否见过文字)`。
    判据 = 连续 `OCR_ABSENT_CONFIRM` 帧无文字，取该连续段的**第一帧**。
    先见过文字才算数；第二个返回值让调用方区分"见过文字但一直到窗口末尾都
    还在"（真没有切镜）和"整窗都没文字"（锚点不可信，需要放宽重扫）。
    """
    last_present: int | None = None
    absent_run = 0
    with FrameSource(video_path, None) as src:
        for idx in range(lo, hi + 1):
            frame = src.load(idx)
            if frame is None:
                break
            present = detect_missile_text(frame)
            if pbar:
                pbar.update(1)
            if present:
                last_present = idx
                absent_run = 0
                continue
            absent_run += 1
            if last_present is not None and absent_run >= OCR_ABSENT_CONFIRM:
                return last_present + 1, True
    return None, last_present is not None


def detect_missile_landing(
    video_path: Path,
    *,
    start_frame: int,
    end_frame: int,
    fps: float,
    suffix_sec: float = MISSILE_PAD_AFTER,
    anchor_sec: float | None = None,
    show_progress: bool = True,
) -> AlignResult:
    """在导弹落地窗口内找"后自动引爆"文字消失的第一帧。

    `anchor_sec` 是末次 OCR 命中时刻（片段所在视频的时间轴）。落地切镜必然
    发生在这之后，窗口取 `[锚点 - LOOKBACK_SEC, 锚点 + suffix_sec]`。

    锚点不可信（整窗都没有文字）时**放宽到整个导弹片段再扫一次**——
    老清单没有锚点字段，只有这种全段扫描才能定位；新清单有锚点，窗口很短。
    仍找不到稳定的消失边界时回退到窗口末尾（BGM 于片段边界进入）。
    """
    lo, hi = _resolve_window(
        start_frame=start_frame,
        end_frame=end_frame,
        fps=fps,
        suffix_sec=suffix_sec,
        anchor_sec=anchor_sec,
    )

    def _fallback() -> AlignResult:
        return AlignResult(frame_idx=hi, t_sec=hi / fps, method="suffix-end")

    if hi <= lo:
        return _fallback()

    warmup_missile_ocr()
    pbar = create_pbar(hi - lo + 1, desc="导弹文字扫描") if show_progress else None

    cut_frame, saw_text = _scan(video_path, lo=lo, hi=hi, pbar=pbar)

    if cut_frame is None and not saw_text and lo > start_frame:
        # 锚点窗口内根本没见到文字：锚点可能偏后/不可信。放宽到整个导弹片段
        # 再扫一次（老清单没有锚点字段，只有这条路能定位）。
        # 注意：若窗口内见过文字、只是一直到末尾都还在，说明这期真的没有
        # 文字消失（极少数落地不切镜），此时不要放宽——否则会扫到片段外的画面。
        if pbar:
            pbar.close()
        pbar = (
            create_pbar(hi - start_frame + 1, desc="导弹文字全段扫描")
            if show_progress
            else None
        )
        cut_frame, _ = _scan(video_path, lo=start_frame, hi=hi, pbar=pbar)

    if pbar:
        pbar.close()

    if cut_frame is None:
        return _fallback()
    return AlignResult(frame_idx=cut_frame, t_sec=cut_frame / fps, method="ocr-vanish")
