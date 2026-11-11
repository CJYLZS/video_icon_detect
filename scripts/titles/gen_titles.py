#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen_titles.py —— 用提示词库调 gemini-4-argon 出候选标题，可选接模型初筛。

用法：
    # 只打印将发出的请求，不联网、不花钱
    python scripts/titles/gen_titles.py --dry-run

    # 默认：只出句，报告落到 .dsh/tmp/titles/<时间戳>/
    python scripts/titles/gen_titles.py

    # 需要时再加一步模型初筛（默认不做）
    python scripts/titles/gen_titles.py --review

    # 本轮禁用已用尽的词/句式，两个空格分隔，填进每型末尾那一行
    python scripts/titles/gen_titles.py --ban "BGM  举报  包围  割草游戏"

说明：
    - 提示词在 `scripts/titles/prompt_all.md`，按 `# 类型名` 分段，段内正文原样发出，
      只追加一行输出格式（一行一条、不要编号/解释/引号）；拼接口径照
      `D:\\code\\title_skill\\gen_titles.py` 的 `build_user_prompt`。
      每个类型末尾有一行 `不允许使用的关键词和句式：{{BAN}}`，由 `--ban` 填入；不给 `--ban`
      就整行不发。每型几条只由正文的「设计 5 个」决定，工具不再补条数行，也没有命令行开关。
    - 五个类型在**同一个会话里串行**发出：上一轮的回答留在 history 里，第 2 条起自动改成
      「再帮我设计 5 个…」并加一句「不要和之前设计的标题重复。」，避免五批各自看不见彼此、
      把同一个钩子写五遍。
    - 出句固定 `gemini-4-argon`。默认不做模型审查：候选原样交用户在会话里挑。
      `--review` 才会调 `deepseek-v4.1-flash` 按四条标准判 pass / borderline / fail，
      `keep` / `maybe` / `drop` 由四条机械算出，不打分、不排名。
    - 本工具只产出候选：查重、分配到哪一期、写 `标题.txt` 都由主审在会话里做。
    - 每次出句都会产生费用：没有用户批准不要跑真接口，先用 `--dry-run` 把请求打印出来。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CN = timezone(timedelta(hours=8))

DEFAULT_BASE_URL = "https://amr-link.open-design.ai/v1"
DEFAULT_GEN_MODEL = "gemini-4-argon"
DEFAULT_REVIEW_MODEL = "deepseek-v4.1-flash"
DEFAULT_PROMPTS = ROOT / "scripts" / "titles" / "prompt_all.md"
BAN_PLACEHOLDER = "{{BAN}}"
BAN_LINE_PREFIX = "不允许使用的关键词和句式"
FOLLOWUP_NOTE = "不要和之前设计的标题重复。"

PREFIX_RE = re.compile(r"^\s*(?:[-*•·—]+\s*|\d{1,2}\s*[.、)）]\s*|[（(]\d{1,2}[)）]\s*|#+\s*|标题\s*\d+\s*[：:]\s*)")
META_HEADS = ("以下", "说明", "注意", "希望", "共计", "共 ", "合计", "以上", "备注")

VERDICTS = ("pass", "borderline", "fail")
CRITERIA = ("understandable", "click_reason", "beyond_brag", "natural")
LABELS = {
    "understandable": "1 理解",
    "click_reason": "2 点击理由",
    "beyond_brag": "3 多一层",
    "natural": "4 自然",
}
TRIAGE_LABEL = {"keep": "通过", "maybe": "待定", "drop": "落选"}
VERDICT_LABEL = {"pass": "pass", "borderline": "~", "fail": "fail"}

