"""Manual cover review. Run ``python tools/cover_review.py --help``.

No model calls, scoring, source edits, or image re-encoding during selection.
Shortlist cells are 860 x 600 pixels (two columns, up to six cells/page).
JSON paths are absolute; all review artifacts live in a new run directory.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import uuid
import warnings

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(r"cover_(\d+)_p(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)s\.jpg", re.I)
COVER_NAMES = {"封面.jpg", "封面.jpeg", "封面.png"}
MAX_PAGE_PIXELS = 40_000_000
LABEL_HEIGHT = 36
BACKGROUND = (28, 28, 28)


class ReviewError(ValueError):
    """A user-actionable input or file error."""


def video_directory(value: str | Path) -> Path:
    path = Path(value).resolve()
    if not path.is_dir():
        raise ReviewError(f"Video directory does not exist: {path}")
    return path


def candidates(video: Path) -> list[dict]:
    folder = video / "cover_candidates"
    if not folder.is_dir():
        raise ReviewError(f"Candidate directory does not exist: {folder}")
    result = []
    for path in sorted(folder.iterdir()):
        match = PATTERN.fullmatch(path.name)
        if not path.is_file():
            continue
        if not match:
            if path.suffix.casefold() in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".avif"}:
                raise ReviewError(f"Unrecognized candidate image name: {path.name}; expected cover_<rank>_p<prob>_<time>s.jpg")
            continue
        rank, probability, time = int(match[1]), float(match[2]), float(match[3])
        if rank < 1 or not math.isfinite(time) or not 0 <= probability <= 1:
            raise ReviewError(f"Invalid candidate rank/probability/time: {path.name}")
        result.append(dict(rank=rank, time=time, probability=probability, source=str(path.resolve())))
    if not result:
        raise ReviewError(f"No candidates matching cover_<rank>_p<prob>_<time>s.jpg in {folder}")
    return sorted(result, key=lambda item: (item["time"], item["rank"], item["source"]))


def choose(items: list[dict], ranks: list[int]) -> list[dict]:
    if not ranks or any(rank < 1 for rank in ranks):
        raise ReviewError("Ranks must be positive integers")
    if len(set(ranks)) != len(ranks):
        raise ReviewError("Repeated requested rank; specify each rank once")
    selected = []
    for rank in ranks:
        matches = [item for item in items if item["rank"] == rank]
        if not matches:
            raise ReviewError(f"Rank {rank} does not exist")
        if len(matches) != 1:
            raise ReviewError(f"Ambiguous rank {rank}: {len(matches)} candidate files")
        selected.append(matches[0])
    return selected


def review_date(video: Path, explicit: str | None = None) -> date:
    try:
        if explicit is not None:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", explicit):
                raise ValueError("expected YYYY-MM-DD")
            return date.fromisoformat(explicit)
        if not re.fullmatch(r"\d{4}\.\d{2}", video.parent.name) or not re.fullmatch(r"\d{4}", video.name):
            raise ValueError("expected YYYY.MM/MMDD directory layout")
        year, month = map(int, video.parent.name.split("."))
        if int(video.name[:2]) != month:
            raise ValueError("MMDD month differs from YYYY.MM")
        return date(year, month, int(video.name[2:]))
    except ValueError as exc:
        raise ReviewError(f"Cannot determine review date: {exc}; use --date YYYY-MM-DD") from exc


def font(size: int = 20):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("msyh.ttc", "arial.ttf"):
        try:
            return ImageFont.truetype(str(fonts / name), size)
        except OSError:
            pass
    return ImageFont.load_default()


def load_image(path: str | Path, *, jpeg: bool = False) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                if jpeg and image.format != "JPEG":
                    raise ReviewError(f"Expected JPEG: {path}")
                image.verify()
            with Image.open(path) as image:
                image.load()
                return image.convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ReviewError(f"Cannot read image {path}: {exc}") from exc


def paste_fit(canvas: Image.Image, image: Image.Image, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Fit the entire source into box, centered, without crop or distortion."""
    x, y, width, height = box
    fitted = image.copy()
    fitted.thumbnail((width, height), Image.Resampling.LANCZOS)
    left, top = x + (width - fitted.width) // 2, y + (height - fitted.height) // 2
    canvas.paste(fitted, (left, top))
    bounds = (left, top, fitted.width, fitted.height)
    fitted.close()
    return bounds


