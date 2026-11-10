"""分段并行导出：分发顺序、并行路数、命令构造、失败传播与真实拼接。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from icon_detect.montage import exporter
from icon_detect.montage.planner import LabeledTimeRange

DATA = Path(__file__).resolve().parent.parent / "data"
ASSET = DATA / "0911.mp4"


def _clips(durations: list[float], gap: float = 5.0) -> list[LabeledTimeRange]:
    out: list[LabeledTimeRange] = []
    t = 0.0
    for d in durations:
        out.append(LabeledTimeRange(start_sec=t, end_sec=t + d, type="icon"))
        t += d + gap
    return out


class TestWorkerCount:
    def test_nvenc_uses_fixed_pool_capped_by_clip_count(self):
        assert exporter._worker_count(True, 41) == exporter.EXPORT_WORKERS
        assert exporter._worker_count(True, 2) == 2
        assert exporter._worker_count(True, 1) == 1
        assert exporter._worker_count(True, 0) == 1

    def test_libx264_stays_serial(self):
        # libx264 每进程已经吃满 CPU 线程，再多开只会互相抢核
        assert exporter._worker_count(False, 41) == 1


class TestExportOrder:
    def test_longest_first_but_covers_every_clip_once(self):
        clips = _clips([2.8, 30.0, 0.5, 12.0, 2.8])
        order = exporter._export_order(clips)
        assert sorted(order) == list(range(len(clips)))
        durations = [clips[i].duration_sec for i in order]
        assert durations == sorted(durations, reverse=True)

    def test_equal_lengths_keep_clip_order(self):
        clips = _clips([5.0, 5.0, 5.0])
        assert exporter._export_order(clips) == [0, 1, 2]


class TestExtractSegmentCommand:
    def _cmd(self, monkeypatch, tmp_path, **kwargs) -> list[str]:
        seen: list[list[str]] = []

        class _Ok:
            returncode = 0
            stdout = ""
            stderr = ""

        monkeypatch.setattr(
            exporter.subprocess,
            "run",
            lambda cmd, **kw: (seen.append(cmd), _Ok())[1],
        )
        seg = LabeledTimeRange(start_sec=12.5, end_sec=15.3)
        exporter._extract_segment(
            Path("in.mp4"), tmp_path / "out.mp4", seg, source_fps=60.0, **kwargs
        )
        return seen[0]

    def test_gpu_path_uses_nvenc_p5_and_cuda_decode(self, monkeypatch, tmp_path):
        cmd = self._cmd(monkeypatch, tmp_path, use_cuda=True)
        joined = " ".join(cmd)
        assert "-hwaccel cuda" in joined
        assert "h264_nvenc -preset p5 -cq 18" in joined
        # 切片按源时间定位，时长与输出帧率都来自规划结果
        assert cmd[cmd.index("-ss") + 1] == "12.500"
        assert cmd[cmd.index("-t") + 1] == "2.800"
        assert cmd[cmd.index("-r") + 1] == "60"

    def test_cpu_path_uses_libx264(self, monkeypatch, tmp_path):
        cmd = self._cmd(monkeypatch, tmp_path, use_cuda=False)
        joined = " ".join(cmd)
        assert "libx264" in joined
        assert "-hwaccel" not in joined


class TestExportParts:
    def test_parts_come_back_in_clip_order(self, monkeypatch, tmp_path):
        clips = _clips([3.0, 1.0, 2.0])

        def fake(video, out, seg, *, source_fps, use_cuda=False):
            # 短段先睡醒，验证返回顺序不取决于完成顺序
            time.sleep(0.05 * (3.0 - seg.duration_sec))
            out.write_bytes(b"x")

        monkeypatch.setattr(exporter, "_extract_segment", fake)
        parts = exporter._export_parts(
            Path("in.mp4"),
            clips,
            tmp_path,
            source_fps=60.0,
            use_cuda=True,
            workers=3,
            segments_dir=None,
            show_progress=False,
        )
        assert [p.name for p in parts] == ["part_000.mp4", "part_001.mp4", "part_002.mp4"]

    def test_segments_actually_overlap(self, monkeypatch, tmp_path):
        """并行不是摆设：多段同时在跑。"""
        clips = _clips([1.0, 1.0, 1.0, 1.0])
        lock = threading.Lock()
        state = {"running": 0, "peak": 0}

        def fake(video, out, seg, *, source_fps, use_cuda=False):
            with lock:
                state["running"] += 1
                state["peak"] = max(state["peak"], state["running"])
            time.sleep(0.15)
            with lock:
                state["running"] -= 1
            out.write_bytes(b"x")

        monkeypatch.setattr(exporter, "_extract_segment", fake)
        exporter._export_parts(
            Path("in.mp4"),
            clips,
            tmp_path,
            source_fps=60.0,
            use_cuda=True,
            workers=4,
            segments_dir=None,
            show_progress=False,
        )
        assert state["peak"] >= 2

    def test_failure_propagates(self, monkeypatch, tmp_path):
        clips = _clips([1.0, 1.0])

        def fake(video, out, seg, *, source_fps, use_cuda=False):
            if seg.start_sec > 0:
                raise RuntimeError("ffmpeg 切片失败: boom")
            out.write_bytes(b"x")

        monkeypatch.setattr(exporter, "_extract_segment", fake)
        with pytest.raises(RuntimeError, match="boom"):
            exporter._export_parts(
                Path("in.mp4"),
                clips,
                tmp_path,
                source_fps=60.0,
                use_cuda=True,
                workers=2,
                segments_dir=None,
                show_progress=False,
            )

    def test_segments_dir_gets_one_copy_per_clip(self, monkeypatch, tmp_path):
        clips = _clips([1.0, 2.0])

        def fake(video, out, seg, *, source_fps, use_cuda=False):
            out.write_bytes(b"x")

        monkeypatch.setattr(exporter, "_extract_segment", fake)
        seg_dir = tmp_path / "segments"
        exporter._export_parts(
            Path("in.mp4"),
            clips,
            tmp_path,
            source_fps=60.0,
            use_cuda=True,
            workers=2,
            segments_dir=seg_dir,
            show_progress=False,
        )
        assert sorted(p.name for p in seg_dir.iterdir()) == [
            "segment_000.mp4",
            "segment_001.mp4",
        ]


@pytest.mark.skipif(not ASSET.is_file(), reason="缺少 data/0911.mp4")
class TestRealExport:
    def test_concat_result_has_planned_duration_and_frame_count(self, tmp_path):
        """真跑一遍：两段 1s 切片各 60 帧，拼起来视频流是 120 帧 / 2.000s。

        只看视频流：容器时长会比视频流长（每段 AAC 尾部带 priming/padding，
        拼接后容器按音频算 2.023s），这是多段 AAC 流的固有表现，不是拼接出错。
        """
        clips = [
            LabeledTimeRange(start_sec=10.0, end_sec=11.0, type="icon"),
            LabeledTimeRange(start_sec=40.0, end_sec=41.0, type="icon"),
        ]
        out = tmp_path / "clip.mp4"
        exporter.export_highlight_video(
            ASSET,
            clips,
            out,
            show_progress=False,
            use_cuda=False,
            source_fps=60.0,
        )
        assert out.is_file() and out.stat().st_size > 0
        import json
        import subprocess

        probe = subprocess.run(
            [
                str(exporter.FFMPEG.with_name("ffprobe.exe")),
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=nb_frames,duration",
                "-of", "json",
                str(out),
            ],
            capture_output=True,
            text=True,
        )
        stream = json.loads(probe.stdout)["streams"][0]
        assert int(stream["nb_frames"]) == 120
        assert float(stream["duration"]) == pytest.approx(2.0, abs=0.01)
