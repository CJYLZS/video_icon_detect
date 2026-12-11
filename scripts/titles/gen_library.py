#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen_library.py —— 按单个类型出句，产出待审候选，不写库。

    只发提示词正文，不依赖任何素材：不读封面、视频、战局统计或定稿目录。产物是库的候选，
    不分配给某一期、也不写 `标题.txt`——每期标题由主审按该期封面从库里挑。

用法：
    python scripts/titles/gen_library.py --list
    python scripts/titles/gen_library.py --type T01 --dry-run
    python scripts/titles/gen_library.py --type T01

说明：
    - 提示词在 `scripts/titles/prompt_lib.md`，按 `# T01 类型名` 分段，段内正文原样发出，
      只追加一行输出格式（一行一条、不要编号/解释/引号）；一次只跑一个类型。
    - 同一类型的各轮在**同一个会话**里串行：第 2 轮起开头改成「再帮我设计5个…」，
      末尾加「不要和之前设计的标题重复。」，所以后面几轮能看到前面已出的句子。
    - 默认 3 轮 × 5 条 = 15 条候选。每轮条数由正文的「设计 5 个」决定，工具不补条数行。
    - 只出候选：审核、入库、写 `docs/titles/基础标题库.md` 都由用户在会话里决定。
      本工具不写库、不查重、不评分、不排名、不改写句子。
    - 每次出句都会产生费用：没有用户批准不要跑真接口，先用 `--dry-run` 把完整请求打印出来。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import gen_titles as gt  # noqa: E402
from icon_detect import llm  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROMPTS = ROOT / "scripts" / "titles" / "prompt_lib.md"
TYPE_RE = re.compile(r"^(T\d{2})\s+(.+)$")
DEFAULT_ROUNDS = 3
HEADING = "序号只用于本轮审核，不入库。"


# ---------------------------------------------------------------- 提示词

def parse_sections(text: str) -> list[dict]:
    """按 `# T01 类型名` 切分提示词库，返回 [{code, name, body}]；正文原样。"""
    sections: list[dict] = []
    for name, body in gt.parse_versions(text):
        match = TYPE_RE.match(name)
        if not match:
            continue
        sections.append({"code": match.group(1), "name": name.strip(), "body": body})
    return sections


def find_section(sections: list[dict], code: str) -> dict | None:
    wanted = (code or "").strip().upper()
    for section in sections:
        if section["code"] == wanted:
            return section
    return None


def build_round_prompts(body: str, rounds: int = DEFAULT_ROUNDS) -> list[str]:
    """第 1 轮完整发，第 2 轮起改成续发并加一句不要重复。"""
    return [gt.build_user_prompt(body, followup=index > 0)
            for index in range(max(1, rounds))]


# ---------------------------------------------------------------- 候选

def flatten_rounds(rounds: list[dict]) -> list[dict]:
    """把各轮拼成一条审核流；与前面轮次重复的句子保留并标出来。"""
    seen: dict[str, int] = {}
    out: list[dict] = []
    for item in rounds:
        for sentence in item["titles"]:
            key = gt.norm_key(sentence)
            first = seen.get(key, 0)
            if not first:
                seen[key] = item["round"]
            out.append({"sentence": sentence, "round": item["round"], "dup_of": first})
    return out


def build_report(meta: dict, section: dict, rounds: list[dict],
                 candidates: list[dict]) -> tuple[str, dict]:
    lines = [f"# 基础标题库候选 · {section['name']}", ""]
    lines.append(f"- 出句 `{meta['gen_model']}`　温度 `{meta['temperature']}`　"
                 f"{meta['rounds']} 轮（每轮条数由正文决定）")
    lines.append(f"- 提示词 `{Path(meta['prompts_file']).name}` 的 `{section['code']}` 段，"
                 "各轮同一会话串行")
    lines.append(f"- 生成时间 {meta['generated_at']}")
    lines += ["", f"{HEADING}入库由用户逐条决定；本工具不写库、不查重、不评分。", ""]

    for item in rounds:
        lines += [f"## 第 {item['round']} 轮（{len(item['titles'])} 条）", ""]
        if item.get("error"):
            lines += [f"调用失败：`{item['error']}`", ""]
        mine = [candidate for candidate in candidates if candidate["round"] == item["round"]]
        for candidate in mine:
            mark = f"　⚠与第 {candidate['dup_of']} 轮重复" if candidate["dup_of"] else ""
            lines.append(f"{candidate['index']}. {candidate['sentence']}{mark}")
        lines.append("")

    lines += ["## 发出去的完整请求", ""]
    for item in rounds:
        lines += [f"### 第 {item['round']} 轮", ""]
        if item["round"] > 1:
            lines += ["（同一会话续发，历史里带着前面各轮的问答）", ""]
        lines += ["````text", item["send"], "````", ""]

    payload = {"meta": meta, "section": section, "rounds": rounds,
               "candidates": candidates}
    return "\n".join(lines), payload


# ---------------------------------------------------------------- 主流程

