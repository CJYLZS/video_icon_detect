"""scripts/titles/gen_library.py 与 add_titles.py 的纯函数测试（不调接口）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "titles"))

import add_titles as at  # noqa: E402
import gen_library as gl  # noqa: E402
import gen_titles as gt  # noqa: E402

ORDER = ["T01", "T02", "T06"]
LIB = "# 基础标题库\n\n> 只收审核通过的短句。\n"


def test_parse_sections_keeps_only_type_headings():
    text = ("说明：每段一个类型\n\n# T01 导弹·数量递进\n\n帮我设计5个标题\n方向：导弹\n\n"
            "# 不是类型\n\n正文\n")
    sections = gl.parse_sections(text)
    assert [section["code"] for section in sections] == ["T01"]
    assert sections[0]["name"] == "T01 导弹·数量递进"
    assert sections[0]["body"] == "帮我设计5个标题\n方向：导弹"


def test_build_round_prompts_first_full_then_followups():
    prompts = gl.build_round_prompts("帮我设计5个标题\n方向：导弹", 3)
    assert len(prompts) == 3
    assert prompts[0].startswith("帮我设计5个标题")
    assert gt.FOLLOWUP_NOTE not in prompts[0]
    for send in prompts[1:]:
        assert send.startswith("再帮我设计5个标题")
        assert gt.FOLLOWUP_NOTE in send
        assert send.endswith("不要编号、不要解释、不要引号。")


def test_flatten_rounds_marks_cross_round_duplicates():
    rounds = [
        {"round": 1, "titles": ["两发导弹送上天", "另一种说法"]},
        {"round": 2, "titles": ["两发导弹 送上天"]},
    ]
    flat = gl.flatten_rounds(rounds)
    assert [item["dup_of"] for item in flat] == [0, 0, 1]


def test_build_report_lists_candidates_failures_and_requests():
    meta = {"gen_model": "gemini-4-carbon", "temperature": 1.0, "rounds": 2,
            "generated_at": "2026-11-16 12:00:00", "prompts_file": "prompt_lib.md"}
    section = {"code": "T01", "name": "T01 导弹·数量递进", "body": "b"}
    rounds = [
        {"round": 1, "send": "请求一", "titles": ["句一"], "error": "",
         "usage": {}, "seconds": 1.0},
        {"round": 2, "send": "请求二", "titles": [], "error": "超时",
         "usage": {}, "seconds": 1.0},
    ]
    candidates = [{"sentence": "句一", "round": 1, "dup_of": 0, "index": 1}]
    markdown, payload = gl.build_report(meta, section, rounds, candidates)
    assert "1. 句一" in markdown
    assert "调用失败：`超时`" in markdown
    assert "请求一" in markdown and "请求二" in markdown
    assert payload["section"]["code"] == "T01"


def test_split_titles_accepts_pipes_bullets_and_numbering():
    assert at.split_titles("1. 句一\n- 句二|（3）句三") == ["句一", "句二", "句三"]


def test_load_types_reads_canonical_order(tmp_path):
    path = tmp_path / "types.md"
    path.write_text("# 类型库\n\n## T01 导弹·数量递进\n\n样本\n\n## T02 导弹·其它\n",
                    encoding="utf-8")
    assert at.load_types(path) == [("T01", "导弹·数量递进"), ("T02", "导弹·其它")]


def test_add_titles_creates_section_in_canonical_order():
    text = LIB + "\n## T02 导弹·其它\n\n- 旧句\n"
    new_text, added, duplicates, rejected = at.add_to_text(
        text, "T01", "导弹·数量递进", ["新句"], ORDER)
    assert added == ["新句"] and not duplicates and not rejected
    assert new_text.index("## T01") < new_text.index("## T02")
    assert "## T01 导弹·数量递进\n\n- 新句\n" in new_text


def test_add_titles_appends_after_existing_bullets_and_dedupes():
    text = LIB + "\n## T01 导弹·数量递进\n\n- 两发导弹送上天\n"
    new_text, added, duplicates, rejected = at.add_to_text(
        text, "T01", "导弹·数量递进",
        ["两发导弹 送上天", "两发导弹，送对面上天", "长" * 61], ORDER)
    assert added == ["两发导弹，送对面上天"]
    assert duplicates == ["两发导弹 送上天"]
    assert rejected == ["长" * 61]
    assert "- 两发导弹送上天\n- 两发导弹，送对面上天\n" in new_text


def test_add_titles_is_idempotent():
    text = LIB + "\n## T01 导弹·数量递进\n\n- 句一\n"
    once, *_ = at.add_to_text(text, "T01", "导弹·数量递进", ["句二"], ORDER)
    twice, added, duplicates, _ = at.add_to_text(
        once, "T01", "导弹·数量递进", ["句二"], ORDER)
    assert added == [] and duplicates == ["句二"]
    assert twice == once
