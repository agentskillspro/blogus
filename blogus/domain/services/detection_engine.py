"""Find every prompt a project ships and hash it.

Four kinds of artifact:

  prompt-file          a .prompt file (YAML front matter plus template)
  skill                a directory with SKILL.md, hashed as a whole
  agent-instructions   CLAUDE.md, AGENTS.md, Cursor/Copilot/... rules
  code                 an LLM API call in Python or JS/TS, with its prompt

Results are deterministic: sorted by id, POSIX paths relative to the root.
"""

from dataclasses import dataclass, field
from pathlib import Path

from blogus.domain.services import hashing
from blogus.domain.services.prompt_parser import ParsedPromptFile, PromptParseError, PromptParser
from blogus.infrastructure.fs.walk import list_files
from blogus.infrastructure.parsers.instruction_files import (
    find_instruction_files,
    find_skills,
    frontmatter,
)
from blogus.infrastructure.parsers.js_parser import JSPromptParser
from blogus.infrastructure.parsers.python_parser import PythonPromptParser

# Version of how LLM calls become hash input (tests/vectors/code_hash.json).
# Bump it, and say so in CHANGELOG.md, whenever a code hash can change; the
# lock's generator records it ("blogus/0.4.0 code/1").
CODE_EXTRACTION = 1

PY_EXT = (".py",)
JS_EXT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
MAX_SOURCE_BYTES = 2_000_000


@dataclass
class Marker:
    """A `@blogus:name sha256:...` comment in code."""

    path: str
    line: int
    name: str
    hash: str | None


@dataclass
class Artifact:
    id: str
    kind: str
    path: str
    sha256: str
    name: str | None = None
    tool: str | None = None  # agent-instructions: claude, cursor, ...
    files: dict[str, str] | None = None  # skill: {relative path: sha256}
    api: str | None = None  # code: openai, anthropic, ...
    symbol: str | None = None  # code: enclosing function
    language: str | None = None  # code: python, javascript, typescript
    line: int | None = None
    end_line: int | None = None
    marker: Marker | None = None  # code: the marker above the call
    text: str | None = None  # code: the extracted prompt (not stored in the lock)
    meta: dict = field(default_factory=dict)

    def lock_entry(self) -> dict:
        """What prompts.lock stores: hashes and locations, never prompt text."""
        entry: dict = {"kind": self.kind, "path": self.path, "sha256": self.sha256}
        if self.name:
            entry["name"] = self.name
        if self.tool:
            entry["tool"] = self.tool
        if self.files is not None:
            entry["files"] = dict(sorted(self.files.items()))
        if self.api:
            entry["api"] = self.api
        if self.symbol:
            entry["symbol"] = self.symbol
        if self.line is not None:
            entry["span"] = {"start_line": self.line, "end_line": self.end_line or self.line}
        return entry

    def to_dict(self) -> dict:
        d = {"id": self.id, **self.lock_entry()}
        if self.language:
            d["language"] = self.language
        if self.marker:
            d["marker"] = {
                "line": self.marker.line,
                "name": self.marker.name,
                "hash": self.marker.hash,
            }
        if self.meta:
            d.update(self.meta)
        return d


@dataclass
class ScanProblem:
    path: str
    message: str
    line: int | None = None
    code: str = "scan.unreadable"  # stable finding code


@dataclass
class ScanResult:
    root: Path
    artifacts: list[Artifact] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)  # markers with no call under them
    problems: list[ScanProblem] = field(default_factory=list)
    prompt_files: dict[str, ParsedPromptFile] = field(default_factory=dict)  # by path
    # Source files scanned for LLM calls, and those that import an LLM SDK but
    # had no call blogus could find: (path, SDK), so coverage gaps are visible.
    code_files: int = 0
    uncovered: list[tuple[str, str]] = field(default_factory=list)

    def by_kind(self, kind: str) -> list[Artifact]:
        return [a for a in self.artifacts if a.kind == kind]

    def counts(self) -> dict[str, int]:
        out = {k: 0 for k in ("prompt-file", "skill", "agent-instructions", "code")}
        for a in self.artifacts:
            out[a.kind] += 1
        return out