REVIEW_SYSTEM = """你是 B 站「和平精英大战场击杀集锦」的标题初筛员。你的任务不是给标题打分、不是排名，而是对每条标题逐条检查下面四个问题，并给出可以被核对的理由。最终选哪条由人决定。

四条标准：
1. 陌生观众能否立刻理解？—— 不依赖系列背景、圈内暗语，也不需要先看懂谐音才明白。看不懂就不过。
2. 是否有明确的点击理由？—— 反差、对抗、升级、意外、鲜明概念，至少有一项成立。要指出是哪一项，以及它落在标题的哪几个字上。
3. 是否比「我打得很好」多表达了一层意思？—— 多出来的是态度、身份、场景、承诺、玩笑还是别的？如果只是换了个说法自夸，算 fail。
4. 是否自然、有记忆点？—— 读起来像一个人会说的话，符合常见短视频标题的语感，不像广告语、对联或文案作业。

规则：
- 四条独立判断，不要因为符合某条就给别的条放水。
- 每条只能是 pass / borderline / fail 三选一，不许打分，不许给总分。
- 理由不超过 40 字，必须引用标题里的具体词；不要复述标准。
- 不确定就写 borderline，并说明卡在哪。
- 不要改写标题，不要提修改建议，只判断。
- 只输出 JSON，不要输出别的文字。

JSON 结构：
{
  "criteria": {
    "understandable": {"verdict": "pass|borderline|fail", "reason": "..."},
    "click_reason": {"verdict": "pass|borderline|fail", "type": "反差|对抗|升级|意外|鲜明概念|无", "reason": "..."},
    "beyond_brag": {"verdict": "pass|borderline|fail", "reason": "..."},
    "natural": {"verdict": "pass|borderline|fail", "reason": "..."}
  },
  "note": "一句话，指出最要命的问题或最强的点"
}"""


# ---------------------------------------------------------------- 提示词

def parse_versions(text: str) -> list[tuple[str, str]]:
    """按 `# 类型名` 切分提示词库，返回 [(类型名, 正文)]；正文原样保留。"""
    versions: list[tuple[str, list[str]]] = []
    for line in (text or "").splitlines():
        if line.startswith("# "):
            versions.append((line[2:].strip(), []))
            continue
        if versions:
            versions[-1][1].append(line)
    out: list[tuple[str, str]] = []
    for name, body in versions:
        prompt = "\n".join(body).strip()
        if name and prompt:
            out.append((name, prompt))
    return out


def apply_bans(prompt: str, banned: str) -> str:
    """把正文里的 {{BAN}} 换成禁用词串；没给禁用词就把那一行整行去掉。"""
    banned = (banned or "").strip()
    kept: list[str] = []
    for line in (prompt or "").splitlines():
        if BAN_PLACEHOLDER in line:
            if not banned:
                continue
            line = line.replace(BAN_PLACEHOLDER, banned)
        kept.append(line)
    return "\n".join(kept).strip()


def build_user_prompt(prompt: str, followup: bool = False) -> str:
    """提示词原样 + 一行输出格式，别的一个字不加。

    `followup=True` 用于同一会话里的第 2 次及以后的请求：开头改成「再帮我设计」，
    并在禁用词行之前插一句「不要和之前设计的标题重复」。
    """
    body = (prompt or "").rstrip()
    if followup:
        body = body.replace("帮我设计", "再帮我设计", 1)
        lines: list[str] = []
        inserted = False
        for line in body.splitlines():
            if not inserted and line.startswith(BAN_LINE_PREFIX):
                lines.append(FOLLOWUP_NOTE)
                inserted = True
            lines.append(line)
        if not inserted:
            lines.append(FOLLOWUP_NOTE)
        body = "\n".join(lines)
    tail = ["", "输出格式：一行一条，只给标题；不要编号、不要解释、不要引号。"]
    return body + "\n" + "\n".join(tail)


# ---------------------------------------------------------------- 文本处理

def norm_key(text: str) -> str:
    """归一化：全半角、字间空格、书名号与标点都不参与比较。"""
    base = (text or "").strip()
    base = base.replace("，", ",").replace("。", ".").replace("！", "!").replace("？", "?")
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", base)


def parse_titles(raw: str, max_len: int = 60) -> list[str]:
    """把模型回复拆成短句：去编号、引号、加粗，丢掉解释性行。"""
    titles: list[str] = []
    for line in (raw or "").splitlines():
        line = PREFIX_RE.sub("", line.strip()).strip()
        line = line.strip("*_` ").strip("「」『』“”\"' ").strip()
        if not line or len(line) > max_len:
            continue
        if line.endswith(("：", ":")):
            continue
        if line.startswith(META_HEADS):
            continue
        titles.append(line)
    seen: set[str] = set()
    unique: list[str] = []
    for title in titles:
        key = norm_key(title)
        if key and key not in seen:
            seen.add(key)
            unique.append(title)
    return unique


# ---------------------------------------------------------------- 接口调用

