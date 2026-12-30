"""Plan and apply project integrations from the bundled templates."""

import hashlib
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
MANIFEST = "skills/fixctl/.fixctl-install.json"


def detected(root: Path) -> list[str]:
    return [
        name
        for name, (folder, commands, _) in RUNTIMES.items()
        if any(
            (root / folder / path).is_file()
            for path in (MANIFEST, "skills/fixctl/SKILL.md", f"{commands}/fixctl.md")
        )
    ]


def add_hooks(data: Record, agy: bool) -> list[str]:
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
    files = {
        Path("skills") / "fixctl" / p.relative_to(skill): p.read_text() for p in sorted(skill.rglob("*.md"))
    }
    files[Path(commands) / "fixctl.md"] = (
        f"Read {folder}/skills/fixctl/SKILL.md and follow it for $ARGUMENTS.\n"
    )
    if runtime == "claude":
        for role in sorted((skill / "roles").glob("*.md")):
            files[Path("agents") / f"fixctl-{role.name}"] = (
                f"---\nname: fixctl-{role.stem}\ndescription: Independent fixctl {role.stem}\n---\n\n"
                + role.read_text()
            )
    return files


def integration(root: Path, runtime: str, *, apply: bool = False) -> Record:
    folder, _, config = RUNTIMES[runtime]
    base = root / folder
    manifest = base / MANIFEST
    config_file = base / config
    files = templates(runtime)
    for path in (manifest, config_file, *(base / name for name in files)):
        require(
            path.resolve() == path and (not path.exists() or path.is_file()), f"Unsafe runtime path {path}"
        )
    data = read(config_file) if config_file.exists() else {}
    missing_hooks = add_hooks(data, runtime == "antigravity")
    prior = read(manifest) if manifest.exists() else {}
    previous = prior.get("files", {})
    require(isinstance(previous, dict), "Invalid fixctl install manifest")
    current = {}
    changes = {}
    customized = []
    for rel, body in files.items():
        path = base / rel
        name = str(rel)
        expected = hashlib.sha256(body.encode()).hexdigest()
        installed = sha(path) if path.exists() else None
        if installed != expected:
            if (
                installed
                and installed != previous.get(name)
                and installed not in PRE_MANIFEST.get(name, set())
            ):
                customized.append(name)
                continue
            changes[name] = "replace" if installed else "create"
        current[name] = expected
    target = dict(version=__version__, files=current)
    # Only retire unmodified files installed by the five-command release.
    legacy = {
        base
        / "skills/fixctl/roles/reproducer.md": "722c4693b61dfe8a354c8af4e5277fdb0ace6652139fc1861dc98372947003b5",
        base
        / "agents/fixctl-reproducer.md": "26cd64436a5c57767adb096499994e715fb830c76a4d3906321f3ff75854607f",
    }
    retire = [p for p, digest in legacy.items() if p.is_file() and p.resolve() == p and sha(p) == digest]
    if apply:
        for name in changes:
            dest = base / name
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_text(files[Path(name)])
        if missing_hooks:
            write(config_file, data)
        for path in retire:
            path.unlink()
        if prior != target:
            write(manifest, target)
    return dict(
        version=prior.get("version"),
        files=changes,
        missing_hooks=missing_hooks,
        customized=customized,
        retire=[str(p.relative_to(base)) for p in retire],
        needs_sync=bool(changes or missing_hooks or retire or prior != target),
    )


def install(root: Path, runtime: str) -> None:
    integration(root, runtime, apply=True)
