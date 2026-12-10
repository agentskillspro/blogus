"""
Parser for .prompt files.

.prompt files use YAML frontmatter for metadata and support multi-turn
conversation blocks using <system>, <user>, <assistant> tags.

Example:
---
name: customer-support
description: Customer support agent
model:
  id: anthropic/claude-sonnet-5-5
  temperature: 0.7
---

<system>
You are a helpful assistant.
</system>

<user>
{{user_input}}
</user>
"""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class PromptVariable:
    """Definition of a template variable."""

    name: str
    description: str = ""
    required: bool = True
    default: str | None = None
    enum: list[str] | None = None


@dataclass
class ModelConfig:
    """Model settings from a .prompt file. All optional: blogus fills gaps from config."""

    id: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None


@dataclass
class PromptMetadata:
    """Metadata parsed from .prompt file frontmatter."""

    name: str
    description: str = ""
    author: str = "unknown"
    category: str = "general"
    tags: list[str] = field(default_factory=list)
    model: ModelConfig = field(default_factory=ModelConfig)
    goal: str | None = None
    variables: list[PromptVariable] = field(default_factory=list)


@dataclass
class ConversationBlock:
    """A block in a multi-turn conversation."""

    role: str  # system, user, assistant
    content: str


@dataclass
class ParsedPromptFile:
    """Result of parsing a .prompt file."""

    metadata: PromptMetadata
    content: str  # Raw content section (after frontmatter)
    blocks: list[ConversationBlock]  # Parsed conversation blocks
    content_hash: str  # SHA256 of content
    raw_text: str  # Original file content
    file_path: Path | None = None


class PromptParseError(Exception):
    """Error during .prompt file parsing."""

    pass


