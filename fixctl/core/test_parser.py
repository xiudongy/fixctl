"""Language-agnostic test result parser (JUnit XML, Go test -json, ac.jsonl, exit code)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class TestCaseResult:
    name: str
    classname: str
    status: str  # "pass" | "fail" | "error" | "skip"
    message: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.classname}::{self.name}" if self.classname else self.name


@dataclass(frozen=True)
class ParsedSuite:
    format: str  # "junit" | "go-json" | "exit-code"
    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    cases: tuple[TestCaseResult, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.failed == 0 and self.errors == 0 and self.total > 0

    def failed_names(self) -> list[str]:
        return [c.full_name for c in self.cases if c.status in ("fail", "error")]

    def to_dict(self) -> dict[str, object]:
        return {
            "format": self.format,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "failed_cases": self.failed_names(),
        }


def parse_junit_xml(path: Path) -> ParsedSuite | None:
    """Parse a single JUnit XML file or directory of JUnit XML files (e.g. Surefire/Gradle)."""
    files: list[Path] = []
    if path.is_file():
        files = [path]
    elif path.is_dir():
        files = sorted(path.rglob("*.xml"))
    if not files:
        return None

    cases: list[TestCaseResult] = []
    for xml_file in files:
        try:
            tree = ET.parse(xml_file)
        except (ET.ParseError, OSError):
            continue
        root = tree.getroot()
        for tc in root.iter("testcase"):
            name = tc.attrib.get("name", "unnamed")
            classname = tc.attrib.get("classname", "")
            failure = tc.find("failure")
            error = tc.find("error")
            skipped = tc.find("skipped")
            if failure is not None:
                msg = (failure.attrib.get("message") or (failure.text or "")).strip()[:300]
                cases.append(TestCaseResult(name=name, classname=classname, status="fail", message=msg))
            elif error is not None:
                msg = (error.attrib.get("message") or (error.text or "")).strip()[:300]
                cases.append(TestCaseResult(name=name, classname=classname, status="error", message=msg))
            elif skipped is not None:
                cases.append(TestCaseResult(name=name, classname=classname, status="skip"))
            else:
                cases.append(TestCaseResult(name=name, classname=classname, status="pass"))

    if not cases:
        return None

    return ParsedSuite(
        format="junit",
        total=len(cases),
        passed=sum(1 for c in cases if c.status == "pass"),
        failed=sum(1 for c in cases if c.status == "fail"),
        errors=sum(1 for c in cases if c.status == "error"),
        skipped=sum(1 for c in cases if c.status == "skip"),
        cases=tuple(cases),
    )


def parse_go_test_json(stdout: str) -> ParsedSuite | None:
    """Parse `go test -json` event stream natively."""
    cases: list[TestCaseResult] = []
    outputs: dict[tuple[str, str], list[str]] = {}
    parsed_any = False

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or "Action" not in ev:
            continue
        parsed_any = True
        pkg = str(ev.get("Package", ""))
        test = str(ev.get("Test", ""))
        action = str(ev.get("Action", ""))
        if not test:
            continue
        key = (pkg, test)
        if action == "output":
            outputs.setdefault(key, []).append(str(ev.get("Output", "")))
        elif action in ("pass", "fail", "skip"):
            msg = "".join(outputs.get(key, []))[-300:].strip() if action == "fail" else ""
            cases.append(TestCaseResult(name=test, classname=pkg, status=action, message=msg))

    if not parsed_any or not cases:
        return None

    return ParsedSuite(
        format="go-json",
        total=len(cases),
        passed=sum(1 for c in cases if c.status == "pass"),
        failed=sum(1 for c in cases if c.status == "fail"),
        errors=0,
        skipped=sum(1 for c in cases if c.status == "skip"),
        cases=tuple(cases),
    )


def parse_test_output(
    exit_code: int,
    stdout: str,
    junit_path: Path | None = None,
) -> ParsedSuite:
    """Parse test results from JUnit XML, Go JSON stream, or fall back to exit code."""
    if junit_path is not None:
        junit = parse_junit_xml(junit_path)
        if junit is not None:
            return junit
    go_suite = parse_go_test_json(stdout)
    if go_suite is not None:
        return go_suite
    return ParsedSuite(
        format="exit-code",
        total=1,
        passed=1 if exit_code == 0 else 0,
        failed=0 if exit_code == 0 else 1,
        errors=0,
        skipped=0,
        cases=(
            TestCaseResult(
                name="command",
                classname="suite",
                status="pass" if exit_code == 0 else "fail",
                message="" if exit_code == 0 else f"exit code {exit_code}",
            ),
        ),
    )
