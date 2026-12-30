"""Plan and apply project integrations from the bundled templates."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from fixctl import __version__
from fixctl.store import Record, read, require, sha, write

RUNTIMES = {
    "claude": (".claude", "commands", "settings.json"),
    "codex": (".codex", "prompts", "hooks.json"),
    "antigravity": (".agents", "workflows", "hooks.json"),
}


# Stock files shipped before install manifests, keyed by project-relative destination.
PRE_MANIFEST = {
    "skills/fixctl/SKILL.md": {
        "60e8c5e3ba80122d593a32cccc08b5da9cc348b411423c7c2ec1eb955888eb05",
        "006e210956a9855907d71e6618917957682803064ac7c44ecdc32221fa9db366",
    },
    "skills/fixctl/roles/fixer.md": {"c12ca8268d127c177123eac8c4f93062ddf0e770af6558c4a6f8beef8e19befe"},
    "agents/fixctl-fixer.md": {"cc6642cbdf9f321d9d2ab9365fa7aa16d5c96fac7ed5959a2868d648ebd908b4"},
    "skills/fixctl/roles/investigator.md": {
        "a7491b1f8b0987583d9c0a1105f800437ff8b04e7ff30f1739a3115119188626"
    },
    "agents/fixctl-investigator.md": {"536cad1a6c158a61baa3605b6d8f5c8495227d4c9d2626cf600f99698dd6a35d"},
    "skills/fixctl/roles/reviewer.md": {"43e7c0b15f88925825192e5f14089debd06e37ca1090c7d0715882f43e14ef89"},
    "agents/fixctl-reviewer.md": {"2bdd15a33b162dd6a19f5b8d750b06cc5819b620914526e6ce32db29faec8760"},
}
RETIRED = {
    "skills/fixctl/roles/reproducer.md": "722c4693b61dfe8a354c8af4e5277fdb0ace6652139fc1861dc98372947003b5",
    "agents/fixctl-reproducer.md": "26cd64436a5c57767adb096499994e715fb830c76a4d3906321f3ff75854607f",
}
MANIFEST = "skills/fixctl/.fixctl-install.json"
SKILL = "skills/fixctl/SKILL.md"


def detected(root: Path) -> list[str]:
    return [
        name
        for name, (folder, commands, _) in RUNTIMES.items()
        if any((root / folder / path).is_file() for path in (MANIFEST, SKILL, f"{commands}/fixctl.md"))
    ]


def add_hooks(data: Record, runtime: str) -> list[str]:
    agy = runtime == "antigravity"
    missing = []
    hooks = data.setdefault("fixctl" if agy else "hooks", {})
    require(isinstance(hooks, dict), "Invalid runtime hooks")
    for event in ["PreToolUse", "Stop"] if agy else ["PreToolUse", "SubagentStop", "Stop"]:
        entries = hooks.setdefault(event, [])
        require(isinstance(entries, list), "Invalid runtime hook list")
        hook = {"type": "command", "command": "fixctl hook"}
        if any(h.get("command") == "fixctl hook" for e in entries for h in e.get("hooks", [e])):
            continue
        entry: Record = hook if agy and event == "Stop" else {"hooks": [hook]}
        if event == "PreToolUse":
            entry["matcher"] = (
                "Bash|shell|exec|Write|Edit|MultiEdit|NotebookEdit|run_command|write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content"
            )
        missing.append(event)
        entries.append(entry)
    return missing


def templates(runtime: str) -> dict[Path, str]:
    folder, commands, _ = RUNTIMES[runtime]
    skill = Path(__file__).parent / "skill"
    files = {Path(commands) / "fixctl.md": f"Read {folder}/{SKILL} and follow it for $ARGUMENTS.\n"}
    for source in sorted(skill.rglob("*.md")):
        body = source.read_text()
        files[Path(SKILL).parent / source.relative_to(skill)] = body
        if runtime == "claude" and source.parent == skill / "roles":
            role = source.stem
            files[Path("agents") / f"fixctl-{source.name}"] = (
                f"---\nname: fixctl-{role}\ndescription: Independent fixctl {role}\n---\n\n{body}"
            )
    return files


@dataclass
class InstallPlan:
    """Keep pending writes private. Only the report goes to stdout."""

    report: Record
    files: dict[Path, str]
    settings: dict[Path, Record]
    retire: list[Path]

    def apply(self) -> None:
        for path, body in self.files.items():
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(body)
        for path in self.retire:
            path.unlink()
        for path, data in self.settings.items():
            write(path, data)


def plan_install(root: Path, runtime: str) -> InstallPlan:
    folder, _, config = RUNTIMES[runtime]
    base = root / folder
    manifest, hooks = base / MANIFEST, base / config
    files = templates(runtime)
    for path in (manifest, hooks, *(base / name for name in files)):
        require(
            path.resolve() == path and (not path.exists() or path.is_file()), f"Unsafe runtime path {path}"
        )

    data = read(hooks) if hooks.exists() else {}
    missing = add_hooks(data, runtime)
    prior = read(manifest) if manifest.exists() else {}
    previous = prior.get("files", {})
    require(isinstance(previous, dict), "Invalid fixctl install manifest")
    managed: dict[str, str] = {}
    changes, customized = {}, []
    for rel, body in files.items():
        path, name = base / rel, str(rel)
        expected = hashlib.sha256(body.encode()).hexdigest()
        installed = sha(path) if path.exists() else None
        if installed and installed not in (expected, previous.get(name), *PRE_MANIFEST.get(name, ())):
            customized.append(name)
            continue
        managed[name] = expected
        if installed != expected:
            changes[name] = "replace" if installed else "create"

    retire = []
    for name, digest in RETIRED.items():
        path = base / name
        if path.is_file() and path.resolve() == path and sha(path) == digest:
            retire.append(name)
    target = dict(version=__version__, files=managed)
    settings = {hooks: data} if missing else {}
    if prior != target:
        settings[manifest] = target
    report = dict(
        version=prior.get("version"),
        files=changes,
        missing_hooks=missing,
        customized=customized,
        retire=retire,
        needs_sync=bool(changes or retire or settings),
    )
    return InstallPlan(
        report,
        {base / name: files[Path(name)] for name in changes},
        settings,
        [base / name for name in retire],
    )


def integration_reports(root: Path) -> dict[str, Record]:
    results = {}
    for name in detected(root):
        try:
            results[name] = plan_install(root, name).report
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            results[name] = dict(
                error=str(exc), next_action=f"Inspect {RUNTIMES[name][0]} settings and paths."
            )
    return results


def ready_runtimes(results: dict[str, Record]) -> list[str]:
    return [
        name
        for name, r in results.items()
        if "error" not in r and not r["missing_hooks"] and r["files"].get(SKILL) != "create"
    ]
