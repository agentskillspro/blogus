"""The result of a blogus operation, shared by the CLI (--json) and MCP."""

from dataclasses import dataclass, field

from blogus import __version__

SCHEMA = 1


@dataclass
class Finding:
    code: str  # stable dotted id, e.g. lock.changed
    severity: str  # error | warning | info
    message: str
    path: str | None = None
    line: int | None = None
    kind: str | None = None
    next: str | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "kind": self.kind,
            "path": self.path,
            "line": self.line,
            "message": self.message,
            "next": self.next,
        }


@dataclass
class Result:
    command: str
    data: dict = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    next: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 1 if any(f.severity == "error" for f in self.findings) else 0

    def sorted_findings(self) -> list[Finding]:
        order = {"error": 0, "warning": 1, "info": 2}
        return sorted(
            self.findings,
            key=lambda f: (order.get(f.severity, 3), f.path or "", f.line or 0, f.code),
        )

    def envelope(self) -> dict:
        return {
            "schema": SCHEMA,
            "blogus": __version__,
            "command": self.command,
            "ok": self.exit_code == 0,
            "data": self.data,
            "findings": [f.to_dict() for f in self.sorted_findings()],
            "error": None,
            "next": self.next,
        }


def error_envelope(command: str, error: dict) -> dict:
    return {
        "schema": SCHEMA,
        "blogus": __version__,
        "command": command,
        "ok": False,
        "data": None,
        "findings": [],
        "error": error,
        "next": error.get("next", []),
    }
