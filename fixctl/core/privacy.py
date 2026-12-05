"""Deterministic privacy & secret scanner for outbound text (PR bodies, comments, reports).

Never uses lossy entropy or Luhn guessing (which false-positives on git SHAs and version strings).
Matches only known credential formats and exact non-trivial values loaded from configured local `.env` files.
Never returns or logs matched secret values — only sorted category names.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ENV_SECRET_CATEGORY = "local_env_secret"
MIN_SECRET_LEN = 8
TRIVIAL_VALUES = frozenset(
    {
        "true",
        "false",
        "yes",
        "no",
        "none",
        "null",
        "localhost",
        "127.0.0.1",
        "development",
        "production",
        "test",
    }
)

KNOWN_KEY_PATTERNS: dict[str, re.Pattern[str]] = {
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private_key": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    "github_token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    "api_key": re.compile(
        r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|sk_live_[A-Za-z0-9]{16,}|rk_live_[A-Za-z0-9]{16,}"
        r"|AIza[0-9A-Za-z_-]{35}|xox[abprs]-[A-Za-z0-9-]{10,}|lin_api_[A-Za-z0-9]{20,}|oa_pat_[A-Za-z0-9_-]{16,})\b"
    ),
    "bearer_token": re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b"),
    "basic_auth": re.compile(r"\bBasic\s+[A-Za-z0-9+/]{16,}={0,2}\b"),
    "url_credentials": re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]{1,64}:[^/\s@]{6,}@[^\s/]+", re.I),
}


@dataclass(frozen=True)
class SecretTerms:
    exact_values: frozenset[str]

    @staticmethod
    def empty() -> SecretTerms:
        return SecretTerms(frozenset())


def _unquote_env_value(raw_val: str) -> str:
    val = raw_val.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    # Unquoted value: strip trailing inline `# comment`
    if " #" in val:
        val = val.split(" #", 1)[0].strip()
    elif "\t#" in val:
        val = val.split("\t#", 1)[0].strip()
    return val


def _parse_env_file(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return pairs
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, _, raw_val = line.partition("=")
        key = key.strip()
        val = _unquote_env_value(raw_val)
        if key and val:
            pairs.append((key, val))
    return pairs


def _looks_like_secret_value(key: str, value: str) -> bool:
    if len(value) < MIN_SECRET_LEN:
        return False
    if value.lower() in TRIVIAL_VALUES:
        return False
    if re.fullmatch(r"https?://[A-Za-z0-9._:-]+(?:/[A-Za-z0-9._/-]*)?", value):
        return False
    if re.search(r"(?:SECRET|TOKEN|KEY|PASSWORD|PASSWD|CREDENTIAL|AUTH|DSN|PRIVATE)", key, re.I):
        return True
    return bool(re.search(r"://[^/\s:@]+:[^/\s@]+@", value))


def load_local_secrets(
    repo_root: Path,
    env_files: Sequence[str] = (".env", ".env.local"),
    extra_dirs: Sequence[Path] = (),
) -> SecretTerms:
    values: set[str] = set()
    search_dirs = [repo_root, *extra_dirs]
    seen_files: set[Path] = set()
    for base_dir in search_dirs:
        for rel in env_files:
            p = Path(rel).expanduser()
            target = (p if p.is_absolute() else (base_dir / p)).resolve()
            if target in seen_files or not target.is_file():
                continue
            seen_files.add(target)
            for key, val in _parse_env_file(target):
                if _looks_like_secret_value(key, val):
                    values.add(val)
    return SecretTerms(frozenset(values))


def scan_privacy(
    text: str,
    terms: SecretTerms | None = None,
    extra_patterns: Mapping[str, str] | None = None,
) -> list[str]:
    """Return sorted categories of detected secrets in `text`. Empty list means safe to publish."""
    found: set[str] = set()
    if terms and any(secret in text for secret in terms.exact_values):
        found.add(ENV_SECRET_CATEGORY)
    for name, pattern in KNOWN_KEY_PATTERNS.items():
        if pattern.search(text):
            found.add(name)
    if extra_patterns:
        for name, raw_regex in extra_patterns.items():
            if re.search(raw_regex, text):
                found.add(name)
    return sorted(found)
