"""Find LLM API calls in Python source.

Detects OpenAI (chat completions and responses), Anthropic (messages) and
LiteLLM calls with Python's ast module, and extracts the prompt they send.
Names that refer to string or list constants in the same file are resolved,
so editing a SYSTEM_PROMPT constant changes the hash of every call using it.
"""

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

# Marker comments: "@blogus:<name> sha256:<hex>" (the 0.3 "@blogus:<name>@v3" form still parses)
MARKER_PATTERN = re.compile(
    r"@blogus:(?P<name>[\w.-]+)(?:@v(?P<version>\d+))?(?:\s+sha256:(?P<hash>[a-f0-9]+))?",
    re.IGNORECASE,
)

PLACEHOLDER = re.compile(r"^\{[^{}]*\}$")
PROMPT_KEYWORDS = ("prompt", "content", "input", "instructions", "system")
LITELLM_FUNCS = {"completion", "acompletion", "text_completion", "atext_completion", "responses"}


@dataclass
class DetectedPrompt:
    """An LLM call (or a dangling marker) found in source code."""

    file_path: Path
    line_number: int
    end_line: int
    prompt_text: str
    detection_type: str  # 'llm_call' or 'marker'
    api_type: str | None
    function_name: str | None
    variable_name: str | None
    linked_prompt: str | None  # name from a @blogus marker
    version_info: str | None  # hash from a @blogus marker
    marker_line: int | None = None
    messages: list[dict[str, str]] = field(default_factory=list)


def match_api(chain: list[str]) -> str | None:
    """Which provider API a call chain like ['client','chat','completions','create'] is."""
    low = [c.lower() for c in chain]
    if not low:
        return None
    if low[0] == "litellm" and low[-1] in LITELLM_FUNCS:
        return "litellm"
    if low[-3:] == ["chat", "completions", "create"] or low[-3:] == [
        "chat",
        "completions",
        "parse",
    ]:
        return "instructor" if low[0] == "instructor" else "openai"
    if low[-2:] == ["chatcompletion", "create"] or low[-2:] == ["responses", "create"]:
        return "openai"
    if low[-2:] in (["messages", "create"], ["messages", "stream"]):
        return "anthropic"
    return None


