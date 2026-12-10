"""Find agent skills and agent instruction files.

A skill is a directory containing SKILL.md (Claude Agent Skills, also used by
Codex and others); the whole directory is the prompt, because Claude reads
the reference files and scripts next to SKILL.md too.

Agent instruction files are the always-on prompts coding agents load:
CLAUDE.md, AGENTS.md, Cursor rules, Copilot instructions and so on.
"""

import fnmatch
import re
from dataclasses import dataclass

import yaml

# (glob, tool). First match wins. A pattern matches at the project root or in
# any subfolder (monorepo packages), so ".cursor/rules/*.mdc" also matches
# "apps/web/.cursor/rules/x.mdc". Globs use fnmatch: * also matches "/".
INSTRUCTION_PATTERNS: list[tuple[str, str]] = [
    ("CLAUDE.md", "claude"),
    (".claude/commands/*.md", "claude"),
    (".claude/agents/*.md", "claude"),
    ("AGENTS.md", "generic"),
    ("AGENTS.override.md", "codex"),
    ("GEMINI.md", "gemini"),
    (".cursorrules", "cursor"),
    (".cursor/rules/*.mdc", "cursor"),
    (".cursor/rules/*.md", "cursor"),
    (".github/copilot-instructions.md", "copilot"),
    (".github/instructions/*.instructions.md", "copilot"),
    (".windsurfrules", "windsurf"),
    (".windsurf/rules/*.md", "windsurf"),
    (".clinerules", "cline"),
    (".clinerules/*", "cline"),
]

# Files inside a skill directory that are never part of the skill.
SKILL_JUNK = {".DS_Store", "Thumbs.db"}
SKILL_JUNK_SUFFIXES = (".pyc",)

FRONTMATTER = re.compile(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)


@dataclass
class SkillFile:
    path: str  # SKILL.md path, relative to the project
    directory: str  # the skill directory ("" for a SKILL.md at the root)
    files: list[str]  # every file of the skill, relative to `directory`


def instruction_tool(rel: str) -> str | None:
    """The tool an agent instruction file belongs to, or None."""
    suffixes = [rel] + [rel[i + 1 :] for i, ch in enumerate(rel) if ch == "/"]
    for pattern, tool in INSTRUCTION_PATTERNS:
        if any(fnmatch.fnmatchcase(s, pattern) for s in suffixes):
            return tool
    return None


def _is_junk(rel_in_skill: str) -> bool:
    parts = rel_in_skill.split("/")
    return (
        parts[-1] in SKILL_JUNK
        or rel_in_skill.endswith(SKILL_JUNK_SUFFIXES)
        or "__pycache__" in parts
    )


def _is_blogus_state(rel: str) -> bool:
    """blogus's own files (config, lock) are never part of a skill."""
    return rel.startswith(".blogus/") or "/.blogus/" in rel


def find_skills(files: list[str]) -> list[SkillFile]:
    """Skills among `files` (sorted relative paths), with the files of each."""
    skills = []
    for rel in files:
        if rel != "SKILL.md" and not rel.endswith("/SKILL.md"):
            continue
        directory = rel[: -len("SKILL.md")].rstrip("/")
        prefix = directory + "/" if directory else ""
        members = [
            f[len(prefix) :]
            for f in files
            if f.startswith(prefix) and not _is_junk(f[len(prefix) :]) and not _is_blogus_state(f)
        ]
        skills.append(SkillFile(path=rel, directory=directory, files=sorted(members)))
    return skills


def find_instruction_files(files: list[str]) -> list[tuple[str, str]]:
    """(path, tool) for every agent instruction file among `files`."""
    found = []
    for rel in files:
        tool = instruction_tool(rel)
        if tool:
            found.append((rel, tool))
    return found


def frontmatter(text: str) -> dict | None:
    """Parsed YAML frontmatter, {} if empty, None if missing or invalid."""
    m = FRONTMATTER.match(text)
    if not m:
        return None
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else ({} if data is None else None)
