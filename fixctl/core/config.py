"""Declarative `.fixctl.toml` configuration loading, validation, and rendering."""

from __future__ import annotations

import json
import subprocess
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from fixctl.core.models import Tier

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

    @property
    def resolved_cost(self) -> str:
        if self.cost != "auto":
            return self.cost
        return "expensive" if self.mode == "ephemeral" or self.browser else "fast"

    @property
    def verify_first(self) -> bool:
        return self.resolved_cost == "fast"


@dataclass(frozen=True)
class GovernanceConfig:
    require_seals: bool = False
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
    auto_harvest_on_publish: bool = True
    verify_tests_timeout_seconds: int = 15
    slow_test_globs: tuple[str, ...] = ()
    slow_test_timeout_seconds: int = 180
    verify_tests_mutation: bool = True
    micro_mutation_max: int = 8
    micro_mutation_budget_seconds: int = 25
    extra_risk_patterns: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelsConfig:
    main: str = "main model=inherit effort=medium"
    reproducer: str = "fixctl-reproducer model=inherit effort=medium"
    reproducer_high: str = "fixctl-reproducer model=inherit effort=high"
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

        Quality-critical judgment nodes (`builder`, T2+/retried `reproducer`, core/rework `fixer`,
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
            if (
                shard_tier.strip().lower() in ("medium", "fast", "low")
                and not high_risk
                and failed_attempts == 0
            ):
                return self.fast_fixer
            return self.fixer
        return {
            "main": self.main,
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


def _section(defaults: Any, raw: dict[str, Any], **normalized: Any) -> Any:
    """Use the section's field types and defaults after validating policy above the conversion layer."""
    values = {}
    for option in fields(defaults):
        key = option.name
        if key not in raw or key in normalized:
            continue
        value, default = raw[key], getattr(defaults, key)
        if isinstance(default, tuple):
            values[key] = _as_str_tuple(value, default)
        elif isinstance(default, dict):
            values[key] = _as_str_dict(value)
        else:
            values[key] = type(default)(value)
    return replace(defaults, **values, **normalized)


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

    unknown = set(gov_raw) - {option.name for option in fields(GovernanceConfig)}
    if unknown:
        raise ValueError(
            f"Unknown governance settings: {', '.join(sorted(unknown))}. Remove them from .fixctl.toml."
        )
    if not isinstance(gov_raw.get("require_seals", False), bool):
        raise ValueError("governance.require_seals must be a boolean")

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

    slow_globs = gov_raw.get("slow_test_globs", [])
    if not isinstance(slow_globs, list) or not all(isinstance(g, str) and g.strip() for g in slow_globs):
        raise ValueError("slow_test_globs must be a list of nonempty repository-relative globs")
    for name in ("verify_tests_timeout_seconds", "slow_test_timeout_seconds"):
        if name in gov_raw and (type(gov_raw[name]) is not int or gov_raw[name] <= 0):
            raise ValueError(f"{name} must be a positive integer")

    packages: list[PackageConfig] = []
    for idx, item in enumerate(pkgs_raw):
        if not isinstance(item, dict):
            raise ValueError(f"packages[{idx}] must be a table")
        name = str(item.get("name") or f"pkg-{idx}").strip()
        packages.append(_section(PackageConfig(name=name), item, name=name))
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
        raise ValueError(f"forge.auto_merge_max_tier must be one of T1, T2, T3 (got {auto_merge_max_tier!r})")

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
        tracker=_section(
            TrackerConfig(),
            tracker_raw,
            close_t0_issue=close_t0_issue,
            gh_user=str(tracker_raw.get("gh_user") or forge_raw.get("gh_user", "")),
        ),
        forge=_section(
            ForgeConfig(),
            forge_raw,
            repo=forge_repo,
            auto_merge=auto_merge,
            merge_method=merge_method,
            auto_merge_max_tier=auto_merge_max_tier,
            gh_user=str(forge_raw.get("gh_user") or tracker_raw.get("gh_user", "")),
        ),
        channel=_section(ChannelConfig(), channel_raw),
        governance=_section(GovernanceConfig(), gov_raw),
        models=_section(ModelsConfig(), models_raw),
        privacy=_section(PrivacyConfig(), priv_raw),
        verifier=_section(VerifierConfig(), ver_raw, mode=mode),
        packages=tuple(packages),
    )


def render_config_toml(cfg: FixctlConfig) -> str:
    """Show common settings and every non-default override, including custom globs."""
    lines = ["# Generated by `fixctl init`. Safe to edit and commit.", f"version = {cfg.version}"]

    def entry(key: str, value: Any) -> None:
        if isinstance(value, dict):
            pairs = (
                f"{json.dumps(k, ensure_ascii=False)} = {json.dumps(v, ensure_ascii=False)}"
                for k, v in value.items()
            )
            encoded = "{ " + ", ".join(pairs) + " }"
        else:
            encoded = json.dumps(value, ensure_ascii=False)
        lines.append(f"{key} = {encoded}")

    def section(name: str, obj: Any, defaults: Any, common: str) -> None:
        lines.extend(["", f"[{name}]"])
        for option in fields(obj):
            key = option.name
            value = getattr(obj, key)
            if key in common.split() or value != getattr(defaults, key):
                entry(key, value)

    lines.extend(["", "[project]"])
    entry("name", cfg.project_name)
    defaults = FixctlConfig(repo_root=cfg.repo_root)
    for key in (
        "default_branch",
        "ticket_dir",
        "worktree_dir",
        "checklists_dir",
        "cache_dir",
        "worktree_setup_cmd",
    ):
        if key in ("default_branch", "ticket_dir", "worktree_dir") or getattr(cfg, key) != getattr(
            defaults, key
        ):
            entry(key, getattr(cfg, key))

    section("tracker", cfg.tracker, TrackerConfig(), "provider repo")
    section("forge", cfg.forge, ForgeConfig(), "provider draft_pr auto_merge")
    section("channel", cfg.channel, ChannelConfig(), "provider human_command_prefix agent_accounts")
    section(
        "governance",
        cfg.governance,
        GovernanceConfig(),
        "max_gate_failures max_review_rounds max_plan_rechecks max_fix_attempts size_review_files "
        "size_review_lines scope_max_bytes verify_tests_timeout_seconds slow_test_timeout_seconds slow_test_globs",
    )
    section("privacy", cfg.privacy, PrivacyConfig(), "secret_env_files")
    section("verifier", cfg.verifier, VerifierConfig(), "mode timeout_seconds")
    if cfg.models != defaults.models:
        section("models", cfg.models, ModelsConfig(), "")
    for pkg in cfg.packages:
        section("[packages]", pkg, PackageConfig(name=""), "name path preset test_cmd")
    return "\n".join(lines) + "\n"
