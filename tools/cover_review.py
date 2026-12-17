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
CLUSTER_TOKEN = re.compile(r"^[cC]?(\d+)$")
COVER_NAMES = {"封面.jpg", "封面.jpeg", "封面.png"}
MAX_PAGE_PIXELS = 40_000_000
LABEL_HEIGHT = 36
BACKGROUND = (28, 28, 28)
DEFAULT_OVERVIEW_PER_PAGE = 20
DEFAULT_OVERVIEW_COLUMNS = 4
DEFAULT_OVERVIEW_CELL_WIDTH = 480
DEFAULT_CLUSTER_GAP = 0.5
DEFAULT_CLUSTER_MAX_SPAN = 1.0
MISSILE_WEEKDAY_PRIORITY = (5, 4, 6, 3, 2, 1, 0)  # Sat > Fri > Sun > Thu > Wed > Tue > Mon
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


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


def load_manifest_segments(video: Path) -> tuple[str | None, list[dict]]:
    """Load optional sibling `<video.name>.json` segment list; returns (None, []) when absent."""
    manifest_path = video / f"{video.name}.json"
    if not manifest_path.is_file():
        return None, []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewError(f"Cannot read manifest {manifest_path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("segments", []), list):
        raise ReviewError(f"Invalid manifest schema in {manifest_path}")
    return str(manifest_path.resolve()), data.get("segments", [])


def missile_flight_windows(segments: list[dict]) -> list[dict]:
    """Extract output-timeline flight windows (start_sec -> missile_ocr_end_sec) from missile segments."""
    windows: list[dict] = []
    for idx, seg in enumerate(segments, start=1):
        if not isinstance(seg, dict) or seg.get("type") != "missile":
            continue
        out = seg.get("output")
        if not isinstance(out, dict):
            continue
        try:
            start_sec = float(out["start_sec"])
            end_sec = float(out["end_sec"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(start_sec) and math.isfinite(end_sec)) or end_sec < start_sec:
            continue
        ocr_end = seg.get("missile_ocr_end_sec")
        if isinstance(ocr_end, (int, float)) and math.isfinite(float(ocr_end)) and float(ocr_end) >= start_sec:
            flight_end = min(float(ocr_end), end_sec)
        else:
            flight_end = end_sec
        windows.append(
            dict(
                segment=seg.get("segment", idx),
                start_sec=round(start_sec, 4),
                flight_end_sec=round(flight_end, 4),
                end_sec=round(end_sec, 4),
            )
        )
    return windows


def annotate_manifest_tags(items: list[dict], segments: list[dict]) -> tuple[list[dict], list[dict]]:
    """Annotate candidates with manifest segment type and M-FLY / M-HIT tags."""
    windows = missile_flight_windows(segments)
    other_spans: list[tuple[float, float, str]] = []
    for seg in segments:
        if not isinstance(seg, dict) or seg.get("type") == "missile":
            continue
        out = seg.get("output")
        if not isinstance(out, dict):
            continue
        try:
            s, e = float(out["start_sec"]), float(out["end_sec"])
        except (KeyError, TypeError, ValueError):
            continue
        seg_type = str(seg.get("type") or "")
        if math.isfinite(s) and math.isfinite(e) and seg_type:
            other_spans.append((s, e, seg_type))

    eps = 1e-6
    tagged: list[dict] = []
    for raw in items:
        item = dict(raw)
        t = item["time"]
        seg_type = None
        seg_tag = None
        is_flight = False
        for w in windows:
            if w["start_sec"] - eps <= t <= w["end_sec"] + eps:
                seg_type = "missile"
                if t <= w["flight_end_sec"] + eps:
                    seg_tag = "M-FLY"
                    is_flight = True
                else:
                    seg_tag = "M-HIT"
                break
        if seg_type is None:
            for s, e, st in other_spans:
                if s - eps <= t <= e + eps:
                    seg_type = st
                    break
        item["segment_type"] = seg_type
        item["segment_tag"] = seg_tag
        item["missile_flight"] = is_flight
        tagged.append(item)
    return tagged, windows


def filter_missile_flight(items: list[dict], windows: list[dict]) -> list[dict]:
    if not windows:
        raise ReviewError("No missile segments found in manifest for --missile-flight")
    filtered = [item for item in items if item.get("missile_flight")]
    if not filtered:
        raise ReviewError("No candidates fall within missile flight windows")
    return filtered


def cluster_candidates(
    items: list[dict],
    *,
    gap: float = DEFAULT_CLUSTER_GAP,
    max_span: float = DEFAULT_CLUSTER_MAX_SPAN,
) -> tuple[list[dict], list[dict]]:
    """Group time-sorted candidates into action clusters and annotate each item with its cluster id."""
    if not math.isfinite(gap) or gap < 0:
        raise ReviewError("--cluster-gap must be a non-negative finite number")
    if not math.isfinite(max_span) or max_span < 0:
        raise ReviewError("--cluster-max-span must be a non-negative finite number")
    groups: list[list[dict]] = []
    eps = 1e-9
    for item in items:
        if (
            not groups
            or item["time"] - groups[-1][-1]["time"] > gap + eps
            or item["time"] - groups[-1][0]["time"] > max_span + eps
        ):
            groups.append([dict(item)])
        else:
            groups[-1].append(dict(item))
    width = max(2, len(str(len(groups))))
    annotated: list[dict] = []
    clusters: list[dict] = []
    for index, members in enumerate(groups, start=1):
        cid = f"C{index:0{width}d}"
        for member in members:
            member["cluster"] = cid
            annotated.append(member)
        rep = max(members, key=lambda it: (it["probability"], -it["rank"], -it["time"]))
        tags = sorted({m["segment_tag"] for m in members if m.get("segment_tag")})
        clusters.append(
            dict(
                cluster=cid,
                cluster_index=index,
                start_time=members[0]["time"],
                end_time=members[-1]["time"],
                count=len(members),
                representative=rep,
                ranks=[member["rank"] for member in members],
                segment_tags=tags,
                has_missile_flight="M-FLY" in tags,
                members=members,
            )
        )
    return annotated, clusters


def choose_clusters(clusters: list[dict], tokens: list[str]) -> tuple[list[str], list[dict]]:
    if not tokens:
        raise ReviewError("Clusters must be non-empty")
    by_index = {cluster["cluster_index"]: cluster for cluster in clusters}
    seen: set[int] = set()
    normalized: list[str] = []
    expanded: list[dict] = []
    for token in tokens:
        match = CLUSTER_TOKEN.fullmatch(token.strip())
        if not match or int(match[1]) < 1:
            raise ReviewError(f"Invalid cluster id: {token!r}; expected e.g. C01")
        idx = int(match[1])
        if idx in seen:
            raise ReviewError(f"Repeated requested cluster {token!r}; specify each cluster once")
        if idx not in by_index:
            last = clusters[-1]["cluster"] if clusters else "none"
            raise ReviewError(f"Cluster {token} does not exist (valid: C01..{last})")
        seen.add(idx)
        cluster = by_index[idx]
        normalized.append(cluster["cluster"])
        expanded.extend(cluster["members"])
    return normalized, expanded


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
        if not re.fullmatch(r"\d{4}\.\d{1,2}", video.parent.name) or not re.fullmatch(r"\d{4}", video.name):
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


def format_label(item: dict) -> str:
    cluster = item.get("cluster")
    cluster_count = item.get("cluster_count")
    tag = item.get("segment_tag")
    suffix = f" [{tag}]" if tag else ""
    if cluster and cluster_count is not None:
        return f"{cluster} | R{item['rank']} | {item['time']:g}s ({cluster_count}f){suffix}"
    if cluster:
        return f"{cluster} | R{item['rank']} | {item['time']:g}s{suffix}"
    return f"Rank {item['rank']} | {item['time']:g}s{suffix}"


def label_color(item: dict) -> str:
    tag = item.get("segment_tag")
    if tag == "M-FLY":
        return "#55eeff"
    if tag == "M-HIT":
        return "#ff9966"
    return "white"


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
            draw.text((x + 8, y + 7), format_label(item), fill=label_color(item), font=label_font)
        path = run / f"{prefix}_{start // per_page + 1:03d}.jpg"
        save_sheet(sheet, path)
        paths.append(str(path))
    return paths


def existing_covers(folder: Path | None) -> list[Path]:
    if folder is None or not folder.is_dir():
        return []
    return sorted(
        (p for p in folder.iterdir() if p.name.casefold() in COVER_NAMES and p.is_file()),
        key=lambda p: p.name,
    )


def month_day_dir(parent: Path, day: date) -> Path | None:
    """Resolve a sibling day folder under `<YYYY.MM>` or the unpadded `<YYYY.M>`; None when absent."""
    for name in (day.strftime("%Y.%m"), f"{day.year}.{day.month}"):
        folder = parent / name / day.strftime("%m%d")
        if folder.is_dir():
            return folder
    return None


def history(video: Path, day: date, run: Path) -> tuple[list[dict], list[dict]]:
    """Inspect D-1..D-7 and D+1..D+2 across adjacent month/year dirs in a 3x3 contact sheet."""
    past_entries = []
    future_entries = []
    sheet = Image.new("RGB", (3 * 360, 3 * 256), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    label_font = font(18)

    for offset in range(1, 8):
        previous = day - timedelta(days=offset)
        folder = month_day_dir(video.parent.parent, previous)
        found = existing_covers(folder)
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
        past_entries.append(entry)

    for idx, offset in enumerate((1, 2), start=7):
        upcoming = day + timedelta(days=offset)
        folder = month_day_dir(video.parent.parent, upcoming)
        found = existing_covers(folder)
        entry = dict(date=upcoming.isoformat(), days_ahead=offset, recent=True,
                     status="missing", source=None)
        x, y = idx % 3 * 360, idx // 3 * 256
        if len(found) > 1:
            raise ReviewError(f"Ambiguous historical covers in {folder}: {[p.name for p in found]}")
        if found:
            color = "#ffcc55"
            label = f"{upcoming.isoformat()} | D+{offset} | NEXT"
            draw.text((x + 6, y + 6), label, fill=color, font=label_font)
            with load_image(found[0]) as image:
                paste_fit(sheet, image, (x, y + LABEL_HEIGHT, 360, 256 - LABEL_HEIGHT))
            draw.rectangle((x, y, x + 359, y + 255), outline=color, width=3)
            entry.update(status="present", source=str(found[0].resolve()))
        else:
            color = "#888888"
            label = f"{upcoming.isoformat()} | D+{offset} | NEXT"
            draw.text((x + 6, y + 6), label, fill=color, font=label_font)
            draw.text((x + 12, y + 110), "NOT YET", fill=color, font=label_font)
        future_entries.append(entry)

    save_sheet(sheet, run / "history.jpg")
    return past_entries, future_entries


def overview(
    video_dir,
    *,
    output_dir=None,
    per_page=DEFAULT_OVERVIEW_PER_PAGE,
    columns=DEFAULT_OVERVIEW_COLUMNS,
    cell_width=DEFAULT_OVERVIEW_CELL_WIDTH,
    date_override=None,
    all_frames=False,
    cluster_gap=DEFAULT_CLUSTER_GAP,
    cluster_max_span=DEFAULT_CLUSTER_MAX_SPAN,
    missile_flight=False,
) -> Path:
    video = video_directory(video_dir)
    day = review_date(video, date_override)
    height = round(cell_width * 250 / 360) + LABEL_HEIGHT
    validate_layout(per_page, columns, cell_width, height)
    manifest_path, segments = load_manifest_segments(video)
    raw_items, windows = annotate_manifest_tags(candidates(video), segments)
    total_candidate_count = len(raw_items)
    flight_candidate_count = sum(1 for item in raw_items if item["missile_flight"])
    active_items = filter_missile_flight(raw_items, windows) if missile_flight else raw_items
    items, clusters = cluster_candidates(active_items, gap=cluster_gap, max_span=cluster_max_span)
    if all_frames:
        display_items = items
    else:
        display_items = []
        for cluster in clusters:
            rep = dict(cluster["representative"])
            rep["cluster_count"] = cluster["count"]
            if cluster["has_missile_flight"]:
                rep["segment_tag"] = "M-FLY"
            elif "M-HIT" in cluster["segment_tags"] and not rep.get("segment_tag"):
                rep["segment_tag"] = "M-HIT"
            display_items.append(rep)
    run = new_run(output_dir, day)
    paths = pages(display_items, run, prefix="overview", per_page=per_page, columns=columns,
                  cell_width=cell_width, cell_height=height)
    write_json(run / "index.json", items)
    past, future = history(video, day, run)
    cluster_summary = [
        dict(
            cluster=c["cluster"],
            start_time=c["start_time"],
            end_time=c["end_time"],
            count=c["count"],
            representative_rank=c["representative"]["rank"],
            representative_time=c["representative"]["time"],
            representative_probability=c["representative"]["probability"],
            ranks=c["ranks"],
            segment_tags=c["segment_tags"],
            has_missile_flight=c["has_missile_flight"],
        )
        for c in clusters
    ]
    write_json(
        run / "review.json",
        dict(
            video_dir=str(video),
            date=day.isoformat(),
            manifest=manifest_path,
            mode="all" if all_frames else "clustered",
            missile_flight_only=missile_flight,
            pages=paths,
            total_candidate_count=total_candidate_count,
            candidate_count=len(items),
            cluster_count=len(clusters),
            displayed_count=len(display_items),
            cluster_gap=cluster_gap,
            cluster_max_span=cluster_max_span,
            missile_flight_windows=windows,
            missile_flight_candidate_count=flight_candidate_count,
            clusters=cluster_summary,
            history_image=str(run / "history.jpg"),
            history=past,
            future=future,
            missing_previous_two_days=[entry["date"] for entry in past[:2] if entry["status"] == "missing"],
        ),
    )
    return run


def shortlist(
    video_dir,
    ranks: list[int] | None = None,
    *,
    clusters: list[str] | None = None,
    output_dir=None,
    cluster_gap=DEFAULT_CLUSTER_GAP,
    cluster_max_span=DEFAULT_CLUSTER_MAX_SPAN,
    missile_flight=False,
) -> Path:
    video = video_directory(video_dir)
    if ranks is None and clusters is None:
        raise ReviewError("Specify at least one --ranks or --clusters value")
    _, segments = load_manifest_segments(video)
    raw_items, windows = annotate_manifest_tags(candidates(video), segments)
    active_items = filter_missile_flight(raw_items, windows) if missile_flight else raw_items
    items, all_clusters = cluster_candidates(active_items, gap=cluster_gap, max_span=cluster_max_span)
    selected: list[dict] = []
    seen_ranks: set[int] = set()
    selected_clusters: list[str] = []
    if clusters is not None:
        selected_clusters, expanded = choose_clusters(all_clusters, clusters)
        rank_counts: dict[int, int] = {}
        for item in items:
            rank_counts[item["rank"]] = rank_counts.get(item["rank"], 0) + 1
        for item in expanded:
            if rank_counts[item["rank"]] != 1:
                raise ReviewError(f"Ambiguous rank {item['rank']}: {rank_counts[item['rank']]} candidate files")
            if item["rank"] not in seen_ranks:
                seen_ranks.add(item["rank"])
                selected.append(item)
    if ranks is not None:
        chosen = choose(items, ranks)
        for item in chosen:
            if item["rank"] not in seen_ranks:
                seen_ranks.add(item["rank"])
                selected.append(item)
    try:
        day = review_date(video)
    except ReviewError:
        day = date.today()
    run = new_run(output_dir, day)
    paths = pages(selected, run, prefix="shortlist", per_page=6, columns=2, cell_width=860, cell_height=600)
    write_json(
        run / "shortlist.json",
        dict(
            video_dir=str(video),
            missile_flight_only=missile_flight,
            clusters=selected_clusters,
            requested_ranks=list(ranks) if ranks is not None else [],
            ranks=[item["rank"] for item in selected],
            candidates=selected,
            pages=paths,
            cell_width=860,
            cell_height=600,
            columns=2,
            per_page=6,
        ),
    )
    return run


def _inspect_day(folder: Path, day: date) -> dict:
    found = existing_covers(folder)
    if len(found) > 1:
        raise ReviewError(f"Ambiguous covers in {folder}: {[p.name for p in found]}")
    existing = str(found[0].resolve()) if found else None
    manifest_path, segments = load_manifest_segments(folder)
    windows = missile_flight_windows(segments)
    cand_dir = folder / "cover_candidates"
    cand_items: list[dict] = []
    if cand_dir.is_dir():
        try:
            cand_items = candidates(folder)
        except ReviewError as exc:
            if "No candidates matching" not in str(exc):
                raise
    tagged, _ = annotate_manifest_tags(cand_items, segments)
    flight_items = [item for item in tagged if item["missile_flight"]]
    if existing:
        status = "done"
    elif tagged:
        status = "ready"
    else:
        status = "no_candidates"
    return dict(
        date=day.isoformat(),
        weekday=WEEKDAY_NAMES[day.weekday()],
        dir=str(folder.resolve()),
        status=status,
        existing_cover=existing,
        manifest=manifest_path,
        candidate_count=len(tagged),
        missile_segment_count=len(windows),
        missile_flight_windows=windows,
        missile_flight_candidate_count=len(flight_items),
        missile_flight_ranks=[item["rank"] for item in flight_items],
    )


def _split_non_conflicting(days: list[date]) -> list[list[date]]:
    """Greedily pack days into minimal waves where every pair in the same wave is >= 3 days apart."""
    waves: list[list[date]] = []
    for d in sorted(days):
        placed = False
        for wave in waves:
            if all(abs((d - other).days) >= 3 for other in wave):
                wave.append(d)
                placed = True
                break
        if not placed:
            waves.append([d])
    return waves


def schedule(month_dir, *, dates: list[str] | None = None) -> dict:
    """Build a pure-text batch schedule: weekly missile cover days + Stride-3 concurrent waves."""
    root = video_directory(month_dir)
    if not re.fullmatch(r"\d{4}\.\d{1,2}", root.name):
        raise ReviewError(f"Expected YYYY.MM or YYYY.M month directory: {root}")
    year, month = map(int, root.name.split("."))
    if not 1 <= month <= 12:
        raise ReviewError(f"Invalid month directory: {root.name}")

    allowed = set(dates) if dates is not None else None
    day_records: dict[date, dict] = {}
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or not re.fullmatch(r"\d{4}", entry.name):
            continue
        if allowed is not None and entry.name not in allowed:
            continue
        try:
            d = date(year, month, int(entry.name[2:]))
        except ValueError:
            continue
        if int(entry.name[:2]) != month:
            continue
        day_records[d] = _inspect_day(entry, d)

    if not day_records:
        raise ReviewError(f"No valid MMDD video directories found in {root}")

    parent_backup = root.parent
    week_starts = sorted({d - timedelta(days=d.weekday()) for d in day_records})
    weeks_out: list[dict] = []
    designated_missile_days: set[date] = set()

    for ws in week_starts:
        week_days = [ws + timedelta(days=i) for i in range(7)]
        week_info: dict[date, dict | None] = {}
        for wd in week_days:
            if wd in day_records:
                week_info[wd] = day_records[wd]
            else:
                sibling = month_day_dir(parent_backup, wd)
                week_info[wd] = _inspect_day(sibling, wd) if sibling is not None else None

        designated: date | None = None
        pending_higher: list[str] = []
        missile_candidates: list[str] = []
        for wd_num in MISSILE_WEEKDAY_PRIORITY:
            wd = ws + timedelta(days=wd_num)
            info = week_info[wd]
            if info is None:
                if designated is None:
                    pending_higher.append(wd.isoformat())
                continue
            if info["missile_segment_count"] > 0:
                missile_candidates.append(wd.isoformat())
                if designated is None:
                    designated = wd

        if designated is not None:
            designated_missile_days.add(designated)
        des_info = week_info[designated] if designated is not None else None
        weeks_out.append(
            dict(
                week_start=ws.isoformat(),
                week_end=(ws + timedelta(days=6)).isoformat(),
                designated_missile_day=designated.isoformat() if designated else None,
                designated_weekday=WEEKDAY_NAMES[designated.weekday()] if designated else None,
                designated_status=des_info["status"] if des_info else None,
                missile_flight_windows=des_info["missile_flight_windows"] if des_info else [],
                missile_flight_candidate_count=des_info["missile_flight_candidate_count"] if des_info else 0,
                week_incomplete=bool(pending_higher),
                pending_higher_priority_days=pending_higher,
                days_with_missile=missile_candidates,
            )
        )

    ready_days = sorted(d for d, rec in day_records.items() if rec["status"] == "ready")
    missile_ready = [d for d in ready_days if d in designated_missile_days]
    normal_ready = [d for d in ready_days if d not in designated_missile_days]

    raw_waves: list[tuple[str, list[date]]] = []
    for idx, group in enumerate(_split_non_conflicting(missile_ready)):
        label = "missile" if idx == 0 else f"missile-{idx + 1}"
        raw_waves.append((label, group))

    # Partition remaining normal days into Stride-3 residue classes so every pair in a wave is >= 3 days apart.
    residue_groups: dict[int, list[date]] = {0: [], 1: [], 2: []}
    for d in normal_ready:
        residue_groups[d.toordinal() % 3].append(d)
    ordered_residues = sorted(
        (grp for grp in residue_groups.values() if grp),
        key=lambda grp: grp[0],
    )
    for idx, grp in enumerate(ordered_residues, start=1):
        raw_waves.append((f"stride-{idx}", grp))

    completed_or_earlier: set[date] = {
        d for d, rec in day_records.items() if rec["status"] == "done"
    }
    all_ready_set = set(ready_days)
    waves_out: list[dict] = []

    for wave_idx, (wave_name, wave_days) in enumerate(raw_waves):
        current_set = set(wave_days)
        later_set = all_ready_set - completed_or_earlier - current_set
        tasks = []
        for d in wave_days:
            rec = day_records[d]
            is_missile = d in designated_missile_days
            allow_missing: list[str] = []
            missing_external: list[str] = []
            for offset in (1, 2):
                prev = d - timedelta(days=offset)
                if prev in completed_or_earlier:
                    continue
                if prev in later_set:
                    allow_missing.append(prev.isoformat())
                    continue
                sibling = month_day_dir(parent_backup, prev)
                if existing_covers(sibling):
                    continue
                missing_external.append(prev.isoformat())
            cmd = f'.venv\\Scripts\\python.exe tools\\cover_review.py overview "{rec["dir"]}"'
            if is_missile:
                cmd += " --missile-flight"
            tasks.append(
                dict(
                    date=rec["date"],
                    weekday=rec["weekday"],
                    dir=rec["dir"],
                    cover_type="missile-flight" if is_missile else "normal",
                    candidate_count=rec["candidate_count"],
                    missile_flight_windows=rec["missile_flight_windows"] if is_missile else [],
                    missile_flight_candidate_count=rec["missile_flight_candidate_count"] if is_missile else 0,
                    overview_cmd=cmd,
                    allow_missing_recent=allow_missing,
                    missing_external_recent=missing_external,
                )
            )
        waves_out.append(
            dict(
                wave=wave_idx,
                name=wave_name,
                max_concurrency=3,
                count=len(tasks),
                tasks=tasks,
            )
        )
        completed_or_earlier.update(current_set)

    skipped = [
        dict(date=rec["date"], dir=rec["dir"], status=rec["status"], existing_cover=rec["existing_cover"])
        for d, rec in sorted(day_records.items())
        if rec["status"] != "ready"
    ]
    return dict(
        month_dir=str(root),
        total_days=len(day_records),
        done_count=sum(1 for rec in day_records.values() if rec["status"] == "done"),
        ready_count=len(ready_days),
        no_candidates_count=sum(1 for rec in day_records.values() if rec["status"] == "no_candidates"),
        weeks=weeks_out,
        waves=waves_out,
        skipped=skipped,
    )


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
    overview_parser = sub.add_parser("overview", help="Review action-cluster representatives (or all frames with --all) and neighboring days")
    overview_parser.add_argument("video_dir", type=Path)
    overview_parser.add_argument("--output-dir", type=Path)
    overview_parser.add_argument("--per-page", type=int, default=DEFAULT_OVERVIEW_PER_PAGE)
    overview_parser.add_argument("--columns", type=int, default=DEFAULT_OVERVIEW_COLUMNS)
    overview_parser.add_argument("--cell-width", type=int, default=DEFAULT_OVERVIEW_CELL_WIDTH)
    overview_parser.add_argument("--date", dest="date_override", help="Override review date (YYYY-MM-DD)")
    overview_parser.add_argument("--all", dest="all_frames", action="store_true", help="Display all candidate frames instead of one representative per action cluster")
    overview_parser.add_argument("--cluster-gap", type=float, default=DEFAULT_CLUSTER_GAP)
    overview_parser.add_argument("--cluster-max-span", type=float, default=DEFAULT_CLUSTER_MAX_SPAN)
    overview_parser.add_argument("--missile-flight", action="store_true", help="Restrict overview to candidates inside manifest missile flight windows")
    short = sub.add_parser("shortlist", help="Review exact ranks and/or expand action clusters; two columns of 860x600 cells, six/page")
    short.add_argument("video_dir", type=Path)
    short.add_argument("--ranks", type=int, nargs="+", default=None)
    short.add_argument("--clusters", type=str, nargs="+", default=None)
    short.add_argument("--output-dir", type=Path)
    short.add_argument("--cluster-gap", type=float, default=DEFAULT_CLUSTER_GAP)
    short.add_argument("--cluster-max-span", type=float, default=DEFAULT_CLUSTER_MAX_SPAN)
    short.add_argument("--missile-flight", action="store_true", help="Restrict shortlist to candidates inside manifest missile flight windows")
    selection = sub.add_parser("select", help="Copy one verified original JPEG to a new cover")
    selection.add_argument("video_dir", type=Path)
    selection.add_argument("--rank", type=int, required=True)
    sched = sub.add_parser("schedule", help="Plan weekly missile cover days and Stride-3 concurrent waves for a month directory")
    sched.add_argument("month_dir", type=Path)
    sched.add_argument("--dates", nargs="+", default=None, help="Optional subset of MMDD folder names")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        result = {"overview": overview, "shortlist": shortlist, "select": select, "schedule": schedule}[command](**args)
        print(json.dumps(result, ensure_ascii=False, indent=2) if isinstance(result, dict) else str(result))
        return 0
    except (ReviewError, OSError, ValueError) as exc:
        print(f"cover_review: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
