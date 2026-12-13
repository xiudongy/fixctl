"""Declarative `.fixctl.toml` configuration loading, validation, and rendering."""

from __future__ import annotations

import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fixctl.core.models import GovernanceProfile, Tier

CONFIG_FILENAME = ".fixctl.toml"

# Boundary-aware test globs (never match production files like `latest.py`, `attestation.py`, `openapi_spec.yaml`)
DEFAULT_TEST_GLOBS: tuple[str, ...] = (
    "**/test_*",
    "test_*",
    "**/*_test.*",
    "*_test.*",
    "**/*.test.*",
    "*.test.*",
    "**/*.spec.*",
    "*.spec.*",
    "**/*Test.java",
    "**/*Tests.java",
    "**/*IT.java",
    "tests/**",
    "test/**",
    "__tests__/**",
    "**/__tests__/**",
)


def strip_dot_slash(path: str) -> str:
    """Normalize slashes and strip leading `./` prefixes without mangling dotfiles like `.github/...`."""
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


@dataclass(frozen=True)
class PackageConfig:
    name: str
    path: str = "."
    preset: str = "auto"
    test_cmd: str = ""
    related_cmd: str = ""
    hygiene_cmd: str = ""
    junit_path: str = ""
    prod_globs: tuple[str, ...] = ("**/*",)
    test_globs: tuple[str, ...] = DEFAULT_TEST_GLOBS

    def resolve_path(self, repo_root: Path) -> Path:
        return (repo_root / self.path).resolve()


@dataclass(frozen=True)
class VerifierConfig:
    mode: str = "worktree"  # "worktree" | "ephemeral"
    timeout_seconds: int = 600
    up: str = ""
    health: str = ""
    down: str = ""
    health_retries: int = 30
    health_interval_seconds: float = 2.0
    browser: str = ""  # "" | "playwright" | "cdp"
    isolated: bool = False
    parallel_sides: bool = False
    recover_once: bool = False
    cost: str = "auto"
    environment_id: str = ""


@dataclass(frozen=True)
class GovernanceConfig:
    profile: GovernanceProfile = GovernanceProfile.STANDARD
    agent_seals: bool = True
    max_gate_failures: int = 3
    max_review_rounds: int = 5
    max_plan_rechecks: int = 2
    max_fix_attempts: int = 2
    size_review_files: int = 2
    size_review_lines: int = 50
    scope_max_bytes: int = 32768
    facts_max_lines: int = 60
    facts_max_bytes: int = 6000
    related_tests_max: int = 60
    drift_check: bool = True
    drift_max_commits: int = 0
    parallel_reviews: bool = True
    parallel_fix_shards: bool = True
    builder_mode: bool = False
    combine_diagnose_scope: bool = False
    risk_gated_plan_review: bool = False
    verify_before_review: str = ""  # "" (profile default) | "off" | "auto" | "always"
    auto_harvest_on_publish: bool = True
    require_verify_tests_before_review: bool = False
    verify_tests_timeout_seconds: int = 15
    verify_tests_mutation: bool = True
    micro_mutation_max: int = 8
    micro_mutation_budget_seconds: int = 25
    extra_risk_patterns: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelsConfig:
    main: str = "main model=inherit effort=medium"
    reproducer: str = "fixctl-reproducer model=inherit effort=medium"
    reproducer_high: str = "fixctl-reproducer model=inherit effort=high"
    diagnoser: str = "fixctl-diagnoser model=inherit effort=high"
    scanner: str = "fixctl-scanner model=inherit effort=medium"
    builder: str = "fixctl-builder model=inherit effort=high"
    fixer: str = "fixctl-fixer model=inherit effort=high"
    rework_fixer: str = "fixctl-fixer model=inherit effort=high"
    fast_fixer: str = "fixctl-fixer model=inherit effort=medium"
    reviewer: str = "fixctl-reviewer model=inherit effort=high"
    tests_reviewer: str = "fixctl-reviewer model=inherit effort=medium"
    delta_reviewer: str = "fixctl-reviewer model=inherit effort=medium"
    harvester: str = "fixctl-harvester model=inherit effort=low"

    def for_role(
        self,
        actor: str,
        *,
        tier: Tier = Tier.T1,
        delta: bool = False,
        review_kind: str = "",
        high_risk: bool = False,
        failed_attempts: int = 0,
        rework: bool = False,
        shard_tier: str = "",
    ) -> str:
        """Select model/effort profile by role, ticket risk tier, and failure escalation.

        Quality-critical judgment nodes (`diagnoser`, T2+/retried `reproducer`, core/rework `fixer`,
        full `attack` review, and high-risk/T3 `delta` reviews) stay on high reasoning profiles.
        """
        if actor == "reviewer":
            if review_kind == "tests":
                return self.reviewer if failed_attempts > 0 else self.tests_reviewer
            if delta:
                if high_risk or tier == Tier.T3 or failed_attempts > 0:
                    return self.reviewer
                return self.delta_reviewer
            return self.reviewer
        if actor == "reproducer":
            if tier in (Tier.T2, Tier.T3) or high_risk or failed_attempts > 0:
                return self.reproducer_high
            return self.reproducer
        if actor == "fixer":
            if rework:
                return self.rework_fixer
            if shard_tier.strip().lower() in ("medium", "fast", "low") and not high_risk and failed_attempts == 0:
                return self.fast_fixer
            return self.fixer
        return {
            "main": self.main,
            "diagnoser": self.diagnoser,
            "scanner": self.scanner,
            "builder": self.builder,
            "harvester": self.harvester,
            "script": "script",
        }.get(actor, actor)


