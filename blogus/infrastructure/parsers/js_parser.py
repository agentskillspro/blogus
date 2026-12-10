"""Find LLM API calls in JavaScript and TypeScript source.

Regex based: OpenAI and Anthropic SDK calls, the Vercel AI SDK and LangChain.
Each call is reported once (overlapping patterns are de-duplicated by call
position) and prompt-like constants it references are folded into its
prompt text, so editing the constant changes the call's hash.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

# Most specific first: the first pattern to claim a call position wins.
LLM_CALL_PATTERNS = [
    (r"\bchat\.completions\.(?:create|parse)\s*\(", "openai"),
    (r"\bresponses\.create\s*\(", "openai"),
    (r"\bmessages\.(?:create|stream)\s*\(", "anthropic"),
    (r"\b(?:generateText|streamText|generateObject|streamObject)\s*\(", "vercel-ai"),
    (r"\.invoke\s*\(\s*\[", "langchain"),
]

MARKER_PATTERN = re.compile(
    r"(?://|/\*|\*)\s*@blogus:(?P<name>[\w.-]+)(?:@v(?P<version>\d+))?(?:\s+sha256:(?P<hash>[a-f0-9]+))?",
    re.IGNORECASE,
)

STRING_PATTERNS = [
    r"`([^`]*)`",
    r'"([^"\\]*(?:\\.[^"\\]*)*)"',
    r"'([^'\\]*(?:\\.[^'\\]*)*)'",
]

PROMPT_VAR = re.compile(
    r"(?:const|let|var)\s+(\w*(?:prompt|system|instruction|message|template)\w*)\s*(?::\s*\w+\s*)?=",
    re.IGNORECASE,
)

FUNCTION_PATTERNS = [
    re.compile(r"(?:async\s+)?function\s*\*?\s*(\w+)"),
    re.compile(
        r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?(?:\([^)]*\)|\w+)\s*(?::\s*[^=]+)?=>"
    ),
    re.compile(
        r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+)*(\w+)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{"
    ),
]

JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function"}


@dataclass
class JSDetectedPrompt:
    file_path: Path
    line_number: int
    end_line: int
    prompt_text: str
    detection_type: str  # 'llm_call' or 'marker'
    api_type: str | None
    function_name: str | None
    variable_name: str | None
    linked_prompt: str | None
    version_info: str | None
    marker_line: int | None = None
    messages: list[dict[str, str]] = field(default_factory=list)


class JSPromptParser:
    def __init__(self):
        self.detected_prompts: list[JSDetectedPrompt] = []
        self._current_file: Path | None = None
        self._source = ""
        self._source_lines: list[str] = []
        self._vars: dict[str, str] = {}

    def parse_file(self, file_path: Path) -> list[JSDetectedPrompt]:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        return self.parse_string(source, file_path)

    def parse_string(
        self, source: str, filename: str | Path = "<string>"
    ) -> list[JSDetectedPrompt]:
        self.detected_prompts = []
        self._current_file = Path(filename)
        self._source = source
        self._source_lines = source.splitlines()
        self._vars = self._prompt_variables()
        self._scan_calls()
        self._scan_markers()
        self.detected_prompts.sort(key=lambda d: d.line_number)
        return self.detected_prompts

    def _line_of(self, pos: int) -> int:
        return self._source.count("\n", 0, pos) + 1

    def _prompt_variables(self) -> dict[str, str]:
        found = {}
        for m in PROMPT_VAR.finditer(self._source):
            value, _ = self._string_at(m.end())
            if value:
                found[m.group(1)] = value
        return found

    def _scan_calls(self) -> None:
        claimed: list[tuple[int, int]] = []
        for pattern, api in LLM_CALL_PATTERNS:
            for m in re.finditer(pattern, self._source):
                if any(start <= m.start() <= end for start, end in claimed):
                    continue
                content, end_pos = self._call_block(m.start())
                claimed.append((m.start(), end_pos))
                messages = self._messages(content)
                text = "\n".join(f"[{x['role']}] {x['content']}" for x in messages) or content
                used = [
                    name for name in self._vars if re.search(rf"\b{re.escape(name)}\b", content)
                ]
                if used:
                    text += "".join(f"\n[{name}] {self._vars[name]}" for name in sorted(used))
                line = self._line_of(m.start())
                marker = self._preceding_marker(line)
                self.detected_prompts.append(
                    JSDetectedPrompt(
                        file_path=self._current_file,
                        line_number=line,
                        end_line=self._line_of(end_pos),
                        prompt_text=text,
                        detection_type="llm_call",
                        api_type=api,
                        function_name=self._containing_function(line),
                        variable_name=None,
                        linked_prompt=marker["name"] if marker else None,
                        version_info=marker["hash"] if marker else None,
                        marker_line=marker["line"] if marker else None,
                        messages=messages,
                    )
                )

    def _scan_markers(self) -> None:
        used = {d.marker_line for d in self.detected_prompts if d.marker_line}
        for i, line in enumerate(self._source_lines, 1):
            if i in used:
                continue
            m = MARKER_PATTERN.search(line)
            if m:
                self.detected_prompts.append(
                    JSDetectedPrompt(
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

    def _call_block(self, start: int) -> tuple[str, int]:
        """The call's argument list, from its "(" to the matching ")"."""
        open_pos = self._source.find("(", start)
        if open_pos == -1:
            return "", start
        depth = 0
        quote = None
        pos = open_pos
        while pos < len(self._source):
            ch = self._source[pos]
            if quote:
                if ch == "\\":
                    pos += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "\"'`":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            pos += 1
        return self._source[open_pos : pos + 1], pos

    def _string_at(self, pos: int) -> tuple[str, int]:
        rest = self._source[pos : pos + 20000]
        for pattern in STRING_PATTERNS:
            m = re.match(r"\s*" + pattern, rest, re.DOTALL)
            if m:
                return m.group(1), pos + m.end()
        return "", pos

    def _messages(self, content: str) -> list[dict[str, str]]:
        m = re.search(r"messages\s*:\s*\[(.*)\]", content, re.DOTALL)
        if not m:
            return []
        msg = re.compile(
            r"\{\s*role\s*:\s*[\"'](\w+)[\"']\s*,\s*content\s*:\s*([`\"'])(.*?)(?<!\\)\2\s*,?\s*\}",
            re.DOTALL,
        )
        return [{"role": x.group(1), "content": x.group(3)} for x in msg.finditer(m.group(1))]

    def _containing_function(self, line_number: int) -> str | None:
        for i in range(line_number - 1, max(-1, line_number - 60), -1):
            if i >= len(self._source_lines):
                continue
            line = self._source_lines[i]
            for pattern in FUNCTION_PATTERNS:
                m = pattern.search(line)
                if m and m.group(1) not in JS_KEYWORDS:
                    return m.group(1)
        return None

    def _preceding_marker(self, line_number: int) -> dict | None:
        for i in range(line_number - 2, max(-1, line_number - 7), -1):
            if 0 <= i < len(self._source_lines):
                m = MARKER_PATTERN.search(self._source_lines[i])
                if m:
                    return {"name": m.group("name"), "hash": m.group("hash"), "line": i + 1}
        return None