def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="按单个类型出句，产出待审候选")
    parser.add_argument("--type", default="", help="类型编号，如 T01")
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS,
                        help=f"同一会话里的轮数，默认 {DEFAULT_ROUNDS}")
    parser.add_argument("--prompts", default=str(DEFAULT_PROMPTS), help="建库提示词库文件")
    parser.add_argument("--gen-model", default=llm.DEFAULT_MODEL,
                        help=f"出句模型；默认 {llm.DEFAULT_MODEL}，换别的只用于验证链路，产出不进库")
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--max-tokens", type=int, default=6000)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--base-url", default="",
                        help="接口地址；不填走 AMR_BASE_URL / .env / 默认值")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--proxy", default="", help="HTTP 代理；不填走环境变量或系统代理")
    parser.add_argument("--dry-run", action="store_true", help="只打印完整请求，不联网")
    parser.add_argument("--list", action="store_true", help="列出提示词库里的类型")
    parser.add_argument("--out-dir", default="", help="报告目录，默认 .dsh/tmp/titles_lib/<时间戳>")
    args = parser.parse_args()

    sections = parse_sections(Path(args.prompts).read_text(encoding="utf-8-sig"))
    if not sections:
        parser.error(f"{args.prompts} 里没解析到 `# T01 类型名` 段落")

    if args.list:
        for section in sections:
            print(f"{section['code']}  {section['name']}")
        return 0
    if not args.type:
        parser.error("不给 --type 就只会 --list；出句要指定一个类型，如 --type T01")

    section = find_section(sections, args.type)
    if section is None:
        parser.error(f"提示词库里没有 {args.type}；现有："
                     + "、".join(item["code"] for item in sections))

    rounds = max(1, args.rounds)
    prompts = build_round_prompts(section["body"], rounds)
    print(f"[{section['name']}] {rounds} 轮，同一会话串行（{args.gen_model}）")

    if args.dry_run:
        print("\n--dry-run：不联网、不落报告。将按顺序发出下面 %d 个请求。\n" % rounds)
        for index, send in enumerate(prompts, 1):
            print(f"=== 第 {index} 轮 ===")
            if index > 1:
                print("（同一会话续发，历史里带着前面各轮的问答）")
            print(send)
            print()
        return 0

    stamp = datetime.now(gt.CN).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out_dir) if args.out_dir else (
        ROOT / ".dsh" / "tmp" / "titles_lib" / stamp
    )
    meta = {
        "gen_model": args.gen_model,
        "temperature": args.temperature,
        "rounds": rounds,
        "generated_at": datetime.now(gt.CN).strftime("%Y-%m-%d %H:%M:%S"),
        "prompts_file": str(Path(args.prompts)),
        "type": section["code"],
    }
    try:
        api_key = llm.resolve_api_key(args.api_key)
    except llm.LLMConfigError as exc:
        parser.error(str(exc))
    client = llm.LLMClient(llm.LLMConfig.from_env(
        base_url=args.base_url, model=args.gen_model, api_key=api_key,
        temperature=args.temperature, max_tokens=args.max_tokens,
        timeout=args.timeout, proxy=args.proxy,
    ))

    def dump_raw(done: list[dict]) -> None:
        """每轮完成就落盘：后面哪一步崩了都不必重花接口钱。"""
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "raw.json").write_text(json.dumps(
            {"meta": meta, "section": section, "rounds": done},
            ensure_ascii=False, indent=2), encoding="utf-8")

    history: list[dict] = []
    done: list[dict] = []
    for index, send in enumerate(prompts, 1):
        started = time.perf_counter()
        usage: dict = {}
        try:
            raw = client.chat(
                history + [{"role": "user", "content": send}],
                usage_sink=usage,
            ).text
            titles = gt.parse_titles(raw)
            error = "" if titles else "没有解析出标题"
        except Exception as exc:  # noqa: BLE001 - 单轮失败不拖垮整批
            raw, titles, error = "", [], f"{type(exc).__name__}: {exc}"
        print(f"  第 {index} 轮：{len(titles)} 条，"
              f"{time.perf_counter() - started:.1f}s"
              + (f"，{llm.format_usage(usage)}" if usage else "")
              + (f"　← {error}" if error else ""))
        done.append({"round": index, "send": send, "titles": titles, "raw": raw,
                     "error": error, "usage": usage,
                     "seconds": round(time.perf_counter() - started, 1)})
        if raw:
            history += [{"role": "user", "content": send},
                        {"role": "assistant", "content": raw}]
        dump_raw(done)

    candidates = flatten_rounds(done)
    if not candidates:
        print("没有生成任何候选。", file=sys.stderr)
        return 1

    for position, candidate in enumerate(candidates, 1):
        candidate["index"] = position
    print(f"\n候选 {len(candidates)} 条（序号只用于审核）：\n")
    for item in done:
        print(f"[第 {item['round']} 轮]")
        for candidate in candidates:
            if candidate["round"] != item["round"]:
                continue
            mark = f"　⚠与第 {candidate['dup_of']} 轮重复" if candidate["dup_of"] else ""
            print(f"  {candidate['index']}. {candidate['sentence']}{mark}")
        print()

    out_dir.mkdir(parents=True, exist_ok=True)
    markdown, payload = build_report(meta, section, done, candidates)
    (out_dir / "report.md").write_text(markdown, encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告：{out_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
