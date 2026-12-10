"""The lock hash rules, pinned by the shared vectors (the Rust API uses the same file)."""

import base64
import json
from pathlib import Path

import pytest

from blogus.domain.services import hashing

VECTORS = json.loads(
    (Path(__file__).parent / "vectors" / "lock_hash.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", VECTORS["text"], ids=lambda c: c["name"])
def test_text_vectors(case):
    raw = base64.b64decode(case["input_b64"])
    assert hashing.canonical(raw) == base64.b64decode(case["canonical_b64"])
    assert hashing.hash_bytes(raw) == case["sha256"]


@pytest.mark.parametrize("case", VECTORS["tree_cases"], ids=lambda c: c["name"])
def test_tree_vectors(case):
    files = {f["path"]: f["sha256"] for f in case["files"]}
    assert hashing.tree_hash(files) == case["sha256"]


@pytest.mark.parametrize("case", VECTORS["lock_json_cases"], ids=lambda c: c["name"])
def test_lock_json_vectors(case):
    assert hashing.canonical_json(case["lock"]).encode() == base64.b64decode(
        case["canonical_json_b64"]
    )
    assert hashing.json_sha256(case["lock"]) == case["sha256"]


@pytest.mark.parametrize("case", VECTORS["v1_compat"], ids=lambda c: c["name"])
def test_v1_vectors(case):
    assert (
        hashing.legacy_v1_hash(base64.b64decode(case["body_b64"]).decode()) == case["content_hash"]
    )


def test_line_endings_and_trailing_newlines_do_not_change_the_hash():
    assert hashing.hash_bytes(b"a\r\nb") == hashing.hash_bytes(b"a\nb\n\n")


def test_marker_prefix_matching():
    full = hashing.hash_text("x")
    assert hashing.hash_matches(full[:16], full)
    assert hashing.hash_matches(full[:12].upper(), full)
    assert not hashing.hash_matches(full[:8], full)  # too short to trust
    assert not hashing.hash_matches("0" * 16, full)


CODE = json.loads(
    (Path(__file__).parent / "vectors" / "code_hash.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CODE["cases"], ids=lambda c: c["name"])
def test_code_extraction_vectors(case):
    from blogus.infrastructure.parsers.js_parser import JSPromptParser
    from blogus.infrastructure.parsers.python_parser import PythonPromptParser

    parser = PythonPromptParser() if case["language"] == "python" else JSPromptParser()
    [call] = [d for d in parser.parse_string(case["source"]) if d.detection_type == "llm_call"]
    assert call.hash_input == case["hash_input"]
    assert hashing.hash_text(call.hash_input) == case["sha256"]
