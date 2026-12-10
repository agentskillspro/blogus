"""Operations that send a prompt to a model provider.

They cost money and send prompt text off the machine, so callers announce
each request (`notify`) before it is made, and every result records where the
prompt went in `sent_to_provider`.
"""

import asyncio
from collections.abc import Callable

from blogus.application.operations import prepare
from blogus.application.result import Finding, Result
from blogus.config import Config
from blogus.infrastructure.llm import runner
from blogus.shared.exceptions import InvalidInput, ProviderError


def _model_for(cfg: Config, parsed, override: str | None) -> tuple[str, str]:
    if override:
        return override, "flag"
    if parsed.metadata.model.id:
        return parsed.metadata.model.id, "prompt front matter"
    return str(cfg.model.value), cfg.model.source


def exec_prompt(
    cfg: Config,
    name: str,
    values: dict,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    notify: Callable[[str], None] = lambda _: None,
) -> Result:
    a, parsed, messages = prepare(cfg, name, values)
    chosen, source = _model_for(cfg, parsed, model)
    runner.litellm()
    runner.load_dotenv(cfg.root)
    runner.check_keys(chosen)
    notify(f"sending prompt {a.name!r} to {chosen} (model from {source})")
    out = asyncio.run(
        runner.chat(
            chosen,
            messages,
            temperature if temperature is not None else parsed.metadata.model.temperature,
            max_tokens or parsed.metadata.model.max_tokens,
        )
    )
    data = {"name": a.name, "sent_to_provider": {"model": chosen, "source": source}, **out}
    return Result("exec", data, [], [])


def compare(
    cfg: Config,
    name: str,
    values: dict,
    models: list[str],
    notify: Callable[[str], None] = lambda _: None,
) -> Result:
    if len(models) < 2:
        raise InvalidInput(
            "compare needs at least two models",
            next=[
                cfg.cmd("compare", name, "-m", "anthropic/claude-sonnet-5-5", "-m", "openai/gpt-5")
            ],
        )
    a, parsed, messages = prepare(cfg, name, values)
    runner.litellm()
    runner.load_dotenv(cfg.root)
    for m in models:
        runner.check_keys(m)
    notify(f"sending prompt {a.name!r} to {', '.join(models)}")
    results = asyncio.run(
        runner.compare(
            models, messages, parsed.metadata.model.temperature, parsed.metadata.model.max_tokens
        )
    )
    failed = [r for r in results if r.get("error")]
    if failed and len(failed) == len(results):
        raise ProviderError(
            "every model failed: " + "; ".join(r["error"] for r in failed),
            next=[cfg.cmd("config")],
        )
    findings = [
        Finding("compare.model-failed", "error", f"{r['model']}: {r['error']}") for r in failed
    ]
    data = {"name": a.name, "sent_to_provider": {"models": models}, "results": results}
    return Result("compare", data, findings, [])


def analyze(
    cfg: Config,
    name: str,
    judge: str | None = None,
    goal: str | None = None,
    notify: Callable[[str], None] = lambda _: None,
) -> Result:
    from blogus.application.operations import _scan, resolve

    result = _scan(cfg, ("prompt-file",))
    a = resolve(result, name)
    parsed = result.prompt_files.get(a.path)
    if parsed is None:
        raise InvalidInput(f"{a.path} does not parse", next=["blogus check"], code="prompt_invalid")
    chosen = judge or str(cfg.judge.value)
    runner.litellm()
    runner.load_dotenv(cfg.root)
    runner.check_keys(chosen)
    notify(f"sending prompt {a.name!r} to judge {chosen}")
    report = asyncio.run(runner.analyze(chosen, parsed.content, goal or parsed.metadata.goal))
    data = {"name": a.name, "sent_to_provider": {"model": chosen}, **report}
    return Result("analyze", data, [], [])


def generate_tests(
    cfg: Config,
    name: str,
    judge: str | None = None,
    goal: str | None = None,
    n: int = 3,
    notify: Callable[[str], None] = lambda _: None,
) -> Result:
    from blogus.application.operations import _scan, resolve
    from blogus.domain.services.prompt_parser import PromptParser

    result = _scan(cfg, ("prompt-file",))
    a = resolve(result, name)
    parsed = result.prompt_files.get(a.path)
    if parsed is None:
        raise InvalidInput(f"{a.path} does not parse", next=["blogus check"], code="prompt_invalid")
    chosen = judge or str(cfg.judge.value)
    runner.litellm()
    runner.load_dotenv(cfg.root)
    runner.check_keys(chosen)
    notify(f"sending prompt {a.name!r} to judge {chosen}")
    variables = PromptParser().extract_variables(parsed.content)
    report = asyncio.run(
        runner.generate_tests(chosen, parsed.content, variables, goal or parsed.metadata.goal, n)
    )
    data = {"name": a.name, "sent_to_provider": {"model": chosen}, **report}
    return Result("test", data, [], [cfg.cmd("render", a.name) + " --var ..."])
