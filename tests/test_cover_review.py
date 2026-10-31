"""Isolated manual-review CLI tests; no videos, models, network, or FFmpeg."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageFont
import pytest


TOOL = Path(__file__).resolve().parents[1] / "tools" / "cover_review.py"
spec = importlib.util.spec_from_file_location("cover_review_tool", TOOL)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


@pytest.fixture
def video(tmp_path):
    folder = tmp_path / "2026.03" / "0302"
    (folder / "cover_candidates").mkdir(parents=True)
    return folder


def candidate(video, rank=1, time=1, *, probability="0.9", size=(160, 90), color="red", fmt="JPEG"):
    path = video / "cover_candidates" / f"cover_{rank:03d}_p{probability}_{time:.3f}s.jpg"
    Image.new("RGB", size, color).save(path, format=fmt)
    return path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_overview_covers_all_images_in_time_order_with_final_partial_page(video, tmp_path):
    sources = [candidate(video, rank=i, time=40-i) for i in range(1, 34)]
    run = review.overview(video, output_dir=tmp_path / "out")
    index = read_json(run / "index.json")
    report = read_json(run / "review.json")
    assert len(index) == report["candidate_count"] == 33
    assert [item["rank"] for item in index] == list(range(33, 0, -1))
    assert [item["time"] for item in index] == list(range(7, 40))
    assert {item["source"] for item in index} == {str(path.resolve()) for path in sources}
    assert all(item["probability"] == 0.9 for item in index)
    assert len(report["pages"]) == 2
    with Image.open(report["pages"][0]) as first, Image.open(report["pages"][1]) as last:
        assert first.size == (1800, 6 * (round(360 * 250 / 360) + review.LABEL_HEIGHT))
        assert last.size == (1800, round(360 * 250 / 360) + review.LABEL_HEIGHT)
    assert (run / "history.jpg").is_file()


@pytest.mark.parametrize("size,expected", [((400, 100), (200, 50)), ((100, 400), (25, 100)), ((100, 100), (100, 100))])
def test_fit_preserves_entire_image_aspect_and_centers(size, expected):
    canvas = Image.new("RGB", (200, 100), "black")
    image = Image.new("RGB", size, "red")
    bounds = review.paste_fit(canvas, image, (0, 0, 200, 100))
    assert bounds == ((200 - expected[0]) // 2, (100 - expected[1]) // 2, *expected)
    assert canvas.getbbox() == (bounds[0], bounds[1], bounds[0] + bounds[2], bounds[1] + bounds[3])


def test_page_labels_and_order(video, tmp_path, monkeypatch):
    candidate(video, rank=1, time=20)
    candidate(video, rank=5, time=2)
    labels = []
    original = review.ImageDraw.ImageDraw.text

    def capture(self, xy, text, *args, **kwargs):
        labels.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(review.ImageDraw.ImageDraw, "text", capture)
    review.overview(video, output_dir=tmp_path / "out")
    assert labels[:2] == ["Rank 5 | 2s", "Rank 1 | 20s"]
    assert any("D-1 | RECENT" in label for label in labels)
    assert any("D-2 | RECENT" in label for label in labels)
    assert "MISSING COVER" in labels


def test_shortlist_reads_only_exact_requested_ranks_and_keeps_requested_order(video, tmp_path):
    candidate(video, rank=1, time=10)
    candidate(video, rank=5, time=2)
    candidate(video, rank=58, time=5)
    candidate(video, rank=9, time=3).write_bytes(b"broken unrelated candidate")
    run = review.shortlist(video, [58, 1, 5], output_dir=tmp_path / "out")
    report = read_json(run / "shortlist.json")
    assert report["ranks"] == [58, 1, 5]
    assert [item["rank"] for item in report["candidates"]] == [58, 1, 5]
    with Image.open(report["pages"][0]) as image:
        assert image.size == (1720, 1200)


def test_shortlist_six_per_page(video, tmp_path):
    for rank in range(1, 8):
        candidate(video, rank=rank)
    run = review.shortlist(video, list(range(1, 8)), output_dir=tmp_path / "out")
    report = read_json(run / "shortlist.json")
    assert len(report["pages"]) == 2
    with Image.open(report["pages"][0]) as image:
        assert image.size == (1720, 1800)
    assert len(report["candidates"]) == 7


@pytest.mark.parametrize("ranks,message", [([1, 1], "Repeated"), ([2], "does not exist"), ([0], "positive"), ([-1], "positive"), ([], "positive")])
def test_rank_errors(video, tmp_path, ranks, message):
    candidate(video)
    with pytest.raises(review.ReviewError, match=message):
        review.shortlist(video, ranks, output_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", ["select", "shortlist"])
def test_duplicate_rank_files_are_ambiguous(video, tmp_path, command):
    candidate(video, time=1)
    candidate(video, time=2)
    with pytest.raises(review.ReviewError, match="Ambiguous rank 1"):
        if command == "select":
            review.select(video, 1)
        else:
            review.shortlist(video, [1], output_dir=tmp_path / "out")
    assert not (video / "封面.jpg").exists()


@pytest.mark.parametrize("bad", ["png", "garbage", "truncated"])
def test_select_rejects_non_jpeg_and_corrupt_images(video, bad):
    path = candidate(video, fmt="PNG" if bad == "png" else "JPEG")
    if bad == "garbage":
        path.write_bytes(b"not an image")
    elif bad == "truncated":
        path.write_bytes(path.read_bytes()[:-25])
    original = path.read_bytes()
    with pytest.raises(review.ReviewError, match="JPEG|Cannot read"):
        review.select(video, 1)
    assert path.read_bytes() == original
    assert not (video / "封面.jpg").exists()


@pytest.mark.parametrize("name", ["封面.jpg", "封面.JPEG", "封面.PNG", "封面.JpG"])
def test_select_never_overwrites_any_existing_cover_extension(video, name):
    source = candidate(video)
    existing = video / name
    existing.write_bytes(b"keep existing even if invalid")
    before = source.read_bytes()
    with pytest.raises(review.ReviewError, match="already exists"):
        review.select(video, 1)
    assert existing.read_bytes() == b"keep existing even if invalid"
    assert source.read_bytes() == before


def test_selection_exclusive_creation_and_original_byte_hash(video, monkeypatch):
    source = candidate(video, size=(321, 123))
    data = source.read_bytes() + b"original trailing bytes retained"
    source.write_bytes(data)
    opened = []
    real_open = Path.open

    def capture(path, mode="r", *args, **kwargs):
        if path.name == "封面.jpg":
            opened.append(mode)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", capture)
    result = review.select(video, 1)
    assert "xb" in opened
    assert result == dict(source=str(source), dest=str(video / "封面.jpg"), dimensions=[321, 123],
                          sha256=hashlib.sha256(data).hexdigest())
    assert (video / "封面.jpg").read_bytes() == source.read_bytes() == data
    with pytest.raises(review.ReviewError, match="already exists"):
        review.select(video, 1)


def test_select_race_uses_exclusive_create(video, monkeypatch):
    candidate(video)
    real_open = Path.open

    def race(path, mode="r", *args, **kwargs):
        if path.name == "封面.jpg" and mode == "xb":
            with real_open(path, "wb") as handle:
                handle.write(b"created concurrently")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", race)
    with pytest.raises(FileExistsError):
        review.select(video, 1)
    assert (video / "封面.jpg").read_bytes() == b"created concurrently"


def test_history_cross_month_and_missing_recent_day(video, tmp_path):
    candidate(video)
    previous = tmp_path / "2026.02" / "0228"
    previous.mkdir(parents=True)
    Image.new("RGB", (90, 160), "blue").save(previous / "封面.PNG")
    run = review.overview(video, output_dir=tmp_path / "out")
    report = read_json(run / "review.json")
    assert [entry["date"] for entry in report["history"]] == [
        "2026-03-01", "2026-02-28", "2026-02-27", "2026-02-26", "2026-02-25", "2026-02-24", "2026-02-23"]
    assert report["missing_previous_two_days"] == ["2026-03-01"]
    assert report["history"][1]["source"] == str(previous / "封面.PNG")
    assert report["history"][1]["recent"] is True
    assert report["history"][2]["recent"] is False


def test_history_cross_year_and_leap_day(tmp_path):
    video = tmp_path / "2027.01" / "0101"
    (video / "cover_candidates").mkdir(parents=True)
    candidate(video)
    run = review.overview(video, output_dir=tmp_path / "out")
    assert read_json(run / "review.json")["history"][0]["date"] == "2026-12-31"
    assert review.review_date(video, "2024-03-01").isoformat() == "2024-03-01"
    run = review.overview(video, output_dir=tmp_path / "out", date_override="2024-03-01")
    assert read_json(run / "review.json")["history"][0]["date"] == "2024-02-29"


def test_missing_all_history_is_reported(video, tmp_path):
    candidate(video)
    run = review.overview(video, output_dir=tmp_path / "out")
    report = read_json(run / "review.json")
    assert len(report["history"]) == 7
    assert all(entry["status"] == "missing" and entry["source"] is None for entry in report["history"])
    assert report["missing_previous_two_days"] == ["2026-03-01", "2026-02-28"]


@pytest.mark.parametrize("parent,name,override", [("misc", "video", None), ("2026.02", "0330", None), ("2026.02", "0230", None), ("misc", "video", "2026-2-03"), ("misc", "video", "invalid")])
def test_bad_date_has_clear_override_hint(tmp_path, parent, name, override):
    with pytest.raises(review.ReviewError, match="--date YYYY-MM-DD"):
        review.review_date(tmp_path / parent / name, override)


def test_explicit_date_and_unique_runs_do_not_overwrite_outputs(video, tmp_path):
    candidate(video)
    out = tmp_path / "out"
    out.mkdir()
    existing = out / "index.json"
    existing.write_bytes(b"untouched")
    first = review.overview(video, output_dir=out, date_override="2026-04-01")
    snapshot = {p: p.read_bytes() for p in first.iterdir()}
    second = review.overview(video, output_dir=out)
    assert first != second
    assert existing.read_bytes() == b"untouched"
    assert all(path.read_bytes() == data for path, data in snapshot.items())
    assert read_json(first / "review.json")["date"] == "2026-04-01"


def test_default_output_under_repository_date(video, tmp_path, monkeypatch):
    candidate(video)
    monkeypatch.setattr(review, "ROOT", tmp_path / "repo")
    run = review.overview(video)
    assert run.parent == tmp_path / "repo" / ".dsh" / "tmp" / "cover_review" / "2026-03-02"


@pytest.mark.parametrize("options", [dict(per_page=0), dict(per_page=121), dict(columns=0), dict(columns=13), dict(cell_width=119), dict(cell_width=1921), dict(per_page=120, columns=12, cell_width=1920)])
def test_layout_limits_before_output_creation(video, tmp_path, options):
    candidate(video)
    with pytest.raises(review.ReviewError, match="must be|safety limit"):
        review.overview(video, output_dir=tmp_path / "out", **options)
    assert not (tmp_path / "out").exists()


def test_font_falls_back_to_default(monkeypatch):
    sentinel = object()
    def unavailable(*args, **kwargs):
        raise OSError("missing font")
    monkeypatch.setattr(ImageFont, "truetype", unavailable)
    monkeypatch.setattr(ImageFont, "load_default", lambda: sentinel)
    assert review.font() is sentinel


def test_cli_error_is_friendly_nonzero(video, capsys):
    candidate(video)
    assert review.main(["select", str(video), "--rank", "99"]) == 1
    captured = capsys.readouterr()
    assert "Rank 99 does not exist" in captured.err
    assert "Traceback" not in captured.err


def test_cli_select_prints_source_destination_dimensions_and_hash(video, capsys):
    source = candidate(video)
    assert review.main(["select", str(video), "--rank", "1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["source"] == str(source)
    assert result["dest"] == str(video / "封面.jpg")
    assert result["dimensions"] == [160, 90]
    assert result["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_script_help_runs_standalone():
    result = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True, text=True)
    assert result.returncode == 0
    assert "overview" in result.stdout and "shortlist" in result.stdout and "select" in result.stdout


def test_missing_candidates_and_directory(tmp_path, video):
    with pytest.raises(review.ReviewError, match="Video directory"):
        review.video_directory(tmp_path / "absent")
    with pytest.raises(review.ReviewError, match="No candidates"):
        review.candidates(video)
    with pytest.raises(review.ReviewError, match="Candidate directory"):
        review.candidates(tmp_path)


def test_overview_preserves_sources_video_and_existing_cover(video, tmp_path):
    source = candidate(video)
    movie = video / "0302.mp4"
    movie.write_bytes(b"video sentinel")
    cover = video / "封面.jpg"
    Image.new("RGB", (32, 32)).save(cover)
    snapshot = {path: path.read_bytes() for path in (source, movie, cover)}
    review.overview(video, output_dir=tmp_path / "out")
    review.shortlist(video, [1], output_dir=tmp_path / "out")
    assert all(path.read_bytes() == data for path, data in snapshot.items())


@pytest.mark.parametrize("command", ["overview", "shortlist"])
def test_contact_sheets_reject_bad_selected_image(video, tmp_path, command):
    candidate(video).write_bytes(b"corrupt JPEG")
    with pytest.raises(review.ReviewError, match="Cannot read image"):
        if command == "overview":
            review.overview(video, output_dir=tmp_path / "out")
        else:
            review.shortlist(video, [1], output_dir=tmp_path / "out")


@pytest.mark.parametrize("name", ["old.jpg", "candidate.PNG", "cover_001.webp"])
def test_unrecognized_candidate_images_are_not_silently_omitted(video, name):
    candidate(video)
    (video / "cover_candidates" / name).write_bytes(b"unexpected image")
    with pytest.raises(review.ReviewError, match="Unrecognized candidate image name"):
        review.candidates(video)


def test_non_image_metadata_is_ignored(video):
    candidate(video)
    (video / "cover_candidates" / "scan_summary.json").write_text("{}", encoding="utf-8")
    assert len(review.candidates(video)) == 1


def test_select_hash_failure_is_reported_and_output_preserved(video, monkeypatch):
    candidate(video)
    original_read = Path.read_bytes
    def altered_read(path):
        if path.name == "封面.jpg":
            return b"simulated changed destination"
        return original_read(path)
    monkeypatch.setattr(Path, "read_bytes", altered_read)
    with pytest.raises(review.ReviewError, match="SHA256 verification failed"):
        review.select(video, 1)
    assert (video / "封面.jpg").exists()
