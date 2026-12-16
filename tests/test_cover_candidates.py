"""Real FFmpeg export/recovery checks with deterministic model responses."""
import json
import subprocess
from unittest.mock import Mock

import pytest
from PIL import Image, ImageChops, ImageStat
from icon_detect.constants import FFMPEG
from icon_detect.cover_candidates import scanner


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "match.mp4"
    subprocess.run([str(FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=640x480:rate=30", "-t", "0.5", "-c:v", "libx264", str(path)], check=True)
    return path


def answer(index, sample, **kwargs):
    yes = index % 2 == 0
    return {"index": index, "sample_time": index / kwargs["fps"], "p_yes": int(yes),
            "predicted": "yes" if yes else "no"}


def test_systemone_request_shape_and_direct_response(monkeypatch):
    import base64
    import io

    image = Image.new("RGB", (2, 2), "red")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    payload = buffer.getvalue()
    captured = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps({"answers": {"test": {"noul": 0.75}}}).encode()

    def open_request(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        return Response()

    monkeypatch.setattr(scanner.urllib.request, "urlopen", open_request)
    result = scanner._ask(0, payload, url=scanner.DEFAULT_JEV_URL, model="jev-d1-3B", fps=1, timeout=1, retries=0)
    assert captured["url"].endswith("/v1/systemone")
    assert set(captured["body"]) == {"state", "images", "questions"}
    assert captured["body"]["questions"]["test"]["type"] == "noul"
    assert base64.b64decode(captured["body"]["images"][0].split(",", 1)[1]) == payload
    assert result["p_yes"] == 0.75
    assert result["predicted"] == "yes"  # 0.75 >= 默认阈值 0.6
    strict = scanner._ask(0, payload, url=scanner.DEFAULT_JEV_URL, model="jev-d1-3B", fps=1,
                          timeout=1, retries=0, threshold=0.8)
    assert strict["predicted"] == "no"


def test_export_cache_force_and_source_change(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    api = Mock(side_effect=answer)
    monkeypatch.setattr(scanner, "_ask", api)
    result = scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)
    assert (result["frames"], result["yes_count"]) == (5, 3)
    images = list((video.parent / "cover_candidates").glob("*.jpg"))
    assert len(images) == 3
    with Image.open(images[0]) as image:
        assert image.size == (640, 480)
    assert scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)["status"] == "cached"
    assert api.call_count == 5
    scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0, force=True)
    assert api.call_count == 10
    # A changed input must invalidate both completed output and its checkpoints.
    video.touch()
    scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)
    assert api.call_count == 15


def test_failure_resume(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    def fail(index, sample, **kwargs):
        return {"index": index, "error": "injected"} if index == 2 else answer(index, sample, **kwargs)
    monkeypatch.setattr(scanner, "_ask", fail)
    with pytest.raises(RuntimeError, match="不完整"):
        scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)
    assert not (video.parent / "cover_candidates").exists()
    assert not (video.parent / ".cover_candidates_work" / "running.lock").exists()
    api = Mock(side_effect=answer)
    monkeypatch.setattr(scanner, "_ask", api)
    assert scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)["status"] == "processed"
    assert api.call_count == 1


def test_handler_uses_main_clip_and_reports_service_down(video, monkeypatch, capsys):
    from argparse import Namespace
    from icon_detect.cli.handlers import _run_cover_candidates_stage
    from icon_detect.montage.layout import build_video_output
    vo = build_video_output(video.parent, "match")
    vo.root.mkdir()
    video.replace(vo.clip)
    vo.cut.write_bytes(b"must not be scanned")
    monkeypatch.setattr(scanner, "service_available", lambda _: False)
    result = _run_cover_candidates_stage(Namespace(), vo)
    assert result["status"] == "skipped"
    assert "JEV 服务未启动" in capsys.readouterr().out
    api = Mock(return_value={"status": "cached", "output": str(vo.root)})
    monkeypatch.setattr(scanner, "scan_candidates", api)
    _run_cover_candidates_stage(Namespace(), vo)
    assert api.call_args.args == (vo.clip,)
    assert api.call_args.kwargs == {
        "output_dir": vo.root,
        "fps": scanner.DEFAULT_COVER_FPS,
        "threshold": scanner.DEFAULT_COVER_THRESHOLD,
        "coarse_fps": scanner.DEFAULT_COARSE_FPS,
        "coarse_threshold": scanner.DEFAULT_COARSE_THRESHOLD,
        "refine_window_sec": scanner.DEFAULT_REFINE_WINDOW_SEC,
        "manifest": vo.manifest,
        "url": scanner.DEFAULT_JEV_URL,
        "model": scanner.DEFAULT_JEV_MODEL,
        "force": False,
    }
    args = Namespace(
        cover_fps=18.0, cover_thresh=0.7, cover_coarse_fps=4.0,
        cover_coarse_thresh=0.5, cover_refine_window=0.3,
        jev_url="http://localhost:8000/v1/systemone", jev_model="jev-test", force=True,
    )
    api.reset_mock()
    _run_cover_candidates_stage(args, vo)
    assert api.call_args.args == (vo.clip,)
    kwargs = api.call_args.kwargs
    assert kwargs["manifest"] == vo.manifest
    assert kwargs["fps"] == 18.0
    assert kwargs["coarse_fps"] == 4.0
    assert kwargs["coarse_threshold"] == 0.5
    assert kwargs["refine_window_sec"] == 0.3
    assert kwargs["threshold"] == 0.7
    assert kwargs["url"].startswith("http://localhost")
    assert kwargs["model"] == "jev-test"
    assert kwargs["force"] is True

