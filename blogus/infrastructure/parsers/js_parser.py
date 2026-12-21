"""Find LLM API calls in JavaScript and TypeScript source.

Regex based, with a small lexer so text inside comments and string literals is
never mistaken for a call: OpenAI and Anthropic SDK calls, the Vercel AI SDK
and LangChain. Each call is reported once.

What is hashed is the call's whole argument list (comments removed, runs of
whitespace outside strings collapsed), so the system prompt, every message
and any expression in them count, plus the values of string constants the
call references by name (all assignments to that name in the file). Values
built in other modules are not followed.

A `@blogus:<name> sha256:<hex>` comment belongs to the statement directly
below it.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# Most specific first: the first pattern to claim a call position wins.
LLM_CALL_PATTERNS = [
    # Whitespace and line breaks may separate the parts of a chain:
    #   client.messages
    #     .create({...})
    (r"\bchat\s*\??\.\s*completions\s*\??\.\s*(?:create|parse)\s*\(", "openai"),
    (r"\bresponses\s*\??\.\s*(?:create|parse|stream)\s*\(", "openai"),
    (r"\bmessages\s*\??\.\s*(?:create|stream)\s*\(", "anthropic"),
    (r"\b(?:generateText|streamText|generateObject|streamObject)\s*\(", "vercel-ai"),
    (r"\.invoke\s*\(\s*\[", "langchain"),
]

# `from "pkg"`, `import "pkg"`, `require("pkg")` and `import("pkg")`: used
# only to tell the user which files had no call blogus could find.
LLM_SDK_IMPORT = re.compile(
    r"""(?:\bfrom|\bimport|\brequire\s*\(|\bimport\s*\()\s*(["'])(?P<pkg>[^"'\n]+)\1"""
)
LLM_SDK_PACKAGES = {
    "openai",
    "@anthropic-ai/sdk",
    "ai",
    "langchain",
    "@google/genai",
    "@google/generative-ai",
    "@mistralai/mistralai",
    "cohere-ai",
    "groq-sdk",
    "ollama",
}
LLM_SDK_SCOPES = ("@ai-sdk/", "@langchain/")


def _is_llm_sdk(pkg: str) -> bool:
    return pkg in LLM_SDK_PACKAGES or pkg.startswith(LLM_SDK_SCOPES)


MARKER_PATTERN = re.compile(
    r"@blogus:(?P<name>[\w.-]+)(?:@v(?P<version>\d+))?(?:\s+sha256:(?P<hash>[a-fA-F0-9]+))?",
)

# NAME = value, with or without const/let/var (so reassignments count too).
CONST_ASSIGN = re.compile(
    r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?::\s*(?:[\w.<>\[\]| ,]+|\{[^{}=;]*\})\s*)?(?:[-+*/%&|^]|\?\?|\|\||&&)?=(?![=>])\s*"
)
# for (const x of items) / for (const [k, v] in obj): x is each item of items.
FOR_OF = re.compile(r"\bfor\s*(?:await\s*)?\(\s*(?:const|let|var)\s+")
# obj.key = value, obj["key"] += value: a change to what obj holds.
PROP_ASSIGN = re.compile(
    r"(?<![\w$.])([A-Za-z_$][\w$]*)(?:\??\.[A-Za-z_$][\w$]*|\[[^\]\n]*\])+\s*(?:[-+]|\?\?)?=(?![=>])\s*"
)
# const { a, b: c } = value / const [x, y] = value: each name depends on value.
DESTRUCTURE = re.compile(r"\b(?:const|let|var)\s*([{\[])")
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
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
# A line ending in one of these continues onto the next line.
CONTINUATION = (
    "=",
    "(",
    ",",
    "+",
    "-",
    "*",
    "?",
    ":",
    "&&",
    "||",
    "??",
    "=>",
    ".",
    "await",
    "return",
    "new",
    "[",
)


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
    stmt_line: int | None = None
    payload: dict | None = None
    incomplete: bool = False  # extraction can't be trusted: the scanner hashes the whole file
    markable: bool = True
    messages: list[dict[str, str]] = field(default_factory=list)

    @property
    def hash_input(self) -> str:
        if self.payload is None:
            return self.prompt_text
        return json.dumps(self.payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# After one of these characters (or keywords), "/" starts a regex literal,
# not a division.
REGEX_AFTER_CHARS = set("(,=:[!&|?{};+-*%<>~^")
REGEX_AFTER_WORDS = {
    "return",
    "typeof",
    "case",
    "do",
    "else",
    "in",
    "of",
    "new",
    "delete",
    "void",
    "throw",
    "yield",
    "await",
    "instanceof",
}


def lex(source: str) -> tuple[list[str], dict[int, int]]:
    """Classify each character: 'c' code, 'q' quoted string, 's' template text,
    'r' regex literal, 'm' comment. Also returns {start: end} for every top-level template
    literal (end exclusive), so its full text, ${...} included, can be read."""
    kinds = ["c"] * len(source)
    templates: dict[int, int] = {}
    i, n = 0, len(source)
    # One entry per open ${...}: [brace depth, index of the template's opening backtick].
    stack: list[list[int]] = []
    last_sig = ""  # last significant code token, to tell regex from division

    def read_template(j: int) -> int:
        """Scan template text from j until the closing backtick or the next ${."""
        while j < n:
            if source[j] == "\\":
                j += 2
                continue
            if source[j] == "`":
                return j + 1
            if source[j] == "$" and j + 1 < n and source[j + 1] == "{":
                return j + 2
            j += 1
        return n

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            j = source.find("\n", i)
            j = n if j == -1 else j
            kinds[i:j] = ["m"] * (j - i)
            i = j
            continue
        if ch == "/" and nxt == "*":
            j = source.find("*/", i + 2)
            j = n if j == -1 else j + 2
            kinds[i:j] = ["m"] * (j - i)
            i = j
            continue
        if ch == "/" and (
            last_sig == "" or last_sig in REGEX_AFTER_CHARS or last_sig in REGEX_AFTER_WORDS
        ):
            j, in_class = i + 1, False
            while j < n and source[j] != "\n":
                c = source[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    j += 1
                    while j < n and (source[j].isalnum() or source[j] == "_"):
                        j += 1  # flags
                    break
                j += 1
            kinds[i:j] = ["r"] * (j - i)
            i, last_sig = j, ")"
            continue
        if ch in "\"'":
            j = i + 1
            while j < n and source[j] != ch and source[j] != "\n":
                j += 2 if source[j] == "\\" else 1
            j = min(j + 1, n)
            kinds[i:j] = ["q"] * (j - i)
            i, last_sig = j, ")"
            continue
        if ch == "`" or (ch == "}" and stack and stack[-1][0] == 0):
            opening = i if ch == "`" else stack.pop()[1]
            j = read_template(i + 1)
            kinds[i:j] = ["s"] * (j - i)
            if source[j - 2 : j] == "${" and j <= n and source[j - 1] == "{":
                stack.append([0, opening])
            else:
                templates[opening] = j  # a whole template literal, nested or not
            i, last_sig = j, ")"
            continue
        if stack:
            if ch == "{":
                stack[-1][0] += 1
            elif ch == "}":
                stack[-1][0] -= 1
        if not ch.isspace():
            if ch.isalnum() or ch in "_$":
                j = i
                while j < n and (source[j].isalnum() or source[j] in "_$"):
                    j += 1
                last_sig = source[i:j]
                i = j
                continue
            last_sig = ch
        i += 1
    return kinds, templates


class JSPromptParser:
    def __init__(self):
        self.detected_prompts: list[JSDetectedPrompt] = []
        # An LLM SDK package the last parsed file imports (None if none).
        self.llm_sdk: str | None = None

    def parse_file(self, file_path: Path) -> list[JSDetectedPrompt]:
        self.llm_sdk = None
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        return self.parse_string(source, file_path)

    def parse_string(
        self, source: str, filename: str | Path = "<string>"
    ) -> list[JSDetectedPrompt]:
        self.detected_prompts = []
        self._file = Path(filename)
        self._source = source
        self._lines = source.splitlines()
        self._kinds, self._templates = lex(source)
        self._line_starts = [0]
        for m in re.finditer("\n", source):
            self._line_starts.append(m.end())
        self._used_markers: set[int] = set()
        self.uncertain = False
        # import { generateText as gen } from "ai": gen(...) is the same call.
        self._aliases = [
            (rf"(?<![\w$.]){re.escape(m.group(2))}\s*\(", "vercel-ai")
            for m in re.finditer(
                r"\b(generateText|streamText|generateObject|streamObject)\s+as\s+([A-Za-z_$][\w$]*)",
                source,
            )
        ]
        self.llm_sdk = self._llm_sdk()
        self._consts = self._string_constants()
        self._scan_calls()
        if self.uncertain:  # one misread makes the whole file's extraction suspect
            for d in self.detected_prompts:
                d.incomplete = True
        self._scan_markers()
        self.detected_prompts.sort(key=lambda d: (d.line_number, d.detection_type))
        return self.detected_prompts

    # ----------------------------------------------------------------- helpers

    def _line_of(self, pos: int) -> int:
        lo, hi = 0, len(self._line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def _llm_sdk(self) -> str | None:
        """The first LLM SDK package the file imports or requires (None if none)."""
        for m in LLM_SDK_IMPORT.finditer(self._source):
            if self._is_code(m.start()) and _is_llm_sdk(m.group("pkg")):
                return m.group("pkg")
        return None

    def _is_code(self, pos: int) -> bool:
        return 0 <= pos < len(self._kinds) and self._kinds[pos] == "c"

    def _string_literal_at(self, pos: int) -> str | None:
        """The string/template literal starting at `pos` (after spaces), unquoted."""
        while pos < len(self._source) and self._source[pos] in " \t\r\n":
            pos += 1
        if (
            pos >= len(self._source)
            or self._source[pos] not in "\"'`"
            or self._kinds[pos] not in "qs"
        ):
            return None
        if pos in self._templates:  # the whole template, ${...} expressions included
            return self._source[pos + 1 : self._templates[pos] - 1]
        end, kind = pos, self._kinds[pos]
        while end < len(self._kinds) and self._kinds[end] == kind:
            end += 1
        return self._source[pos + 1 : end - 1]

    def _expr_end(self, pos: int) -> int:
        """End of the expression starting at pos: the ; , or line break that ends it."""
        depth, i, n = 0, pos, len(self._source)
        while i < n:
            ch, kind = self._source[i], self._kinds[i]
            if kind == "c":
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    if depth == 0:
                        return i
                    depth -= 1
                elif depth == 0 and ch in ";,":
                    return i
                elif depth == 0 and ch == "\n":
                    before = self._code_text(self._line_of(i)).rstrip()
                    rest = self._source[i + 1 : i + 200].lstrip()
                    if not before.endswith(CONTINUATION) and not rest.startswith(
                        (".", "?", ":", "+", "&&", "||")
                    ):
                        return i
            i += 1
        return n

    def _value_at(self, pos: int) -> tuple[str | dict, set[str]] | None:
        """(value, names it uses) for the expression assigned at pos.

        A lone string or template literal is kept as its text; anything else
        (concatenations, objects, other names) as its normalized source, so any
        edit to it changes the value.
        """
        while pos < len(self._source) and (
            self._source[pos] in " \t\r\n" or self._kinds[pos] == "m"
        ):
            pos += 1
        end = self._expr_end(pos)
        if end <= pos:
            return None
        text = self._string_literal_at(pos)
        if pos in self._templates:
            literal_end = self._templates[pos]
        else:
            literal_end = pos
            while literal_end < end and self._kinds[literal_end] == "q":
                literal_end += 1
        if text is not None and not self._source[literal_end:end].strip():
            if pos in self._templates:  # names used in its ${...} parts (code inside the template)
                return text, set(IDENT.findall(self._code_only(pos, literal_end)))
            # A quoted '${x}' is literal text, not a template: tag it so the two never hash alike.
            return ({"string": text} if "${" in text else text), set()
        # Tagged, so an expression never hashes like a string with the same text.
        return {"expr": self._normalized(pos, end)}, set(IDENT.findall(self._code_only(pos, end)))

    def _string_constants(self) -> dict[str, list]:
        """Every value assigned to each name in the file (all of them: any may be the one used)."""
        found: dict[str, list] = {}
        self._uses: dict[str, set[str]] = {}

        def add(name: str, value) -> None:
            found.setdefault(name, []).append(value[0])
            self._uses.setdefault(name, set()).update(value[1] - {name})

        for pattern in (CONST_ASSIGN, PROP_ASSIGN):
            for m in pattern.finditer(self._source):
                if not self._is_code(m.start()):
                    continue
                value = self._value_at(m.end())
                if value is None:
                    continue
                assigned = self._source[
                    m.start() : m.end()
                ].rstrip()  # "prompt +=", "opts.system ="
                op = re.search(r"(?:\?\?|\|\||&&|[-+*/%&|^])?=$", assigned).group(0)
                target = re.sub(r"\s+", "", assigned[: -len(op)])
                if pattern is PROP_ASSIGN or op != "=":
                    # obj.key = v, x += v: record where and how, not just the value
                    add(m.group(1), ({"set": target, "op": op, "value": value[0]}, value[1]))
                else:
                    add(m.group(1), value)
        for m in DESTRUCTURE.finditer(self._source):
            if not self._is_code(m.start()):
                continue
            open_pos = m.start(1)
            close = self._call_end(open_pos)  # the whole pattern, defaults included
            rest = self._source[close : close + 200]
            eq = re.match(r"\s*(?::\s*[^=;]+?)?\s*=(?![=>])\s*", rest)  # optional TS annotation
            if not eq:
                continue
            value = self._value_at(close + eq.end())
            if value is None:
                continue
            pattern_text = self._normalized(open_pos, close)
            for name in set(IDENT.findall(self._code_only(open_pos, close))):
                add(name, ({"from": value[0], "pattern": pattern_text}, value[1]))
        for m in FOR_OF.finditer(self._source):
            if not self._is_code(m.start()):
                continue
            start = m.end()
            if self._source[start : start + 1] in "{[":
                head_end = self._call_end(start)
            else:
                ident = IDENT.match(self._source, start)
                if not ident:
                    continue
                head_end = ident.end()
            loop = re.match(
                r"\s*(?::\s*[^=;)]+?)?\s+(of|in)\s+", self._source[head_end : head_end + 200]
            )
            if not loop:
                continue
            value = self._value_at(head_end + loop.end())
            if value is None:
                continue
            for name in set(IDENT.findall(self._code_only(start, head_end))):
                add(name, ({"each": value[0], loop.group(1): True}, value[1]))
        return found

    def _refs(self, names: set[str]) -> dict:
        """Values of `names` and, transitively, of the names those values use."""
        refs: dict = {}
        todo = sorted(n for n in names if n in self._consts)
        while todo:
            if len(refs) >= 200:
                self.uncertain = True  # too many to follow: hash the whole file
                break
            name = todo.pop()
            if name in refs:
                continue
            values = self._consts[name]
            refs[name] = values[0] if len(values) == 1 else values
            todo.extend(
                sorted(n for n in self._uses.get(name, ()) if n in self._consts and n not in refs)
            )
        return dict(sorted(refs.items()))

    def _normalized(self, start: int, end: int) -> str:
        """Source between start and end with comments dropped and code whitespace collapsed."""
        out: list[str] = []
        space = False
        for i in range(start, end):
            kind = self._kinds[i]
            ch = self._source[i]
            if kind == "m":
                space = True
                continue
            if kind == "c" and ch in " \t\r\n":
                space = True
                continue
            if space and out:
                out.append(" ")
            space = False
            out.append(ch)
        return "".join(out)

    def _call_end(self, open_pos: int) -> int:
        """Index after the bracket matching the one at open_pos."""
        # If the lexer misread what surrounds this call (it is a heuristic),
        # count brackets in the raw text rather than trust its string spans.
        trust = self._kinds[open_pos] == "c"
        depth = 0
        for i in range(open_pos, len(self._source)):
            if trust and self._kinds[i] != "c":
                continue
            ch = self._source[i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    return i + 1
        return len(self._source)

    def _statement_line(self, line: int) -> int:
        """First line of the statement containing `line` (1-based)."""
        while line > 1:
            prev = self._code_text(line - 1).rstrip()
            if prev == "":
                break
            if not prev.endswith(CONTINUATION) and not self._code_text(line).lstrip().startswith(
                (".", "?.")
            ):
                break
            line -= 1
        return line

    def _code_text(self, line: int) -> str:
        """Line `line` with comments and string contents blanked."""
        start = self._line_starts[line - 1]
        end = self._line_starts[line] - 1 if line < len(self._line_starts) else len(self._source)
        return "".join(
            ch if self._kinds[i] == "c" else ("x" if self._kinds[i] in "qs" else " ")
            for i, ch in enumerate(self._source[start:end], start)
        )

    # ------------------------------------------------------------------- calls

    def _scan_calls(self) -> None:
        claimed: list[tuple[int, int]] = []
        for pattern, api in LLM_CALL_PATTERNS + self._aliases:
            for m in re.finditer(pattern, self._source):
                if any(s <= m.start() < e for s, e in claimed):
                    continue
                # A whole-line // comment is commented-out code: skip it. Call
                # text in a block or trailing comment may be a misread (a regex
                # like /[/*]/ looks like a comment opener): treat as uncertain.
                if self._kinds[m.start()] == "m":
                    line = self._line_of(m.start())
                    if self._comment_line(line) and self._lines[line - 1].lstrip().startswith("//"):
                        continue
                    self.uncertain = True
                # Call-like text the lexer put inside a string, template or
                # regex is either literal text or a sign the lexer misread the
                # file. Either way the extraction can't be trusted: report it,
                # never put a marker in it, and let the scanner hash the file.
                in_code = self._kinds[m.start()] == "c"
                if not in_code:
                    self.uncertain = True
                open_pos = self._source.index("(", m.start())
                end = self._call_end(open_pos)
                claimed.append((m.start(), end))
                args = self._normalized(open_pos, end)
                refs = self._refs(set(IDENT.findall(self._code_only(open_pos, end))))
                payload = {"call": args}
                if refs:
                    payload["refs"] = refs
                line = self._line_of(m.start())
                stmt_line = self._statement_line(line)
                marker = self._marker_above(stmt_line)
                messages = self._messages(self._source[open_pos:end])
                display = "\n".join(f"[{x['role']}] {x['content']}" for x in messages) or args
                if refs:
                    display += "".join(
                        f"\n[{k}] {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                        for k, v in refs.items()
                    )
                self.detected_prompts.append(
                    JSDetectedPrompt(
                        file_path=self._file,
                        line_number=line,
                        end_line=self._line_of(end - 1),
                        prompt_text=display,
                        detection_type="llm_call",
                        api_type=api,
                        function_name=self._containing_function(line),
                        variable_name=None,
                        linked_prompt=marker["name"] if marker else None,
                        version_info=marker["hash"] if marker else None,
                        marker_line=marker["line"] if marker else None,
                        stmt_line=stmt_line,
                        payload=payload,
                        messages=messages,
                        incomplete=not in_code or end >= len(self._source),
                        markable=in_code and self._safe_marker_line(stmt_line),
                    )
                )

    def _code_only(self, start: int, end: int) -> str:
        return "".join(
            ch if self._kinds[i] == "c" else " "
            for i, ch in enumerate(self._source[start:end], start)
        )

    def _messages(self, content: str) -> list[dict[str, str]]:
        msg = re.compile(
            r"\{\s*role\s*:\s*[\"'](\w+)[\"']\s*,\s*content\s*:\s*([`\"'])(.*?)(?<!\\)\2\s*,?\s*\}",
            re.DOTALL,
        )
        return [{"role": x.group(1), "content": x.group(3)} for x in msg.finditer(content)]

    def _containing_function(self, line: int) -> str | None:
        for i in range(line - 1, max(-1, line - 60), -1):
            if i >= len(self._lines):
                continue
            text = self._code_text(i + 1)
            for pattern in FUNCTION_PATTERNS:
                m = pattern.search(text)
                if m and m.group(1) not in JS_KEYWORDS:
                    return m.group(1)
        return None

    # ----------------------------------------------------------------- markers

    def _safe_marker_line(self, line: int) -> bool:
        """A `//` comment can go above `line` without landing in a string or template."""
        start = self._line_starts[line - 1]
        if start >= len(self._kinds) or self._kinds[start] != "c":
            return False
        if any(s < start < e for s, e in self._templates.items()):
            return False
        # Only at a statement boundary: the line starts a statement (not JSX
        # text or a {...} child) and the previous code line ended one.
        first = self._code_text(line).lstrip()[:1]
        if first in ("{", "<", ")", "]", "}") or not first:
            return False
        prev = line - 1
        while prev >= 1 and not self._code_text(prev).strip():
            prev -= 1
        return prev < 1 or self._code_text(prev).rstrip().endswith((";", "{", "}"))

    def _comment_line(self, line: int) -> bool:
        text = self._lines[line - 1] if 0 < line <= len(self._lines) else ""
        stripped = text.strip()
        if not stripped:
            return False
        start = self._line_starts[line - 1] + (len(text) - len(text.lstrip()))
        return self._kinds[start] == "m"

    def _marker_above(self, stmt_line: int) -> dict | None:
        line = stmt_line - 1
        while line >= 1 and self._comment_line(line):
            if line not in self._used_markers:
                m = MARKER_PATTERN.search(self._lines[line - 1])
                if m:
                    self._used_markers.add(line)
                    return {
                        "name": m.group("name"),
                        "hash": (m.group("hash") or "").lower() or None,
                        "line": line,
                    }
            line -= 1
        return None

    def _scan_markers(self) -> None:
        for line in range(1, len(self._lines) + 1):
            if line in self._used_markers or not self._comment_line(line):
                continue
            m = MARKER_PATTERN.search(self._lines[line - 1])
            if m:
                self.detected_prompts.append(
                    JSDetectedPrompt(
                        file_path=self._file,
                        line_number=line,
                        end_line=line,
                        prompt_text="",
                        detection_type="marker",
                        api_type=None,
                        function_name=None,
                        variable_name=None,
                        linked_prompt=m.group("name"),
                        version_info=(m.group("hash") or "").lower() or None,
                        marker_line=line,
                    )
                )