def clean_name(value, fallback: str) -> str:
    """A name fit for the lock: a single line of at most 200 characters."""
    if isinstance(value, str):
        value = "".join(ch for ch in value if ch.isprintable() or ch == " ")  # no NUL/control chars
        value = " ".join(value.split())
        if 0 < len(value) <= 200:
            return value
    return fallback


def _read(root: Path, rel: str) -> bytes:
    return (root / rel).read_bytes()


def scan(
    root: Path,
    kinds: tuple[str, ...] = ("prompt-file", "skill", "agent-instructions", "code"),
    exclude: list[str] | None = None,
) -> ScanResult:
    root = Path(root)
    skipped: list[str] = []
    files = list_files(root, exclude, skipped)
    result = ScanResult(root=root)
    for rel in skipped:
        result.problems.append(
            ScanProblem(
                rel.encode("utf-8", "replace").decode("utf-8"),
                "file name has a newline, backslash or invalid UTF-8, so blogus can't lock it; rename it",
                code="scan.unsupported-name",
            )
        )

    if "prompt-file" in kinds:
        _scan_prompt_files(root, files, result)
    if "skill" in kinds:
        _scan_skills(root, files, result)
    if "agent-instructions" in kinds:
        _scan_instructions(root, files, result)
    if "code" in kinds:
        _scan_code(root, files, result)

    result.artifacts.sort(key=lambda a: a.id)
    result.markers.sort(key=lambda m: (m.path, m.line))
    result.problems.sort(key=lambda p: (p.path, p.line or 0, p.message))
    result.uncovered.sort()
    return result


def _scan_prompt_files(root: Path, files: list[str], result: ScanResult) -> None:
    parser = PromptParser()
    for rel in files:
        if not rel.endswith(".prompt"):
            continue
        data = _read(root, rel)
        name = Path(rel).stem
        meta: dict = {}
        try:
            parsed = parser.parse_string(data.decode("utf-8"))
            parsed.file_path = root / rel
            result.prompt_files[rel] = parsed
            if parsed.metadata.name and parsed.metadata.name != "untitled":
                name = clean_name(parsed.metadata.name, name)
            if parsed.metadata.description:
                meta["description"] = parsed.metadata.description
        except (PromptParseError, UnicodeDecodeError) as e:
            result.problems.append(ScanProblem(rel, f"cannot parse: {e}", code="prompt.parse"))
        result.artifacts.append(
            Artifact(
                id=rel,
                kind="prompt-file",
                path=rel,
                name=name,
                sha256=hashing.hash_bytes(data),
                meta=meta,
            )
        )


def _scan_skills(root: Path, files: list[str], result: ScanResult) -> None:
    for skill in find_skills(files):
        prefix = skill.directory + "/" if skill.directory else ""
        hashes = {f: hashing.hash_bytes(_read(root, prefix + f)) for f in skill.files}
        name = Path(skill.directory).name or Path(root).name
        meta: dict = {}
        try:
            fm = frontmatter(_read(root, skill.path).decode("utf-8"))
        except UnicodeDecodeError:
            fm = None
        if fm is None:
            meta["frontmatter"] = False
        else:
            name = clean_name(fm.get("name"), name)
            if isinstance(fm.get("description"), str):
                meta["description"] = fm["description"].strip()
        result.artifacts.append(
            Artifact(
                id=skill.path,
                kind="skill",
                path=skill.path,
                name=name,
                sha256=hashing.tree_hash(hashes),
                files=hashes,
                meta=meta,
            )
        )


def _scan_instructions(root: Path, files: list[str], result: ScanResult) -> None:
    for rel, tool in find_instruction_files(files):
        result.artifacts.append(
            Artifact(
                id=rel,
                kind="agent-instructions",
                path=rel,
                tool=tool,
                sha256=hashing.hash_bytes(_read(root, rel)),
            )
        )