def test_large_selection_expression_with_real_ffmpeg():
    expression = scanner._selection_expression(list(range(1000)))
    result = subprocess.run([str(FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                             "testsrc2=size=16x16:rate=10:duration=0.1",
                             "-vf", "select=" + expression, "-f", "null", "-"], capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


def test_threshold_controls_yes_set_and_invalidates_cache(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    probabilities = [0.5, 0.59, 0.6, 0.75, 0.4]

    def ask(index, sample, **kwargs):
        return {"index": index, "sample_time": index / kwargs["fps"], "p_yes": probabilities[index]}

    def cover_name(rank, index, p_yes):
        return "cover_%03d_p%.4f_%.3fs.jpg" % (rank, p_yes, index / 10.0)

    monkeypatch.setattr(scanner, "_ask", ask)
    root = video.parent
    published = root / "cover_candidates"
    assert scanner.scan_candidates(video, output_dir=root, fps=10.0, coarse_fps=0)["yes_count"] == 2  # 默认 0.6：0.60 与 0.75
    assert sorted(p.name for p in published.glob("*.jpg")) == [cover_name(1, 3, 0.75), cover_name(2, 2, 0.6)]
    summary = json.loads((published / "scan_summary.json").read_text(encoding="utf-8"))
    assert summary["threshold"] == 0.6
    with pytest.raises(ValueError, match="threshold"):
        scanner.scan_candidates(video, output_dir=root, fps=10.0, coarse_fps=0, threshold=1.5)
    # 阈值是渲染配方的一部分：变化必须重判定，不能命中缓存。
    relaxed = scanner.scan_candidates(video, output_dir=root, fps=10.0, coarse_fps=0, threshold=0.5)
    assert (relaxed["status"], relaxed["yes_count"]) == ("processed", 4)
    assert sorted(p.name for p in published.glob("*.jpg")) == [
        cover_name(1, 3, 0.75), cover_name(2, 2, 0.6), cover_name(3, 1, 0.59), cover_name(4, 0, 0.5)]
    strict = scanner.scan_candidates(video, output_dir=root, fps=10.0, coarse_fps=0, threshold=0.8)
    assert strict["yes_count"] == 0
    assert not list(published.glob("*.jpg"))
    assert scanner.scan_candidates(video, output_dir=root, fps=10.0, coarse_fps=0, threshold=0.8)["status"] == "cached"


def test_cover_name_is_confidence_ranked_and_stale_layout_rescans(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    probabilities = [0.9, 0.62, 0.8, 0.4, 0.55]
    api = Mock(side_effect=lambda index, sample, **kwargs: {
        "index": index, "sample_time": index / kwargs["fps"], "p_yes": probabilities[index]})
    monkeypatch.setattr(scanner, "_ask", api)
    published = video.parent / "cover_candidates"
    assert scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)["yes_count"] == 3
    names = sorted(p.name for p in published.glob("*.jpg"))
    assert names == ["cover_001_p0.9000_0.000s.jpg",
                     "cover_002_p0.8000_0.200s.jpg",
                     "cover_003_p0.6200_0.100s.jpg"]
    # 首字段是置信度排名：按名称升序即置信度降序。
    assert [n.split("_")[2][1:] for n in names] == ["0.9000", "0.8000", "0.6200"]
    assert api.call_count == 5
    assert scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)["status"] == "cached"
    # 旧命名（无 rank/p 字段）不是合法产物，必须整轮重扫。
    for path in published.glob("cover_*.jpg"):
        index = int(path.name.split("_")[1])
        path.rename(published / ("cover_%06d_%010.3fs.jpg" % (index, index / 10.0)))
    assert scanner.scan_candidates(video, output_dir=video.parent, fps=10.0, coarse_fps=0)["status"] == "processed"
    assert sorted(p.name for p in published.glob("*.jpg")) == names
    assert api.call_count == 5  # 逐帧判定复用 checkpoint，重命名不重跑模型


def test_extract_scan_intervals_keeps_knockdowns_and_dedupes_missiles(tmp_path):
    manifest = tmp_path / "clip.json"
    segments = [
        {"type": "knockdown", "output": {"start_sec": 10.0, "end_sec": 12.0, "duration_sec": 2.0}},
        {"type": "missile", "source": {"start_sec": 100.0, "end_sec": 105.0},
         "output": {"start_sec": 20.0, "end_sec": 23.0, "duration_sec": 3.0}},
        # Overlaps the first missile source by 4/5 (>50%): the same missile copy, longest output wins.
        {"type": "missile", "source": {"start_sec": 101.0, "end_sec": 106.0},
         "output": {"start_sec": 0.0, "end_sec": 6.0, "duration_sec": 6.0}},
        {"type": "missile", "source": {"start_sec": 200.0, "end_sec": 210.0},
         "output": {"start_sec": 30.0, "end_sec": 38.0, "duration_sec": 8.0}},
        {"type": "tail", "output": {"start_sec": 50.0, "end_sec": 60.0, "duration_sec": 10.0}},
        {"type": "lead", "output": {"start_sec": 2.0, "end_sec": 3.0, "duration_sec": 1.0}},
        {"type": "unknown", "output": {"start_sec": 3.0, "end_sec": 4.0, "duration_sec": 1.0}},
        # Gap 0.02s merges into the first knockdown interval.
        {"type": "knockdown", "output": {"start_sec": 12.02, "end_sec": 12.03, "duration_sec": 0.01}},
        {"type": "knockdown", "output": {"start_sec": 15.0, "end_sec": 14.0, "duration_sec": -1.0}},
        {"type": "knockdown", "output": {"start_sec": 15.0, "end_sec": 16.0, "duration_sec": 1.0}},
    ]
    manifest.write_text(json.dumps({"segments": segments}), encoding="utf-8")
    assert scanner.extract_scan_intervals(manifest) == [
        (0.0, 6.0), (10.0, 12.03), (15.0, 16.0), (30.0, 38.0),
    ]

    assert scanner.extract_scan_intervals(None) is None
    assert scanner.extract_scan_intervals(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert scanner.extract_scan_intervals(bad) is None
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"segments": []}), encoding="utf-8")
    assert scanner.extract_scan_intervals(empty) is None
    ignored = tmp_path / "ignored.json"
    ignored.write_text(json.dumps({"segments": [segments[4], segments[5]]}), encoding="utf-8")
    assert scanner.extract_scan_intervals(ignored) is None