@dataclass(frozen=True)
class TrackerConfig:
    provider: str = "github"  # "github" | "local" | "linear"
    repo: str = ""
    team: str = ""
    gh_user: str = ""
    close_issue_on_merge: bool = True
    close_t0_issue: str = "off"  # "off" | "fixed_on_main" | "all"


@dataclass(frozen=True)
class ForgeConfig:
    provider: str = "github"  # "github" | "local" | "gitlab"
    repo: str = ""
    gh_user: str = ""
    draft_pr: bool = True
    auto_merge: str = "off"  # "off" | "github-auto" | "merge"
    merge_method: str = "squash"  # "squash" | "merge" | "rebase"
    delete_branch_on_merge: bool = True
    auto_merge_max_tier: str = "T1"  # "T1" | "T2" | "T3"
    auto_merge_require_ci: bool = True
    auto_merge_ci_timeout_seconds: int = 600


@dataclass(frozen=True)
class ChannelConfig:
    provider: str = "github-comments"  # "github-comments" | "cli"
    human_command_prefix: str = "/fixctl"
    agent_accounts: tuple[str, ...] = ()
    allowed_associations: tuple[str, ...] = ("OWNER", "MEMBER", "COLLABORATOR")


@dataclass(frozen=True)
class PrivacyConfig:
    secret_env_files: tuple[str, ...] = (".env", ".env.local")
    extra_patterns: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FixctlConfig:
    repo_root: Path
    version: int = 1
    project_name: str = ""
    default_branch: str = "main"
    ticket_dir: str = ".fixctl/tickets"
    worktree_dir: str = ".fixctl/worktrees"
    checklists_dir: str = ".fixctl/checklists"
    cache_dir: str = ".fixctl/cache"
    worktree_setup_cmd: str = ""
    tracker: TrackerConfig = field(default_factory=TrackerConfig)
    forge: ForgeConfig = field(default_factory=ForgeConfig)
    channel: ChannelConfig = field(default_factory=ChannelConfig)
    governance: GovernanceConfig = field(default_factory=GovernanceConfig)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    verifier: VerifierConfig = field(default_factory=VerifierConfig)
    packages: tuple[PackageConfig, ...] = (PackageConfig(name="root"),)

    @property
    def tickets_root(self) -> Path:
        p = Path(self.ticket_dir).expanduser()
        return p if p.is_absolute() else (self.repo_root / p).resolve()

    @property
    def worktrees_root(self) -> Path:
        p = Path(self.worktree_dir).expanduser()
        return p if p.is_absolute() else (self.repo_root / p).resolve()

    @property
    def checklists_root(self) -> Path:
        p = Path(self.checklists_dir).expanduser()
        return p if p.is_absolute() else (self.repo_root / p).resolve()

    @property
    def cache_root(self) -> Path:
        p = Path(self.cache_dir).expanduser()
        return p if p.is_absolute() else (self.repo_root / p).resolve()

    @property
    def effective_builder_mode(self) -> bool:
        if self.governance.profile == GovernanceProfile.STRICT:
            return False
        return self.governance.builder_mode or self.governance.profile == GovernanceProfile.ADAPTIVE

    @property
    def effective_combine_diagnose_scope(self) -> bool:
        if self.governance.profile == GovernanceProfile.STRICT:
            return False
        return self.governance.combine_diagnose_scope or self.effective_builder_mode

    @property
    def effective_risk_gated_plan_review(self) -> bool:
        if self.governance.profile == GovernanceProfile.STRICT:
            return False
        return self.governance.risk_gated_plan_review or self.governance.profile == GovernanceProfile.ADAPTIVE

    @property
    def effective_require_verify_tests(self) -> bool:
        return self.governance.require_verify_tests_before_review or self.governance.profile in (
            GovernanceProfile.ADAPTIVE,
            GovernanceProfile.STRICT,
        )

    @property
    def effective_verify_before_review(self) -> bool:
        raw = self.governance.verify_before_review.strip().lower()
        if not raw:
            raw = "auto" if self.governance.profile == GovernanceProfile.ADAPTIVE else "off"
        if raw == "always":
            return True
        if raw == "auto":
            if self.governance.profile == GovernanceProfile.ADAPTIVE and self.verifier.cost != "auto":
                return self.verifier.cost == "fast"
            return self.verifier.mode == "worktree"
        return False

    def package_for_file(self, rel_path: str) -> PackageConfig:
        """Return the most specific configured package owning `rel_path`."""
        norm = strip_dot_slash(rel_path)
        best: PackageConfig | None = None
        best_len = -1
        for pkg in self.packages:
            pkg_norm = strip_dot_slash(pkg.path).rstrip("/")
            if pkg_norm in ("", "."):
                if best_len < 0:
                    best = pkg
                    best_len = 0
            elif (norm == pkg_norm or norm.startswith(pkg_norm + "/")) and len(pkg_norm) > best_len:
                best = pkg
                best_len = len(pkg_norm)
        return best if best is not None else self.packages[0]