class PythonPromptParser:
    def __init__(self):
        self.detected_prompts: list[DetectedPrompt] = []
        self._imports: dict[str, str] = {}
        self._strings: dict[str, str] = {}
        self._lists: dict[str, ast.AST] = {}
        self._current_file: Path | None = None
        self._source_lines: list[str] = []

    def parse_file(self, file_path: Path) -> list[DetectedPrompt]:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        return self.parse_string(source, file_path)

    def parse_string(self, source: str, filename: str | Path = "<string>") -> list[DetectedPrompt]:
        self.detected_prompts = []
        self._current_file = Path(filename)
        self._imports = {}
        self._strings = {}
        self._lists = {}
        self._source_lines = source.splitlines()
        try:
            tree = ast.parse(source, filename=str(filename))
        except (SyntaxError, ValueError):
            return self._regex_fallback(source)
        self._collect(tree)
        self._visit(tree, None)
        self._scan_markers()
        return self.detected_prompts

    def _collect(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self._imports[alias.asname or alias.name.split(".")[0]] = (
                        alias.name if alias.asname else alias.name.split(".")[0]
                    )
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    self._imports[alias.asname or alias.name] = f"{node.module or ''}.{alias.name}"
        # String and list constants, in source order so later names can use earlier ones.
        assigns = [n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign))]
        assigns.sort(key=lambda n: (n.lineno, n.col_offset))
        for node in assigns:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is None or len(targets) != 1 or not isinstance(targets[0], ast.Name):
                continue
            name = targets[0].id
            if isinstance(node.value, ast.List):
                self._lists[name] = node.value
                continue
            text = self._string(node.value, resolve=True)
            if text and not PLACEHOLDER.match(text):
                self._strings[name] = text

    def _visit(self, node: ast.AST, function: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call):
            self._check_call(node, function)
        for child in ast.iter_child_nodes(node):
            self._visit(child, function)

    def _chain(self, node: ast.AST) -> list[str]:
        chain: list[str] = []
        while True:
            if isinstance(node, ast.Attribute):
                chain.insert(0, node.attr)
                node = node.value
            elif isinstance(node, ast.Name):
                if node.id in self._imports:
                    chain = self._imports[node.id].strip(".").split(".") + chain
                else:
                    chain.insert(0, node.id)
                break
            elif isinstance(node, ast.Call):
                node = node.func
            else:
                break
        return chain

    def _check_call(self, node: ast.Call, function: str | None) -> None:
        api = match_api(self._chain(node.func))
        if not api:
            return
        messages, text = self._extract(node)
        if not text and not messages:
            return
        marker = self._preceding_marker(node.lineno)
        self.detected_prompts.append(
            DetectedPrompt(
                file_path=self._current_file,
                line_number=node.lineno,
                end_line=getattr(node, "end_lineno", node.lineno),
                prompt_text=text,
                detection_type="llm_call",
                api_type=api,
                function_name=function,
                variable_name=None,
                linked_prompt=marker["name"] if marker else None,
                version_info=marker["hash"] if marker else None,
                marker_line=marker["line"] if marker else None,
                messages=messages,
            )
        )

    def _extract(self, node: ast.Call) -> tuple[list[dict[str, str]], str]:
        messages: list[dict[str, str]] = []
        parts: list[str] = []
        for kw in node.keywords:
            if kw.arg == "messages":
                value = kw.value
                if isinstance(value, ast.Name) and value.id in self._lists:
                    value = self._lists[value.id]
                messages = self._messages(value)
                if not messages:
                    parts.append(f"[messages] {self._string(kw.value)}")
            elif kw.arg in PROMPT_KEYWORDS:
                text = self._string(kw.value)
                if text:
                    parts.append(f"[{kw.arg}] {text}")
        if not messages and not parts and node.args:
            first = node.args[0]
            if isinstance(first, ast.List):
                messages = self._messages(first)
            else:
                text = self._string(first)
                if text:
                    parts.append(text)
        if messages:
            parts.append("\n".join(f"[{m['role']}] {m['content']}" for m in messages))
        return messages, "\n".join(parts)

    def _messages(self, node: ast.AST) -> list[dict[str, str]]:
        if not isinstance(node, ast.List):
            return []
        out = []
        for elem in node.elts:
            if isinstance(elem, ast.Dict):
                msg = {}
                for key, value in zip(elem.keys, elem.values, strict=False):
                    if isinstance(key, ast.Constant) and key.value in ("role", "content"):
                        msg[key.value] = self._string(value)
                if "role" in msg and "content" in msg:
                    out.append(msg)
        return out

    def _string(self, node: ast.AST, resolve: bool = True) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            out = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    out.append(str(value.value))
                elif isinstance(value, ast.FormattedValue):
                    inner = value.value
                    if resolve and isinstance(inner, ast.Name) and inner.id in self._strings:
                        out.append(self._strings[inner.id])
                    else:
                        out.append("{" + ast.unparse(inner) + "}")
            return "".join(out)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._string(node.left, resolve) + self._string(node.right, resolve)
        # "...".format(x=...) and similar: the template is what matters.
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("format", "strip", "dedent")
        ):
            return self._string(node.func.value, resolve)
        if isinstance(node, ast.Call) and node.args and self._chain(node.func)[-1:] == ["dedent"]:
            return self._string(node.args[0], resolve)
        if isinstance(node, ast.Name):
            if resolve and node.id in self._strings:
                return self._strings[node.id]
            return "{" + node.id + "}"
        return ""

    def _preceding_marker(self, line_number: int) -> dict | None:
        for i in range(line_number - 2, max(-1, line_number - 7), -1):
            if 0 <= i < len(self._source_lines):
                m = MARKER_PATTERN.search(self._source_lines[i])
                if m and "#" in self._source_lines[i]:
                    return {"name": m.group("name"), "hash": m.group("hash"), "line": i + 1}
        return None

    def _scan_markers(self) -> None:
        used = {d.marker_line for d in self.detected_prompts if d.marker_line}
        for i, line in enumerate(self._source_lines, 1):
            if "#" not in line or i in used:
                continue
            m = MARKER_PATTERN.search(line)
            if not m:
                continue
            self.detected_prompts.append(
                DetectedPrompt(
                    file_path=self._current_file,
                    line_number=i,
                    end_line=i,
                    prompt_text="",
                    detection_type="marker",
                    api_type=None,
                    function_name=None,
                    variable_name=None,
                    linked_prompt=m.group("name"),
                    version_info=m.group("hash"),
                    marker_line=i,
                )
            )

    def _regex_fallback(self, source: str) -> list[DetectedPrompt]:
        """Files that don't parse still get their LLM calls reported (with no prompt)."""
        pattern = re.compile(
            r"(chat\.completions\.create|messages\.create|responses\.create|litellm\.a?completion)\s*\("
        )
        found = []
        for i, line in enumerate(source.splitlines(), 1):
            m = pattern.search(line)
            if m:
                found.append(
                    DetectedPrompt(
                        file_path=self._current_file,
                        line_number=i,
                        end_line=i,
                        prompt_text=line.strip(),
                        detection_type="llm_call",
                        api_type="unknown",
                        function_name=None,
                        variable_name=None,
                        linked_prompt=None,
                        version_info=None,
                    )
                )
        return found