def _scan_code(root: Path, files: list[str], result: ScanResult) -> None:
    py, js = PythonPromptParser(), JSPromptParser()
    for rel in files:
        if not rel.endswith(PY_EXT + JS_EXT):
            continue
        path = root / rel
        try:
            if path.stat().st_size > MAX_SOURCE_BYTES:
                continue
        except OSError:
            continue
        if rel.endswith(PY_EXT):
            detections, language = py.parse_file(path), "python"
        else:
            detections = js.parse_file(path)
            language = (
                "typescript" if rel.endswith((".ts", ".tsx", ".mts", ".cts")) else "javascript"
            )

        result.code_files += 1
        parser = py if language == "python" else js
        calls = [d for d in detections if d.detection_type != "marker"]
        if not calls and parser.llm_sdk:
            result.uncovered.append((rel, parser.llm_sdk))
        incomplete = any(getattr(d, "incomplete", False) for d in calls)
        file_hash = hashing.hash_bytes(path.read_bytes()) if incomplete else None
        if incomplete:
            result.problems.append(
                ScanProblem(
                    rel,
                    "blogus can't follow everything the LLM calls here send, so it hashes the whole file: "
                    "any edit to it counts as a prompt change. A .prompt file gives exact coverage.",
                    code="code.whole-file",
                )
            )
        taken: set[str] = set()
        for d in detections:
            if d.detection_type == "marker":
                result.markers.append(Marker(rel, d.line_number, d.linked_prompt, d.version_info))
                continue
            marker = (
                Marker(rel, d.marker_line, d.linked_prompt, d.version_info)
                if d.marker_line
                else None
            )
            base = (marker.name if marker else None) or d.function_name or d.api_type or "call"
            artifact_id, n = f"{rel}#{base}", 2
            while artifact_id in taken:
                artifact_id, n = f"{rel}#{base}-{n}", n + 1
            if marker and artifact_id != f"{rel}#{marker.name}":
                result.problems.append(
                    ScanProblem(
                        rel,
                        f"marker name {marker.name!r} is used twice in this file; "
                        f"this call is locked as {artifact_id.split('#', 1)[1]}",
                        d.marker_line,
                        code="marker.duplicate",
                    )
                )
            taken.add(artifact_id)
            result.artifacts.append(
                Artifact(
                    id=artifact_id,
                    kind="code",
                    path=rel,
                    name=marker.name if marker else None,
                    sha256=file_hash or hashing.hash_text(d.hash_input),
                    api=d.api_type,
                    symbol=d.function_name,
                    language=language,
                    line=d.line_number,
                    end_line=d.end_line,
                    marker=marker,
                    text=d.prompt_text,
                    meta={
                        "stmt_line": d.stmt_line or d.line_number,
                        "markable": getattr(d, "markable", True),
                        **({"whole_file": True} if file_hash else {}),
                    },
                )
            )


class MarkerInsertError(Exception):
    pass


def insert_marker(root: Path, artifact: Artifact, name: str) -> str:
    """Add `@blogus:<name> sha256:<hash>` above the statement holding a code artifact.

    Python files are re-parsed before writing; if the comment would break the
    file, nothing is written and MarkerInsertError says why.
    """
    import ast

    marker = f"@blogus:{name} sha256:{artifact.sha256[:16]}"
    path = root / artifact.path
    raw = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    at = int(artifact.meta.get("stmt_line") or artifact.line) - 1
    target = lines[at]
    indent = target[: len(target) - len(target.lstrip())]
    comment = "#" if artifact.language == "python" else "//"
    lines.insert(at, f"{indent}{comment} {marker}")
    text = newline.join(lines) + (newline if raw.endswith(("\n", "\r")) else "")
    if artifact.language == "python":
        try:
            ast.parse(text)
        except SyntaxError as e:
            raise MarkerInsertError(
                f"a comment at line {at + 1} would break the file ({e.msg})"
            ) from None
    path.write_bytes(text.encode("utf-8"))
    return marker
