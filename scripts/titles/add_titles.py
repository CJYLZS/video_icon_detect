#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""add_titles.py —— 把审核通过的短句追加到 `docs/titles/基础标题库.md` 的类型小节。

用法：
    python scripts/titles/add_titles.py --type T01 --titles "句1|句2"
    python scripts/titles/add_titles.py --type T01 --file approved.txt
    Get-Content approved.txt | python scripts/titles/add_titles.py --type T01
    python scripts/titles/add_titles.py --type T01 --titles "句1|句2" --dry-run

说明：
    - 只在用户逐条审核通过后调用；本工具不做判断、不改写句子、不加编号。
    - 候选按 `|` 或换行拆分，自动去掉粘贴带来的编号与列表符号。
    - 类型小节按 `docs/titles/标题类型库.md` 的 `## T01 名称` 顺序建，缺就插在正确位置。
    - 归一化后与库内任何一句重复的直接拒绝并列出；空句、超过 60 字的也拒绝。
    - 不记播放量、发布时间与来源，句中保留原标点与字间空格。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gen_titles as gt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LIB = ROOT / "docs" / "titles" / "基础标题库.md"
DEFAULT_TYPES = ROOT / "docs" / "titles" / "标题类型库.md"
MAX_LEN = 60
SECTION_RE = re.compile(r"^##\s+(T\d{2})\s+(.+?)\s*$")
PART_RE = re.compile(r"^\s*(?:[-*•·—]+\s*|\d{1,2}\s*[.、)）]\s*|[（(]\d{1,2}[)）]\s*)")


# ---------------------------------------------------------------- 读

def load_types(path: Path = DEFAULT_TYPES) -> list[tuple[str, str]]:
    """按 `## T01 名称` 取类型的顺序与名称，与统计脚本共用同一份定义。"""
    out: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = SECTION_RE.match(line)
        if match:
            out.append((match.group(1), match.group(2)))
    return out


def split_titles(text: str) -> list[str]:
    """按 `|` 与换行拆分，去掉编号/列表符号与首尾引号。"""
    items: list[str] = []
    for line in (text or "").splitlines():
        for part in line.split("|"):
            item = PART_RE.sub("", part.strip()).strip()
            item = item.strip("「」『』\"'").strip()
            if item:
                items.append(item)
    return items


def read_titles(args: argparse.Namespace) -> list[str]:
    if args.titles:
        return split_titles(args.titles)
    if args.file:
        return split_titles(Path(args.file).read_text(encoding="utf-8-sig"))
    return split_titles(sys.stdin.read())


# ---------------------------------------------------------------- 写

def collect_existing(text: str) -> set[str]:
    """库内已有的短句（列表项与两列表格都认），用于归一化去重。"""
    found: set[str] = set()
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("- ") or stripped.startswith("* "):
            found.add(gt.norm_key(stripped[2:]))
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if cells and not set(cells[-1]) <= set("-: "):
                found.add(gt.norm_key(cells[-1]))
    found.discard("")
    return found


def section_bounds(lines: list[str], code: str) -> tuple[int, int] | None:
    start = None
    for index, line in enumerate(lines):
        match = SECTION_RE.match(line)
        if not match:
            continue
        if start is None:
            if match.group(1) == code:
                start = index
        else:
            return start, index
    if start is None:
        return None
    return start, len(lines)


def insert_section(lines: list[str], code: str, name: str,
                   order: list[str]) -> list[str]:
    """按类型库顺序插入新小节；未知类型放末尾。"""
    rank = {item: position for position, item in enumerate(order)}
    target = rank.get(code, len(rank))
    position = len(lines)
    for index, line in enumerate(lines):
        match = SECTION_RE.match(line)
        if match and rank.get(match.group(1), len(rank)) > target:
            position = index
            break
    block: list[str] = []
    if position > 0 and lines[position - 1].strip():
        block.append("")
    block.append(f"## {code} {name}")
    return lines[:position] + block + lines[position:]


def add_to_text(text: str, code: str, name: str, titles: list[str],
                order: list[str]) -> tuple[str, list[str], list[str], list[str]]:
    """返回 (新文本, 已追加, 库内重复, 被拒绝)。只追加、不排序、不改写。"""
    lines = (text or "").rstrip("\n").splitlines()
    existing = collect_existing(text)
    added: list[str] = []
    duplicates: list[str] = []
    rejected: list[str] = []
    for title in titles:
        key = gt.norm_key(title)
        if not key or len(title) > MAX_LEN:
            rejected.append(title)
            continue
        if key in existing:
            duplicates.append(title)
            continue
        existing.add(key)
        added.append(title)

    if added:
        bounds = section_bounds(lines, code)
        if bounds is None:
            lines = insert_section(lines, code, name, order)
            bounds = section_bounds(lines, code)
        start, end = bounds
        content = lines[start + 1:end]
        while content and not content[0].strip():
            content.pop(0)
        while content and not content[-1].strip():
            content.pop()
        tail = [""] if end < len(lines) else []
        lines = lines[:start + 1] + [""] + content + [f"- {title}" for title in added] \
            + tail + lines[end:]
        while lines and not lines[-1].strip():
            lines.pop()

    return "\n".join(lines) + ("\n" if lines else ""), added, duplicates, rejected


def render_section(text: str, code: str) -> str:
    lines = (text or "").splitlines()
    bounds = section_bounds(lines, code)
    if bounds is None:
        return ""
    start, end = bounds
    return "\n".join(lines[start:end]).strip()


# ---------------------------------------------------------------- 主流程

def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="把审核通过的短句追加进基础标题库")
    parser.add_argument("--type", required=True, help="类型编号，如 T01")
    parser.add_argument("--titles", default="", help="短句，`|` 或换行分隔")
    parser.add_argument("--file", default="", help="从文件读短句（一行一条）")
    parser.add_argument("--lib", default=str(DEFAULT_LIB))
    parser.add_argument("--types", default=str(DEFAULT_TYPES))
    parser.add_argument("--dry-run", action="store_true", help="只打印结果，不写文件")
    args = parser.parse_args()

    code = args.type.strip().upper()
    types = load_types(Path(args.types))
    names = dict(types)
    if code not in names:
        parser.error(f"类型库里没有 {code}；现有：" + "、".join(item for item, _ in types))

    library = Path(args.lib)
    if not library.is_file():
        parser.error(f"找不到 {library}")
    text = library.read_text(encoding="utf-8-sig")
    titles = read_titles(args)
    if not titles:
        parser.error("没有读到任何短句（--titles / --file / stdin 均为空）")

    new_text, added, duplicates, rejected = add_to_text(
        text, code, names[code], titles, [item for item, _ in types])

    print(f"[{code} {names[code]}] 候选 {len(titles)} 条："
          f"追加 {len(added)}、库内重复 {len(duplicates)}、拒绝 {len(rejected)}")
    for title in added:
        print(f"  + {title}")
    for title in duplicates:
        print(f"  = 已有：{title}")
    for title in rejected:
        print(f"  ! 拒绝（空句或超过 {MAX_LEN} 字）：{title}")

    if args.dry_run:
        print("\n--dry-run：不写文件。本小节将是：\n")
        print(render_section(new_text, code) or "（空）")
        return 0
    if added:
        library.write_text(new_text, encoding="utf-8")
        print(f"\n已写入 {library}")
    else:
        print("\n没有新增，文件未改动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
