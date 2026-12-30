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


def reviewer_ready(root: Path, runtime: str) -> bool:
    folder, _, config = RUNTIMES[runtime]
    base = root / folder
    required = [SKILL, "skills/fixctl/roles/reviewer.md"]
    if runtime == "claude":
        required.append("agents/fixctl-reviewer.md")
    try:
        return all(
            (base / name).is_file() and (base / name).resolve() == base / name for name in [*required, config]
        ) and not add_hooks(read(base / config), runtime)
    except (OSError, ValueError, AttributeError, TypeError):
        return False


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

    def apply(self) -> None:
        for path, body in self.files.items():
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(body)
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
    changes, customized, pending = {}, [], {}
    for rel, body in files.items():
        path, name = base / rel, str(rel)
        expected = hashlib.sha256(body.encode()).hexdigest()
        installed = sha(path) if path.exists() else None
        if installed and installed not in (expected, previous.get(name)):
            customized.append(name)
            continue
        managed[name] = expected
        if installed != expected:
            pending[path] = body
            changes[name] = "replace" if installed else "create"

    target = dict(version=__version__, files=managed)
    settings = {hooks: data} if missing else {}
    if prior != target:
        settings[manifest] = target
    report = dict(
        files=changes,
        missing_hooks=missing,
        customized=customized,
        needs_sync=bool(changes or settings),
    )
    return InstallPlan(report, pending, settings)