def _as_str_tuple(raw: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return default
    return tuple(str(x) for x in raw if str(x).strip())


def _as_str_dict(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if str(k).strip() and str(v).strip()}


def find_repo_root(start: Path | None = None) -> Path:
    """Resolve the primary Git repository root, even when invoked inside a linked worktree."""
    cur = (start or Path.cwd()).resolve()
    try:
        proc = subprocess.run(
            ["git", "-C", str(cur), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common_dir = Path(proc.stdout.strip()).resolve()
            if common_dir.name == ".git":
                return common_dir.parent
            # Fallback to show-toplevel when common-dir is non-standard
            top = subprocess.run(
                ["git", "-C", str(cur), "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=10,
            )
            if top.returncode == 0 and top.stdout.strip():
                return Path(top.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass

    for candidate in (cur, *cur.parents):
        if (candidate / CONFIG_FILENAME).is_file() or (candidate / ".git").exists():
            return candidate
    return cur


def load_config(repo_root: Path | None = None) -> FixctlConfig:
    root = find_repo_root(repo_root)
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        return FixctlConfig(repo_root=root, project_name=root.name)

    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    version = int(raw.get("version", 1))
    if version != 1:
        raise ValueError(f"Unsupported .fixctl.toml version: {version} (expected 1)")

    project = raw.get("project") or {}
    tracker_raw = raw.get("tracker") or {}
    forge_raw = raw.get("forge") or {}
    channel_raw = raw.get("channel") or {}
    gov_raw = raw.get("governance") or {}
    models_raw = raw.get("models") or {}
    priv_raw = raw.get("privacy") or {}
    ver_raw = raw.get("verifier") or {}
    pkgs_raw = raw.get("packages") or []

    profile_str = str(gov_raw.get("profile", "standard")).strip().lower()
    try:
        profile = GovernanceProfile(profile_str)
    except ValueError as exc:
        raise ValueError(
            f"governance.profile must be one of lean, standard, adaptive, strict (got {profile_str!r})"
        ) from exc

    vbr_str = str(gov_raw.get("verify_before_review", "")).strip().lower()
    if vbr_str not in ("", "off", "auto", "always"):
        raise ValueError(
            f"governance.verify_before_review must be one of off, auto, always (got {vbr_str!r})"
        )

    mode = str(ver_raw.get("mode", "worktree")).strip().lower()
    if mode not in ("worktree", "ephemeral"):
        raise ValueError(f"verifier.mode must be 'worktree' or 'ephemeral' (got {mode!r})")

    for option in ("isolated", "parallel_sides", "recover_once"):
        if not isinstance(ver_raw.get(option, False), bool):
            raise ValueError(f"verifier.{option} must be a boolean")
    if (ver_raw.get("parallel_sides") or ver_raw.get("recover_once")) and not ver_raw.get("isolated"):
        raise ValueError("parallel_sides and recover_once require verifier.isolated=true")
    if ver_raw.get("recover_once") and (
        mode != "ephemeral" or not ver_raw.get("up") or not ver_raw.get("down")
    ):
        raise ValueError("recover_once requires ephemeral up and down commands")
    cost = ver_raw.get("cost", "auto")
    if cost not in ("auto", "fast", "expensive"):
        raise ValueError("verifier.cost must be auto, fast or expensive")

    packages: list[PackageConfig] = []
    for idx, item in enumerate(pkgs_raw):
        if not isinstance(item, dict):
            raise ValueError(f"packages[{idx}] must be a table")
        name = str(item.get("name") or f"pkg-{idx}").strip()
        packages.append(
            PackageConfig(
                name=name,
                path=str(item.get("path", ".")),
                preset=str(item.get("preset", "auto")),
                test_cmd=str(item.get("test_cmd", "")),
                related_cmd=str(item.get("related_cmd", "")),
                hygiene_cmd=str(item.get("hygiene_cmd", "")),
                junit_path=str(item.get("junit_path", "")),
                prod_globs=_as_str_tuple(item.get("prod_globs"), ("**/*",)),
                test_globs=_as_str_tuple(item.get("test_globs"), DEFAULT_TEST_GLOBS),
            )
        )
    if not packages:
        packages.append(PackageConfig(name="root"))

    tracker_repo = str(tracker_raw.get("repo", ""))
    forge_repo = str(forge_raw.get("repo", "") or tracker_repo)

    close_t0_issue = str(tracker_raw.get("close_t0_issue", "off")).strip().lower()
    if close_t0_issue not in ("off", "fixed_on_main", "all"):
        raise ValueError(
            f"tracker.close_t0_issue must be one of off, fixed_on_main, all (got {close_t0_issue!r})"
        )
    auto_merge = str(forge_raw.get("auto_merge", "off")).strip().lower()
    if auto_merge not in ("off", "github-auto", "merge"):
        raise ValueError(f"forge.auto_merge must be one of off, github-auto, merge (got {auto_merge!r})")
    merge_method = str(forge_raw.get("merge_method", "squash")).strip().lower()
    if merge_method not in ("squash", "merge", "rebase"):
        raise ValueError(f"forge.merge_method must be one of squash, merge, rebase (got {merge_method!r})")
    auto_merge_max_tier = str(forge_raw.get("auto_merge_max_tier", "T1")).strip().upper()
    if auto_merge_max_tier not in ("T1", "T2", "T3"):
        raise ValueError(
            f"forge.auto_merge_max_tier must be one of T1, T2, T3 (got {auto_merge_max_tier!r})"
        )

    return FixctlConfig(
        repo_root=root,
        version=version,
        project_name=str(project.get("name") or root.name),
        default_branch=str(project.get("default_branch", "main")),
        ticket_dir=str(project.get("ticket_dir", ".fixctl/tickets")),
        worktree_dir=str(project.get("worktree_dir", ".fixctl/worktrees")),
        checklists_dir=str(project.get("checklists_dir", ".fixctl/checklists")),
        cache_dir=str(project.get("cache_dir", ".fixctl/cache")),
        worktree_setup_cmd=str(project.get("worktree_setup_cmd", "")),
        tracker=TrackerConfig(
            provider=str(tracker_raw.get("provider", "github")),
            repo=tracker_repo,
            team=str(tracker_raw.get("team", "")),
            gh_user=str(tracker_raw.get("gh_user", "") or forge_raw.get("gh_user", "")),
            close_issue_on_merge=bool(tracker_raw.get("close_issue_on_merge", True)),
            close_t0_issue=close_t0_issue,
        ),
        forge=ForgeConfig(
            provider=str(forge_raw.get("provider", "github")),
            repo=forge_repo,
            gh_user=str(forge_raw.get("gh_user", "") or tracker_raw.get("gh_user", "")),
            draft_pr=bool(forge_raw.get("draft_pr", True)),
            auto_merge=auto_merge,
            merge_method=merge_method,
            delete_branch_on_merge=bool(forge_raw.get("delete_branch_on_merge", True)),
            auto_merge_max_tier=auto_merge_max_tier,
            auto_merge_require_ci=bool(forge_raw.get("auto_merge_require_ci", True)),
            auto_merge_ci_timeout_seconds=int(forge_raw.get("auto_merge_ci_timeout_seconds", 600)),
        ),
        channel=ChannelConfig(
            provider=str(channel_raw.get("provider", "github-comments")),
            human_command_prefix=str(channel_raw.get("human_command_prefix", "/fixctl")),
            agent_accounts=_as_str_tuple(channel_raw.get("agent_accounts"), ()),
            allowed_associations=_as_str_tuple(
                channel_raw.get("allowed_associations"), ("OWNER", "MEMBER", "COLLABORATOR")
            ),
        ),
        governance=GovernanceConfig(
            profile=profile,
            agent_seals=bool(gov_raw.get("agent_seals", True)),
            max_gate_failures=int(gov_raw.get("max_gate_failures", 3)),
            max_review_rounds=int(gov_raw.get("max_review_rounds", 5)),
            max_plan_rechecks=int(gov_raw.get("max_plan_rechecks", 2)),
            max_fix_attempts=int(gov_raw.get("max_fix_attempts", 2)),
            size_review_files=int(gov_raw.get("size_review_files", 2)),
            size_review_lines=int(gov_raw.get("size_review_lines", 50)),
            scope_max_bytes=int(gov_raw.get("scope_max_bytes", 32768)),
            facts_max_lines=int(gov_raw.get("facts_max_lines", 60)),
            facts_max_bytes=int(gov_raw.get("facts_max_bytes", 6000)),
            related_tests_max=int(gov_raw.get("related_tests_max", 60)),
            drift_check=bool(gov_raw.get("drift_check", True)),
            drift_max_commits=int(gov_raw.get("drift_max_commits", 0)),
            parallel_reviews=bool(gov_raw.get("parallel_reviews", True)),
            parallel_fix_shards=bool(gov_raw.get("parallel_fix_shards", True)),
            builder_mode=bool(gov_raw.get("builder_mode", False)),
            combine_diagnose_scope=bool(gov_raw.get("combine_diagnose_scope", False)),
            risk_gated_plan_review=bool(gov_raw.get("risk_gated_plan_review", False)),
            verify_before_review=vbr_str,
            auto_harvest_on_publish=bool(gov_raw.get("auto_harvest_on_publish", True)),
            require_verify_tests_before_review=bool(gov_raw.get("require_verify_tests_before_review", False)),
            verify_tests_timeout_seconds=int(gov_raw.get("verify_tests_timeout_seconds", 15)),
            verify_tests_mutation=bool(gov_raw.get("verify_tests_mutation", True)),
            micro_mutation_max=int(gov_raw.get("micro_mutation_max", 8)),
            micro_mutation_budget_seconds=int(gov_raw.get("micro_mutation_budget_seconds", 25)),
            extra_risk_patterns=_as_str_dict(gov_raw.get("extra_risk_patterns")),
        ),
        models=ModelsConfig(
            main=str(models_raw.get("main", ModelsConfig.main)),
            reproducer=str(models_raw.get("reproducer", ModelsConfig.reproducer)),
            reproducer_high=str(models_raw.get("reproducer_high", ModelsConfig.reproducer_high)),
            diagnoser=str(models_raw.get("diagnoser", ModelsConfig.diagnoser)),
            scanner=str(models_raw.get("scanner", ModelsConfig.scanner)),
            builder=str(models_raw.get("builder", ModelsConfig.builder)),
            fixer=str(models_raw.get("fixer", ModelsConfig.fixer)),
            rework_fixer=str(models_raw.get("rework_fixer", ModelsConfig.rework_fixer)),
            fast_fixer=str(models_raw.get("fast_fixer", ModelsConfig.fast_fixer)),
            reviewer=str(models_raw.get("reviewer", ModelsConfig.reviewer)),
            tests_reviewer=str(models_raw.get("tests_reviewer", ModelsConfig.tests_reviewer)),
            delta_reviewer=str(models_raw.get("delta_reviewer", ModelsConfig.delta_reviewer)),
            harvester=str(models_raw.get("harvester", ModelsConfig.harvester)),
        ),
        privacy=PrivacyConfig(
            secret_env_files=_as_str_tuple(priv_raw.get("secret_env_files"), (".env", ".env.local")),
            extra_patterns=_as_str_dict(priv_raw.get("extra_patterns")),
        ),
        verifier=VerifierConfig(
            mode=mode,
            timeout_seconds=int(ver_raw.get("timeout_seconds", 600)),
            up=str(ver_raw.get("up", "")),
            health=str(ver_raw.get("health", "")),
            down=str(ver_raw.get("down", "")),
            health_retries=int(ver_raw.get("health_retries", 30)),
            health_interval_seconds=float(ver_raw.get("health_interval_seconds", 2.0)),
            browser=str(ver_raw.get("browser", "")),
            cost=cost,
            isolated=ver_raw.get("isolated", False),
            parallel_sides=ver_raw.get("parallel_sides", False),
            recover_once=ver_raw.get("recover_once", False),
            environment_id=str(ver_raw.get("environment_id", "")),
        ),
        packages=tuple(packages),
    )


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_config_toml(cfg: FixctlConfig) -> str:
    """Serialize a FixctlConfig into a human-friendly `.fixctl.toml` file."""
    lines = [
        "# Generated by `fixctl init`. Safe to edit and commit.",
        f"version = {cfg.version}",
        "",
        "[project]",
        f"name = {_toml_str(cfg.project_name)}",
        f"default_branch = {_toml_str(cfg.default_branch)}",
        f"ticket_dir = {_toml_str(cfg.ticket_dir)}",
        f"worktree_dir = {_toml_str(cfg.worktree_dir)}",
        *([f"worktree_setup_cmd = {_toml_str(cfg.worktree_setup_cmd)}"] if cfg.worktree_setup_cmd else []),
        "",
        "[tracker]",
        f"provider = {_toml_str(cfg.tracker.provider)}  # github | local | linear",
        f"repo = {_toml_str(cfg.tracker.repo)}",
        *(["close_issue_on_merge = false"] if not cfg.tracker.close_issue_on_merge else []),
        *(
            [f"close_t0_issue = {_toml_str(cfg.tracker.close_t0_issue)}"]
            if cfg.tracker.close_t0_issue != "off"
            else []
        ),
        "",
        "[forge]",
        f"provider = {_toml_str(cfg.forge.provider)}  # github | local",
        f"draft_pr = {'true' if cfg.forge.draft_pr else 'false'}",
        f"auto_merge = {_toml_str(cfg.forge.auto_merge)}  # off | github-auto | merge",
        *(
            [f"merge_method = {_toml_str(cfg.forge.merge_method)}"]
            if cfg.forge.merge_method != "squash"
            else []
        ),
        *(["delete_branch_on_merge = false"] if not cfg.forge.delete_branch_on_merge else []),
        *(
            [f"auto_merge_max_tier = {_toml_str(cfg.forge.auto_merge_max_tier)}"]
            if cfg.forge.auto_merge_max_tier != "T1"
            else []
        ),
        *(["auto_merge_require_ci = false"] if not cfg.forge.auto_merge_require_ci else []),
        "",
        "[channel]",
        f"provider = {_toml_str(cfg.channel.provider)}",
        f"human_command_prefix = {_toml_str(cfg.channel.human_command_prefix)}",
        f"agent_accounts = [{', '.join(_toml_str(a) for a in cfg.channel.agent_accounts)}]",
        "",
        "[governance]",
        f"profile = {_toml_str(cfg.governance.profile.value)}  # lean | standard | adaptive | strict",
        f"agent_seals = {'true' if cfg.governance.agent_seals else 'false'}",
        f"max_gate_failures = {cfg.governance.max_gate_failures}",
        f"max_review_rounds = {cfg.governance.max_review_rounds}",
        f"max_plan_rechecks = {cfg.governance.max_plan_rechecks}",
        f"max_fix_attempts = {cfg.governance.max_fix_attempts}",
        f"size_review_files = {cfg.governance.size_review_files}",
        f"size_review_lines = {cfg.governance.size_review_lines}",
        f"scope_max_bytes = {cfg.governance.scope_max_bytes}",
        *(["builder_mode = true"] if cfg.governance.builder_mode else []),
        *(["combine_diagnose_scope = true"] if cfg.governance.combine_diagnose_scope else []),
        *(["risk_gated_plan_review = true"] if cfg.governance.risk_gated_plan_review else []),
        *(
            [f"verify_before_review = {_toml_str(cfg.governance.verify_before_review)}"]
            if cfg.governance.verify_before_review
            else []
        ),
        *(["require_verify_tests_before_review = true"] if cfg.governance.require_verify_tests_before_review else []),
        *(["auto_harvest_on_publish = false"] if not cfg.governance.auto_harvest_on_publish else []),
        "",
        "[privacy]",
        f"secret_env_files = [{', '.join(_toml_str(p) for p in cfg.privacy.secret_env_files)}]",
        "",
        "[verifier]",
        f"mode = {_toml_str(cfg.verifier.mode)}  # worktree | ephemeral",
        f"timeout_seconds = {cfg.verifier.timeout_seconds}",
    ]
    for flag in ("isolated", "parallel_sides", "recover_once"):
        if getattr(cfg.verifier, flag):
            lines.append(f"{flag} = true")
    if cfg.verifier.cost != "auto":
        lines.append(f"cost = {_toml_str(cfg.verifier.cost)}")
    if cfg.verifier.environment_id:
        lines.append(f"environment_id = {_toml_str(cfg.verifier.environment_id)}")
    if cfg.verifier.up:
        lines.append(f"up = {_toml_str(cfg.verifier.up)}")
    if cfg.verifier.health:
        lines.append(f"health = {_toml_str(cfg.verifier.health)}")
    if cfg.verifier.down:
        lines.append(f"down = {_toml_str(cfg.verifier.down)}")
    if cfg.verifier.browser:
        lines.append(f"browser = {_toml_str(cfg.verifier.browser)}")

    for pkg in cfg.packages:
        lines.extend(
            [
                "",
                "[[packages]]",
                f"name = {_toml_str(pkg.name)}",
                f"path = {_toml_str(pkg.path)}",
                f"preset = {_toml_str(pkg.preset)}",
                f"test_cmd = {_toml_str(pkg.test_cmd)}",
            ]
        )
        if pkg.related_cmd:
            lines.append(f"related_cmd = {_toml_str(pkg.related_cmd)}")
        if pkg.hygiene_cmd:
            lines.append(f"hygiene_cmd = {_toml_str(pkg.hygiene_cmd)}")
        if pkg.junit_path:
            lines.append(f"junit_path = {_toml_str(pkg.junit_path)}")
    lines.append("")
    return "\n".join(lines)
