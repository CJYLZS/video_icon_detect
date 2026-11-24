"""auto-cut 单元测试（不运行 ffmpeg / 不解码视频）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from icon_detect.autocut.cut_button import first_stable_run, parse_countdown
from icon_detect.autocut.manifest import load_manifest


class TestParseCountdown:
    def test_full_match(self):
        assert parse_countdown(["返回大厅(113秒)"]) == 113
        assert parse_countdown(["返回大厅（119秒）"]) == 119
        assert parse_countdown(["返回大厅 (99 秒)"]) == 99

    def test_noisy_ocr_line(self):
        assert parse_countdown(["道世区大10189 返回大厅(115秒)"]) == 115

    def test_no_match(self):
        assert parse_countdown(["分享战绩"]) is None
        assert parse_countdown([]) is None
        assert parse_countdown([""]) is None


class TestFirstStableRun:
    def test_0901_real_case_fadein_misread(self):
        # 实测 0901：按钮淡入帧"120秒"被 OCR 读成 1（<=113 误命中），
        # 真 113 秒在 6 秒后才出现；必须跳过单帧误读定位到真 113。
        samples = [
            (8444, 120), (8445, None), (8446, 120), (8447, 120),
            (8448, 1), (8449, 120), (8450, 120),
            (8812, 113), (8813, 113), (8814, 113),
        ]
        assert first_stable_run(samples, 113) == 8812

    def test_two_consecutive_misreads_not_enough(self):
        # 两帧连读误读也不足以确认（默认需连续 3 帧）
        samples = [(0, 1), (1, 1), (2, 120), (3, 113), (4, 113), (5, 113)]
        assert first_stable_run(samples, 113) == 3

    def test_stable_at_start(self):
        assert first_stable_run([(0, 113), (1, 113), (2, 113)], 113) == 0

    def test_no_stable_run_returns_none(self):
        # 全是单帧误读：返回 None（不截断），绝不回退到误读帧
        samples = [(0, 120), (1, 120), (2, 1), (3, 120), (4, None)]
        assert first_stable_run(samples, 113) is None

    def test_run_broken_by_none(self):
        # 稳定段中间夹一帧 None 会打断计数
        samples = [(0, 113), (1, 113), (2, None), (3, 113), (4, 113), (5, 113)]
        assert first_stable_run(samples, 113) == 3

    def test_custom_need_run(self):
        samples = [(0, 113), (1, 113)]
        assert first_stable_run(samples, 113, need_run=2) == 0
        assert first_stable_run(samples, 113, need_run=3) is None


class TestBuildFilterGraph:
    """帧/样本坐标的图构造。5346 帧 @60fps = 89.1s；44100Hz。"""

    def test_graph_structure(self):
        from icon_detect.autocut.render import build_filter_graph

        graph, maps = build_filter_graph(
            split_frame=5346,
            cut_frame=6282,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=10.391,  # 输出时间轴的 BGM 延迟
            has_audio=True,
        )
        # front_samples = round(89.1*44100) = 3929310; cut_samples = round(104.7*44100) = 4617270
        assert "[0:v]trim=start_frame=0:end_frame=5346,setpts=(PTS-STARTPTS)/(1.450000)[vf]" in graph
        assert "[0:v]trim=start_frame=5346:end_frame=6282,setpts=PTS-STARTPTS[vb]" in graph
        assert (
            "[0:a]aresample=44100:first_pts=0,atrim=start_sample=0:end_sample=3929310,"
            "asetpts=PTS-STARTPTS,atempo=1.450000[af]" in graph
        )
        assert (
            "[0:a]aresample=44100:first_pts=0,"
            "atrim=start_sample=3929310:end_sample=4617270,"
            "asetpts=PTS-STARTPTS[ab]" in graph
        )
        assert "[vf][af][vb][ab]concat=n=2:v=1:a=1[fv][fa]" in graph
        # 输出时长 = (5346/1.45 + 936)/60 = 77.0483s；fade st = 62.0483，dB 线性 60dB/15s = 4dB/s
        assert "adelay=delays=10391:all=1" in graph
        assert "amix=inputs=2:duration=first:normalize=0" in graph
        assert "alimiter=limit=0.95" in graph
        assert (
            "volume=volume='if(lt(t\\,62.048276)\\,1\\,pow(10\\,-4.000000*(t-62.048276)/20))':eval=frame"
            in graph
        )
        assert "afade=t=out:st=76.048276:d=1.000000" in graph
        # bgm 裁到输出时长
        assert "apad,atrim=start=0:end=77.048276[bgm]" in graph
        assert maps == ["-map", "[vout]", "-map", "[aout]"]

    def test_audio_honors_container_pts_not_decoded_sample_count(self):
        """回归：音频链必须先按容器 pts 重同步，不能用 asetpts=N/SR/TB。

        源 mp4 是多段 AAC stream-copy 拼接，每个拼接边界的 packet duration 被截短
        （标记 priming/padding 样本应丢弃）。asetpts=N/SR/TB 按解码帧序号重排时间轴，
        会把这些本该丢弃的样本当成有效内容留下，音频内容随拼接边界累积滞后
        （0831.mp4 实测：91 个截短包共 66126 样本 = 1.4995s，片尾音频滞后 1.36s）。
        aresample=SR:first_pts=0 会按容器 pts 补齐/丢弃样本，实测漂移归零。
        """
        from icon_detect.autocut.render import build_filter_graph

        graph, _ = build_filter_graph(
            split_frame=5346,
            cut_frame=6282,
            sample_rate=48000,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=True,
        )
        assert "asetpts=N/SR/TB" not in graph
        # 采样率必须取实际值，不能硬编码
        assert graph.count("[0:a]aresample=48000:first_pts=0,atrim=start_sample=") == 2

    def test_no_bgm_keeps_original_audio_without_second_input(self):
        """回归：--bgm none 且视频有音轨时，不能引用不存在的 [1:a]。

        has_audio 只说明"源视频有音轨"，has_bgm 才说明"有第二个 -i 输入"。
        两者混用会生成引用 [1:a] 的滤镜图却只传一个输入，ffmpeg 直接报
        "Invalid file index 1 in filtergraph description"。
        此时应保留原声（仍 map 音频），只是不混音、不淡出 BGM。
        """
        from icon_detect.autocut.render import build_filter_graph

        graph, maps = build_filter_graph(
            split_frame=600,
            cut_frame=3000,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=True,
            has_bgm=False,
        )
        assert "[1:a]" not in graph
        assert "amix" not in graph
        # 原声仍要保留并映射出去
        assert "[0:a]aresample=44100:first_pts=0,atrim=start_sample=" in graph
        assert "[vf][af][vb][ab]concat=n=2:v=1:a=1[fv][fa]" in graph
        assert maps == ["-map", "[vout]", "-map", "[aout]"]

    def test_no_bgm_command_has_single_input(self, tmp_json_dir: Path):
        """bgm=None 时命令只有一个 -i，且滤镜图不引用第二输入。"""
        from icon_detect.autocut.render import build_autocut_command

        cmd = build_autocut_command(
            video=tmp_json_dir / "in.mp4",
            bgm=None,
            output=tmp_json_dir / "o.mp4",
            split_frame=600,
            cut_frame=1200,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=True,
        )
        assert cmd.count("-i") == 1
        assert "[1:a]" not in " ".join(cmd)

    def test_align_zero_skips_adelay(self):
        from icon_detect.autocut.render import build_filter_graph

        graph, _ = build_filter_graph(
            split_frame=600,
            cut_frame=3000,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=True,
        )
        assert "adelay" not in graph
        # 输出时长 = (600/1.45 + 2400)/60 = 46.8966s
        assert "apad,atrim=start=0:end=46.896552[bgm]" in graph

    def test_no_audio(self):
        from icon_detect.autocut.render import build_filter_graph

        graph, maps = build_filter_graph(
            split_frame=600,
            cut_frame=3000,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=False,
        )
        assert "[0:a]" not in graph
        assert "[vf][vb]concat=n=2:v=1:a=0[fv]" in graph
        assert maps == ["-map", "[vout]"]

    def test_fade_clamped_when_short(self):
        from icon_detect.autocut.render import build_filter_graph

        graph, _ = build_filter_graph(
            split_frame=60,
            cut_frame=600,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=True,
        )
        # 输出时长 = (60/1.45 + 540)/60 = 9.6897s < 15s -> 淡出窗口铺满全片 (0~9.6897s)，
        # dB 率 = 60/9.6897 = 6.192171 dB/s，afade 从 8.6897s 起线性归零
        assert "pow(10\\,-6.192171*(t-0.000000)/20)" in graph
        assert "afade=t=out:st=8.689655:d=1.000000" in graph

    def test_output_duration(self):
        from icon_detect.autocut.render import output_duration_sec

        d = output_duration_sec(split_frame=5346, cut_frame=6282, fps=60.0, speed=1.45)
        assert d == pytest.approx((5346 / 1.45 + 936) / 60.0, abs=1e-6)


class TestGpuCommand:
    """GPU/CPU 编码选择。"""

    def _base_kwargs(self, tmp_video: Path, tmp_out: Path):
        return dict(
            video=tmp_video,
            bgm=None,
            output=tmp_out,
            split_frame=600,
            cut_frame=1200,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=False,
        )

    def test_gpu_uses_nvenc(self, tmp_json_dir: Path):
        from icon_detect.autocut.render import build_autocut_command

        cmd = build_autocut_command(gpu=True, **self._base_kwargs(tmp_json_dir / "in.mp4", tmp_json_dir / "o.mp4"))
        joined = " ".join(cmd)
        assert "-hwaccel cuda -i" in joined
        assert "h264_nvenc -preset p5 -cq 18" in joined
        assert "libx264" not in joined

    def test_cpu_uses_libx264(self, tmp_json_dir: Path):
        from icon_detect.autocut.render import build_autocut_command

        cmd = build_autocut_command(gpu=False, **self._base_kwargs(tmp_json_dir / "in.mp4", tmp_json_dir / "o.mp4"))
        joined = " ".join(cmd)
        assert "-hwaccel" not in joined
        assert "libx264 -preset fast -crf 18" in joined


class TestPlanRecipe:
    """AutoCutPlan 要能给出自己的配方标记，供渲染写入与缓存比对共用同一来源。"""

    def _plan(self, tmp: Path, **over):
        from icon_detect.autocut.manifest import ManifestInfo
        from icon_detect.autocut.pipeline import AutoCutPlan

        kw = dict(
            video=tmp / "v.mp4",
            output=tmp / "v_bgm.mp4",
            manifest=ManifestInfo(path=None, tail_start_sec=None, missile_span=None),
            fps=60.0,
            total_frames=12000,
            split_sec=100.0,
            split_frame=6000,
            cut_result=None,
            align_result=None,
            cut_frame=12000,
        )
        kw.update(over)
        return AutoCutPlan(**kw)

    def test_recipe_matches_layout_tag(self, tmp_json_dir: Path):
        from icon_detect.montage.layout import autocut_recipe_tag

        plan = self._plan(tmp_json_dir, speed=1.45, fade_sec=15.0, cut_value=113)
        assert plan.recipe == autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)

    def test_recipe_tracks_plan_params(self, tmp_json_dir: Path):
        base = self._plan(tmp_json_dir, speed=1.45, fade_sec=15.0, cut_value=113).recipe
        assert self._plan(tmp_json_dir, speed=1.6, fade_sec=15.0, cut_value=113).recipe != base
        assert self._plan(tmp_json_dir, speed=1.45, fade_sec=15.0, cut_value=120).recipe != base


class TestRecipeTagEmbedding:
    """渲染配方标记必须写进成片 metadata，供第二阶段缓存比对。"""

    def _kwargs(self, tmp: Path):
        return dict(
            video=tmp / "in.mp4",
            bgm=None,
            output=tmp / "o.mp4",
            split_frame=600,
            cut_frame=1200,
            sample_rate=44100,
            fps=60.0,
            speed=1.45,
            fade_sec=15.0,
            align_sec=0.0,
            has_audio=False,
        )

    def test_recipe_written_as_comment_metadata(self, tmp_json_dir: Path):
        from icon_detect.autocut.render import build_autocut_command

        cmd = build_autocut_command(recipe="autocut-v1;speed=1.45", **self._kwargs(tmp_json_dir))
        assert "-metadata" in cmd
        assert "comment=autocut-v1;speed=1.45" in cmd

    def test_no_recipe_writes_no_metadata(self, tmp_json_dir: Path):
        from icon_detect.autocut.render import build_autocut_command

        cmd = build_autocut_command(**self._kwargs(tmp_json_dir))
        assert not any(a.startswith("comment=") for a in cmd)


@pytest.fixture()
def tmp_json_dir():
    """沙盒下 pytest tmp_path 不可用，改用工作区内临时目录。"""
    d = Path(__file__).resolve().parents[1] / "output" / "test_tmp_autocut"
    d.mkdir(parents=True, exist_ok=True)
    yield d
    for f in d.glob("*"):
        f.unlink(missing_ok=True)
    d.rmdir()


class TestLoadManifest:
    def test_missing_file(self, tmp_json_dir: Path):
        info = load_manifest(tmp_json_dir / "v.mp4")
        assert info.path is None
        assert info.tail_start_sec is None
        assert info.missile_span is None

    def test_with_missile_start(self, tmp_json_dir: Path):
        data = {
            "segments": [
                {"type": "missile", "output": {"start_sec": 0.0, "end_sec": 19.0}},
                {"type": "knockdown", "output": {"start_sec": 19.0, "end_sec": 21.8}},
                {"type": "tail", "output": {"start_sec": 89.1, "end_sec": 109.1}},
            ]
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.path == p
        assert info.tail_start_sec == pytest.approx(89.1)
        assert info.missile_span == (0.0, 19.0)

    def test_without_missile_start(self, tmp_json_dir: Path):
        data = {
            "segments": [
                {"type": "knockdown", "output": {"start_sec": 0.0, "end_sec": 2.8}},
                {"type": "tail", "output": {"start_sec": 120.7, "end_sec": 140.7}},
            ]
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.tail_start_sec == pytest.approx(120.7)
        assert info.missile_span is None

    def test_missile_pad_after_read_back(self, tmp_json_dir: Path):
        """清单记录的导弹后延秒数必须回读：plan_autocut 的解析链以它优先。"""
        data = {
            "missile_pad_after_sec": 4.5,
            "segments": [
                {"type": "missile", "output": {"start_sec": 0.0, "end_sec": 19.0}},
                {"type": "tail", "output": {"start_sec": 89.1, "end_sec": 109.1}},
            ],
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.missile_pad_after_sec == pytest.approx(4.5)

    def test_missile_pad_after_missing_is_none(self, tmp_json_dir: Path):
        """老清单没有该字段 -> None（回退显式参数/常量），不能当成 0。"""
        data = {
            "segments": [
                {"type": "missile", "output": {"start_sec": 0.0, "end_sec": 19.0}},
                {"type": "tail", "output": {"start_sec": 89.1, "end_sec": 109.1}},
            ]
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.missile_pad_after_sec is None
        assert info.missile_span == (0.0, 19.0)

    @pytest.mark.parametrize("bad", [0, -2.0, "abc", None, {}])
    def test_missile_pad_after_invalid_ignored(self, tmp_json_dir: Path, bad):
        """0/负数/非数值一律不采信：会让落地搜索窗口塌成 1s 预滚。"""
        data = {
            "missile_pad_after_sec": bad,
            "segments": [{"type": "tail", "output": {"start_sec": 1.0, "end_sec": 21.0}}],
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        assert load_manifest(tmp_json_dir / "v.mp4", p).missile_pad_after_sec is None

    def test_tail_uses_last_segment(self, tmp_json_dir: Path):
        data = {
            "segments": [
                {"type": "tail", "output": {"start_sec": 1.0, "end_sec": 2.0}},
                {"type": "knockdown", "output": {"start_sec": 2.0, "end_sec": 3.0}},
                {"type": "tail", "output": {"start_sec": 50.0, "end_sec": 70.0}},
            ]
        }
        p = tmp_json_dir / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.tail_start_sec == pytest.approx(50.0)


class TestMissileSuffixResolution:
    """落地切镜搜索后缀解析链：清单记录值 > 显式参数 > constants.MISSILE_PAD_AFTER。

    清单值只影响搜索窗口，这里把检测函数替换成记录参数的桩，只验证解析结果
    （清单没回读该字段时 `--missile-pad-after` 改了值也不生效）。
    """

    def _suffix(self, monkeypatch, tmp_json_dir: Path, *, manifest_pad, param_pad, ocr_end=None):
        from icon_detect.autocut import pipeline
        from icon_detect.autocut.landing import AlignResult
        from icon_detect.autocut.manifest import ManifestInfo, MediaInfo
        from icon_detect.video.index import VideoPtsIndex

        video = tmp_json_dir / "v.mp4"
        video.write_bytes(b"stub")
        seen: dict = {}

        monkeypatch.setattr(
            pipeline, "probe_media_info",
            lambda p: MediaInfo(
                width=1920, height=1080, fps=60.0,
                duration_sec=100.0, has_audio=True, sample_rate=44100,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_manifest",
            lambda v, j=None: ManifestInfo(
                path=None, tail_start_sec=50.0, missile_span=(0.0, 20.0),
                missile_pad_after_sec=manifest_pad,
                missile_ocr_end_sec=ocr_end,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_or_build_index",
            lambda v: VideoPtsIndex(
                frame_indices=tuple(range(6000)),
                pts_sec=tuple(i / 60.0 for i in range(6000)),
                duration_sec=100.0,
            ),
        )
        monkeypatch.setattr(pipeline, "detect_countdown_cut", lambda *a, **k: None)

        def _landing(
            _video, *, start_frame, end_frame, fps, suffix_sec,
            anchor_sec=None, show_progress=True,
        ):
            seen["suffix"] = suffix_sec
            seen["anchor"] = anchor_sec
            return AlignResult(frame_idx=end_frame, t_sec=end_frame / fps, method="suffix-end")

        monkeypatch.setattr(pipeline, "detect_missile_landing", _landing)
        pipeline.plan_autocut(video, bgm=None, missile_pad_after=param_pad, show_progress=False)
        return seen["suffix"]

    def test_manifest_wins_over_param(self, monkeypatch, tmp_json_dir: Path):
        assert self._suffix(monkeypatch, tmp_json_dir, manifest_pad=8.0, param_pad=2.0) == 8.0

    def test_param_used_when_manifest_lacks_field(self, monkeypatch, tmp_json_dir: Path):
        assert self._suffix(monkeypatch, tmp_json_dir, manifest_pad=None, param_pad=2.0) == 2.0

    def test_constant_used_when_both_absent(self, monkeypatch, tmp_json_dir: Path):
        from icon_detect.constants import MISSILE_PAD_AFTER

        got = self._suffix(monkeypatch, tmp_json_dir, manifest_pad=None, param_pad=None)
        assert got == MISSILE_PAD_AFTER

    def test_ocr_anchor_is_passed_through(self, monkeypatch, tmp_json_dir: Path):
        """清单里的末次 OCR 命中要传给落地检测（窗口锚点，不是片段末尾）。"""
        from icon_detect.autocut import pipeline
        from icon_detect.autocut.landing import AlignResult
        from icon_detect.autocut.manifest import ManifestInfo, MediaInfo
        from icon_detect.video.index import VideoPtsIndex

        video = tmp_json_dir / "v.mp4"
        video.write_bytes(b"stub")
        seen: dict = {}
        monkeypatch.setattr(
            pipeline, "probe_media_info",
            lambda p: MediaInfo(
                width=1920, height=1080, fps=60.0,
                duration_sec=100.0, has_audio=True, sample_rate=44100,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_manifest",
            lambda v, j=None: ManifestInfo(
                path=None, tail_start_sec=50.0, missile_span=(0.0, 20.0),
                missile_pad_after_sec=4.0, missile_ocr_end_sec=12.5,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_or_build_index",
            lambda v: VideoPtsIndex(
                frame_indices=tuple(range(6000)),
                pts_sec=tuple(i / 60.0 for i in range(6000)),
                duration_sec=100.0,
            ),
        )
        monkeypatch.setattr(pipeline, "detect_countdown_cut", lambda *a, **k: None)

        def _landing(_video, *, start_frame, end_frame, fps, suffix_sec,
                     anchor_sec=None, show_progress=True):
            seen["anchor"] = anchor_sec
            return AlignResult(frame_idx=end_frame, t_sec=end_frame / fps, method="suffix-end")

        monkeypatch.setattr(pipeline, "detect_missile_landing", _landing)
        pipeline.plan_autocut(video, bgm=None, show_progress=False)
        assert seen["anchor"] == 12.5


class TestLandingFromManifest:
    """落地切镜位置由第一阶段算好写进清单，第二阶段直接采用、不再重扫。"""

    def _manifest_json(self, path: Path, landing):
        data = {
            "missile_landing_sec": landing,
            "segments": [
                {"type": "missile", "output": {"start_sec": 0.0, "end_sec": 19.0}},
                {"type": "tail", "output": {"start_sec": 89.1, "end_sec": 109.1}},
            ],
        }
        p = path / "v.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return p

    def test_read_back(self, tmp_json_dir: Path):
        p = self._manifest_json(tmp_json_dir, 8.25)
        info = load_manifest(tmp_json_dir / "v.mp4", p)
        assert info.missile_landing_sec == pytest.approx(8.25)

    def test_absent_is_none(self, tmp_json_dir: Path):
        p = self._manifest_json(tmp_json_dir, None)
        data = json.loads(p.read_text(encoding="utf-8"))
        data.pop("missile_landing_sec")
        p.write_text(json.dumps(data), encoding="utf-8")
        assert load_manifest(tmp_json_dir / "v.mp4", p).missile_landing_sec is None

    def test_out_of_range_ignored(self, tmp_json_dir: Path):
        """越界的落地时刻说明清单被改坏过，退回第二阶段自检。"""
        p = self._manifest_json(tmp_json_dir, 40.0)  # 片段区间是 [0, 19]
        assert load_manifest(tmp_json_dir / "v.mp4", p).missile_landing_sec is None

    def _plan(self, monkeypatch, tmp_json_dir: Path, *, landing):
        from icon_detect.autocut import pipeline
        from icon_detect.autocut.manifest import ManifestInfo, MediaInfo
        from icon_detect.video.index import VideoPtsIndex

        video = tmp_json_dir / "v.mp4"
        video.write_bytes(b"stub")
        monkeypatch.setattr(
            pipeline, "probe_media_info",
            lambda p: MediaInfo(
                width=1920, height=1080, fps=60.0,
                duration_sec=120.0, has_audio=False, sample_rate=0,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_manifest",
            lambda v, j=None: ManifestInfo(
                path=None, tail_start_sec=90.0, missile_span=(0.0, 19.0),
                missile_pad_after_sec=4.0, missile_ocr_end_sec=12.5,
                missile_landing_sec=landing,
            ),
        )
        monkeypatch.setattr(
            pipeline, "load_or_build_index",
            lambda v: VideoPtsIndex(
                frame_indices=tuple(range(7200)),
                pts_sec=tuple(i / 60.0 for i in range(7200)),
                duration_sec=120.0,
            ),
        )
        monkeypatch.setattr(pipeline, "detect_countdown_cut", lambda *a, **k: None)
        return pipeline, video

    def test_still_scans_clip_even_with_manifest_estimate(self, monkeypatch, tmp_json_dir: Path):
        """清单里的是第一阶段估计（只为定片头垫片），BGM 入场仍以成片重扫为准。"""
        pipeline, video = self._plan(monkeypatch, tmp_json_dir, landing=8.25)
        from icon_detect.autocut.landing import AlignResult

        seen: dict = {}

        def _landing(_video, *, start_frame, end_frame, fps, suffix_sec,
                     anchor_sec=None, show_progress=True):
            seen["called"] = True
            return AlignResult(frame_idx=end_frame, t_sec=9.5, method="ocr-vanish")

        monkeypatch.setattr(pipeline, "detect_missile_landing", _landing)
        plan = pipeline.plan_autocut(video, bgm=None, show_progress=False)
        assert seen.get("called") is True
        assert plan.align_result.method == "ocr-vanish"
        assert plan.align_sec_src == pytest.approx(9.5)

    def test_scans_when_manifest_lacks_value(self, monkeypatch, tmp_json_dir: Path):
        pipeline, video = self._plan(monkeypatch, tmp_json_dir, landing=None)
        from icon_detect.autocut.landing import AlignResult

        seen: dict = {}

        def _landing(_video, *, start_frame, end_frame, fps, suffix_sec,
                     anchor_sec=None, show_progress=True):
            seen["called"] = True
            return AlignResult(frame_idx=end_frame, t_sec=end_frame / fps, method="ocr-vanish")

        monkeypatch.setattr(pipeline, "detect_missile_landing", _landing)
        plan = pipeline.plan_autocut(video, bgm=None, show_progress=False)
        assert seen.get("called") is True
        assert plan.align_result.method == "ocr-vanish"


class TestProbeFrameRate:
    """探测副本的帧率必须取整数：切片是 `-r round(fps)`，扫描要和它一致。"""

    def test_rounds_source_rate(self):
        from icon_detect.montage.exporter import _probe_frame_rate

        assert _probe_frame_rate(59.8038) == 60.0
        assert _probe_frame_rate(60.0) == 60.0
        assert _probe_frame_rate(29.97) == 30.0

    def test_never_zero(self):
        from icon_detect.montage.exporter import _probe_frame_rate

        assert _probe_frame_rate(0.2) == 1.0


class TestEstimateMissileLanding:
    """第一阶段的落地估计只看播放序第一段：BGM 就是从它进场。"""

    def _plan(self, pieces):
        from types import SimpleNamespace
        from icon_detect.montage.planner import LabeledTimeRange

        clips = [LabeledTimeRange(a, b, t, ocr_end_sec=a2) for a, b, t, a2 in pieces]
        return SimpleNamespace(clips=clips, head_count=len(clips))

    def test_anchor_plus_one_frame(self):
        from icon_detect.montage.exporter import _estimate_missile_landing

        plan = self._plan([(500.0, 515.0, "missile", 511.13)])
        assert _estimate_missile_landing(plan, source_fps=60.0) == pytest.approx(
            11.13 + 1 / 60, abs=1e-9
        )

    def test_ignores_later_missiles(self):
        """片头第一段没有锚点时不能拿正文里那枚的落地当入场点。"""
        from icon_detect.montage.exporter import _estimate_missile_landing

        plan = self._plan(
            [
                (500.0, 515.0, "missile", None),
                (20.0, 35.0, "missile", 28.0),
            ]
        )
        assert _estimate_missile_landing(plan, source_fps=60.0) is None

    def test_head_not_starting_with_missile(self):
        from icon_detect.montage.exporter import _estimate_missile_landing

        plan = self._plan([(20.0, 22.8, "knockdown", None)])
        assert _estimate_missile_landing(plan, source_fps=60.0) is None