def validate_layout(per_page: int, columns: int, cell_width: int, cell_height: int) -> None:
    if not 1 <= per_page <= 120:
        raise ReviewError("--per-page must be between 1 and 120")
    if not 1 <= columns <= 12:
        raise ReviewError("--columns must be between 1 and 12")
    if not 120 <= cell_width <= 1920:
        raise ReviewError("--cell-width must be between 120 and 1920")
    pixels = columns * cell_width * math.ceil(per_page / columns) * cell_height
    if pixels > MAX_PAGE_PIXELS:
        raise ReviewError(f"Page exceeds {MAX_PAGE_PIXELS:,} pixel safety limit; reduce layout options")


def new_run(output: str | Path | None, day: date) -> Path:
    root = Path(output).resolve() if output is not None else ROOT / ".dsh" / "tmp" / "cover_review" / day.isoformat()
    root.mkdir(parents=True, exist_ok=True)
    run = root / ("run_" + datetime.now().strftime("%H%M%S") + "_" + uuid.uuid4().hex)
    run.mkdir()  # Never reuse a run or overwrite an existing artifact.
    return run


def write_json(path: Path, value) -> None:
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def save_sheet(canvas: Image.Image, path: Path) -> None:
    with path.open("xb") as handle:
        canvas.save(handle, format="JPEG", quality=92)
    canvas.close()


def pages(items: list[dict], run: Path, *, prefix: str, per_page: int,
          columns: int, cell_width: int, cell_height: int) -> list[str]:
    validate_layout(per_page, columns, cell_width, cell_height)
    paths = []
    label_font = font()
    for start in range(0, len(items), per_page):
        batch = items[start:start + per_page]
        sheet = Image.new("RGB", (columns * cell_width, math.ceil(len(batch) / columns) * cell_height), BACKGROUND)
        draw = ImageDraw.Draw(sheet)
        for index, item in enumerate(batch):
            x, y = index % columns * cell_width, index // columns * cell_height
            with load_image(item["source"], jpeg=True) as image:
                paste_fit(sheet, image, (x, y + LABEL_HEIGHT, cell_width, cell_height - LABEL_HEIGHT))
            label = f"Rank {item['rank']} | {item['time']:g}s"
            draw.text((x + 8, y + 7), label, fill="white", font=label_font)
        path = run / f"{prefix}_{start // per_page + 1:03d}.jpg"
        save_sheet(sheet, path)
        paths.append(str(path))
    return paths


def month_day_dir(parent: Path, day: date) -> Path | None:
    """Resolve a sibling day folder under `<YYYY.MM>` or the unpadded `<YYYY.M>`; None when absent."""
    for name in (day.strftime("%Y.%m"), f"{day.year}.{day.month}"):
        folder = parent / name / day.strftime("%m%d")
        if folder.is_dir():
            return folder
    return None


