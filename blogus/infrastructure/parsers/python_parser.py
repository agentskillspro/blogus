"""Find LLM API calls in Python source.

Detects OpenAI (chat completions and responses), Anthropic (messages),
LiteLLM and LangChain chat model calls with Python's ast module and extracts
what they send as a structured value: every prompt-bearing argument
(messages, system, input, instructions, prompt, ...) with lists, dicts and
content blocks kept intact.

Names are resolved the way Python would at the call: the last assignment
before the call in the same function, else the enclosing scope, else the
module. Anything blogus cannot resolve to a literal is kept as a placeholder
({"ref": name} or {"expr": source}), so editing that code still changes the
hash; a value built at runtime in another module is not followed.

A `@blogus:<name> sha256:<hex>` comment belongs to the statement directly
below it (the comment block immediately above the statement's first line).
"""

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# Marker comments: "@blogus:<name> sha256:<hex>" (the 0.3 "@blogus:<name>@v3" form still parses)
MARKER_PATTERN = re.compile(
    r"@blogus:(?P<name>[\w.-]+)(?:@v(?P<version>\d+))?(?:\s+sha256:(?P<hash>[a-fA-F0-9]+))?",
)

# Keyword arguments that carry prompt content.
PROMPT_KEYWORDS = (
    "messages",
    "system",
    "input",
    "instructions",
    "prompt",
    "content",
    "contents",
    "tools",
)
LITELLM_FUNCS = {"completion", "acompletion", "text_completion", "atext_completion", "responses"}
# LangChain chat models are called with a message list; a dict argument is a
# runnable chain's input, which is not matched (too many false positives).
LANGCHAIN_METHODS = {"invoke", "ainvoke", "stream", "astream"}
MAX_DEPTH = 12
# How many names, attributes and function returns a callee is followed through
# to find the LLM function it stands for (`self.completion = litellm.completion`).
MAX_CALLEE_DEPTH = 6
# Modules whose import means the file probably talks to an LLM. Used only to
# tell the user which files had no call blogus could find (scan coverage).
LLM_SDKS = {
    "openai",
    "anthropic",
    "litellm",
    "instructor",
    "langchain",
    "langchain_openai",
    "langchain_anthropic",
    "langchain_core",
    "langchain_community",
    "google.genai",
    "google.generativeai",
    "mistralai",
    "cohere",
    "groq",
    "ollama",
}
# Representation steps per call: bounds the work (and the hash input) however
# names are reassigned; beyond it, source text stands in for values.
MAX_WORK = 2000
PARTIAL = (ast.Assign, ast.AugAssign, ast.AnnAssign)
LOOPS = (ast.For, ast.AsyncFor)
COMPOUND: tuple = tuple(
    getattr(ast, n)
    for n in ("If", "For", "AsyncFor", "While", "Try", "TryStar", "With", "AsyncWith", "Match")
    if hasattr(ast, n)
)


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
    stmt_line: int | None = None  # first line of the statement holding the call
    payload: dict | None = None  # structured prompt (what is hashed)
    # The extraction couldn't follow everything the call sends (too complex, or
    # the source was misread): the scanner hashes the whole file instead.
    incomplete: bool = False
    markable: bool = True  # a marker comment can safely go above it
    messages: list[dict[str, str]] = field(default_factory=list)

    @property
    def hash_input(self) -> str:
        if self.payload is None:
            return self.prompt_text
        return json.dumps(self.payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def match_api(chain: list[str]) -> str | None:
    """Which provider API a call chain like ['client','chat','completions','create'] is."""
    low = [c.lower() for c in chain]
    if not low:
        return None
    if low[0] == "litellm" and low[-1] in LITELLM_FUNCS:
        return "litellm"
    if low[-3:] in (["chat", "completions", "create"], ["chat", "completions", "parse"]):
        return "instructor" if low[0] == "instructor" else "openai"
    if low[-2:] == ["chatcompletion", "create"]:
        return "openai"
    if low[-2:] in (["responses", "create"], ["responses", "parse"], ["responses", "stream"]):
        return "openai"
    if low[-2:] in (["messages", "create"], ["messages", "stream"]):
        return "anthropic"
    return None


class _Scope:
    def __init__(self, node: ast.AST, parent: "_Scope | None"):
        self.node = node
        self.parent = parent
        self.assigns: dict[str, list[tuple[tuple[int, int], ast.AST | None, ast.AST]]] = {}
        self.is_class = isinstance(node, ast.ClassDef)

    @property
    def start(self) -> tuple[int, int]:
        return (getattr(self.node, "lineno", 0), getattr(self.node, "col_offset", 0))


class PythonPromptParser:
    def __init__(self):
        self.detected_prompts: list[DetectedPrompt] = []
        # An LLM SDK module the last parsed file imports (None if none).
        self.llm_sdk: str | None = None

    def parse_file(self, file_path: Path) -> list[DetectedPrompt]:
        self.llm_sdk = None
        try:
            source = file_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            return []
        return self.parse_string(source, file_path)

    def parse_string(self, source: str, filename: str | Path = "<string>") -> list[DetectedPrompt]:
        self.detected_prompts = []
        self._file = Path(filename)
        self._lines = source.splitlines()
        self._imports: dict[str, str] = {}
        self._used_markers: set[int] = set()
        self.llm_sdk = None
        try:
            tree = ast.parse(source, filename=str(filename))
        except (SyntaxError, ValueError):
            return self._regex_fallback()
        self._collect_imports(tree)
        self.llm_sdk = _llm_sdk(tree)
        self._parents: dict[int, ast.AST] = {}
        self._field: dict[int, str] = {}  # which field of its parent a node sits in
        for n in ast.walk(tree):
            for fname, value in ast.iter_fields(n):
                for c in value if isinstance(value, list) else [value]:
                    if isinstance(c, ast.AST):
                        self._parents[id(c)] = n
                        self._field[id(c)] = fname
        self._compound_cache: dict[int, frozenset] = {}
        module = _Scope(tree, None)
        self._scope_of: dict[int, _Scope] = {}
        self._build_scopes(tree, module)
        self._visit(tree, module, None, None)
        self._scan_markers()
        self.detected_prompts.sort(key=lambda d: (d.line_number, d.detection_type))
        return self.detected_prompts

    # ------------------------------------------------------------- collection

    def _collect_imports(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    self._imports[alias.asname or root] = alias.name if alias.asname else root
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    self._imports[alias.asname or alias.name] = f"{node.module or ''}.{alias.name}"

    def _build_scopes(self, node: ast.AST, scope: _Scope) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope.assigns.setdefault(child.name, []).append((_pos(child), child, child))
                inner = _Scope(child, scope)
                self._scope_of[id(child)] = inner
                self._build_scopes(child, inner)
                continue
            if isinstance(child, ast.Lambda):
                inner = _Scope(child, scope)
                self._scope_of[id(child)] = inner
                self._build_scopes(child, inner)
                continue
            targets: list[ast.AST] = []
            value: ast.AST | None = None
            if isinstance(child, ast.Assign):
                targets, value = child.targets, child.value
            elif isinstance(child, ast.AnnAssign) and child.value is not None:
                targets, value = [child.target], child.value
            elif isinstance(child, ast.AugAssign):
                targets = [child.target]
                value = ast.copy_location(
                    ast.BinOp(left=child.target, op=child.op, right=child.value), child
                )
            elif isinstance(child, ast.NamedExpr):
                targets, value = [child.target], child.value
            elif isinstance(child, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
                for t in (
                    [child.target]
                    if isinstance(child, (ast.For, ast.AsyncFor))
                    else [i.optional_vars for i in child.items if i.optional_vars is not None]
                ):
                    loop = isinstance(child, (ast.For, ast.AsyncFor))
                    for n in ast.walk(t):
                        if isinstance(n, ast.Name):
                            # for x in items: x is "each of items"; with ... as x: unknown
                            scope.assigns.setdefault(n.id, []).append(
                                (_pos(child), child if loop else None, child)
                            )
            for target in targets:
                base = target
                while isinstance(base, (ast.Subscript, ast.Attribute)):
                    base = base.value
                if base is not target and isinstance(base, ast.Name):
                    # x["k"] = v changes what x holds without replacing it: count the
                    # whole statement as a possible value, never as one that cuts
                    # off earlier ones (see _candidates).
                    scope.assigns.setdefault(base.id, []).append((_pos(child), child, child))
                    continue
                if isinstance(target, ast.Name):
                    scope.assigns.setdefault(target.id, []).append((_pos(child), value, child))
                elif isinstance(target, (ast.Tuple, ast.List)):
                    paired = (
                        isinstance(value, (ast.Tuple, ast.List))
                        and len(value.elts) == len(target.elts)
                        and not any(isinstance(e, ast.Starred) for e in target.elts)
                    )
                    if paired:  # a, b = "x", "y": each name gets its own value
                        for elt, val in zip(target.elts, value.elts, strict=True):
                            if isinstance(elt, ast.Name):
                                scope.assigns.setdefault(elt.id, []).append(
                                    (_pos(child), val, child)
                                )
                        continue
                    for elt in ast.walk(target):  # unpacking from something else: value unknown
                        if isinstance(elt, ast.Name):
                            scope.assigns.setdefault(elt.id, []).append((_pos(child), None, child))
            self._build_scopes(child, scope)

    # ----------------------------------------------------------------- visit

    def _visit(
        self, node: ast.AST, scope: _Scope, function: str | None, stmt: ast.stmt | None
    ) -> None:
        for child in ast.iter_child_nodes(node):
            child_scope, child_function, child_stmt = scope, function, stmt
            if id(child) in self._scope_of:
                child_scope = self._scope_of[id(child)]
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    child_function = child.name
            if isinstance(child, ast.stmt):
                child_stmt = child
            if isinstance(child, ast.Call):
                self._check_call(child, child_scope, child_function, child_stmt)
            self._visit(child, child_scope, child_function, child_stmt)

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

    def _check_call(
        self, node: ast.Call, scope: _Scope, function: str | None, stmt: ast.stmt | None
    ) -> None:
        self._budget = MAX_WORK
        self._incomplete = False
        self._following: set[int] = set()  # functions being followed (no recursion)
        api = match_api(self._chain(node.func))
        if not api:
            api = self._callee_api(node.func, scope, (_pos(node), node), 0, set())
        if not api and self._is_langchain_call(node, scope):
            api = "langchain"
        if not api:
            return
        payload: dict = {}
        if api == "langchain":
            payload["messages"] = self._repr(node.args[0], scope, (_pos(node), node), 0)
        for kw in node.keywords:
            if kw.arg is None:
                payload.setdefault("**", []).append(
                    self._repr(kw.value, scope, (_pos(node), node), 0)
                )
            elif kw.arg in PROMPT_KEYWORDS:
                payload[kw.arg] = self._repr(kw.value, scope, (_pos(node), node), 0)
        if not payload and node.args:
            payload["args"] = [self._repr(a, scope, (_pos(node), node), 0) for a in node.args]
        if not payload:
            return
        stmt_line = stmt.lineno if stmt is not None else node.lineno
        marker = self._marker_above(stmt_line)
        self.detected_prompts.append(
            DetectedPrompt(
                file_path=self._file,
                line_number=node.lineno,
                end_line=getattr(node, "end_lineno", node.lineno),
                prompt_text=_display(payload),
                detection_type="llm_call",
                api_type=api,
                function_name=function,
                variable_name=None,
                linked_prompt=marker["name"] if marker else None,
                version_info=marker["hash"] if marker else None,
                marker_line=marker["line"] if marker else None,
                stmt_line=stmt_line,
                payload=payload,
                incomplete=self._incomplete,
            )
        )

    def _callee_api(
        self, expr: ast.AST | None, scope: _Scope, ref: tuple, depth: int, seen: set[int]
    ) -> str | None:
        """The provider API of an LLM function reached through a wrapper.

        `complete = litellm.completion`, `self.create = client.chat.completions.create`,
        a `@property` or same-file function returning `litellm.completion`: the
        callee is followed through names, `self.<attr>` assignments in its
        class and function returns to a reference to a known API function.
        """
        if expr is None or depth > MAX_CALLEE_DEPTH or id(expr) in seen:
            return None
        seen.add(id(expr))
        if isinstance(expr, ast.Attribute):
            api = match_api(self._chain(expr))
            if api:
                return api
            base = expr.value
            if isinstance(base, ast.Name) and base.id in ("self", "cls"):
                for value, where, at in self._class_attr(expr.attr, scope):
                    api = self._callee_api(value, where, at, depth + 1, seen)
                    if api:
                        return api
            return None
        if isinstance(expr, ast.Name):
            if expr.id in self._imports:  # from litellm import completion
                return match_api(self._chain(expr))
            for value, where, at in self._candidates(expr.id, scope, ref):
                if isinstance(value, ast.expr):
                    api = self._callee_api(value, where, at, depth + 1, seen)
                    if api:
                        return api
            return None
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            # make_client(): what a same-file function returns
            for value, _where, _at in self._candidates(expr.func.id, scope, ref):
                if isinstance(value, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    api = self._returns_api(value, depth, seen)
                    if api:
                        return api
        return None

    def _returns_api(self, fn: ast.AST, depth: int, seen: set[int]) -> str | None:
        inner = self._scope_of.get(id(fn))
        if inner is None:
            return None
        for ret in _own_returns(fn):
            api = self._callee_api(ret.value, inner, (_pos(ret), ret), depth + 1, seen)
            if api:
                return api
        return None

    def _class_attr(self, attr: str, scope: _Scope) -> list:
        """What `self.<attr>` may be in the class around `scope`: a property's
        return values, a class attribute, or any `self.<attr> = value` in a method."""
        cls: _Scope | None = scope
        while cls is not None and not cls.is_class:
            cls = cls.parent
        if cls is None:
            return []
        out = []
        for _where, value, stmt in cls.assigns.get(attr, []):
            if isinstance(value, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(
                    (isinstance(d, ast.Name) and d.id in ("property", "cached_property"))
                    or (isinstance(d, ast.Attribute) and d.attr == "cached_property")
                    for d in value.decorator_list
                ):
                    inner = self._scope_of.get(id(value))
                    out += [(r.value, inner, (_pos(r), r)) for r in _own_returns(value)]
            elif isinstance(value, ast.expr):
                out.append((value, cls, (_pos(stmt), stmt)))
        for method in cls.node.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            inner = self._scope_of.get(id(method))
            for n in ast.walk(method):
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign) and n.value is not None:
                    targets, value = [n.target], n.value
                else:
                    continue
                if any(
                    isinstance(t, ast.Attribute)
                    and t.attr == attr
                    and isinstance(t.value, ast.Name)
                    and t.value.id == "self"
                    for t in targets
                ):
                    out.append((value, inner, (_pos(n), n)))
        return out

    def _is_langchain_call(self, node: ast.Call, scope: _Scope) -> bool:
        """`.invoke([...])` and friends: a chat model called with a message list,
        mirroring the JS rule. The list may be a name bound to one in this file."""
        if (
            not isinstance(node.func, ast.Attribute)
            or node.func.attr not in LANGCHAIN_METHODS
            or not node.args
        ):
            return False
        first = node.args[0]
        if isinstance(first, ast.List):
            return True
        return isinstance(first, ast.Name) and self._bound_to_list(
            first.id, scope, (_pos(node), node), set()
        )

    def _bound_to_list(self, name: str, scope: _Scope, ref: tuple, seen: set[str]) -> bool:
        if name in seen:
            return False
        seen.add(name)
        for value, where, at in self._candidates(name, scope, ref):
            if isinstance(value, ast.List):
                return True
            if isinstance(value, ast.Name) and self._bound_to_list(value.id, where, at, seen):
                return True
        return False

    # -------------------------------------------------------- representation

    def _branch_path(self, node: ast.AST) -> tuple:
        """Which branch of each if/loop/try/with/match `node` sits in, outermost first.

        One step per enclosing compound statement: (statement id, field), where
        field is body/orelse/handlers/finalbody/test/..., and except handlers
        and match cases count as their own branches.
        """
        key = id(node)
        if key not in self._compound_cache:
            path, cur = [], node
            while True:
                parent = self._parents.get(id(cur))
                if parent is None or isinstance(
                    parent,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.Module),
                ):
                    break
                if isinstance(parent, COMPOUND + (ast.ExceptHandler, ast.match_case)):
                    path.append((id(parent), self._field.get(id(cur), "")))
                cur = parent
            self._compound_cache[key] = tuple(reversed(path))
        return self._compound_cache[key]

    def _loops_around(self, node: ast.AST) -> set[int]:
        found, cur = set(), self._parents.get(id(node))
        while cur is not None and not isinstance(
            cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.Module)
        ):
            if isinstance(cur, (ast.For, ast.AsyncFor, ast.While)):
                found.add(id(cur))
            cur = self._parents.get(id(cur))
        return found

    def _inside(self, node: ast.AST, ancestors: set[int]) -> bool:
        cur = self._parents.get(id(node))
        while cur is not None:
            if id(cur) in ancestors:
                return True
            cur = self._parents.get(id(cur))
        return False

    def _always_before(self, assignment: ast.AST, reader: ast.AST) -> bool:
        """The assignment runs on every path to the read: it is in the same branch
        of every compound statement around it as the read is. A walrus inside an
        expression may be skipped (and, or, if-else), so it never counts."""
        if isinstance(assignment, ast.NamedExpr):
            return False
        a, r = self._branch_path(assignment), self._branch_path(reader)
        return len(a) <= len(r) and r[: len(a)] == a

    def _candidates(self, name: str, scope: _Scope, ref: tuple) -> list:
        """The values `name` may hold where it is read, as [(value, scope, ref)].

        In the reading scope: walk back from the read through earlier
        assignments and stop at the first one that always runs on the way there
        (not inside an if/loop/try the read is outside of): Python's reaching
        definitions, approximately. In an enclosing function or the module,
        read later when the inner code runs: every assignment.
        """
        pos, anchor = ref
        current: _Scope | None = scope
        at, innermost = pos, True
        while current is not None:
            if current.is_class and not innermost:
                current = current.parent  # class bodies are not visible from methods
                continue
            binds = current.assigns.get(name)
            if binds:
                if not innermost:
                    self._budget -= len(binds)
                    return [(value, current, (where, node)) for where, value, node in binds]
                chosen = []
                # Inside a loop, an assignment later in the loop reaches the next iteration.
                loops = self._loops_around(anchor)
                if loops:
                    for where, value, node in binds:
                        if where >= at and self._inside(node, loops):
                            chosen.append((value, current, (where, node)))
                            self._budget -= 1
                for where, value, node in reversed([b for b in binds if b[0] < at]):
                    chosen.append((value, current, (where, node)))
                    self._budget -= 1
                    if value is not node and self._always_before(node, anchor):
                        break  # always runs before the read: earlier ones can't reach it
                return list(reversed(chosen))
            at = current.start
            current = current.parent
            innermost = False
        return []

    def _returns(self, name: str, scope: _Scope, ref: tuple, depth: int) -> list:
        """What a same-file function called `name` returns, represented."""
        out = []
        for value, _where, _ref in self._candidates(name, scope, ref):
            if (
                not isinstance(value, (ast.FunctionDef, ast.AsyncFunctionDef))
                or id(value) in self._following
            ):
                continue
            inner = self._scope_of.get(id(value))
            self._following.add(id(value))
            try:
                for ret in _own_returns(value):
                    if ret.value is not None:
                        out.append(self._repr(ret.value, inner, (_pos(ret), ret), depth + 1))
            finally:
                self._following.discard(id(value))
        return out

    def _repr(self, node: ast.AST | None, scope: _Scope, line: tuple, depth: int):
        if node is None:
            return {"expr": "?"}
        self._budget -= 1
        if depth > MAX_DEPTH or self._budget <= 0:
            self._incomplete = True
            return {"expr": "?"}

        def r(n):
            return self._repr(n, scope, line, depth + 1)

        if isinstance(node, ast.Constant):
            v = node.value
            return v if isinstance(v, (str, int, float, bool)) or v is None else repr(v)
        if isinstance(node, ast.JoinedStr):
            parts: list = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
                elif isinstance(value, ast.FormattedValue):
                    inner = r(value.value)
                    if isinstance(inner, dict) and set(inner) == {"ref"}:
                        inner = "{" + ast.unparse(value.value) + "}"
                    if value.conversion != -1 or value.format_spec is not None:  # {x!r:.2f}
                        inner = {
                            "value": inner,
                            "conversion": value.conversion,
                            "format": r(value.format_spec) if value.format_spec else None,
                        }
                    parts.append(inner)
            if all(isinstance(p, str) for p in parts):
                return "".join(parts)
            return {"fstring": parts}  # keep resolved values that aren't plain strings
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = r(node.left), r(node.right)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
            return {"concat": [left, right]}
        if isinstance(node, ast.BinOp):  # "Say %s" % s, and other operators
            return {"op": type(node.op).__name__, "left": r(node.left), "right": r(node.right)}
        if isinstance(node, ast.Starred):
            return {"spread": r(node.value)}
        if isinstance(node, (ast.List, ast.Tuple)):
            return [r(e) for e in node.elts]
        if isinstance(node, ast.Dict):
            out = {}
            for key, value in zip(node.keys, node.values, strict=False):
                if key is None:
                    out["**" + ast.unparse(value)] = r(value)
                elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                    out[key.value] = r(value)
                else:
                    out["{" + ast.unparse(key) + "}"] = r(value)
            return out
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):  # a partial update
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            return {"update": ast.unparse(target), "with": r(node.value)}
        if isinstance(node, ast.Name):
            values = [
                {"ref": node.id}
                if v is None or (isinstance(v, ast.stmt) and not isinstance(v, PARTIAL + LOOPS))
                else {"each": self._repr(v.iter, where, at, depth + 1)}
                if isinstance(v, LOOPS)
                else self._repr(v, where, at, depth + 1)
                for v, where, at in self._candidates(node.id, scope, line)
            ]
            unique: list = []
            for v in values:
                if v not in unique:
                    unique.append(v)
            if not unique:
                return {"ref": node.id}
            return unique[0] if len(unique) == 1 else {"one_of": unique}
        if isinstance(node, ast.Call):
            out: dict = {"call": ast.unparse(node.func)}
            if isinstance(node.func, ast.Attribute):
                out["on"] = r(node.func.value)
            if node.args:
                out["args"] = [r(a) for a in node.args]
            if node.keywords:
                out["kwargs"] = {(kw.arg or "**"): r(kw.value) for kw in node.keywords}
            if isinstance(node.func, ast.Name):  # a function in this file: what it returns counts
                returns = self._returns(node.func.id, scope, line, depth)
                if returns:
                    out["returns"] = returns
            return out
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            # [f(x) for x in items]: the shape, and what it iterates over, resolved
            out = {"comprehension": ast.unparse(node), "over": [r(g.iter) for g in node.generators]}
            return out
        if isinstance(node, ast.IfExp):
            return {"if": r(node.test), "then": r(node.body), "else": r(node.orelse)}
        if isinstance(node, ast.BoolOp):
            return {type(node.op).__name__.lower(): [r(v) for v in node.values]}
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            base = r(node.value)
            if base == {"ref": ast.unparse(node.value)}:  # nothing known about the base
                return {"ref": ast.unparse(node)}
            if isinstance(node, ast.Attribute):
                return {"attr": node.attr, "of": base}
            return {"item": r(node.slice), "of": base}
        return {"expr": ast.unparse(node)}

    # ---------------------------------------------------------------- markers

    def _marker_above(self, stmt_line: int) -> dict | None:
        """A marker in the comment block directly above line `stmt_line` (1-based)."""
        i = stmt_line - 2
        while 0 <= i < len(self._lines) and self._lines[i].strip().startswith("#"):
            if i + 1 not in self._used_markers:
                m = MARKER_PATTERN.search(self._lines[i])
                if m:
                    self._used_markers.add(i + 1)
                    return {
                        "name": m.group("name"),
                        "hash": (m.group("hash") or "").lower() or None,
                        "line": i + 1,
                    }
            i -= 1
        return None

    def _scan_markers(self) -> None:
        for i, line in enumerate(self._lines, 1):
            if i in self._used_markers or not line.strip().startswith("#"):
                continue
            m = MARKER_PATTERN.search(line)
            if m:
                self.detected_prompts.append(
                    DetectedPrompt(
                        file_path=self._file,
                        line_number=i,
                        end_line=i,
                        prompt_text="",
                        detection_type="marker",
                        api_type=None,
                        function_name=None,
                        variable_name=None,
                        linked_prompt=m.group("name"),
                        version_info=(m.group("hash") or "").lower() or None,
                        marker_line=i,
                    )
                )

    def _regex_fallback(self) -> list[DetectedPrompt]:
        """Files that don't parse still get their LLM calls reported (prompt unknown)."""
        # Match dotted names once, then let the AST parser's provider rules decide.
        source = "\n".join(self._lines)
        dotted = re.compile(r"\b\w+(?:\s*\.\s*\w+)+")
        call = re.compile(r"\s*\(")
        found = []
        offset, i = 0, 1
        for match in dotted.finditer(source):
            if not call.match(source, match.end()):
                continue
            chain = re.split(r"\s*\.\s*", match.group())
            if match_api(chain) is None:
                continue
            i += source.count("\n", offset, match.start())
            offset = match.start()
            line = self._lines[i - 1]
            if line.lstrip().startswith("#"):
                continue
            found.append(
                DetectedPrompt(
                    file_path=self._file,
                    line_number=i,
                    end_line=i + match.group().count("\n"),
                    prompt_text=line.strip(),
                    detection_type="llm_call",
                    api_type="unknown",
                    function_name=None,
                    variable_name=None,
                    linked_prompt=None,
                    version_info=None,
                    stmt_line=i,
                    incomplete=True,  # the file doesn't parse: hash all of it
                    markable=False,
                )
            )
        return found


def _llm_sdk(tree: ast.AST) -> str | None:
    """The first LLM SDK module the file imports (type-only modules aside)."""
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            if "types" in parts:
                continue
            for n in (".".join(parts[:2]), parts[0]):
                if n in LLM_SDKS:
                    return n
    return None


def _own_returns(fn: ast.AST) -> list[ast.Return]:
    """Return statements of `fn` itself, not of functions or lambdas nested in it."""
    found, todo = [], list(ast.iter_child_nodes(fn))
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(n, ast.Return):
            found.append(n)
        todo.extend(ast.iter_child_nodes(n))
    return sorted(found, key=_pos)


def _pos(node: ast.AST) -> tuple[int, int]:
    return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _display(payload: dict) -> str:
    """Readable prompt text for `blogus show`: chat messages as [role] lines."""
    lines = []
    for key in sorted(payload):
        value = payload[key]
        if (
            key == "messages"
            and isinstance(value, list)
            and all(isinstance(m, dict) and "role" in m and "content" in m for m in value)
        ):
            for m in value:
                content = m.get("content")
                text = (
                    content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                )
                lines.append(f"[{m.get('role', '?')}] {text}")
        elif isinstance(value, str):
            lines.append(f"[{key}] {value}")
        else:
            lines.append(f"[{key}] {json.dumps(value, ensure_ascii=False, sort_keys=True)}")
    return "\n".join(lines)
