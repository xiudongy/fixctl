"""Language-agnostic diff risk analysis and automatic tier escalation (`T1 -> T2 -> T3`)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import changed_files, diff_numstat, diff_patch_lines, is_production_file
from fixctl.core.models import TIER_RANK, Tier

# Built-in language-agnostic risk patterns (matched against changed diff lines & paths)
BUILTIN_RISK_PATTERNS: dict[str, re.Pattern[str]] = {
    "auth_permission": re.compile(
        r"\b(auth(?:oriz|entic)?|permission|rbac|acl|jwt|oauth|session|token|role_?check|is_?admin)\b",
        re.I,
    ),
    "money_billing": re.compile(
        r"\b(price|amount|currency|invoice|payment|refund|billing|ledger|balance|decimal|cents|tax)\b",
        re.I,
    ),
    "destructive_delete": re.compile(
        r"\b(delete_?all|truncate|drop\s+table|rm\s+-rf|purge|destroy|wipe|cascade)\b",
        re.I,
    ),
    "concurrency_lock": re.compile(
        r"\b(@Transactional|synchronized|mutex|rwmutex|lock|semaphore|atomic|for\s+update|goroutine|asyncio\.Lock)\b",
        re.I,
    ),
    "sql_query_mutation": re.compile(
        r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|ALTER\s+TABLE)\b",
        re.I,
    ),
    "external_network": re.compile(
        r"\b(webhook|http\.Client|fetch\(|axios|requests\.(?:post|put|delete)|grpc|stripe|twilio)\b",
        re.I,
    ),
    "time_timezone": re.compile(
        r"\b(timezone|utc|dst|datetime\.now|time\.Now|ZoneId|Instant\.now|cron)\b",
        re.I,
    ),
    "state_transition": re.compile(
        r"\b(transition|state_?machine|workflow_?state|status\s*==|setStatus)\b",
        re.I,
    ),
}

CONTRACT_PATH_RE = re.compile(
    r"(?:^|/)(?:openapi|swagger)[^/]*\.(?:ya?ml|json)$"
    r"|\.(?:proto|graphql|gql)$"
    r"|(?:^|/)(?:schema|contracts?|idl)/",
    re.I,
)

MIGRATION_PATH_RE = re.compile(
    r"(?:^|/)(?:migrations?|alembic|flyway|liquibase|prisma/migrations|db/migrate)/"
    r"|\.sql$",
    re.I,
)


@dataclass(frozen=True)
class RiskReport:
    base_sha: str
    head_sha: str
    changed_files: tuple[str, ...]
    prod_files: tuple[str, ...]
    test_files: tuple[str, ...]
    prod_lines_added: int
    prod_lines_deleted: int
    affected_packages: tuple[str, ...]
    risk_hits: dict[str, list[str]] = field(default_factory=dict)
    contract_files: tuple[str, ...] = ()
    migration_files: tuple[str, ...] = ()
    size_review_triggered: bool = False
    recommended_tier: Tier = Tier.T1
    reasons: tuple[str, ...] = ()

    @property
    def prod_lines_changed(self) -> int:
        return self.prod_lines_added + self.prod_lines_deleted

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "changed_files": list(self.changed_files),
            "prod_files": list(self.prod_files),
            "test_files": list(self.test_files),
            "prod_lines_added": self.prod_lines_added,
            "prod_lines_deleted": self.prod_lines_deleted,
            "prod_lines_changed": self.prod_lines_changed,
            "affected_packages": list(self.affected_packages),
            "risk_hits": self.risk_hits,
            "contract_files": list(self.contract_files),
            "migration_files": list(self.migration_files),
            "size_review_triggered": self.size_review_triggered,
            "recommended_tier": self.recommended_tier.value,
            "reasons": list(self.reasons),
        }


def analyze_risk(
    worktree: Path,
    base_sha: str,
    head_sha: str,
    cfg: FixctlConfig,
    *,
    injected_ac: bool = False,
    sibling_sites: int = 0,
) -> RiskReport:
    """Compute language-agnostic diff risk metrics and automatic tier escalation."""
    files = changed_files(worktree, base_sha, head_sha)
    numstat = diff_numstat(worktree, base_sha, head_sha)

    patterns = dict(BUILTIN_RISK_PATTERNS)
    for name, raw_regex in cfg.governance.extra_risk_patterns.items():
        patterns[name] = re.compile(raw_regex, re.I)

    prod_files: list[str] = []
    test_files: list[str] = []
    affected_pkgs: set[str] = set()
    contract_files: list[str] = []
    migration_files: list[str] = []
    risk_hits: dict[str, list[str]] = {}
    added_total = 0
    deleted_total = 0

    for f in files:
        pkg = cfg.package_for_file(f)
        if is_production_file(f, pkg.test_globs):
            prod_files.append(f)
            affected_pkgs.add(pkg.name)
            add, dele = numstat.get(f, (0, 0))
            added_total += add
            deleted_total += dele

            if CONTRACT_PATH_RE.search(f):
                contract_files.append(f)
            if MIGRATION_PATH_RE.search(f):
                migration_files.append(f)

            lines = diff_patch_lines(worktree, base_sha, head_sha, f)
            haystack = f + "\n" + "\n".join(lines)
            for pname, regex in patterns.items():
                if regex.search(haystack):
                    risk_hits.setdefault(pname, []).append(f)
        else:
            test_files.append(f)

    tier = Tier.T1
    reasons: list[str] = []

    def escalate(target: Tier, reason: str) -> None:
        nonlocal tier
        if TIER_RANK[target] > TIER_RANK[tier]:
            tier = target
        reasons.append(f"{target.value}: {reason}")

    size_triggered = (
        len(prod_files) > cfg.governance.size_review_files
        or (added_total + deleted_total) > cfg.governance.size_review_lines
    )
    if size_triggered:
        escalate(
            Tier.T2,
            f"diff size ({len(prod_files)} prod files, {added_total + deleted_total} lines) exceeds threshold",
        )
    if risk_hits:
        escalate(Tier.T2, f"risk patterns matched: {', '.join(sorted(risk_hits))}")
    if contract_files:
        escalate(Tier.T2, f"contract files modified: {', '.join(contract_files)}")
    if sibling_sites > 0:
        escalate(Tier.T2, f"{sibling_sites} sibling defect site(s) in scope")

    if migration_files:
        escalate(Tier.T3, f"schema/migration files modified: {', '.join(migration_files)}")
    if len(affected_pkgs) >= 2:
        escalate(
            Tier.T3,
            f"coordinated change across {len(affected_pkgs)} packages: {', '.join(sorted(affected_pkgs))}",
        )
    if injected_ac:
        escalate(Tier.T3, "defect reproduction relies on an injected condition")

    return RiskReport(
        base_sha=base_sha,
        head_sha=head_sha,
        changed_files=tuple(files),
        prod_files=tuple(prod_files),
        test_files=tuple(test_files),
        prod_lines_added=added_total,
        prod_lines_deleted=deleted_total,
        affected_packages=tuple(sorted(affected_pkgs)),
        risk_hits=risk_hits,
        contract_files=tuple(contract_files),
        migration_files=tuple(migration_files),
        size_review_triggered=size_triggered,
        recommended_tier=tier,
        reasons=tuple(reasons),
    )
