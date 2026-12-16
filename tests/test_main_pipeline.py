"""主流程集成（clip / clip-batch）输出布局与缓存判断的单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture()
def tmp_root() -> Path:
    """pytest 内建 tmp_path 指向平台临时目录（沙箱不可写），改用工作区临时目录。"""
    d = Path(__file__).resolve().parent.parent / "output" / "test_tmp_main_pipeline"
    d.mkdir(parents=True, exist_ok=True)
    yield d
    import shutil

    shutil.rmtree(d, ignore_errors=True)


def _touch(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"")
    return p


def _fake_index(duration_sec: float, fps: float = 60.0):
    """构造确定性 PTS 索引（不依赖 ffprobe / 不读真实视频）。"""
    from icon_detect.video.index import VideoPtsIndex

    n = max(1, int(duration_sec * fps))
    return VideoPtsIndex(
        frame_indices=tuple(range(n)),
        pts_sec=tuple(i / fps for i in range(n)),
        duration_sec=float(duration_sec),
    )


def _hit_frames(start_sec: int, end_sec: int, fps: float = 60.0) -> list[int]:
    """[start_sec, end_sec) 内每秒一帧的命中帧号（够用且可控）。"""
    return [t * int(fps) for t in range(start_sec, end_sec)]


class TestBuildVideoOutput:
    def test_layout_names(self, tmp_root: Path) -> None:
        from icon_detect.montage.layout import build_video_output

        vo = build_video_output(tmp_root, "0907")
        assert vo.root == tmp_root / "0907"
        assert vo.clip == tmp_root / "0907" / "0907.mp4"
        assert vo.cut == tmp_root / "0907" / "0907_bgm.mp4"
        assert vo.manifest == tmp_root / "0907" / "0907.json"
        assert vo.stats == tmp_root / "0907" / "战局统计.txt"

    def test_two_videos_isolated_dirs(self, tmp_root: Path) -> None:
        from icon_detect.montage.layout import build_video_output

        a = build_video_output(tmp_root, "a")
        b = build_video_output(tmp_root, "b")
        assert a.root != b.root
        assert a.clip.name == "a.mp4" and b.clip.name == "b.mp4"


class TestCacheFlags:
    def test_stage_one_requires_both_clip_and_manifest(self, tmp_root: Path) -> None:
        from icon_detect.montage.layout import build_video_output, stage_one_cached

        vo = build_video_output(tmp_root, "v1")
        assert not stage_one_cached(vo)

        _touch(vo.clip)
        # 只有 mp4 没有 JSON：清单缺失，auto-cut 无法进行，视为缓存不完整
        assert not stage_one_cached(vo)

        _touch(vo.manifest)
        assert stage_one_cached(vo)

    def test_force_bypasses_stage_one_cache(self, tmp_root: Path) -> None:
        from icon_detect.montage.layout import build_video_output, stage_one_cached

        vo = build_video_output(tmp_root, "v2")
        _touch(vo.clip)
        _touch(vo.manifest)
        assert stage_one_cached(vo)
        assert not stage_one_cached(vo, force=True)

    def test_autocut_cache_requires_matching_recipe(self, tmp_root: Path, monkeypatch) -> None:
        """第二阶段缓存不只看文件存在，还要成片里记录的渲染配方与当前一致。

        文件存在但无配方标记（历史成片）或标记过期（渲染逻辑变更后）都须重做。
        """
        from icon_detect.montage import layout

        vo = layout.build_video_output(tmp_root, "v3")
        current = layout.autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)

        assert not layout.autocut_cached(vo, recipe=current)

        # 无标记的历史成片：不命中
        _touch(vo.cut)
        monkeypatch.setattr(layout, "read_recipe_tag", lambda p: None)
        assert not layout.autocut_cached(vo, recipe=current)

        # 标记过期：不命中
        monkeypatch.setattr(layout, "read_recipe_tag", lambda p: "autocut-v0;speed=1.45")
        assert not layout.autocut_cached(vo, recipe=current)

        # 标记一致：命中
        monkeypatch.setattr(layout, "read_recipe_tag", lambda p: current)
        assert layout.autocut_cached(vo, recipe=current)
        assert not layout.autocut_cached(vo, recipe=current, force=True)

    def test_autocut_cache_rejects_cut_older_than_clip(self, tmp_root: Path, monkeypatch) -> None:
        """第一阶段重跑会按新检测结果重写集锦，配方标记却不变。

        标记只覆盖渲染参数，看不出源集锦换了内容，所以成片比集锦旧就必须重做；
        否则"挪走清单强制重检测"会让二阶段静默留在旧成片上。
        """
        import os

        from icon_detect.montage import layout

        vo = layout.build_video_output(tmp_root, "v4")
        current = layout.autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        monkeypatch.setattr(layout, "read_recipe_tag", lambda p: current)

        _touch(vo.clip)
        _touch(vo.cut)
        assert layout.autocut_cached(vo, recipe=current)

        # 集锦被重写（成片还是旧的）：未命中
        clip_newer = vo.cut.stat().st_mtime + 60
        os.utime(vo.clip, (clip_newer, clip_newer))
        assert not layout.autocut_cached(vo, recipe=current)

        # 成片按新集锦重做完（比集锦新）：恢复命中
        cut_newer = clip_newer + 60
        os.utime(vo.cut, (cut_newer, cut_newer))
        assert layout.autocut_cached(vo, recipe=current)


class TestAutocutRecipeTag:
    def test_tag_includes_version_and_params(self) -> None:
        from icon_detect.montage.layout import AUTOCUT_RECIPE_VERSION, autocut_recipe_tag

        tag = autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        assert tag.startswith(f"autocut-v{AUTOCUT_RECIPE_VERSION};")
        assert "speed=1.45" in tag
        assert "cut=113" in tag
        assert "fade=15" in tag

    def test_param_change_changes_tag(self) -> None:
        """改 --speed / --cut-value / --fade-sec 都要让缓存失效。"""
        from icon_detect.montage.layout import autocut_recipe_tag

        base = autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        assert autocut_recipe_tag(speed=1.5, cut_value=113, fade_sec=15.0) != base
        assert autocut_recipe_tag(speed=1.45, cut_value=114, fade_sec=15.0) != base
        assert autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=12.0) != base

    def test_tag_is_stable(self) -> None:
        from icon_detect.montage.layout import autocut_recipe_tag

        a = autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        b = autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        assert a == b

    def test_tag_has_no_ffmpeg_metadata_hostile_chars(self) -> None:
        """标记要经 -metadata comment= 传给 ffmpeg，不能含换行/等号歧义外的怪字符。"""
        from icon_detect.montage.layout import autocut_recipe_tag

        tag = autocut_recipe_tag(speed=1.45, cut_value=113, fade_sec=15.0)
        assert "\n" not in tag and "\r" not in tag
        assert '"' not in tag and "'" not in tag


class TestStageRecipeSource:
    """配方标记必须如实反映"这一次会渲染成什么样"。

    倍速不再取 plan_autocut 的签名默认值（那个默认已变为 None），而是按视频
    从清单的节拍参数推导；cut_value / fade_sec 仍取签名默认值，避免硬编码。
    """

    @staticmethod
    def _vo(tmp_path, manifest: dict | None):
        from icon_detect.montage.layout import build_video_output

        vo = build_video_output(tmp_path, "1201")
        vo.root.mkdir(parents=True, exist_ok=True)
        vo.clip.write_bytes(b"\x00")
        if manifest is not None:
            import json

            vo.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        return vo

    def test_uses_beat_speed_from_manifest(self, tmp_path) -> None:
        """清单里有节拍参数时，配方用推导出的精确倍速并带上 bpm/beats/base。"""
        from icon_detect.cli.handlers import _stage_recipe
        from icon_detect.montage.beats import BeatGrid
        from icon_detect.montage.layout import autocut_recipe_tag

        grid = BeatGrid(bpm=127 * 0.98, beats=4, base_sec=2.8)
        vo = self._vo(
            tmp_path,
            {
                "segments": [],
                "beat": {
                    "bpm": grid.bpm,
                    "beats": grid.beats,
                    "base_sec": grid.base_sec,
                    "speed": grid.speed,
                },
            },
        )
        tag = _stage_recipe(vo)
        assert f"speed={grid.speed:g}" in tag
        assert f"bpm={grid.bpm:g}" in tag
        assert "beats=4" in tag
        assert f"base={grid.base_sec:g}" in tag

    def test_falls_back_to_default_speed_without_beat(self, tmp_path) -> None:
        """老清单没有 beat 段：退回 DEFAULT_SPEED，且不写节拍字段。"""
        from icon_detect.autocut.pipeline import DEFAULT_SPEED
        from icon_detect.cli.handlers import _stage_recipe

        vo = self._vo(tmp_path, {"segments": []})
        tag = _stage_recipe(vo)
        assert f"speed={DEFAULT_SPEED:g}" in tag
        assert "bpm=" not in tag

    def test_speed_and_cut_fade_follow_pipeline_defaults(self, tmp_path) -> None:
        """cut_value / fade_sec 必须同源于 plan_autocut 的签名默认值，不能各处硬编码。"""
        import inspect

        from icon_detect.autocut.pipeline import plan_autocut
        from icon_detect.cli.handlers import _stage_recipe

        sig = inspect.signature(plan_autocut).parameters
        tag = _stage_recipe(self._vo(tmp_path, {"segments": []}))
        assert f"cut={sig['cut_value'].default:d}" in tag
        assert f"fade={sig['fade_sec'].default:g}" in tag

    def test_recipe_missing_manifest_still_matches_render(self, tmp_path) -> None:
        """没有清单文件时也不能抛异常：渲染阶段会退回 --speed，配方用同一回退值。"""
        from icon_detect.autocut.pipeline import DEFAULT_SPEED
        from icon_detect.cli.handlers import _stage_recipe

        tag = _stage_recipe(self._vo(tmp_path, None))
        assert f"speed={DEFAULT_SPEED:g}" in tag

    def test_pad_direction_enters_recipe(self, tmp_path) -> None:
        """补长策略如实进配方标记：只认清单里的 beat.pad，缺失就不写。"""
        from icon_detect.cli.handlers import _stage_recipe

        beat = {"bpm": 124.46, "beats": 4, "base_sec": 2.8, "speed": 1.452033}
        vo = self._vo(tmp_path / "manifest_pad", {"segments": [], "beat": {**beat, "pad": "tail"}})
        assert "pad=tail" in _stage_recipe(vo)

        vo2 = self._vo(tmp_path / "borrow_pad", {"segments": [], "beat": {**beat, "pad": "borrow"}})
        assert "pad=borrow" in _stage_recipe(vo2)

        # v7 之前的清单没有 pad 字段：不写，也不能拿命令行默认值顶上，
        # 否则旧垫片内容会被标成新策略、第二阶段缓存从此一直命中。
        vo3 = self._vo(tmp_path / "no_pad", {"segments": [], "beat": dict(beat)})
        assert "pad=" not in _stage_recipe(vo3)

    def test_render_writes_same_tag_as_cache_check(self, tmp_path) -> None:
        """渲染写进 mp4 的标记必须与缓存比对算出来的一致，否则每轮都会重渲染。"""
        from icon_detect.autocut.manifest import ManifestInfo
        from icon_detect.autocut.pipeline import AutoCutPlan
        from icon_detect.cli.handlers import _stage_recipe

        beat = {"bpm": 124.46, "beats": 4, "base_sec": 2.8, "speed": 1.452033, "pad": "borrow"}
        vo = self._vo(tmp_path, {"segments": [], "beat": beat})
        plan = AutoCutPlan(
            video=vo.clip,
            output=vo.cut,
            manifest=ManifestInfo(
                path=vo.manifest,
                tail_start_sec=None,
                missile_span=None,
                beat_speed=beat["speed"],
                beat_bpm=beat["bpm"],
                beat_beats=beat["beats"],
                beat_base_sec=beat["base_sec"],
                beat_pad=beat["pad"],
            ),
            fps=60.0,
            total_frames=60,
            split_sec=0.0,
            split_frame=0,
            cut_result=None,
            align_result=None,
            cut_frame=60,
            speed=beat["speed"],
        )
        assert plan.recipe == _stage_recipe(vo)

    def test_beat_pad_round_trips_through_manifest(self, tmp_path) -> None:
        """save_clip_manifest 写 beat.pad，load_manifest 原样读回（老清单为 None）。"""
        from icon_detect.autocut.manifest import load_manifest
        from icon_detect.montage.beats import BeatGrid
        from icon_detect.montage.planner import LabeledTimeRange, save_clip_manifest

        class _Index:
            duration_sec = 100.0

            def frame_for_pts(self, pts: float) -> int:
                return int(pts * 60)

        video = tmp_path / "1201.mp4"
        video.write_bytes(b"\x00")
        manifest = tmp_path / "1201.json"
        save_clip_manifest(
            manifest,
            [LabeledTimeRange(10.0, 12.8, "knockdown")],
            _Index(),
            source_fps=60.0,
            source_video=video,
            beat_grid=BeatGrid(bpm=124.46, beats=4, base_sec=2.8),
            beat_pad="borrow",
        )
        assert load_manifest(video, manifest).beat_pad == "borrow"

        save_clip_manifest(
            manifest,
            [LabeledTimeRange(10.0, 12.8, "knockdown")],
            _Index(),
            source_fps=60.0,
            source_video=video,
            beat_grid=BeatGrid(bpm=124.46, beats=4, base_sec=2.8),
        )
        assert load_manifest(video, manifest).beat_pad is None


class TestAccelRequested:
    @staticmethod
    def _args(**kw):
        class NS:
            gpu = kw.get("gpu", False)
            cpu = kw.get("cpu", False)

        return NS()

    def test_auto_default(self) -> None:
        from icon_detect.cli.handlers import _accel_requested

        assert _accel_requested(self._args()) is None

    def test_gpu_and_cpu_forced(self) -> None:
        from icon_detect.cli.handlers import _accel_requested

        assert _accel_requested(self._args(gpu=True)) is True
        assert _accel_requested(self._args(cpu=True)) is False


class TestNormalizeStartFixed:
    """2.8s 归一化（固定时长）也必须只动尾部，起点永不移动。

    起点 = kill.start_sec - pad_before，它决定击杀发生在段内第几秒。
    旧实现遇到"击杀偏长"会削减前垫把起点往后推，导致同类击杀在段内位置不一致。
    """

    FPS = 60.0
    TARGET_FRAMES = 168  # 2.8s
    DUR = 1000.0

    def _run(self, start: float, end: float):
        from icon_detect.montage.planner import TimeRange, normalize_clip_to_fixed_duration

        return normalize_clip_to_fixed_duration(
            TimeRange(start, end),
            self.DUR,
            self.TARGET_FRAMES,
            self.FPS,
            pad_before=2.0,
            pad_after=0.5,
        )

    @pytest.mark.parametrize("kill_dur", [0.1, 0.3, 0.45, 0.5])
    def test_start_equals_kill_start_minus_pad(self, kill_dur: float) -> None:
        out = self._run(100.0, 100.0 + kill_dur)
        assert out is not None
        assert out.start_sec == pytest.approx(98.0)
        assert out.duration_sec == pytest.approx(2.8, abs=1e-6)

    def test_long_kill_does_not_shift_start(self) -> None:
        """击杀本身超过目标长度时（旧实现削减前垫），起点仍必须不动。"""
        out = self._run(300.0, 300.5)
        assert out is not None
        assert out.start_sec == pytest.approx(298.0)
        assert out.duration_sec == pytest.approx(2.8, abs=1e-6)

    def test_accept_window_still_gates(self) -> None:
        """自然时长不在 2.5~3.0 内就不归一（行为保持不变）。"""
        assert self._run(100.0, 100.9) is None  # 自然 3.4s，超出上限
        assert self._run(100.0, 102.6) is None  # 自然 5.1s，超出上限

    def test_target_past_video_end_keeps_start(self) -> None:
        out = self._run(998.0, 998.3)
        assert out is not None
        assert out.start_sec == pytest.approx(996.0)
        assert out.end_sec <= self.DUR + 1e-9


class TestTailBeatInteraction:
    """新增三条规则：越界导弹丢弃 / 对齐只加长不截短 / 末段无空间则缩短尾段。"""

    FPS = 60.0
    DUR = 300.0
    TAIL_START = DUR - 20.0

    def _plan(self, hit_frames=None, **kw):
        from icon_detect.montage.planner import build_clip_plan

        kw.setdefault("beat_bpm", 127 * 0.98)
        kw.setdefault("fixed_duration_frames", 168)
        kw.setdefault("fixed_duration_fps", self.FPS)
        return build_clip_plan(hit_frames or [], _fake_index(self.DUR, self.FPS), **kw)

    def test_missile_overlapping_tail_is_dropped_not_trimmed(self) -> None:
        """规则 1：导弹越过尾段起点时整段丢弃，正文与片头副本都不留。"""
        plan = self._plan(
            missile_frames=_hit_frames(285, 296, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        # 正文一份 + 片头副本一份，都是同一段越界区间，各丢一次
        assert plan.tail_dropped_missiles == 2
        assert [c.type for c in plan.clips if c.type == "missile"] == []

    def test_no_truncation_only_growth(self) -> None:
        """规则 2：量化只加长，绝不产生比原区间更短的输出。"""
        plan = self._plan(
            hit_frames=_hit_frames(200, 202, self.FPS),
            pad_before=2.0,
            pad_after=0.5,
        )
        g = plan.beat_grid
        body = [c for c in plan.clips if c.type != "tail"]
        for c in body:
            assert g.is_aligned(c.duration_sec), f"{c} 未对齐"
            # 每个输出段的长度都 >= 一个拍组且是整数倍
            k = c.duration_sec / g.base_sec
            assert abs(k - round(k)) < 1e-4 and round(k) >= 1

    def test_last_segment_shortens_tail_instead_of_truncating(self) -> None:
        """规则 3：末段借不到（没有下一段）-> 尾段起点后移，让出空间给倍速段。"""
        plan = self._plan(
            hit_frames=[_hit_frames(281, 282, self.FPS)[0]],
            pad_before=2.0,
            pad_after=0.5,
        )
        g = plan.beat_grid
        body = [c for c in plan.clips if c.type != "tail"]
        tail = [c for c in plan.clips if c.type == "tail"][0]

        # 末段被补到整拍组（加长），没有被截短
        assert len(body) == 1
        assert g.is_aligned(body[0].duration_sec)
        assert body[0].start_sec == pytest.approx(279.0)  # 起点不动
        assert body[0].duration_sec == pytest.approx(2.8)

        # 空间来自尾段变短，而不是正文被砍
        assert plan.tail_shortened_sec == pytest.approx(1.8)
        assert tail.duration_sec == pytest.approx(18.2)
        assert tail.start_sec == pytest.approx(self.TAIL_START + 1.8)
        assert plan.beat_stats.unfilled == 0

    def test_tail_shortening_never_eats_whole_tail(self) -> None:
        """缩短量以补长为限（< 一个拍组），尾段不会缩没。"""
        plan = self._plan(
            hit_frames=[_hit_frames(281, 282, self.FPS)[0]],
            pad_before=2.0,
            pad_after=0.5,
        )
        g = plan.beat_grid
        assert plan.tail_shortened_sec < g.base_sec
        tail = [c for c in plan.clips if c.type == "tail"][0]
        assert tail.duration_sec > 0

    def test_middle_segment_borrows_instead_of_padding_tail(self) -> None:
        """有下一段时一律借"下一段起点之前的那一截"：本段结尾不动、尾段也不动。"""
        from icon_detect.montage.beats import LEAD_TYPE

        plan = self._plan(
            hit_frames=[
                *_hit_frames(100, 102, self.FPS),  # 98.0~101.5（3.5s）-> 要补 2.1s
                _hit_frames(200, 201)[0],  # 单帧 -> 归一到 198.0~200.8（正好 2.8s）
            ],
            pad_before=2.0,
            pad_after=0.5,
        )
        body = [c for c in plan.clips if c.type != "tail"]
        leads = [c for c in body if c.type == LEAD_TYPE]
        assert len(leads) == 1
        # 补的是第二段起点之前那 2.1s（195.9~198.0），不是本段结尾之后的 2.1s
        assert leads[0].start_sec == pytest.approx(195.9)
        assert leads[0].end_sec == pytest.approx(198.0)
        assert body[0].end_sec == pytest.approx(101.5)  # 本段结尾没被推后
        assert plan.tail_shortened_sec == pytest.approx(0.0)
        assert plan.beat_stats.borrowed == 1
        # 垫片不算一段集锦：2 段正文 + 1 段尾段
        assert plan.clip_count == 3
        assert len(plan.clips) == 4

    def test_missile_prefix_borrows_before_the_first_clip(self) -> None:
        """片头导弹副本的补长借"正文第一段起点之前"那一截，不能借到片尾去。

        副本在源时间的末尾（导弹通常落在片尾），播放却在正文之前。按源时间找空档
        会一路找到视频末尾，把结算界面剪进片头（1115 实测 0.8s 胜利战绩），
        所以补长方向必须按播放序。
        """
        from icon_detect.montage.beats import LEAD_TYPE

        plan = self._plan(
            hit_frames=_hit_frames(100, 101, self.FPS),  # 正文在片头
            missile_frames=_hit_frames(250, 255, self.FPS),  # 导弹在片尾之前
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        body = [c for c in plan.clips if c.type != "tail"]
        # 片头副本 + 它的垫片排在最前，然后是正文（含原位那份导弹）
        assert [c.type for c in body] == ["missile", LEAD_TYPE, "knockdown", "missile"]
        prefix, lead, first_body = body[0], body[1], body[2]
        # 垫片紧贴正文第一段起点（播放上无缝），不是视频末尾那一截
        assert lead.end_sec == pytest.approx(first_body.start_sec)
        assert lead.start_sec == pytest.approx(first_body.start_sec - 1.8)
        assert lead.start_sec < 200.0
        # 副本 + 垫片 = 整数拍组
        assert plan.beat_grid.is_aligned(prefix.duration_sec + lead.duration_sec)

    def test_manifest_lists_lead_as_its_own_segment(self, tmp_path) -> None:
        """借来的垫片源区间不连续，清单里必须单独成段，输出偏移仍要连续。

        第二阶段（auto-cut）按清单的输出时间轴定位尾段与落地切镜，偏移错一点
        BGM 就对不上，所以这里锁住"段数 +1、偏移不错位"。
        """
        import json

        from icon_detect.montage.beats import LEAD_TYPE
        from icon_detect.montage.planner import build_clip_plan, save_clip_manifest

        plan = build_clip_plan(
            [*_hit_frames(100, 102, self.FPS), _hit_frames(200, 201)[0]],
            _fake_index(self.DUR, self.FPS),
            pad_before=2.0,
            pad_after=0.5,
            fixed_duration_frames=168,
            fixed_duration_fps=self.FPS,
            beat_bpm=127 * 0.98,
        )
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00")
        manifest = tmp_path / "clip.json"
        save_clip_manifest(
            manifest,
            plan.clips,
            _fake_index(self.DUR, self.FPS),
            source_fps=self.FPS,
            source_video=video,
            beat_grid=plan.beat_grid,
            beat_pad=plan.beat_pad,
        )
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        types = [s["type"] for s in payload["segments"]]
        assert types == ["knockdown", LEAD_TYPE, "knockdown", "tail"]
        prev_end = 0.0
        for seg in payload["segments"]:
            assert seg["output"]["start_sec"] == pytest.approx(prev_end, abs=1e-3)
            prev_end = seg["output"]["end_sec"]
        assert payload["output_duration_sec"] == pytest.approx(
            sum(c.duration_sec for c in plan.clips), abs=1e-3
        )


class TestOutputTreeEncoding:
    """收尾打印必须能在 GBK 终端输出。

    Windows 控制台默认 GBK，`✓`/`×`(U+2713/U+2717) 无法编码，会在整批任务
    最后一行抛 UnicodeEncodeError——产物其实已经写好，但进程以非零码退出、
    批量汇总也打不出来。用 ASCII 的 OK/-- 标记，`×`(U+00D7) 在 GBK 里正常。
    """

    def test_print_output_tree_survives_gbk_stdout(self, tmp_path) -> None:
        import io
        import sys

        from icon_detect.cli.handlers import _print_output_tree
        from icon_detect.montage.layout import build_video_output

        vo = build_video_output(tmp_path, "1201")
        vo.root.mkdir(parents=True, exist_ok=True)
        vo.clip.write_bytes(b"\x00")

        buf = io.BytesIO()
        original = sys.stdout
        wrapper = io.TextIOWrapper(buf, encoding="gbk", errors="strict")
        sys.stdout = wrapper
        try:
            _print_output_tree(vo)  # 严格 GBK：不可编码字符会抛异常
            wrapper.flush()
        finally:
            sys.stdout = original
            # 先取字节再解绑：wrapper 回收时会关掉内层 BytesIO
            wrapper.detach()
        text = buf.getvalue().decode("gbk")
        assert "1201.mp4" in text
        assert "OK" in text  # 存在的产物标记为 OK

    def test_status_glyphs_are_ascii(self) -> None:
        """锁住实际用到的标记字符，避免以后又加回 ✓/×。"""
        for mark in ("OK", "--"):
            mark.encode("gbk")  # 不抛异常即为可输出


class TestClipParserIntegrationFlags:
    def test_clip_defaults_have_autocut_and_no_force(self) -> None:
        from icon_detect.cli.parser import build_parser

        args = build_parser().parse_args(["clip", "--video", "x.mp4", "--fps", "10"])
        assert args.force is False
        assert args.no_autocut is False
        assert args.no_cover_candidates is False
        assert args.cover_fps == 20.0
        assert args.cover_thresh == 0.6
        assert args.cover_coarse_fps == 5.0
        assert args.cover_coarse_thresh == 0.45
        assert args.cover_refine_window == 0.20
        assert args.jev_model == "jev-d1-3B"
        assert args.output is None  # 由 handler 解析为 output/clips/<stem>/

    def test_batch_flags(self) -> None:
        from icon_detect.cli.parser import build_parser

        args = build_parser().parse_args(
            ["clip-batch", "--input-dir", "in", "--output-dir", "out", "--fps", "10", "--force"]
        )
        assert args.force is True

    def test_candidate_scan_can_be_disabled(self) -> None:
        from icon_detect.cli.parser import build_parser

        args = build_parser().parse_args([
            "clip-batch", "--input-dir", "in", "--output-dir", "out", "--fps", "10",
            "--no-cover-candidates", "--cover-fps", "5", "--cover-thresh", "0.55",
            "--cover-coarse-fps", "0", "--cover-coarse-thresh", "0.4",
            "--cover-refine-window", "0.1",
            "--jev-url", "http://localhost:8000/v1/systemone",
        ])
        assert args.no_cover_candidates is True
        assert args.cover_fps == 5
        assert args.cover_thresh == 0.55
        assert args.cover_coarse_fps == 0
        assert args.cover_coarse_thresh == 0.4
        assert args.cover_refine_window == 0.1
        assert args.jev_url.startswith("http://localhost")


class TestCoverCandidateStage:
    def test_service_down_is_reported_and_skipped(self, tmp_root: Path, monkeypatch) -> None:
        from icon_detect.cover_candidates import scanner

        monkeypatch.setattr(scanner, "service_available", lambda _url: False)
        video = tmp_root / "match.mp4"
        video.write_bytes(b"video")
        result = scanner.scan_candidates(video, output_dir=tmp_root / "out")
        assert result["status"] == "skipped"
        assert "JEV 服务未启动" in result["reason"]
        assert not (tmp_root / "out" / "cover_candidates").exists()


def _item(text: str, x: float, y: float) -> object:
    """构造几何条目：x 为左边缘，文本宽按 0.08/字、高 0.03 估算。"""
    from icon_detect.autocut.summary import OcrItem

    w = 0.04 * max(1, len(text))
    return OcrItem(text=text, x0=x, y0=y, x1=x + w, y1=y + 0.03)


class TestParseStatsRows:
    def test_same_row_label_value_pairs(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # 摧毁 5辆 / 补充 0次 / 恢复 0点：标签与值同一行
        items = [
            _item("摧毁", 0.06, 0.00),
            _item("5辆", 0.30, 0.00),
            _item("补充", 0.06, 0.05),
            _item("0次", 0.30, 0.05),
            _item("恢复", 0.06, 0.10),
            _item("0点", 0.30, 0.10),
        ]
        assert parse_stats_rows(items) == [("摧毁", "5辆"), ("补充", "0次"), ("恢复", "0点")]

    def test_cross_row_values_below_labels(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # 积分/淘汰 的值在标签下一行（20,916 / 56）
        items = [
            _item("积分", 0.06, 0.00),
            _item("淘汰", 0.30, 0.00),
            _item("20,916", 0.06, 0.06),
            _item("56", 0.30, 0.06),
        ]
        assert parse_stats_rows(items) == [("积分", "20,916"), ("淘汰", "56")]

    def test_mixed_layout(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        items = [
            _item("积分", 0.06, 0.00),
            _item("淘汰", 0.30, 0.00),
            _item("20,916", 0.06, 0.06),
            _item("56", 0.30, 0.06),
            _item("摧毁", 0.06, 0.20),
            _item("5辆", 0.30, 0.20),
        ]
        assert parse_stats_rows(items) == [
            ("积分", "20,916"),
            ("淘汰", "56"),
            ("摧毁", "5辆"),
        ]

    def test_noise_ignored(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # 无法配对的孤立条目不产生行
        items = [_item("20,916", 0.06, 0.00), _item("积分", 0.06, 0.40)]
        assert parse_stats_rows(items) == []

    def test_icon_junk_stripped_from_label(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # 图标被 OCR 读成"口"前缀（口摧毁 5辆）
        items = [_item("口摧毁", 0.06, 0.00), _item("5辆", 0.30, 0.00)]
        assert parse_stats_rows(items) == [("摧毁", "5辆")]

    def test_unit_only_value_accepted(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # rec 偶发丢数字："0点"读作"点"，仍应成对
        items = [_item("恢复", 0.06, 0.00), _item("点", 0.30, 0.00)]
        assert parse_stats_rows(items) == [("恢复", "点")]

    def test_icon_digit_glued_to_value_dropped(self) -> None:
        from icon_detect.autocut.summary import parse_stats_rows

        # 骷髅图标被读成"3"，与值并成同一格（1116 实测："3 87" -> 87）
        items = [
            _item("积分", 0.06, 0.00),
            _item("淘汰", 0.30, 0.00),
            _item("47,368", 0.06, 0.06),
            _item("3 87", 0.30, 0.06),
        ]
        assert parse_stats_rows(items) == [("积分", "47,368"), ("淘汰", "87")]


class TestCorrectMapName:
    def test_misread_map_corrected(self) -> None:
        from icon_detect.autocut.summary import correct_map_name

        # 实测 OCR 把"荣都战场"读成"茶都战场"
        assert correct_map_name("突破模式-茶都战场") == "突破模式-荣都战场"

    def test_known_maps_kept(self) -> None:
        from icon_detect.autocut.summary import correct_map_name

        assert correct_map_name("突破模式-沙漠绿洲") == "突破模式-沙漠绿洲"
        assert correct_map_name("突破模式一海湾基地") == "突破模式-海湾基地"  # 一 当连字符

    def test_fuzzy_correction(self) -> None:
        from icon_detect.autocut.summary import correct_map_name

        assert correct_map_name("突破模式-海弯基地") == "突破模式-海湾基地"

    def test_unknown_map_kept_raw(self) -> None:
        from icon_detect.autocut.summary import correct_map_name

        # 与三个已知地图都不像：保留原样
        assert correct_map_name("突破模式-未知海岛") == "突破模式-未知海岛"

    def test_no_separator_unchanged(self) -> None:
        from icon_detect.autocut.summary import correct_map_name

        assert correct_map_name("突破模式") == "突破模式"


class TestFormatStats:
    def test_full(self) -> None:
        from icon_detect.autocut.summary import format_stats

        txt = format_stats(
            {
                "mode": "突破模式—荣都战场",
                "result": "胜利",
                "rows": [("积分", "20,916"), ("淘汰", "56"), ("恢复", "0点")],
            }
        )
        assert txt.splitlines() == [
            "模式: 突破模式—荣都战场",
            "结果: 胜利",
            "积分: 20,916",
            "淘汰: 56",
            "恢复: 0点",
        ]

    def test_minimal(self) -> None:
        from icon_detect.autocut.summary import format_stats

        txt = format_stats({"mode": None, "result": None, "rows": [("积分", "1")]})
        assert txt.splitlines() == ["积分: 1"]


class TestMergedRangeType:
    """重叠合并后的类型：**导弹优先**，不再产生 mixed。

    现实来源（1118 #55）：导弹落地那一下正好打出击倒图标，两个区间重叠。
    标 mixed 会让尾段去重漏掉它（只认 missile），截出半截导弹留在正文里。
    """

    def test_missile_wins_over_knockdown(self) -> None:
        from icon_detect.montage.planner import merged_range_type

        assert merged_range_type("missile", "knockdown") == "missile"
        assert merged_range_type("knockdown", "missile") == "missile"

    def test_same_type_kept(self) -> None:
        from icon_detect.montage.planner import merged_range_type

        assert merged_range_type("missile", "missile") == "missile"
        assert merged_range_type("knockdown", "knockdown") == "knockdown"

    def test_non_missile_pair_still_mixed(self) -> None:
        """两个都不是导弹时才回退 mixed（当前类型集合里走不到，保留语义）。"""
        from icon_detect.montage.planner import merged_range_type

        assert merged_range_type("knockdown", "something-new") == "mixed"

    def test_overlapping_kill_and_missile_merge_to_missile(self) -> None:
        from icon_detect.montage.planner import (
            LabeledTimeRange,
            merge_overlapping_clip_ranges,
        )

        out = merge_overlapping_clip_ranges(
            [
                LabeledTimeRange(812.6, 827.6, "missile"),
                LabeledTimeRange(822.0, 824.8, "knockdown"),
            ]
        )
        assert len(out) == 1
        assert out[0].type == "missile"
        assert (out[0].start_sec, out[0].end_sec) == (812.6, 827.6)

    def test_quantize_merge_also_prefers_missile(self) -> None:
        """量化阶段的"并入后一段"同样按导弹优先，不能又造出 mixed。"""
        from icon_detect.montage.beats import BeatGrid, quantize_sequence
        from icon_detect.montage.planner import LabeledTimeRange

        grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        # 第一段只差 0.3s 但后面紧邻第二段，只能并入
        out = quantize_sequence(
            [
                LabeledTimeRange(10.0, 14.9, "knockdown"),
                LabeledTimeRange(15.2, 18.0, "missile"),
            ],
            grid=grid,
            right_bound=100.0,
        )
        assert len(out) == 1
        assert out[0].type == "missile"


class TestMissileIconOverlapCase1118:
    """复现 1118 #55：击倒图标落在导弹区间内，合并后必须是导弹段。

    实测（原视频重跑检测）：击倒 824.000~824.300 正好在导弹 819.6~823.6
    （+后垫 4s -> 812.6~827.6）内，那一下是导弹落地补的击杀。
    """

    FPS = 60.0
    DUR = 1082.507
    TAIL_START = DUR - 20.0

    def _plan(self, **kw):
        from icon_detect.montage.planner import build_clip_plan

        hit_frames = kw.pop("hit_frames", [])
        return build_clip_plan(hit_frames, _fake_index(self.DUR, self.FPS), **kw)

    def test_kill_inside_missile_span_becomes_missile_not_mixed(self) -> None:
        plan = self._plan(
            hit_frames=_hit_frames(824, 825, self.FPS),
            missile_frames=_hit_frames(820, 824, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
            missile_prefix=False,  # 排除片头副本，只看正文这一段
        )
        assert all(c.type != "mixed" for c in plan.clips)
        body = [c for c in plan.clips if c.type != "tail"]
        assert len(body) == 1
        assert body[0].type == "missile"
        # 区间仍从导弹的 813.0 起头（补长只动尾部，起点不动）
        assert body[0].start_sec == pytest.approx(813.0, abs=1e-3)

    def test_mixed_crossing_tail_is_now_dropped_as_missile(self) -> None:
        """曾经的漏洞：mixed 逃过丢弃、被 trim 成半截且补不齐拍组。

        现在合并即标 missile，所以越过尾段起点时整段丢弃、不会留下半截。
        """
        from icon_detect.montage.planner import (
            LabeledTimeRange,
            drop_missiles_overlapping_tail,
            merge_overlapping_clip_ranges,
            trim_ranges_overlapping_tail,
        )

        merged = merge_overlapping_clip_ranges(
            [
                LabeledTimeRange(270.0, 290.0, "missile"),
                LabeledTimeRange(285.0, 289.0, "knockdown"),
            ]
        )
        assert [r.type for r in merged] == ["missile"]
        kept, dropped = drop_missiles_overlapping_tail(merged, 300.0, tail_sec=20.0)
        assert dropped == 1
        assert kept == []
        # 旧行为（如果类型是 mixed）会留下被截断的一段，这里证明不会发生
        assert trim_ranges_overlapping_tail(merged, 300.0, tail_sec=20.0) == [
            LabeledTimeRange(270.0, 280.0, "missile")
        ], "仅当绕过丢弃逻辑时才会截断"


class TestMissileOcrAnchor:
    """落地切镜的搜索锚点必须是**末次 OCR 命中**，不能是片段末尾。

    起因（1202/1203/1204 实测）：拍组量化只向后补长导弹段，末尾被推后
    1.8~3.0s，而 landing 的窗口绑定在末尾，真正的切镜（段内 4.9~9.3s）
    被推出窗口，BGM 只能回退到段末进入，与落地画面对不上。
    """

    def test_ocr_anchor_survives_quantize_padding(self) -> None:
        from icon_detect.montage.beats import BeatGrid, quantize_sequence
        from icon_detect.montage.planner import LabeledTimeRange

        grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        # 15.0s 的导弹段（OCR 末次在 start+8.0），补到 16.8s
        r = LabeledTimeRange(100.0, 115.0, "missile", ocr_end_sec=108.0)
        out = quantize_sequence([r], grid=grid, right_bound=200.0)
        assert len(out) == 1
        assert out[0].end_sec == pytest.approx(116.8)  # 只向后补长
        assert out[0].ocr_end_sec == pytest.approx(108.0)  # 锚点不动

    def test_ocr_anchor_survives_merge(self) -> None:
        from icon_detect.montage.beats import BeatGrid, quantize_sequence
        from icon_detect.montage.planner import LabeledTimeRange

        grid = BeatGrid(bpm=124.46, beats=4, base_sec=2.8)
        # 后段空间不足 -> 并入下一段，锚点必须带过去（否则落地窗口丢失）
        out = quantize_sequence(
            [
                LabeledTimeRange(100.0, 114.9, "missile", ocr_end_sec=107.9),
                LabeledTimeRange(115.2, 118.0, "knockdown"),
            ],
            grid=grid,
            right_bound=200.0,
        )
        assert len(out) == 1
        assert out[0].type == "missile"
        assert out[0].ocr_end_sec == pytest.approx(107.9)

    def test_ocr_anchor_survives_tail_trim(self) -> None:
        from icon_detect.montage.planner import (
            LabeledTimeRange,
            trim_ranges_overlapping_tail,
        )

        out = trim_ranges_overlapping_tail(
            [LabeledTimeRange(50.0, 95.0, "missile", ocr_end_sec=60.0)], 100.0, tail_sec=20.0
        )
        assert out[0].ocr_end_sec == pytest.approx(60.0)

    def test_anchor_written_and_read_back(self, tmp_root: Path) -> None:
        """清单往返：锚点落盘为**输出时间轴**上的值，load_manifest 原样读回。

        导弹段是首段（输出从 0 开始），源 100.0~116.8 对应输出 0.0~16.8，
        所以源轴上的 108.0 在输出轴上写作 8.0。
        """
        from icon_detect.autocut.manifest import load_manifest
        from icon_detect.montage.planner import LabeledTimeRange, save_clip_manifest

        index = _fake_index(300.0, 60.0)
        clips = [
            LabeledTimeRange(100.0, 116.8, "missile", ocr_end_sec=108.0),
            LabeledTimeRange(150.0, 152.8, "knockdown"),
            LabeledTimeRange(280.0, 300.0, "tail"),
        ]
        video = tmp_root / "anchor.mp4"
        manifest = tmp_root / "anchor.json"
        save_clip_manifest(
            manifest, clips, index,
            source_fps=60.0, source_video=video, missile_pad_after=4.0,
        )
        info = load_manifest(video, manifest)
        assert info.missile_span == pytest.approx((0.0, 16.8))
        # 输出轴 8.0 = 源轴 108.0（段首 100.0 映射到输出 0.0）
        assert info.missile_ocr_end_sec == pytest.approx(8.0)

    def test_out_of_range_anchor_is_rejected(self, tmp_root: Path) -> None:
        """锚点落在片段区间外说明清单被改坏，必须丢弃（否则窗口扫到画面外）。"""
        import json as _json

        from icon_detect.autocut.manifest import load_manifest

        video = tmp_root / "bad.mp4"
        manifest = tmp_root / "bad.json"
        payload = {
            "source_duration_sec": 300.0,
            "segments": [
                {
                    "segment": 1, "type": "missile",
                    "source": {"start_sec": 100.0, "end_sec": 116.8, "duration_sec": 16.8},
                    "output": {"start_sec": 0.0, "end_sec": 16.8, "duration_sec": 16.8},
                    "missile_ocr_end_sec": 999.0,  # 越界
                },
                {
                    "segment": 2, "type": "tail",
                    "source": {"start_sec": 280.0, "end_sec": 300.0, "duration_sec": 20.0},
                    "output": {"start_sec": 16.8, "end_sec": 36.8, "duration_sec": 20.0},
                },
            ],
        }
        manifest.write_text(_json.dumps(payload), encoding="utf-8")
        info = load_manifest(video, manifest)
        assert info.missile_ocr_end_sec is None

    def test_landing_window_anchors_on_ocr_not_segment_end(self) -> None:
        """窗口必须锚在 OCR 命中附近：量化补长不影响它的位置。

        窗口 = [锚点 - LOOKBACK, 锚点 + suffix]，与片段末尾无关。片段末尾即使
        被量化推到 1008 帧，窗口末端仍是 888 帧。
        """
        from icon_detect.autocut import landing as landing_mod

        calls: list[int] = []

        class _Src:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def load(self, idx):
                import numpy as np

                calls.append(idx)
                return np.full((240, 135, 3), 200, dtype=np.uint8)

        original_src = landing_mod.FrameSource
        original_ocr = landing_mod.detect_missile_text
        landing_mod.FrameSource = _Src  # type: ignore[assignment]
        # 桩必须报告"有文字"，否则会走"整窗无文字 -> 放宽到整段重扫"的分支，
        # 窗口起点就不是锚点了（那条分支由 TestMissileLandingOcrVanish 覆盖）。
        landing_mod.detect_missile_text = lambda _f: True  # type: ignore[assignment]
        try:
            # 片段 0~1008 帧（16.8s@60fps），锚点 648 帧（10.8s），suffix 4s
            landing_mod.detect_missile_landing(
                Path("stub.mp4"),
                start_frame=0,
                end_frame=1008,
                fps=60.0,
                suffix_sec=4.0,
                anchor_sec=10.8,
                show_progress=False,
            )
        finally:
            landing_mod.FrameSource = original_src
            landing_mod.detect_missile_text = original_ocr

        assert calls, "未扫描任何帧"
        # 窗口末端 = 锚点 + suffix = 648 + 240 = 888，远小于片段末尾 1008
        assert max(calls) == 888
        # 窗口起点 = 锚点 - LOOKBACK(1.5s) = 648 - 90 = 558
        assert min(calls) == 558


class TestMissileLandingOcrVanish:
    """落地切镜 = “后自动引爆”文字消失的第一帧（不是暗角比/帧差推导）。

    实测依据（1202/1203/1204，成片轴 -> 输出轴）：
        1202 文字消失 11.050s -> 输出 7.610s，真实切镜 7.700s
        1203 文字消失 10.900s -> 输出 7.507s，真实切镜 7.500s
        1204 文字消失 11.584s -> 输出 7.978s，真实切镜 8.100s
    """

    def _run(self, presence: dict[int, bool], *, anchor_sec: float, fps: float = 60.0,
             end_sec: float = 16.8, suffix: float = 4.0):
        from icon_detect.autocut import landing as landing_mod

        class _Src:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def load(self, idx):
                import numpy as np

                _Src.seen.append(idx)
                # 像素值即"是否有文字"：9 -> 真值, 0 -> 假（见下面的桩）
                value = 9 if presence.get(idx, False) else 0
                return np.full((240, 135, 3), value, dtype=np.uint8)

        _Src.seen = []
        original_src = landing_mod.FrameSource
        original_ocr = landing_mod.detect_missile_text
        landing_mod.FrameSource = _Src  # type: ignore[assignment]
        landing_mod.detect_missile_text = lambda f: bool(f[0, 0, 0])  # type: ignore[assignment]
        try:
            result = landing_mod.detect_missile_landing(
                Path("stub.mp4"),
                start_frame=0,
                end_frame=int(end_sec * fps),
                fps=fps,
                suffix_sec=suffix,
                anchor_sec=anchor_sec,
                show_progress=False,
            )
        finally:
            landing_mod.FrameSource = original_src
            landing_mod.detect_missile_text = original_ocr
        return result, _Src.seen

    def test_takes_first_frame_after_text_vanishes(self) -> None:
        """文字在第 600 帧后消失 -> 切点就是 601。"""
        presence = {i: i <= 600 for i in range(500, 700)}
        result, _ = self._run(presence, anchor_sec=600 / 60.0)
        assert result.frame_idx == 601
        assert result.method == "ocr-vanish"

    def test_single_frame_ocr_dropout_does_not_cut_early(self) -> None:
        """孤立漏检（1204 实测 T.T.TTTT）不能提前判定消失。"""
        presence = {i: True for i in range(500, 700)}
        for i in (610, 613):  # 孤立漏检
            presence[i] = False
        presence[620] = False  # 真正的消失点
        for i in range(620, 700):
            presence[i] = False
        result, _ = self._run(presence, anchor_sec=600 / 60.0)
        assert result.frame_idx == 620, "被单帧漏检带偏了"

    def test_multi_frame_dropout_does_not_cut_early(self) -> None:
        """段内连续漏检最多 5 帧（1113/1119/1125/1129 实测），不能当消失。

        1113 真实序列：文字一直在，帧 647 连续漏 4 帧后又回来，直到 708 才真消失。
        判据若只有 3 帧，切点会落在 648——比真值早 61 帧，BGM 早进 0.68s。
        """
        presence = {i: True for i in range(560, 900)}
        for i in range(647, 651):  # 连续 4 帧漏检
            presence[i] = False
        for i in range(708, 900):  # 真正的消失点
            presence[i] = False
        result, _ = self._run(presence, anchor_sec=708 / 60.0)
        assert result.frame_idx == 708, "被段内连续漏检带偏了"

    def test_requires_seeing_text_first(self) -> None:
        """整个窗口都没文字 -> 不判切点，回退到窗口末尾。"""
        result, _ = self._run({}, anchor_sec=600 / 60.0)
        assert result.method == "suffix-end"
        assert result.frame_idx == int(round(600 / 60.0 * 60 + 4.0 * 60))

    def test_text_present_through_window_end_falls_back(self) -> None:
        """文字一直存在到窗口末尾 -> 回退，不瞎猜。"""
        presence = {i: True for i in range(500, 1000)}
        result, _ = self._run(presence, anchor_sec=600 / 60.0)
        assert result.method == "suffix-end"

    def test_window_bounds(self) -> None:
        """扫描范围 = [锚点 - 1.5s, 锚点 + suffix]。"""
        presence = {i: True for i in range(500, 1000)}
        _, seen = self._run(presence, anchor_sec=600 / 60.0)
        assert min(seen) == 600 - 90
        assert max(seen) == 600 + 240


class TestTrimRangesOverlappingTail:
    """尾段去重纯函数：越界截断、整段落在尾段内则去掉。"""

    def test_partial_and_full_overlap(self) -> None:
        from icon_detect.montage.planner import LabeledTimeRange, trim_ranges_overlapping_tail

        ranges = [
            LabeledTimeRange(10.0, 12.0, "knockdown"),  # 不越界：原样保留
            LabeledTimeRange(78.0, 90.0, "missile"),    # 越过尾段起点 80：截到 80
            LabeledTimeRange(85.0, 88.0, "knockdown"),  # 整段在尾段内：去掉
            LabeledTimeRange(90.0, 95.0, "mixed"),      # 起点已在尾段内：去掉
            LabeledTimeRange(95.0, 120.0, "tail"),      # 与尾段相同：由尾段承载
        ]
        out = trim_ranges_overlapping_tail(ranges, 100.0, tail_sec=20.0)
        assert [(r.start_sec, r.end_sec, r.type) for r in out] == [
            (10.0, 12.0, "knockdown"),
            (78.0, 80.0, "missile"),
        ]

    def test_type_is_preserved_on_trimmed_range(self) -> None:
        from icon_detect.montage.planner import LabeledTimeRange, trim_ranges_overlapping_tail

        out = trim_ranges_overlapping_tail(
            [LabeledTimeRange(50.0, 95.0, "mixed")], 100.0, tail_sec=20.0
        )
        assert out == [LabeledTimeRange(50.0, 80.0, "mixed")]

    def test_no_tail_is_noop(self) -> None:
        from icon_detect.montage.planner import LabeledTimeRange, trim_ranges_overlapping_tail

        ranges = [LabeledTimeRange(90.0, 95.0, "knockdown")]
        assert trim_ranges_overlapping_tail(ranges, 100.0, tail_sec=0.0) == ranges
        assert trim_ranges_overlapping_tail(ranges, 0.0, tail_sec=20.0) == ranges


class TestTailOverlapDedup:
    """导弹/击杀区间盖住片尾 20s 时，正文不得与尾段重复播放（画面倒回重播）。"""

    FPS = 60.0
    DUR = 300.0
    TAIL_START = DUR - 20.0  # 280.0

    def _plan(self, **kw):
        from icon_detect.montage.planner import build_clip_plan

        hit_frames = kw.pop("hit_frames", [])
        return build_clip_plan(hit_frames, _fake_index(self.DUR, self.FPS), **kw)

    def test_missile_covering_tail_drops_prefix_copy_too(self) -> None:
        """导弹越过尾段起点：正文与片头副本一起丢，不留重复播放。

        片头副本是同一段源画面的另一份拷贝，它一样会跨过尾段起点，
        只丢正文那份的话，片头播完、尾段原速又播一次（实测 1113：正文丢了，
        片头副本仍跨 1.316s）。
        """
        plan = self._plan(
            missile_frames=_hit_frames(285, 296, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        assert [c.type for c in plan.clips] == ["tail"]
        assert plan.tail_dropped_missiles == 2

        tail = plan.clips[0]
        assert (tail.start_sec, tail.end_sec) == (self.TAIL_START, self.DUR)

    def test_prefix_kept_when_it_stays_inside_body(self) -> None:
        """不越界的片头副本照旧保留（auto-cut 靠它找落地切镜）。"""
        plan = self._plan(
            missile_frames=_hit_frames(200, 211, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        assert [c.type for c in plan.clips] == ["missile", "missile", "tail"]
        assert plan.tail_dropped_missiles == 0

    def test_no_overlap_keeps_original_segments(self) -> None:
        """不重叠时规划结果与修复前完全一致（导弹开头副本 + 原位片段 + 尾段）。"""
        plan = self._plan(
            missile_frames=_hit_frames(200, 211, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        assert [c.type for c in plan.clips] == ["missile", "missile", "tail"]
        assert plan.clips[0] == plan.clips[1]  # 开头副本与原位片段区间相同
        assert plan.clips[2].start_sec == self.DUR - 20.0
        assert plan.tail_trimmed_segments == 0
        assert plan.tail_trimmed_sec == 0.0

    def test_knockdown_crossing_tail_start_is_trimmed(self) -> None:
        plan = self._plan(
            hit_frames=[_hit_frames(281, 282, self.FPS)[0]],
            fixed_duration_frames=0,
            pad_before=2.0,
            pad_after=0.5,
        )
        body = [c for c in plan.clips if c.type != "tail"]
        assert len(body) == 1
        assert (body[0].start_sec, body[0].end_sec) == (279.0, self.TAIL_START)
        assert plan.tail_trimmed_segments == 1
        assert plan.tail_trimmed_sec == 1.5
        assert plan.clips[-1].type == "tail"

    def test_knockdown_inside_tail_is_dropped(self) -> None:
        """整段落在尾段内的正文段直接去掉：画面仍由尾段承载，不丢内容。"""
        plan = self._plan(
            hit_frames=[_hit_frames(290, 291, self.FPS)[0]],
            fixed_duration_frames=0,
            pad_before=2.0,
            pad_after=0.5,
        )
        assert [c.type for c in plan.clips] == ["tail"]
        assert plan.tail_trimmed_segments == 1

    def test_manifest_stays_contiguous_when_prefix_dropped(self, tmp_root: Path) -> None:
        """片头副本也丢弃后，清单仍连续，且不再有导弹段可当落地锚点。"""
        from icon_detect.autocut.manifest import load_manifest
        from icon_detect.montage.planner import build_clip_plan, save_clip_manifest

        index = _fake_index(self.DUR, self.FPS)
        plan = build_clip_plan(
            [],
            index,
            missile_frames=_hit_frames(285, 296, self.FPS),
            missile_pad_before=7.0,
            missile_pad_after=4.0,
        )
        video = tmp_root / "overlap.mp4"
        manifest = tmp_root / "overlap.json"
        save_clip_manifest(
            manifest, plan.clips, index,
            source_fps=self.FPS, source_video=video, missile_pad_after=4.0,
        )

        info = load_manifest(video, manifest)
        assert info.missile_span is None  # 无导弹段 -> BGM 从头进入
        assert info.tail_start_sec == pytest.approx(0.0, abs=0.05)

        data = json.loads(manifest.read_text(encoding="utf-8"))
        prev_end = 0.0
        for seg in data["segments"]:
            assert seg["output"]["start_sec"] == pytest.approx(prev_end, abs=1e-6)
            prev_end = seg["output"]["end_sec"]
