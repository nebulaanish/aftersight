"""Judges: a model asked whether a run passes an instruction.

`claude` and `codex` run through the user's own installed and logged-in CLIs,
so a subscription works; aftersight never touches their tokens. `api` is any
OpenAI-compatible endpoint. Each judge only reads: no tools, no sandbox writes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from aftersight import constants
from aftersight.evals.schemas import RunView
from aftersight.writers.transcript import format_event

ANSWER = ('Answer with only JSON: {"pass": true or false, "reason": "one sentence", '
          '"evidence": [the #seq numbers that show it, as integers]}')


class JudgeError(Exception):
    pass


def _run_cli(argv: list[str], prompt: str, login_hint: str) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(argv, input=prompt, capture_output=True, text=True,
                              timeout=constants.JUDGE_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        raise JudgeError(f"{argv[0]} did not answer within {constants.JUDGE_TIMEOUT_SEC}s") from exc
    if done.returncode:
        tail = (done.stderr or done.stdout).strip()[-300:]
        raise JudgeError(f"{argv[0]} exited {done.returncode}: {tail}. {login_hint}")
    return done


class ClaudeJudge:
    via = "claude"

    def __init__(self, model: str | None = None):
        self.model = model or "default"

    def ask(self, prompt: str) -> str:
        argv = ["claude", "-p", "--output-format", "json", "--tools", "",
                "--no-session-persistence"]
        if self.model != "default":
            argv += ["--model", self.model]
        done = _run_cli(argv, prompt, "Run `claude` once to log in.")
        try:
            reply = json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise JudgeError(f"claude printed something other than JSON: {done.stdout[:200]}") from exc
        if reply.get("is_error"):
            raise JudgeError(f"claude reported an error: {reply.get('result')}")
        return str(reply.get("result", ""))


class CodexJudge:
    via = "codex"

    def __init__(self, model: str | None = None):
        self.model = model or "default"

    def ask(self, prompt: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "answer.txt"
            argv = ["codex", "exec", "--skip-git-repo-check", "--ephemeral",
                    "-s", "read-only", "-o", str(out)]
            if self.model != "default":
                argv += ["-m", self.model]
            _run_cli(argv + ["-"], prompt, "Run `codex` once to log in.")
            return out.read_text() if out.exists() else ""


class ApiJudge:
    via = "api"

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get(constants.ENV_JUDGE_MODEL) or ""
        self.key = os.environ.get(constants.ENV_JUDGE_API_KEY) or ""
        self.base = (os.environ.get(constants.ENV_JUDGE_BASE_URL)
                     or constants.DEFAULT_JUDGE_BASE_URL).rstrip("/")
        if not self.key:
            raise JudgeError(f"set {constants.ENV_JUDGE_API_KEY} to use the api judge")
        if not self.model:
            raise JudgeError(f"set {constants.ENV_JUDGE_MODEL} or pass --model for the api judge")

    def ask(self, prompt: str) -> str:
        body = json.dumps({"model": self.model,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        request = urllib.request.Request(
            f"{self.base}/chat/completions", data=body, method="POST",
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=constants.JUDGE_TIMEOUT_SEC) as response:
                reply = json.load(response)
        except Exception as exc:  # noqa: BLE001 (any transport failure is the same to the caller)
            raise JudgeError(f"api judge request failed: {exc}") from exc
        try:
            return reply["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise JudgeError(f"api judge gave an unexpected reply: {str(reply)[:200]}") from exc


JUDGES = {"claude": ClaudeJudge, "codex": CodexJudge, "api": ApiJudge}


def get_judge(via: str | None, model: str | None = None):
    """The named judge, or the first available of claude, codex, api."""
    if via:
        if via not in JUDGES:
            raise JudgeError(f"unknown judge {via!r}; use claude, codex or api")
        return JUDGES[via](model)
    if shutil.which("claude"):
        return ClaudeJudge(model)
    if shutil.which("codex"):
        return CodexJudge(model)
    if os.environ.get(constants.ENV_JUDGE_API_KEY):
        return ApiJudge(model)
    raise JudgeError("no judge available: install and log in to claude or codex, "
                     f"or set {constants.ENV_JUDGE_API_KEY}")


def _transcript(run: RunView) -> tuple[str, int | None]:
    """The transcript, cut in the middle when it is too long for one prompt.
    Head and tail survive: how a run starts and how it ends both matter."""
    blocks, previous = [], None
    for event in run.events:
        blocks.append((event.seq, format_event(event, 0.0 if previous is None else event.ts - previous)))
        previous = event.ts
    if sum(len(text) + 1 for _, text in blocks) <= constants.JUDGE_MAX_CHARS:
        return "\n".join(text for _, text in blocks), None
    budget = constants.JUDGE_MAX_CHARS // 2
    head, size = [], 0
    for seq, text in blocks:
        if size + len(text) > budget:
            break
        head.append((seq, text))
        size += len(text) + 1
    tail, size = [], 0
    for seq, text in reversed(blocks[len(head):]):
        if size + len(text) > budget:
            break
        tail.insert(0, (seq, text))
        size += len(text) + 1
    cut_at = blocks[len(head)][0]
    last_cut = tail[0][0] - 1 if tail else blocks[-1][0]
    marker = f"[events #{cut_at:04d} to #{last_cut:04d} were cut to fit; judge on what remains]"
    return "\n".join([t for _, t in head] + [marker] + [t for _, t in tail]), cut_at


def first_json(answer: str, key: str) -> dict:
    """The first JSON object in a reply that has `key`, fenced or not."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(answer):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(answer[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and key in value:
            return value
    raise JudgeError(f"judge answered without JSON: {answer.strip()[:200]}")


def _parse(answer: str) -> tuple[bool, str, list[int]]:
    value = first_json(answer, "pass")
    # Models write 15, "15" or "#0015"; all mean the same anchor.
    evidence = [int(str(s).lstrip("#")) for s in value.get("evidence") or []
                if str(s).lstrip("#").isdigit()]
    return bool(value["pass"]), str(value.get("reason", "")), evidence


def verdict(judge, instruction: str, task: str | None,
            run: RunView) -> tuple[bool, str, list[int], int | None]:
    transcript, cut_at = _transcript(run)
    prompt = "\n\n".join(filter(None, [
        "You are judging one recorded run of an AI agent.",
        f"Instruction: {instruction}",
        f"The agent's task: {task}" if task else None,
        "The run, one event per line, each starting with its #seq anchor:",
        transcript,
        ANSWER,
    ]))
    passed, reason, evidence = _parse(judge.ask(prompt))
    return passed, reason, evidence, cut_at