def load_api_key(explicit: str) -> str:
    if explicit:
        return explicit
    env = os.environ.get("AMR_API_KEY", "").strip()
    if env:
        return env
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip() in ("AMR_API_KEY", "API_KEY"):
                return value.strip().strip('"').strip("'")
    raise SystemExit(
        "缺少 AMR_API_KEY：设置环境变量 AMR_API_KEY，或在仓库根目录 .env 里写一行 "
        "AMR_API_KEY=sk-..."
    )


def format_usage(usage: dict) -> str:
    """把 usage 压成一行：prompt 总量、其中命中缓存的部分、completion。"""
    if not usage:
        return ""
    prompt = usage.get("prompt_tokens", 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens") or details.get("cached_read_tokens") or 0
    completion = usage.get("completion_tokens", 0)
    return f"prompt {prompt}（缓存 {cached}）／completion {completion}"


def chat_completion(api_key: str, base_url: str, model: str, messages: list[dict],
                    temperature: float, max_tokens: int, timeout: float,
                    proxy: str = "", json_mode: bool = False,
                    usage_sink: dict | None = None) -> str:
    """单次 chat/completions；5xx 与超时重试 4 次，4xx 直接抛。"""
    url = base_url.rstrip("/") + "/chat/completions"
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    opener = urllib.request.build_opener(*handlers)

    last_error: Exception | None = None
    for attempt in range(4):
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(
            url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            choices = payload.get("choices") or []
            content = (choices[0].get("message") or {}).get("content") if choices else ""
            if isinstance(content, list):  # 兼容分片返回
                content = "".join(part.get("text", "") for part in content
                                  if isinstance(part, dict))
            content = (content or "").strip()
            if usage_sink is not None:
                usage_sink.update(payload.get("usage") or {})
            if not content:
                raise RuntimeError(
                    "模型返回空内容：" + json.dumps(payload, ensure_ascii=False)[:300]
                )
            return content
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            if exc.code in (401, 403):
                raise RuntimeError(f"鉴权失败（HTTP {exc.code}）：{detail}；先查 AMR_API_KEY") from exc
            if exc.code == 400 and json_mode:  # 有的兼容接口不认 response_format
                json_mode = False
                last_error = exc
                continue
            if exc.code in (400, 404, 422):
                raise RuntimeError(f"请求被拒（HTTP {exc.code}）：{detail}") from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt < 3:
            time.sleep(min(1.5 * (2 ** attempt), 8))
    raise RuntimeError(f"调用失败（重试 4 次）：{last_error}")


# ---------------------------------------------------------------- 初筛

def parse_review(raw: str) -> dict:
    """解析一条标题的 JSON 判断；容忍代码围栏与前后废话。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    left, right = text.find("{"), text.rfind("}")
    if left < 0 or right < 0:
        raise ValueError(f"模型没有返回 JSON：{raw[:200]!r}")
    data = json.loads(text[left:right + 1])

    criteria = data.get("criteria") or {}
    clean: dict[str, dict] = {}
    for key in CRITERIA:
        item = criteria.get(key) or {}
        verdict = str(item.get("verdict", "borderline")).strip().lower()
        if verdict not in VERDICTS:
            verdict = "borderline"
        entry = {"verdict": verdict, "reason": str(item.get("reason", "")).strip()}
        if key == "click_reason":
            entry["type"] = str(item.get("type", "无")).strip() or "无"
        clean[key] = entry
    return {"criteria": clean, "note": str(data.get("note", "")).strip()}


def triage(criteria: dict) -> str:
    """四条机械合成：有 fail 即落选，有 borderline 即待定，全 pass 才通过。"""
    verdicts = [criteria[key]["verdict"] for key in CRITERIA]
    if "fail" in verdicts:
        return "drop"
    if "borderline" in verdicts:
        return "maybe"
    return "keep"


def aggregate(samples: list[dict]) -> tuple[dict, float]:
    """多样本按每条标准多数票合并；平票按 borderline。"""
    merged: dict[str, dict] = {}
    for key in CRITERIA:
        verdicts = [sample["criteria"][key]["verdict"] for sample in samples]
        counts = {verdict: verdicts.count(verdict) for verdict in VERDICTS}
        top = max(counts.values())
        winners = [verdict for verdict, count in counts.items() if count == top]
        verdict = winners[0] if len(winners) == 1 else "borderline"
        reason = next(
            (sample["criteria"][key]["reason"] for sample in samples
             if sample["criteria"][key]["verdict"] == verdict
             and sample["criteria"][key]["reason"]),
            "",
        )
        entry = {"verdict": verdict, "reason": reason}
        if key == "click_reason":
            entry["type"] = next(
                (sample["criteria"][key].get("type", "无") for sample in samples
                 if sample["criteria"][key]["verdict"] == verdict),
                "无",
            )
        merged[key] = entry
    vector = tuple(merged[key]["verdict"] for key in CRITERIA)
    agree = sum(
        1 for sample in samples
        if tuple(sample["criteria"][key]["verdict"] for key in CRITERIA) == vector
    ) / len(samples)
    return merged, round(agree, 2)


def review_one(api_key: str, base_url: str, model: str, title: str, temperature: float,
               timeout: float, proxy: str, attempts: int = 3) -> dict | None:
    """审一条标题；解析失败重发，仍失败返回 None 由调用方记账。"""
    messages = [
        {"role": "system", "content": REVIEW_SYSTEM},
        {"role": "user", "content": f"标题：{title}"},
    ]
    last: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            raw = chat_completion(api_key, base_url, model, messages, temperature,
                                  3000, timeout, proxy, json_mode=True)
            return parse_review(raw)
        except Exception as exc:  # noqa: BLE001 - 单条失败不拖垮整批
            last = exc
            if "鉴权失败" in str(exc):
                raise
            if attempt < attempts - 1:
                time.sleep(min(1.5 * (attempt + 1), 4))
    print(f"  初筛失败（{attempts} 次）：{title!r} —— {type(last).__name__}: {last}",
          file=sys.stderr)
    return None


def review_titles(api_key: str, base_url: str, model: str, titles: list[str],
                  temperature: float, samples: int, workers: int, timeout: float,
                  proxy: str) -> dict[str, dict]:
    """逐条初筛，返回 {短句: {criteria, note, triage, agreement, samples}}。"""
    tasks = [(title, index) for title in titles for index in range(max(1, samples))]
    raw: dict[str, list[dict]] = {title: [] for title in titles}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(review_one, api_key, base_url, model, title,
                        temperature, timeout, proxy): title
            for title, _ in tasks
        }
        for future in as_completed(futures):
            title = futures[future]
            data = future.result()
            if data is not None:
                raw[title].append(data)

    results: dict[str, dict] = {}
    for title in titles:
        done = raw[title]
        if not done:
            continue
        if len(done) == 1:
            criteria, agreement = done[0]["criteria"], 1.0
        else:
            criteria, agreement = aggregate(done)
        results[title] = {
            "criteria": criteria,
            "note": done[0].get("note", ""),
            "triage": triage(criteria),
            "agreement": round(agreement, 2),
            "samples": len(done),
        }
    return results


# ---------------------------------------------------------------- 报告

def build_report(meta: dict, versions: list[dict], candidates: list[dict]) -> tuple[str, dict]:
    lines = ["# 标题候选", ""]
    lines.append(
        f"- 出句 `{meta['gen_model']}`　温度 `{meta['temperature']}`　"
        f"{len(versions)} 个类型各 1 次"
    )
    if meta.get("banned"):
        lines.append(f"- 禁用词 `{meta['banned']}`")
    lines += [
        f"- 初筛 `{meta['review_model'] or '未做'}`"
        + (f"　温度 `{meta['review_temperature']}`　每条 `{meta['review_samples']}` 次"
           if meta["review_model"] else ""),
        f"- 生成时间 {meta['generated_at']}",
        "",
        "候选只供主审用：由用户在会话里挑，查重、分配到哪一期、写 `标题.txt` 都在会话里做。",
        "",
    ]
    if candidates:
        reviewed = [item for item in candidates if item.get("criteria")]
        if reviewed:
            lines += ["## 总览", "", "| 类型 | 短句 | 初筛 |", "|---|---|---|"]
            for item in candidates:
                lines.append(f"| {item['type']} | {item['sentence']} "
                             f"| {TRIAGE_LABEL.get(item.get('triage', ''), '')} |")
        else:
            lines += ["## 总览", "", "| 来源类型 | 短句 |", "|---|---|"]
            for item in candidates:
                lines.append(f"| {item['type']} | {item['sentence']} |")
        lines.append("")

    for version in versions:
        lines += [f"## {version['type']}（{len(version['titles'])} 条）", ""]
        if version.get("error"):
            lines += [f"调用失败：`{version['error']}`", ""]
        items = [item for item in candidates if item["type"] == version["type"]]
        if items and items[0].get("criteria"):
            lines += ["| # | 短句 | 1 理解 | 2 点击理由 | 3 多一层 | 4 自然 | 初筛 |",
                      "|---|---|---|---|---|---|---|"]
            for index, item in enumerate(items, 1):
                cells = [str(index), item["sentence"]]
                for key in CRITERIA:
                    entry = item["criteria"][key]
                    cell = VERDICT_LABEL[entry["verdict"]]
                    if key == "click_reason" and entry.get("type"):
                        cell = f"{cell}（{entry['type']}）"
                    cells.append(cell)
                cells.append(TRIAGE_LABEL.get(item.get("triage", ""), ""))
                lines.append("| " + " | ".join(cells) + " |")
            lines += ["", "判定理由：", ""]
            for index, item in enumerate(items, 1):
                lines.append(f"**{index}. {item['sentence']}**（{item.get('triage', '')}）")
                lines.append("")
                for key in CRITERIA:
                    entry = item["criteria"][key]
                    lines.append(f"- {LABELS[key]}：{VERDICT_LABEL[entry['verdict']]}"
                                 f"　{entry['reason']}")
                if item.get("note"):
                    lines.append(f"- 备注：{item['note']}")
                lines.append("")
        else:
            for index, title in enumerate(version["titles"], 1):
                lines.append(f"{index}. {title}")
            lines.append("")
        lines += ["提示词（发出去的完整正文）：", "", "````text", version["send"], "````", ""]

    payload = {"meta": meta, "versions": versions, "candidates": candidates}
    return "\n".join(lines), payload


# ---------------------------------------------------------------- 主流程

def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # 管道/重定向时按 UTF-8 写，控制台本身走 Unicode
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="按提示词库出候选标题，可选初筛")
    parser.add_argument("--prompts", default=str(DEFAULT_PROMPTS), help="提示词库文件")
    parser.add_argument("--ban", default="",
                        help="本轮禁用的关键词/句式，两个空格分隔；不给就不发这一行")
    parser.add_argument("--gen-temperature", type=float, default=1.0)
    parser.add_argument("--max-tokens", type=int, default=6000)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--base-url", default=os.environ.get("AMR_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--api-key", default="")
    parser.add_argument("--proxy", default="", help="HTTP 代理；不填走环境变量或系统代理")
    parser.add_argument("--gen-model", default=DEFAULT_GEN_MODEL,
                        help="出句模型；默认 gemini-4-argon，换别的只用于验证链路，产出不进定稿")
    parser.add_argument("--review-model", default=DEFAULT_REVIEW_MODEL)
    parser.add_argument("--review-temperature", type=float, default=1.0)
    parser.add_argument("--review-samples", type=int, default=1)
    parser.add_argument("--review-workers", type=int, default=6)
    parser.add_argument("--review", action="store_true", help="加一步模型初筛（默认不做）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将发出的请求，不联网")
    parser.add_argument("--out-dir", default="", help="报告目录，默认 .dsh/tmp/titles/<时间戳>")
    args = parser.parse_args()

    parsed = parse_versions(Path(args.prompts).read_text(encoding="utf-8-sig"))
    if not parsed:
        parser.error(f"{args.prompts} 里没解析到 `# 类型名` 段落")
    versions = []
    for index, (name, prompt) in enumerate(parsed):
        body = apply_bans(prompt, args.ban)
        versions.append({"type": name, "prompt": body,
                         "send": build_user_prompt(body, followup=index > 0),
                         "titles": [], "raw": "", "error": "", "seconds": 0.0})
    print(f"提示词库 {Path(args.prompts).name}：{'、'.join(v['type'] for v in versions)}"
          f"（同一会话串行 {len(versions)} 次）")
    if args.ban.strip():
        print(f"禁用词：{args.ban.strip()}")

    if args.dry_run:
        print(f"\n将发出 {len(versions)} 次出句（{args.gen_model}）"
              + (f" + 每条约 1 次初筛（{args.review_model}）" if args.review else "")
              + "；--dry-run 不联网。")
        for version in versions:
            print(f"\n=== {version['type']} ===")
            print(version["send"])
        return 0

    stamp = datetime.now(CN).strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out_dir) if args.out_dir else (
        ROOT / ".dsh" / "tmp" / "titles" / stamp
    )
    meta = {
        "gen_model": args.gen_model,
        "temperature": args.gen_temperature,
        "banned": args.ban.strip(),
        "review_model": args.review_model if args.review else "",
        "review_temperature": args.review_temperature,
        "review_samples": args.review_samples,
        "generated_at": datetime.now(CN).strftime("%Y-%m-%d %H:%M:%S"),
        "prompts_file": str(Path(args.prompts)),
    }
    candidates: list[dict] = []

    def dump_raw() -> None:
        """出句、初筛一完成就落盘：后面哪一步崩了都不必重花接口钱。"""
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "raw.json").write_text(json.dumps(
            {"meta": meta, "versions": versions, "candidates": candidates},
            ensure_ascii=False, indent=2), encoding="utf-8")

    api_key = load_api_key(args.api_key)

    def generate(version: dict, messages: list[dict]) -> dict:
        """在同一个会话里发一条：历史里已有前面几轮的问答。"""
        started = time.perf_counter()
        usage: dict = {}
        try:
            raw = chat_completion(
                api_key, args.base_url, args.gen_model,
                messages + [{"role": "user", "content": version["send"]}],
                args.gen_temperature, args.max_tokens, args.timeout, args.proxy,
                usage_sink=usage,
            )
            titles = parse_titles(raw)
            error = "" if titles else "没有解析出标题"
        except Exception as exc:  # noqa: BLE001 - 单个类型失败不拖垮整批
            raw, titles, error = "", [], f"{type(exc).__name__}: {exc}"
        print(f"  {version['type']}：{len(titles)} 条，"
              f"{time.perf_counter() - started:.1f}s"
              + (f"，{format_usage(usage)}" if usage else "")
              + (f"　← {error}" if error else ""))
        return {**version, "titles": titles, "raw": raw, "error": error,
                "usage": usage,
                "seconds": round(time.perf_counter() - started, 1)}

    history: list[dict] = []
    for index, version in enumerate(versions):
        versions[index] = generate(version, history)
        done = versions[index]
        if done["raw"]:
            history += [{"role": "user", "content": done["send"]},
                        {"role": "assistant", "content": done["raw"]}]

    prompt_total = sum(int((v.get("usage") or {}).get("prompt_tokens", 0)) for v in versions)
    cached_total = sum(
        int(((v.get("usage") or {}).get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        for v in versions)
    if prompt_total:
        print(f"  合计 prompt {prompt_total}（缓存 {cached_total}）")

    seen: set[str] = set()
    for version in versions:
        for title in version["titles"]:
            key = norm_key(title)
            if key and key not in seen:
                seen.add(key)
                candidates.append({"sentence": title, "type": version["type"]})
    if not candidates:
        print("没有生成任何候选。", file=sys.stderr)
        return 1
    dump_raw()

    if args.review:
        print(f"\n初筛 {len(candidates)} 条（{args.review_model}）…")
        reviewed = review_titles(
            api_key, args.base_url, args.review_model,
            [item["sentence"] for item in candidates],
            args.review_temperature, args.review_samples,
            args.review_workers, args.timeout, args.proxy,
        )
        for item in candidates:
            item.update(reviewed.get(item["sentence"], {"triage": "unreviewed"}))
        dump_raw()

    if args.review:
        counts = {key: sum(1 for item in candidates if item.get("triage") == key)
                  for key in ("keep", "maybe", "drop")}
        print(f"\n候选 {len(candidates)} 条：通过 {counts['keep']} / 待定 {counts['maybe']} / "
              f"落选 {counts['drop']}\n")
    else:
        print(f"\n候选 {len(candidates)} 条\n")
    for version in versions:
        print(f"[{version['type']}]")
        for index, item in enumerate(
                [c for c in candidates if c["type"] == version["type"]], 1):
            label = TRIAGE_LABEL.get(item.get("triage", ""), "")
            print(f"  {label}　{item['sentence']}" if label else f"  {index}. {item['sentence']}")
    print()

    out_dir.mkdir(parents=True, exist_ok=True)
    markdown, payload = build_report(meta, versions, candidates)
    (out_dir / "report.md").write_text(markdown, encoding="utf-8")
    (out_dir / "report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告：{out_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