def test_two_level_scan_refines_hits_ranks_and_invalidates_cache(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    probabilities = {
        0: 0.10, 4: 0.50, 8: 0.20,
        1: 0.70, 2: 0.05, 3: 0.10, 5: 0.05, 6: 0.95, 7: 0.10, 9: 0.99,
    }

    def ask(index, sample, **kwargs):
        return {"index": index, "sample_time": index / kwargs["fps"], "p_yes": probabilities[index]}

    api = Mock(side_effect=ask)
    monkeypatch.setattr(scanner, "_ask", api)
    root = video.parent
    kwargs = {"fps": 20.0, "coarse_fps": 5.0, "coarse_threshold": 0.45, "refine_window_sec": 0.20}
    result = scanner.scan_candidates(video, output_dir=root, **kwargs)
    assert result["status"] == "processed"
    assert (result["frames"], result["yes_count"]) == (9, 2)
    called = [call.args[0] for call in api.call_args_list]
    # Coarse grid {0,4,8}; the hit at fine index 4 expands to 0..0.4s and fills 1,2,3,5,6,7.
    assert sorted(called) == [0, 1, 2, 3, 4, 5, 6, 7, 8]
    assert len(called) == len(set(called))
    assert 9 not in called  # cold region outside every refine window

    published = root / "cover_candidates"
    summary = json.loads((published / "scan_summary.json").read_text(encoding="utf-8"))
    assert summary["frames"] == 9
    assert summary["coarse_frames"] == 3
    assert summary["refine_frames"] == 6
    assert summary["coarse_fps"] == 5.0
    assert summary["coarse_threshold"] == 0.45
    assert summary["refine_window_sec"] == 0.20
    assert summary["scan_intervals"] is None
    assert summary["config"]["version"] == 7
    assert summary["config"]["coarse_fps"] == 5.0
    assert summary["config"]["refine_window_sec"] == 0.20
    assert summary["config"]["scan_intervals"] is None
    results = json.loads((published / "scan_results.json").read_text(encoding="utf-8"))
    assert [record["index"] for record in results] == list(range(9))
    assert results[4]["sample_time"] == pytest.approx(0.2)
    names = sorted(path.name for path in published.glob("*.jpg"))
    assert names == [
        "cover_001_p0.9500_0.300s.jpg",
        "cover_002_p0.7000_0.050s.jpg",
    ]

    assert scanner.scan_candidates(video, output_dir=root, **kwargs)["status"] == "cached"
    assert api.call_count == 9
    changed_threshold = scanner.scan_candidates(
        video, output_dir=root, fps=20.0, coarse_fps=5.0, coarse_threshold=0.9, refine_window_sec=0.20)
    assert changed_threshold["status"] == "processed"
    assert (changed_threshold["frames"], changed_threshold["yes_count"]) == (3, 0)
    assert api.call_count == 12
    changed_window = scanner.scan_candidates(
        video, output_dir=root, fps=20.0, coarse_fps=5.0, coarse_threshold=0.45, refine_window_sec=0.0)
    assert changed_window["status"] == "processed"
    assert (changed_window["frames"], changed_window["yes_count"]) == (3, 0)
    assert api.call_count == 15


@pytest.mark.parametrize(
    ("failure_index", "expected_retry"),
    [(0, [0, 1, 2, 3, 5, 6, 7]), (2, [2])],
)
def test_two_level_failure_resume(video, monkeypatch, failure_index, expected_retry):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    probabilities = {index: 0.1 for index in range(10)}
    probabilities.update({1: 0.7, 4: 0.5, 6: 0.95})
    root = video.parent

    def first(index, sample, **kwargs):
        if index == failure_index:
            return {"index": index, "error": "injected"}
        return {"index": index, "sample_time": index / kwargs["fps"], "p_yes": probabilities[index]}

    monkeypatch.setattr(scanner, "_ask", first)
    kwargs = {"fps": 20.0, "coarse_fps": 5.0, "coarse_threshold": 0.45, "refine_window_sec": 0.20}
    with pytest.raises(RuntimeError, match="不完整"):
        scanner.scan_candidates(video, output_dir=root, **kwargs)
    assert not (root / "cover_candidates").exists()
    checkpoint = root / ".cover_candidates_work" / "checkpoint.jsonl"
    assert checkpoint.is_file() and checkpoint.read_text(encoding="utf-8").strip()
    assert not (root / ".cover_candidates_work" / "running.lock").exists()

    api = Mock(side_effect=lambda index, sample, **kw: {
        "index": index, "sample_time": index / kw["fps"], "p_yes": probabilities[index]})
    monkeypatch.setattr(scanner, "_ask", api)
    result = scanner.scan_candidates(video, output_dir=root, **kwargs)
    assert result["status"] == "processed"
    assert (result["frames"], result["yes_count"]) == (9, 2)
    assert sorted(call.args[0] for call in api.call_args_list) == sorted(expected_retry)


def test_scan_parameter_validation(video):
    root = video.parent
    with pytest.raises(ValueError, match="coarse_threshold"):
        scanner.scan_candidates(video, output_dir=root, coarse_threshold=1.5)
    with pytest.raises(ValueError, match="refine_window_sec"):
        scanner.scan_candidates(video, output_dir=root, refine_window_sec=-0.1)
    with pytest.raises(ValueError, match="coarse_fps"):
        scanner.scan_candidates(video, output_dir=root, coarse_fps=-1.0)


def test_manifest_intervals_focus_single_round_scan(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    manifest = video.parent / "clip.json"
    manifest.write_text(json.dumps({"segments": [
        {"type": "knockdown", "output": {"start_sec": 0.10, "end_sec": 0.14, "duration_sec": 0.04}},
        {"type": "missile", "source": {"start_sec": 100.0, "end_sec": 105.0},
         "output": {"start_sec": 0.20, "end_sec": 0.25, "duration_sec": 0.05}},
        {"type": "tail", "output": {"start_sec": 0.30, "end_sec": 0.50, "duration_sec": 0.20}},
    ]}), encoding="utf-8")
    api = Mock(side_effect=lambda index, sample, **kwargs: {
        "index": index, "sample_time": index / kwargs["fps"], "p_yes": 0.0})
    monkeypatch.setattr(scanner, "_ask", api)
    result = scanner.scan_candidates(
        video, output_dir=video.parent, fps=20.0, coarse_fps=0, manifest=manifest)
    assert result["status"] == "processed"
    assert result["frames"] == 4
    assert sorted(call.args[0] for call in api.call_args_list) == [2, 3, 4, 5]
    assert result["yes_count"] == 0
    published = video.parent / "cover_candidates"
    assert not list(published.glob("*.jpg"))
    summary = json.loads((published / "scan_summary.json").read_text(encoding="utf-8"))
    assert summary["scan_intervals"] == [[0.1, 0.14], [0.2, 0.25]]
    assert summary["config"]["scan_intervals"] == [[0.1, 0.14], [0.2, 0.25]]
    assert scanner.scan_candidates(
        video, output_dir=video.parent, fps=20.0, coarse_fps=0, manifest=manifest)["status"] == "cached"


def test_adaptive_export_branches_match_names_and_pixels(video, monkeypatch):
    monkeypatch.setattr(scanner, "service_available", lambda _: True)
    probabilities = [0.7, 0.9, 0.6, 0.95, 0.8]
    api = Mock(side_effect=lambda index, sample, **kwargs: {
        "index": index, "sample_time": index / kwargs["fps"], "p_yes": probabilities[index]})
    monkeypatch.setattr(scanner, "_ask", api)
    fast_root = video.parent / "fast_out"
    slow_root = video.parent / "slow_out"
    expected_names = [
        "cover_001_p0.9500_0.300s.jpg",
        "cover_002_p0.9000_0.100s.jpg",
        "cover_003_p0.8000_0.400s.jpg",
        "cover_004_p0.7000_0.000s.jpg",
        "cover_005_p0.6000_0.200s.jpg",
    ]

    fast = scanner.scan_candidates(video, output_dir=fast_root, fps=10.0, coarse_fps=0, threshold=0.6)
    assert (fast["status"], fast["yes_count"]) == ("processed", 5)
    fast_images = sorted((fast_root / "cover_candidates").glob("*.jpg"))
    assert [path.name for path in fast_images] == expected_names
    for path in fast_images:
        with Image.open(path) as image:
            assert image.size == (640, 480)

    monkeypatch.setattr(scanner, "FAST_EXPORT_MAX_IMAGES", 2)
    slow = scanner.scan_candidates(video, output_dir=slow_root, fps=10.0, coarse_fps=0, threshold=0.6)
    assert (slow["status"], slow["yes_count"]) == ("processed", 5)
    slow_images = sorted((slow_root / "cover_candidates").glob("*.jpg"))
    assert [path.name for path in slow_images] == expected_names
    assert (slow_root / ".cover_candidates_work" / "select.ffscript").is_file()
    assert not (fast_root / ".cover_candidates_work" / "select.ffscript").exists()

    # Sequential export emits frames in time order; each cover file must be the frame at its own index.
    expected_records = [
        ("cover_001_p0.9500_0.300s.jpg", 3),
        ("cover_002_p0.9000_0.100s.jpg", 1),
        ("cover_003_p0.8000_0.400s.jpg", 4),
        ("cover_004_p0.7000_0.000s.jpg", 0),
        ("cover_005_p0.6000_0.200s.jpg", 2),
    ]
    reference_dir = video.parent / "references"
    reference_dir.mkdir()
    for name, index in expected_records:
        reference = reference_dir / f"ref_{index}.jpg"
        subprocess.run(
            [str(FFMPEG), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
             "-vf", f"fps=10,select=eq(n\\,{index})", "-frames:v", "1", "-q:v", "2", str(reference)],
            check=True,
        )
        with Image.open(slow_root / "cover_candidates" / name) as actual, Image.open(reference) as expected:
            assert actual.size == expected.size == (640, 480)
            difference = ImageChops.difference(actual.convert("RGB"), expected.convert("RGB"))
            mean_difference = sum(ImageStat.Stat(difference).mean) / 3
        assert mean_difference < 1.0
