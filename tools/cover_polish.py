"""AGY cover-polishing helpers. Run ``python tools/cover_polish.py --help``.

Handles monthly directory scanning, 4:3 center-cropping + PNG atomic finalization
into ``封面_polished.png``, and side-by-side raw-vs-polished comparison sheets.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid
import warnings

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
RAW_COVER_NAMES = ("封面.jpg", "封面.jpeg", "封面.png")
POLISHED_NAME = "封面_polished.png"
CHATGPT_NAME = "封面_chatgpt.png"
UUID_PNG_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png$",
    re.I,
)
DATE_DIR_RE = re.compile(r"^\d{4}$")
RANGE_RE = re.compile(r"^(\d+)-(\d+)$")

TARGET_RATIO = 4 / 3
RATIO_TOLERANCE = 0.015
DEFAULT_MIN_WIDTH = 960
DEFAULT_MIN_HEIGHT = 720
MAX_PAGE_PIXELS = 40_000_000
COMPARE_ROWS_PER_PAGE = 6
DEFAULT_COMPARE_CELL_WIDTH = 560
LABEL_HEIGHT = 36
CELL_PAD = 16
BACKGROUND = (24, 24, 28)


class PolishError(ValueError):
    """User-actionable error during cover polish scanning, finalization, or compare."""


def expand_date_specs(specs: list[str] | None) -> list[str]:
    """Expand date tokens (space/comma-separated items or zero-padded ranges like 0201-0210)."""
    if not specs:
        return []
    expanded: list[str] = []
    seen: set[str] = set()
    for raw in specs:
        for token in str(raw).split(","):
            item = token.strip()
            if not item:
                continue
            range_match = RANGE_RE.fullmatch(item)
            if range_match:
                start_str, end_str = range_match[1], range_match[2]
                start_num, end_num = int(start_str), int(end_str)
                if end_num < start_num:
                    raise PolishError(f"Invalid date range (end before start): {item!r}")
                if end_num - start_num > 200:
                    raise PolishError(f"Date range too large (> 200 items): {item!r}")
                width = len(start_str)
                for val in range(start_num, end_num + 1):
                    name = str(val).zfill(width)
                    if name not in seen:
                        seen.add(name)
                        expanded.append(name)
            else:
                if "-" in item:
                    raise PolishError(f"Invalid date range token: {item!r}")
                if item not in seen:
                    seen.add(item)
                    expanded.append(item)
    return expanded


def find_raw_cover(video_dir: Path) -> Path | None:
    """Return the first existing raw cover file in priority order, or None."""
    for name in RAW_COVER_NAMES:
        candidate = video_dir / name
        if candidate.is_file():
            return candidate.resolve()
    return None


def find_polished_covers(video_dir: Path) -> list[dict]:
    """List polished cover artifacts sorted by mtime descending."""
    items: list[dict] = []
    for entry in video_dir.iterdir():
        if not entry.is_file():
            continue
        name = entry.name
        if name == POLISHED_NAME:
            kind = "agy"
        elif name == CHATGPT_NAME or UUID_PNG_RE.fullmatch(name):
            kind = "chatgpt"
        else:
            continue
        items.append(
            dict(
                name=name,
                path=str(entry.resolve()),
                kind=kind,
                mtime=entry.stat().st_mtime,
            )
        )
    return sorted(items, key=lambda it: (it["mtime"], it["name"]), reverse=True)


def resolve_episode_dirs(target: str | Path, dates: list[str] | None = None) -> tuple[Path, list[Path]]:
    """Resolve a month root (or single episode dir) and ordered episode directories."""
    root = Path(target).resolve()
    if not root.is_dir():
        raise PolishError(f"Target directory does not exist: {root}")
    if dates:
        names = expand_date_specs(dates)
        if not names:
            raise PolishError("--dates produced no directory names")
        dirs: list[Path] = []
        for name in names:
            ep_dir = root / name
            if not ep_dir.is_dir():
                raise PolishError(f"Requested episode directory does not exist: {ep_dir}")
            dirs.append(ep_dir.resolve())
        return root, dirs

    children = sorted(
        (p.resolve() for p in root.iterdir() if p.is_dir() and DATE_DIR_RE.fullmatch(p.name)),
        key=lambda p: p.name,
    )
    if children:
        return root, children
    return root.parent, [root]


def sha256_file(path: Path) -> str:
    """Compute hex SHA256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _load_rgb_image(path: Path) -> Image.Image:
    """Open and fully decode an image file into RGB, guarding against corruption/bombs."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                im.load()
                return im.convert("RGB")
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise PolishError(f"Cannot read image {path}: {exc}") from exc


def center_crop_to_ratio(
    img: Image.Image,
    target_ratio: float = TARGET_RATIO,
    tol: float = RATIO_TOLERANCE,
) -> tuple[Image.Image, bool]:
    """Center-crop image to target aspect ratio unless already within tolerance."""
    w, h = img.size
    if w <= 0 or h <= 0:
        raise PolishError(f"Invalid image dimensions: {w}x{h}")
    ratio = w / h
    if abs(ratio - target_ratio) <= tol:
        return img, False
    if ratio > target_ratio:
        nw = max(1, int(round(h * target_ratio)))
        x0 = (w - nw) // 2
        return img.crop((x0, 0, x0 + nw, h)), True
    nh = max(1, int(round(w / target_ratio)))
    y0 = (h - nh) // 2
    return img.crop((0, y0, w, y0 + nh)), True


def _load_font(size: int = 18):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("msyh.ttc", "arial.ttf"):
        try:
            return ImageFont.truetype(str(fonts / name), size)
        except OSError:
            pass
    return ImageFont.load_default()


def scan(
    target_dir: str | Path,
    dates: list[str] | None = None,
    include_chatgpt: bool = False,
) -> dict:
    """Scan episode directories and classify into ready, done, and no_raw."""
    root, dirs = resolve_episode_dirs(target_dir, dates)
    ready: list[dict] = []
    done: list[dict] = []
    no_raw: list[dict] = []

    for ep_dir in dirs:
        raw = find_raw_cover(ep_dir)
        polished = find_polished_covers(ep_dir)
        agy = next((p for p in polished if p["kind"] == "agy"), None)
        newest = polished[0] if polished else None

        if raw is None:
            no_raw.append(
                dict(
                    name=ep_dir.name,
                    dir=str(ep_dir),
                    polished_path=newest["path"] if newest else None,
                    polished_kind=newest["kind"] if newest else None,
                )
            )
            continue

        if agy is not None or (not include_chatgpt and newest is not None):
            chosen = agy if agy is not None else newest
            done.append(
                dict(
                    name=ep_dir.name,
                    dir=str(ep_dir),
                    raw_cover=str(raw),
                    polished_path=chosen["path"],
                    polished_kind=chosen["kind"],
                )
            )
            continue

        with _load_rgb_image(raw) as raw_img:
            raw_dims = [raw_img.width, raw_img.height]
        ready.append(
            dict(
                name=ep_dir.name,
                dir=str(ep_dir),
                raw_cover=str(raw),
                raw_dimensions=raw_dims,
                dest=str((ep_dir / POLISHED_NAME).resolve()),
                existing_chatgpt=newest["path"] if newest else None,
            )
        )

    return dict(
        root=str(root),
        include_chatgpt=include_chatgpt,
        summary=dict(
            total=len(dirs),
            ready=len(ready),
            done=len(done),
            no_raw=len(no_raw),
        ),
        ready=ready,
        done=done,
        no_raw=no_raw,
    )


def finalize(
    video_dir: str | Path,
    source: str | Path,
    force: bool = False,
    min_width: int = DEFAULT_MIN_WIDTH,
    min_height: int = DEFAULT_MIN_HEIGHT,
) -> dict:
    """Validate, center-crop to 4:3, and atomically write ``封面_polished.png``."""
    ep_dir = Path(video_dir).resolve()
    if not ep_dir.is_dir():
        raise PolishError(f"Video directory does not exist: {ep_dir}")
    src = Path(source).resolve()
    if not src.is_file():
        raise PolishError(f"Source image does not exist: {src}")

    dest = ep_dir / POLISHED_NAME
    overwritten = dest.exists()
    if overwritten and not force:
        raise PolishError(f"Polished cover already exists; pass --force to overwrite: {dest}")

    rgb = _load_rgb_image(src)
    try:
        src_dims = [rgb.width, rgb.height]
        cropped_img, was_cropped = center_crop_to_ratio(rgb)
        try:
            cw, ch = cropped_img.size
            if rgb.width < min_width or rgb.height < min_height or cw < min_width or ch < min_height:
                raise PolishError(
                    f"Image too small for final cover (source {rgb.width}x{rgb.height}, "
                    f"4:3 cropped {cw}x{ch}; minimum required {min_width}x{min_height})"
                )

            tmp = ep_dir / f".{POLISHED_NAME}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
            try:
                cropped_img.save(tmp, format="PNG")
                os.replace(tmp, dest)
            except BaseException:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                raise
        finally:
            if cropped_img is not rgb:
                cropped_img.close()
    finally:
        rgb.close()

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(dest) as check:
                check.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PolishError(f"Written PNG verification failed for {dest}: {exc}") from exc

    return dict(
        dest=str(dest.resolve()),
        source=str(src),
        source_dimensions=src_dims,
        dimensions=[cw, ch],
        cropped=was_cropped,
        size_bytes=dest.stat().st_size,
        sha256=sha256_file(dest),
        overwritten=overwritten,
    )


def _save_compare_image(canvas: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.casefold() in {".jpg", ".jpeg"}:
        canvas.save(path, format="JPEG", quality=92)
    else:
        canvas.save(path)


def compare(
    target_dir: str | Path,
    dates: list[str] | None = None,
    out: str | Path | None = None,
    cell_width: int = DEFAULT_COMPARE_CELL_WIDTH,
    rows_per_page: int = COMPARE_ROWS_PER_PAGE,
) -> dict:
    """Render side-by-side raw vs polished 4:3 comparison contact sheet(s)."""
    if cell_width < 120 or cell_width > 2400:
        raise PolishError(f"--cell-width must be between 120 and 2400, got {cell_width}")
    if rows_per_page < 1 or rows_per_page > 30:
        raise PolishError(f"--rows-per-page must be between 1 and 30, got {rows_per_page}")

    _, dirs = resolve_episode_dirs(target_dir, dates)
    pairs: list[tuple[Path, Path, dict]] = []
    for ep_dir in dirs:
        raw = find_raw_cover(ep_dir)
        polished = find_polished_covers(ep_dir)
        if raw is None or not polished:
            continue
        chosen = next((p for p in polished if p["kind"] == "agy"), polished[0])
        pairs.append((ep_dir, raw, chosen))

    if not pairs:
        raise PolishError("No directories with both raw and polished covers found")

    cell_height = int(round(cell_width / TARGET_RATIO))
    page_w = cell_width * 2 + CELL_PAD * 3
    max_page_h = (cell_height + LABEL_HEIGHT) * min(rows_per_page, len(pairs)) + CELL_PAD * (
        min(rows_per_page, len(pairs)) + 1
    )
    if page_w * max_page_h > MAX_PAGE_PIXELS:
        raise PolishError(
            f"Requested page pixel count ({page_w}x{max_page_h}) exceeds limit {MAX_PAGE_PIXELS}"
        )

    chunks = [pairs[i : i + rows_per_page] for i in range(0, len(pairs), rows_per_page)]
    total_pages = len(chunks)

    if out is not None:
        out_path = Path(out).resolve()
        if not out_path.suffix:
            out_path = out_path.with_suffix(".jpg")
        page_paths = (
            [out_path]
            if total_pages == 1
            else [
                out_path.with_name(f"{out_path.stem}_{idx:02d}{out_path.suffix}")
                for idx in range(1, total_pages + 1)
            ]
        )
    else:
        run_dir = (
            ROOT
            / "output"
            / "cover_polish_review"
            / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        )
        page_paths = [run_dir / f"compare_{idx:02d}.jpg" for idx in range(1, total_pages + 1)]

    font = _load_font(18)
    for chunk, page_path in zip(chunks, page_paths):
        page_h = (cell_height + LABEL_HEIGHT) * len(chunk) + CELL_PAD * (len(chunk) + 1)
        canvas = Image.new("RGB", (page_w, page_h), BACKGROUND)
        draw = ImageDraw.Draw(canvas)
        try:
            for row_idx, (ep_dir, raw_path, pol) in enumerate(chunk):
                y = CELL_PAD + row_idx * (cell_height + LABEL_HEIGHT + CELL_PAD)
                left_label = f"{ep_dir.name} | RAW ({raw_path.name})"
                right_label = f"{ep_dir.name} | POLISHED ({pol['name']})"

                with _load_rgb_image(raw_path) as raw_img:
                    cropped_raw, _ = center_crop_to_ratio(raw_img)
                    resized_raw = cropped_raw.resize((cell_width, cell_height), Image.Resampling.LANCZOS)
                    if cropped_raw is not raw_img:
                        cropped_raw.close()
                    canvas.paste(resized_raw, (CELL_PAD, y + LABEL_HEIGHT))
                    resized_raw.close()

                with _load_rgb_image(Path(pol["path"])) as pol_img:
                    cropped_pol, _ = center_crop_to_ratio(pol_img)
                    resized_pol = cropped_pol.resize((cell_width, cell_height), Image.Resampling.LANCZOS)
                    if cropped_pol is not pol_img:
                        cropped_pol.close()
                    canvas.paste(resized_pol, (CELL_PAD * 2 + cell_width, y + LABEL_HEIGHT))
                    resized_pol.close()

                draw.text((CELL_PAD + 4, y + 8), left_label, fill=(225, 225, 230), font=font)
                draw.text(
                    (CELL_PAD * 2 + cell_width + 4, y + 8),
                    right_label,
                    fill=(120, 255, 160),
                    font=font,
                )
            _save_compare_image(canvas, page_path)
        finally:
            canvas.close()

    return dict(
        count=len(pairs),
        pages=[str(p.resolve()) for p in page_paths],
        entries=[
            dict(name=ep_dir.name, raw=str(raw_path), polished=pol["path"])
            for ep_dir, raw_path, pol in pairs
        ],
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    scan_p = sub.add_parser("scan", help="Scan episode directories for pending/done cover polish states")
    scan_p.add_argument("target_dir", type=Path)
    scan_p.add_argument("--dates", nargs="+", default=None, help="Optional MMDD list/ranges (e.g. 0201-0205)")
    scan_p.add_argument(
        "--include-chatgpt",
        action="store_true",
        help="Treat directories that only have ChatGPT polished covers as ready for AGY polish",
    )

    fin_p = sub.add_parser("finalize", help="Validate, center-crop 4:3, and save 封面_polished.png")
    fin_p.add_argument("video_dir", type=Path)
    fin_p.add_argument("--source", type=Path, required=True, help="Generated image file path")
    fin_p.add_argument("--force", action="store_true", help="Overwrite existing 封面_polished.png")
    fin_p.add_argument("--min-width", type=int, default=DEFAULT_MIN_WIDTH)
    fin_p.add_argument("--min-height", type=int, default=DEFAULT_MIN_HEIGHT)

    cmp_p = sub.add_parser("compare", help="Build side-by-side raw vs polished 4:3 comparison sheet(s)")
    cmp_p.add_argument("target_dir", type=Path)
    cmp_p.add_argument("--dates", nargs="+", default=None, help="Optional MMDD list/ranges")
    cmp_p.add_argument("--out", type=Path, default=None, help="Optional output image path")
    cmp_p.add_argument("--cell-width", type=int, default=DEFAULT_COMPARE_CELL_WIDTH)
    cmp_p.add_argument("--rows-per-page", type=int, default=COMPARE_ROWS_PER_PAGE)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        result = {"scan": scan, "finalize": finalize, "compare": compare}[command](**args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (PolishError, OSError, ValueError) as exc:
        print(f"cover_polish: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
