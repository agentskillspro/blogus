"""Calls to model providers, through LiteLLM (the blogus[llm] extra).

Only exec, compare, analyze and test come here. litellm is imported lazily so
every other command starts fast and works without it installed. Before any
request the provider's API key is checked, so a missing key fails in
milliseconds with the variable to set instead of after a network timeout.
"""

import asyncio
import json
import re
import time
from pathlib import Path

from blogus.shared.exceptions import LLMExtraMissing, ProviderError, ProviderKeyMissing

INSTALL_LLM = "uv tool install 'blogus[llm]'"


def litellm():
    try:
        import litellm as lib
    except ImportError:
        raise LLMExtraMissing(
            "this command calls a model provider and needs the llm extra",
            next=[INSTALL_LLM, "or: pip install 'blogus[llm]'"],
        ) from None
    lib.suppress_debug_info = True
    return lib


def load_dotenv(root: Path) -> None:
    try:
        from dotenv import load_dotenv as _load
    except ImportError:
        return
    env = root / ".env"
    if env.is_file():
        _load(env, override=False)


def check_keys(model: str) -> None:
    lib = litellm()
    try:
        status = lib.validate_environment(model)
    except Exception:
        return  # unknown provider: let the call itself report
    missing = status.get("missing_keys") or []
    if not status.get("keys_in_environment", True) and missing:
        raise ProviderKeyMissing(
            f"{model} needs {', '.join(missing)} in the environment",
            next=[f"export {missing[0]}=...", "or pick another model with --model"],
        )


async def chat(
    model: str,
    messages: list[dict],
    temperature: float | None = None,
    max_tokens: int | None = None,
    json_mode: bool = False,
) -> dict:
    lib = litellm()
    kwargs: dict = {"model": model, "messages": messages}
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    start = time.monotonic()
    try:
        resp = await lib.acompletion(**kwargs)
    except Exception as e:
        raise ProviderError(
            f"{model}: {type(e).__name__}: {str(e)[:300]}", next=["blogus config"]
        ) from None
    usage = getattr(resp, "usage", None)
    return {
        "model": model,
        "text": resp.choices[0].message.content or "",
        "duration_s": round(time.monotonic() - start, 3),
        "usage": {
            "input_tokens": getattr(usage, "prompt_tokens", None),
            "output_tokens": getattr(usage, "completion_tokens", None),
        },
    }


async def compare(
    models: list[str], messages: list[dict], temperature=None, max_tokens=None
) -> list[dict]:
    async def one(model):
        try:
            return await chat(model, messages, temperature, max_tokens)
        except ProviderError as e:
            return {"model": model, "error": e.message}

    return list(await asyncio.gather(*(one(m) for m in models)))


def _json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        data = json.loads(match.group(0) if match else text)
    except (json.JSONDecodeError, AttributeError):
        raise ProviderError(
            "the judge model did not return JSON; try another --judge",
            next=["--judge anthropic/claude-sonnet-5-5"],
        ) from None
    if not isinstance(data, dict):
        raise ProviderError(
            "the judge model returned JSON that is not an object",
            next=["--judge anthropic/claude-sonnet-5-5"],
        )
    return data


ANALYZE = """You review prompts that ship inside software products.

Goal of the prompt: {goal}

The prompt (front matter removed; {{{{variables}}}} are filled at runtime):
<prompt>
{prompt}
</prompt>

Return only JSON:
{{"goal": "<the goal, inferred if none was given>",
  "goal_alignment": <1-10, how well the prompt serves the goal>,
  "effectiveness": <1-10, how clear, specific and robust it is>,
  "issues": ["<concrete problem>", ...],
  "suggestions": ["<concrete edit that would fix a problem>", ...]}}"""

TESTS = """You write test cases for a prompt that ships inside a software product.

Goal: {goal}
Variables the prompt takes: {variables}

<prompt>
{prompt}
</prompt>

Write {n} varied test cases, including at least one edge case. Return only JSON:
{{"cases": [{{"inputs": {{"<variable>": "<value>"}}, "expected": "<what a good response does>",
             "why": "<what this case checks>"}}]}}"""


async def analyze(judge: str, prompt: str, goal: str | None) -> dict:
    out = await chat(
        judge,
        [
            {
                "role": "user",
                "content": ANALYZE.format(goal=goal or "(not given: infer it)", prompt=prompt),
            }
        ],
        temperature=0,
    )
    data = _json(out["text"])
    return {
        "goal": str(data.get("goal") or goal or ""),
        "goal_alignment": _score(data.get("goal_alignment")),
        "effectiveness": _score(data.get("effectiveness")),
        "issues": [str(x) for x in data.get("issues") or []],
        "suggestions": [str(x) for x in data.get("suggestions") or []],
        "judge": judge,
    }


async def generate_tests(
    judge: str, prompt: str, variables: list[str], goal: str | None, n: int
) -> dict:
    out = await chat(
        judge,
        [
            {
                "role": "user",
                "content": TESTS.format(
                    goal=goal or "(not given: infer it from the prompt)",
                    variables=", ".join(variables) or "(none)",
                    prompt=prompt,
                    n=n,
                ),
            }
        ],
        temperature=0.7,
    )
    data = _json(out["text"])
    cases = []
    for case in data.get("cases") or []:
        if isinstance(case, dict):
            inputs = case.get("inputs") if isinstance(case.get("inputs"), dict) else {}
            cases.append(
                {
                    "inputs": {str(k): str(v) for k, v in inputs.items()},
                    "expected": str(case.get("expected", "")),
                    "why": str(case.get("why", "")),
                }
            )
    return {"cases": cases, "judge": judge}


def _score(value) -> int | None:
    try:
        return max(1, min(10, int(value)))
    except (TypeError, ValueError):
        return None
