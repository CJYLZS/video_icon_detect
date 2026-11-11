"""scripts/titles/gen_titles.py 的纯函数测试（不调接口）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "titles"))

import gen_titles as gt  # noqa: E402


def make_criteria(*verdicts):
    return {key: {"verdict": verdict, "reason": "", "type": "无"}
            for key, verdict in zip(gt.CRITERIA, verdicts)}


def test_parse_versions_splits_on_header_and_keeps_body():
    text = (
        "# simple-v1\n\n帮我设计5个短视频标题，视频内容主要是射击游戏的击杀合集\n\n"
        "# medium-v1\n\n帮我设计5个B站短视频标题\n要求： 「口语化表达」。\n"
    )
    assert gt.parse_versions(text) == [
        ("simple-v1", "帮我设计5个短视频标题，视频内容主要是射击游戏的击杀合集"),
        ("medium-v1", "帮我设计5个B站短视频标题\n要求： 「口语化表达」。"),
    ]


def test_parse_versions_drops_preamble_and_empty_sections():
    text = "说明文字\n\n# simple-v1\n\n\n# simple-v2\n\n正文\n"
    assert gt.parse_versions(text) == [("simple-v2", "正文")]


def test_build_user_prompt_appends_only_the_format_suffix():
    assert gt.build_user_prompt("写标题") == (
        "写标题\n\n输出格式：一行一条，只给标题；不要编号、不要解释、不要引号。"
    )


def test_prompt_library_bodies_are_sent_verbatim_plus_one_format_line():
    """正文之后只多一行输出格式：不加条数行、不加别的材料。"""
    text = (ROOT / "scripts" / "titles" / "prompt_all.md").read_text(encoding="utf-8")
    for name, body in gt.parse_versions(text):
        banned = gt.apply_bans(body, "A  B")
        assert gt.build_user_prompt(banned) == banned + (
            "\n\n输出格式：一行一条，只给标题；不要编号、不要解释、不要引号。"
        ), name


def test_apply_bans_fills_placeholder_and_keeps_other_lines():
    prompt = "写标题\n不允许使用的关键词和句式：{{BAN}}\n要求：口语化"
    assert gt.apply_bans(prompt, "BGM  举报") == (
        "写标题\n不允许使用的关键词和句式：BGM  举报\n要求：口语化"
    )


def test_apply_bans_drops_line_when_no_bans():
    prompt = "写标题\n不允许使用的关键词和句式：{{BAN}}"
    assert gt.apply_bans(prompt, "") == "写标题"
    assert gt.apply_bans(prompt, "   ") == "写标题"


def test_prompt_library_carries_ban_line_and_send_has_no_placeholder():
    text = (ROOT / "scripts" / "titles" / "prompt_all.md").read_text(encoding="utf-8")
    versions = gt.parse_versions(text)
    assert versions and all(gt.BAN_PLACEHOLDER in body for _, body in versions)
    send = gt.build_user_prompt(gt.apply_bans(versions[0][1], "A  B"))
    assert "不允许使用的关键词和句式：A  B" in send
    assert gt.BAN_PLACEHOLDER not in send
    assert send.endswith("不要编号、不要解释、不要引号。")


def test_followup_prompt_switches_to_resend_and_adds_no_repeat():
    send = gt.build_user_prompt(
        "帮我设计5个标题\n不允许使用的关键词和句式：A", followup=True)
    assert send.startswith("再帮我设计5个标题")
    assert gt.FOLLOWUP_NOTE in send
    assert send.index(gt.FOLLOWUP_NOTE) < send.index("不允许使用的关键词和句式")


def test_followup_prompt_without_ban_line_appends_note_last():
    send = gt.build_user_prompt("帮我设计5个标题", followup=True)
    assert send.splitlines()[:2] == ["再帮我设计5个标题", gt.FOLLOWUP_NOTE]


def test_first_prompt_stays_a_fresh_request():
    send = gt.build_user_prompt("帮我设计5个标题")
    assert send.startswith("帮我设计5个标题\n")
    assert gt.FOLLOWUP_NOTE not in send


def test_format_usage_prefers_cached_tokens_and_tolerates_missing():
    assert gt.format_usage({
        "prompt_tokens": 364, "completion_tokens": 600,
        "prompt_tokens_details": {"cached_tokens": 128, "cached_read_tokens": 0},
    }) == "prompt 364（缓存 128）／completion 600"
    assert gt.format_usage({
        "prompt_tokens": 86, "completion_tokens": 332,
        "prompt_tokens_details": {"cached_read_tokens": 0},
    }) == "prompt 86（缓存 0）／completion 332"
    assert gt.format_usage({}) == ""


def test_norm_key_ignores_punctuation_and_spaces():
    assert gt.norm_key("三秒一个，投降都排不上队") == gt.norm_key("三秒一个 投降都排不上队")


def test_parse_titles_drops_numbering_and_meta_lines():
    raw = "\n".join([
        "1. 你们玩的是求生，我玩的是点名",
        "2. **对面只管冲，我只管清空**",
        "3. 《官方没有封号，说明这很合理》",
        "以上 3 条按强弱排序：",
        "说明：这句是解释",
        "",
    ])
    assert gt.parse_titles(raw) == [
        "你们玩的是求生，我玩的是点名",
        "对面只管冲，我只管清空",
        "《官方没有封号，说明这很合理》",
    ]


def test_parse_titles_dedupes_normalized_duplicates():
    raw = "三秒一个，投降都排不上队\n三秒一个 投降都排不上队\n"
    assert gt.parse_titles(raw) == ["三秒一个，投降都排不上队"]


def test_triage_is_mechanical():
    assert gt.triage(make_criteria("pass", "pass", "pass", "pass")) == "keep"
    assert gt.triage(make_criteria("pass", "borderline", "pass", "pass")) == "maybe"
    assert gt.triage(make_criteria("pass", "pass", "fail", "pass")) == "drop"


def test_parse_review_accepts_fenced_json():
    raw = '```json\n{"criteria": {"understandable": {"verdict": "PASS", "reason": "都懂"},' \
          ' "click_reason": {"verdict": "pass", "type": "反差", "reason": "前后落差"},' \
          ' "beyond_brag": {"verdict": "borderline", "reason": "略"},' \
          ' "natural": {"verdict": "pass", "reason": "顺"}}, "note": "梗门槛"}\n```'
    data = gt.parse_review(raw)
    assert data["criteria"]["understandable"]["verdict"] == "pass"
    assert data["criteria"]["click_reason"]["type"] == "反差"
    assert data["note"] == "梗门槛"
    assert gt.triage(data["criteria"]) == "maybe"


def test_aggregate_takes_majority_and_breaks_ties_to_borderline():
    def sample(verdict):
        return {"criteria": {key: {"verdict": verdict, "reason": "", "type": "无"}
                             for key in gt.CRITERIA}}

    merged, agree = gt.aggregate([sample("pass"), sample("pass"), sample("fail")])
    assert merged["natural"]["verdict"] == "pass"
    assert agree == pytest.approx(2 / 3, abs=0.01)

    merged, _ = gt.aggregate([sample("pass"), sample("fail")])
    assert merged["natural"]["verdict"] == "borderline"


def test_build_report_without_review_has_no_verdict_column():
    meta = {
        "gen_model": "gemini-4-argon", "temperature": 1.0,
        "review_model": "", "review_temperature": 1.0, "review_samples": 1,
        "generated_at": "2026-11-10 11:00:00",
    }
    versions = [{
        "type": "simple-v1", "prompt": "写标题", "send": "写标题\n\n输出格式：一行一条。",
        "titles": ["对面以为我开了"], "raw": "", "error": "", "seconds": 1.0,
    }]
    candidates = [{"sentence": "对面以为我开了", "type": "simple-v1"}]
    markdown, payload = gt.build_report(meta, versions, candidates)
    assert "| 来源类型 | 短句 |" in markdown
    assert "通过" not in markdown and "待定" not in markdown
    assert payload["candidates"][0]["sentence"] == "对面以为我开了"


def test_build_report_lists_candidates_and_prompts():
    meta = {
        "gen_model": "gemini-4-argon", "temperature": 1.0,
        "review_model": "deepseek-v4.1-flash", "review_temperature": 1.0,
        "review_samples": 1, "generated_at": "2026-11-10 11:00:00",
    }
    versions = [{
        "type": "simple-v1", "prompt": "写标题", "send": "写标题\n\n输出格式：一行一条。",
        "titles": ["对面以为我开了"], "raw": "", "error": "", "seconds": 1.0,
    }]
    candidates = [{
        "sentence": "对面以为我开了", "type": "simple-v1",
        "criteria": make_criteria("borderline", "pass", "pass", "pass"),
        "note": "理解门槛", "triage": "maybe", "agreement": 1.0, "samples": 1,
    }]
    markdown, payload = gt.build_report(meta, versions, candidates)
    assert "| simple-v1 | 对面以为我开了 | 待定 |" in markdown
    assert "写标题\n\n输出格式：一行一条。" in markdown
    assert "理解门槛" in markdown
    assert payload["candidates"][0]["triage"] == "maybe"