class PromptParser:
    """Parser for .prompt files."""

    # Pattern to match YAML frontmatter (--- at start and end)
    FRONTMATTER_PATTERN = re.compile(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", re.DOTALL)

    # Pattern to match conversation blocks like <system>...</system>
    BLOCK_PATTERN = re.compile(
        r"<(system|user|assistant)>\s*(.*?)\s*</\1>", re.DOTALL | re.IGNORECASE
    )

    # Pattern to extract Handlebars variables
    VARIABLE_PATTERN = re.compile(r"\{\{\s*(\w+)\s*\}\}")

    # Pattern for Handlebars conditionals
    CONDITIONAL_PATTERN = re.compile(r"\{\{#if\s+(\w+)\}\}(.*?)\{\{/if\}\}", re.DOTALL)

    def parse_file(self, path: Path) -> ParsedPromptFile:
        """
        Parse a .prompt file.

        Args:
            path: Path to the .prompt file

        Returns:
            ParsedPromptFile with metadata and content

        Raises:
            PromptParseError: If parsing fails
        """
        if not path.exists():
            raise PromptParseError(f"File not found: {path}")
        if not path.is_file():
            raise PromptParseError(f"Not a file: {path}")

        if not path.suffix == ".prompt":
            raise PromptParseError(f"Expected .prompt file, got: {path.suffix}")

        try:
            raw_text = path.read_text(encoding="utf-8")
        except Exception as e:
            raise PromptParseError(f"Failed to read file: {e}") from e

        result = self.parse_string(raw_text)
        result.file_path = path
        return result

    def parse_string(self, text: str) -> ParsedPromptFile:
        """
        Parse .prompt content from string.

        Args:
            text: Raw .prompt file content

        Returns:
            ParsedPromptFile with metadata and content
        """
        text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        metadata, content = self._parse_frontmatter(text)

        # Parse conversation blocks
        blocks = self._parse_blocks(content)

        # Calculate content hash (of the content section only)
        content_hash = self._calculate_hash(content)

        return ParsedPromptFile(
            metadata=metadata,
            content=content,
            blocks=blocks,
            content_hash=content_hash,
            raw_text=text,
        )

    def _parse_frontmatter(self, text: str) -> tuple[PromptMetadata, str]:
        """Parse YAML frontmatter and return metadata + remaining content."""
        match = self.FRONTMATTER_PATTERN.match(text)

        if not match:
            # No frontmatter, use defaults
            return PromptMetadata(name="untitled"), text.strip()

        yaml_text = match.group(1)
        content = text[match.end() :].strip()

        try:
            data = yaml.safe_load(yaml_text) or {}
        except yaml.YAMLError as e:
            raise PromptParseError(f"Invalid YAML frontmatter: {e}") from e
        if not isinstance(data, dict):
            raise PromptParseError("Frontmatter must be a YAML mapping")

        metadata = self._parse_metadata(data)
        return metadata, content

    def _parse_metadata(self, data: dict[str, Any]) -> PromptMetadata:
        """Parse metadata dictionary into PromptMetadata."""
        # Parse model config
        model_data = data.get("model", {})
        if isinstance(model_data, str):
            model_config = ModelConfig(id=model_data)
        elif isinstance(model_data, dict):

            def num(key, cast):
                value = model_data.get(key)
                if value is None:
                    return None
                try:
                    return cast(value)
                except (TypeError, ValueError):
                    raise PromptParseError(f"model.{key} must be a number, got {value!r}") from None

            model_config = ModelConfig(
                id=model_data.get("id"),
                temperature=num("temperature", float),
                max_tokens=num("max_tokens", int),
                top_p=num("top_p", float),
            )
        else:
            model_config = ModelConfig()

        # Parse variables
        variables = []
        var_data = data.get("variables", [])
        if isinstance(var_data, list):
            for v in var_data:
                if isinstance(v, dict):
                    if not isinstance(v.get("name"), str) or not v.get("name"):
                        raise PromptParseError(
                            f"every variable needs a string name, got {v.get('name')!r}"
                        )
                    variables.append(
                        PromptVariable(
                            name=v.get("name", ""),
                            description=v.get("description", ""),
                            required=v.get("required", True),
                            default=v.get("default"),
                            enum=v.get("enum"),
                        )
                    )
                elif isinstance(v, str):
                    variables.append(PromptVariable(name=v))

        # Parse tags
        tags = data.get("tags", [])
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]

        # Parse goal (can be multiline)
        goal = data.get("goal")
        if isinstance(goal, str):
            goal = goal.strip()

        name = data.get("name", "untitled")
        if not isinstance(name, str):
            raise PromptParseError(f"name must be a string, got {name!r}")
        return PromptMetadata(
            name=name,
            description=data.get("description", ""),
            author=data.get("author", "unknown"),
            category=data.get("category", "general"),
            tags=tags,
            model=model_config,
            goal=goal,
            variables=variables,
        )

    def _parse_blocks(self, content: str) -> list[ConversationBlock]:
        """Parse conversation blocks from content."""
        blocks = []

        for match in self.BLOCK_PATTERN.finditer(content):
            role = match.group(1).lower()
            block_content = match.group(2).strip()
            blocks.append(ConversationBlock(role=role, content=block_content))

        # If no blocks found, treat entire content as a single user message
        if not blocks and content.strip():
            blocks.append(ConversationBlock(role="user", content=content.strip()))

        return blocks

    def _calculate_hash(self, content: str) -> str:
        """Calculate SHA256 hash of content."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]

    def extract_variables(self, content: str) -> list[str]:
        """Extract variable names from content."""
        matches = self.VARIABLE_PATTERN.findall(content)
        # Preserve order, remove duplicates
        seen = set()
        result = []
        for var in matches:
            if var not in seen:
                seen.add(var)
                result.append(var)
        return result

    def render(self, content: str, values: dict[str, str]) -> str:
        """
        Render prompt content with variable substitution.

        Supports:
        - Simple variables: {{variable_name}}
        - Conditionals: {{#if variable}}...{{/if}}
        """
        result = content

        # Handle conditionals first
        def replace_conditional(match):
            var_name = match.group(1)
            inner = match.group(2)
            if var_name in values and values[var_name]:
                return inner
            return ""

        result = self.CONDITIONAL_PATTERN.sub(replace_conditional, result)

        # Then substitute variables. A function replacement keeps values
        # literal: backslashes and "\\1" in a value are not regex escapes.
        def replace_variable(match):
            name = match.group(1)
            return str(values[name]) if name in values else match.group(0)

        return self.VARIABLE_PATTERN.sub(replace_variable, result)

    def to_messages(
        self, blocks: list[ConversationBlock], values: dict[str, str] | None = None
    ) -> list[dict[str, str]]:
        """
        Convert conversation blocks to LLM message format.

        Args:
            blocks: List of ConversationBlock
            values: Optional variable values for rendering

        Returns:
            List of {"role": "...", "content": "..."} dicts
        """
        messages = []
        for block in blocks:
            content = self.render(block.content, values or {})
            messages.append({"role": block.role, "content": content})
        return messages

    def write_file(self, path: Path, metadata: PromptMetadata, content: str) -> None:
        """
        Write a .prompt file.

        Args:
            path: Output path
            metadata: Prompt metadata
            content: Prompt content (may include conversation blocks)
        """
        # Build YAML frontmatter
        frontmatter = {
            "name": metadata.name,
            "description": metadata.description,
            "author": metadata.author,
            "category": metadata.category,
            "tags": metadata.tags,
        }

        if metadata.goal:
            frontmatter["goal"] = metadata.goal

        # Model config, only what was set
        model = {
            key: value
            for key, value in (
                ("id", metadata.model.id),
                ("temperature", metadata.model.temperature),
                ("max_tokens", metadata.model.max_tokens),
                ("top_p", metadata.model.top_p),
            )
            if value is not None
        }
        if model:
            frontmatter["model"] = model

        # Variables
        if metadata.variables:
            frontmatter["variables"] = [
                {
                    "name": v.name,
                    "description": v.description,
                    "required": v.required,
                    **({"default": v.default} if v.default else {}),
                    **({"enum": v.enum} if v.enum else {}),
                }
                for v in metadata.variables
            ]

        # Write file
        yaml_str = yaml.dump(frontmatter, default_flow_style=False, sort_keys=False)
        output = f"---\n{yaml_str}---\n\n{content.rstrip()}\n"

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output, encoding="utf-8")


# Convenience function
def parse_prompt_file(path: Path) -> ParsedPromptFile:
    """Parse a .prompt file."""
    parser = PromptParser()
    return parser.parse_file(path)
