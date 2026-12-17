"""Isolated unit tests for tools/cover_polish.py and Node cover-pool integration."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import uuid

from PIL import Image
import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "cover_polish.py"
spec = importlib.util.spec_from_file_location("cover_polish_tool", TOOL)
polish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(polish)


def _save_img(path: Path, size=(1200, 900), color="navy", fmt=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    try:
        img.save(path, format=fmt)
    finally:
        img.close()
    return path


def test_scan_month_dir_statuses_and_date_ranges(tmp_path):
    month = tmp_path / "2027.02"
    _save_img(month / "0201" / "封面.jpg", size=(1200, 900))
    _save_img(month / "0201" / "封面_polished.png", size=(1152, 864))

    _save_img(month / "0202" / "封面.jpg", size=(1200, 900))
    _save_img(month / "0202" / "封面_chatgpt.png", size=(1152, 864))

    _save_img(month / "0203" / "封面.jpg", size=(1200, 900))
    _save_img(month / "0203" / f"{uuid.uuid4()}.png", size=(1152, 864))

    _save_img(month / "0204" / "封面.jpg", size=(2360, 1640))

    (month / "0205").mkdir(parents=True)

    full = polish.scan(month)
    assert full["summary"] == {"total": 5, "ready": 1, "done": 3, "no_raw": 1}
    assert [x["name"] for x in full["ready"]] == ["0204"]
    assert full["ready"][0]["raw_dimensions"] == [2360, 1640]
    done_kinds = {x["name"]: x["polished_kind"] for x in full["done"]}
    assert done_kinds == {"0201": "agy", "0202": "chatgpt", "0203": "chatgpt"}
    assert [x["name"] for x in full["no_raw"]] == ["0205"]

    rng = polish.scan(month, dates=["0202-0205"])
    assert rng["summary"] == {"total": 4, "ready": 1, "done": 2, "no_raw": 1}

    comma = polish.scan(month, dates=["0201,0204"])
    assert [x["name"] for x in comma["done"]] == ["0201"]
    assert [x["name"] for x in comma["ready"]] == ["0204"]

    incl = polish.scan(month, include_chatgpt=True)
    assert incl["summary"] == {"total": 5, "ready": 3, "done": 1, "no_raw": 1}
    assert [x["name"] for x in incl["ready"]] == ["0202", "0203", "0204"]
    assert [x["name"] for x in incl["done"]] == ["0201"]


def test_scan_single_episode_dir(tmp_path):
    ep = tmp_path / "2027.02" / "0204"
    _save_img(ep / "封面.jpg", size=(1600, 1200))
    res = polish.scan(ep)
    assert res["summary"] == {"total": 1, "ready": 1, "done": 0, "no_raw": 0}
    assert res["ready"][0]["name"] == "0204"


def test_finalize_exact_4_3_jpeg_saves_png_and_sha256(tmp_path):
    ep = tmp_path / "2027.02" / "0201"
    ep.mkdir(parents=True)
    src = _save_img(tmp_path / "gen.jpg", size=(1152, 864), color=(180, 90, 20), fmt="JPEG")

    res = polish.finalize(ep, src)
    dest = Path(res["dest"])
    assert dest.name == "封面_polished.png"
    assert res["source_dimensions"] == [1152, 864]
    assert res["dimensions"] == [1152, 864]
    assert res["cropped"] is False
    assert res["overwritten"] is False
    assert res["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
    with Image.open(dest) as im:
        assert im.format == "PNG"
        assert im.size == (1152, 864)


def test_finalize_non_4_3_center_crops_wide_and_tall(tmp_path):
    ep_wide = tmp_path / "0201"
    ep_wide.mkdir()
    wide_src = _save_img(tmp_path / "wide.png", size=(1600, 900))
    res_wide = polish.finalize(ep_wide, wide_src)
    assert res_wide["dimensions"] == [1200, 900]
    assert res_wide["cropped"] is True

    ep_tall = tmp_path / "0202"
    ep_tall.mkdir()
    tall_src = _save_img(tmp_path / "tall.png", size=(1200, 1600))
    res_tall = polish.finalize(ep_tall, tall_src)
    assert res_tall["dimensions"] == [1200, 900]
    assert res_tall["cropped"] is True


def test_finalize_refuses_overwrite_without_force_and_allows_with_force(tmp_path):
    ep = tmp_path / "0201"
    ep.mkdir()
    src1 = _save_img(tmp_path / "s1.jpg", size=(1152, 864), color=(10, 20, 30))
    src2 = _save_img(tmp_path / "s2.jpg", size=(1152, 864), color=(200, 150, 40))

    r1 = polish.finalize(ep, src1)
    assert polish.main(["finalize", str(ep), "--source", str(src2)]) == 2

    r2 = polish.finalize(ep, src2, force=True)
    assert r2["overwritten"] is True
    assert r2["sha256"] != r1["sha256"]


def test_finalize_rejects_small_missing_and_corrupt_sources(tmp_path):
    ep = tmp_path / "0201"
    ep.mkdir()
    small = _save_img(tmp_path / "small.jpg", size=(640, 480))
    with pytest.raises(polish.PolishError, match="too small"):
        polish.finalize(ep, small)

    with pytest.raises(polish.PolishError, match="does not exist"):
        polish.finalize(ep, tmp_path / "missing.jpg")

    corrupt = tmp_path / "corrupt.jpg"
    corrupt.write_bytes(b"not an image at all")
    with pytest.raises(polish.PolishError, match="Cannot read image"):
        polish.finalize(ep, corrupt)


def test_compare_single_and_multipage(tmp_path):
    empty = tmp_path / "empty_month"
    (empty / "0201").mkdir(parents=True)
    with pytest.raises(polish.PolishError, match="No directories"):
        polish.compare(empty)

    month = tmp_path / "2027.02"
    for day in range(1, 9):
        d = month / f"02{day:02d}"
        _save_img(d / "封面.jpg", size=(1600, 900), color=(day * 20, 40, 40))
        _save_img(d / "封面_polished.png", size=(1152, 864), color=(40, day * 20, 80))

    out_multi = tmp_path / "sheets" / "grid.jpg"
    res = polish.compare(month, out=out_multi, cell_width=320, rows_per_page=6)
    assert res["count"] == 8
    assert len(res["pages"]) == 2
    assert Path(res["pages"][0]).name == "grid_01.jpg"
    assert Path(res["pages"][1]).name == "grid_02.jpg"
    with Image.open(res["pages"][0]) as p1, Image.open(res["pages"][1]) as p2:
        assert p1.width == p2.width == 320 * 2 + polish.CELL_PAD * 3
        assert p1.height > p2.height > 0

    single_out = tmp_path / "single.jpg"
    s_res = polish.compare(month / "0201", out=single_out, cell_width=320)
    assert s_res["pages"] == [str(single_out.resolve())]
    assert single_out.is_file() and single_out.stat().st_size > 0


def test_bili_upload_plan_recognizes_cover_polished_png(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node not installed")

    month = tmp_path / "2027.02"
    ep = month / "0201"
    ep.mkdir(parents=True)
    (ep / "0201_bgm.mp4").write_bytes(b"0" * 1024)
    (ep / "标题.txt").write_text("和平精英大战场测试标题\n", encoding="utf-8")
    _save_img(ep / "封面.jpg", size=(1200, 900))

    cmd = [
        "node",
        str(ROOT / "scripts" / "bili_upload.mjs"),
        "--root",
        str(month),
        "--dirs",
        "0201",
        "--plan",
        "--json",
    ]
    raw_proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True)
    raw_plan = json.loads(raw_proc.stdout)
    assert raw_plan["targets"][0]["coverKind"] == "raw"
    assert Path(raw_plan["targets"][0]["coverPath"]).name == "封面.jpg"

    _save_img(ep / "封面_polished.png", size=(1152, 864))
    pol_proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True)
    pol_plan = json.loads(pol_proc.stdout)
    assert pol_plan["targets"][0]["coverKind"] == "polished"
    assert Path(pol_plan["targets"][0]["coverPath"]).name == "封面_polished.png"