def history(video: Path, day: date, run: Path) -> list[dict]:
    """Inspect exactly seven calendar days, including adjacent month/year dirs."""
    entries = []
    sheet = Image.new("RGB", (3 * 360, 3 * 256), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    label_font = font(18)
    for offset in range(1, 8):
        previous = day - timedelta(days=offset)
        folder = month_day_dir(video.parent.parent, previous)
        found = sorted((p for p in folder.iterdir() if p.name.casefold() in COVER_NAMES and p.is_file()),
                       key=lambda p: p.name) if folder is not None else []
        entry = dict(date=previous.isoformat(), days_ago=offset, recent=offset <= 2,
                     status="missing", source=None)
        x, y = (offset - 1) % 3 * 360, (offset - 1) // 3 * 256
        color = "#ffcc55" if offset <= 2 else "white"
        label = f"{previous.isoformat()} | D-{offset}" + (" | RECENT" if offset <= 2 else "")
        draw.text((x + 6, y + 6), label, fill=color, font=label_font)
        if len(found) > 1:
            raise ReviewError(f"Ambiguous historical covers in {folder}: {[p.name for p in found]}")
        if found:
            with load_image(found[0]) as image:
                paste_fit(sheet, image, (x, y + LABEL_HEIGHT, 360, 256 - LABEL_HEIGHT))
            entry.update(status="present", source=str(found[0].resolve()))
        else:
            draw.text((x + 12, y + 110), "MISSING COVER", fill=color, font=label_font)
        if offset <= 2:
            draw.rectangle((x, y, x + 359, y + 255), outline=color, width=3)
        entries.append(entry)
    save_sheet(sheet, run / "history.jpg")
    return entries


def overview(video_dir, *, output_dir=None, per_page=30, columns=5, cell_width=360, date_override=None) -> Path:
    video = video_directory(video_dir)
    day = review_date(video, date_override)
    height = round(cell_width * 250 / 360) + LABEL_HEIGHT
    validate_layout(per_page, columns, cell_width, height)
    items = candidates(video)
    run = new_run(output_dir, day)
    paths = pages(items, run, prefix="overview", per_page=per_page, columns=columns,
                  cell_width=cell_width, cell_height=height)
    write_json(run / "index.json", items)
    past = history(video, day, run)
    write_json(run / "review.json", dict(video_dir=str(video), date=day.isoformat(), pages=paths,
               candidate_count=len(items), history_image=str(run / "history.jpg"), history=past,
               missing_previous_two_days=[entry["date"] for entry in past[:2] if entry["status"] == "missing"]))
    return run


def shortlist(video_dir, ranks: list[int], *, output_dir=None) -> Path:
    video = video_directory(video_dir)
    selected = choose(candidates(video), ranks)
    try:
        day = review_date(video)
    except ReviewError:
        day = date.today()
    run = new_run(output_dir, day)
    paths = pages(selected, run, prefix="shortlist", per_page=6, columns=2, cell_width=860, cell_height=600)
    write_json(run / "shortlist.json", dict(video_dir=str(video), ranks=ranks, candidates=selected, pages=paths,
               cell_width=860, cell_height=600, columns=2, per_page=6))
    return run


def select(video_dir, rank: int) -> dict:
    video = video_directory(video_dir)
    item = choose(candidates(video), [rank])[0]
    existing = [path for path in video.iterdir() if path.name.casefold() in COVER_NAMES]
    if existing:
        raise ReviewError(f"Cover already exists; refusing to overwrite: {existing[0]}")
    source = Path(item["source"])
    # Validate and copy the same immutable byte snapshot, even if the file changes later.
    data = source.read_bytes()
    with load_image(io.BytesIO(data), jpeg=True) as image:
        dimensions = list(image.size)
    digest = hashlib.sha256(data).hexdigest()
    dest = video / "封面.jpg"
    with dest.open("xb") as handle:
        handle.write(data)
    actual = hashlib.sha256(dest.read_bytes()).hexdigest()
    if actual != digest:
        raise ReviewError(f"SHA256 verification failed for {dest}; output preserved for inspection")
    return dict(source=str(source), dest=str(dest), dimensions=dimensions, sha256=actual)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    overview_parser = sub.add_parser("overview", help="Review all candidates in time order and seven previous days")
    overview_parser.add_argument("video_dir", type=Path)
    overview_parser.add_argument("--output-dir", type=Path)
    overview_parser.add_argument("--per-page", type=int, default=30)
    overview_parser.add_argument("--columns", type=int, default=5)
    overview_parser.add_argument("--cell-width", type=int, default=360)
    overview_parser.add_argument("--date", dest="date_override", help="Override review date (YYYY-MM-DD)")
    short = sub.add_parser("shortlist", help="Review exact ranks; two columns of 860x600 cells, six/page")
    short.add_argument("video_dir", type=Path)
    short.add_argument("--ranks", type=int, nargs="+", required=True)
    short.add_argument("--output-dir", type=Path)
    selection = sub.add_parser("select", help="Copy one verified original JPEG to a new cover")
    selection.add_argument("video_dir", type=Path)
    selection.add_argument("--rank", type=int, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        result = {"overview": overview, "shortlist": shortlist, "select": select}[command](**args)
        print(json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result))
        return 0
    except (ReviewError, OSError, ValueError) as exc:
        print(f"cover_review: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
