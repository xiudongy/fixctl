"""Runtime guardrail hooks (`PreToolUse`, `SubagentStop`, `Stop`) for Claude Code / Codex / Antigravity."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from fixctl.core.config import load_config
from fixctl.core.git_ops import current_head
from fixctl.core.seals import record_file_seal, record_head_seal
from fixctl.core.state import TicketStore

SEPARATORS = frozenset({"&&", "||", ";", "|", "|&", "&", "(", ")", "\n"})
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)", re.S)
WRAPPER_EXES = frozenset({"env", "command", "sudo", "nohup", "exec"})
SHELL_EXES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
WRITE_TOOLS = frozenset(
    {
        "Write",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
FORBIDDEN_FIXCTL_SUBS = frozenset({"waive", "accept", "decide", "hook"})


def split_shell_segments(command: str) -> list[list[str]]:
    """Split a shell command into simple command token lists, stripping non-shell heredoc payloads."""
    cleaned = HEREDOC_RE.sub(lambda m: "<<HEREDOC" + m.group(3), command).replace("\\\n", " ")
    lexer = shlex.shlex(cleaned, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = cleaned.split()

    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in SEPARATORS:
            if segments[-1]:
                segments.append([])
        else:
            segments[-1].append(tok)
    return [seg for seg in segments if seg]


def _unwrap_cmd(segment: list[str]) -> tuple[list[str], str, list[str]]:
    """Extract leading env assignments, unwrap common launchers, and return `(env_assigns, exe, args)`."""
    env_assigns: list[str] = []
    idx = 0
    while idx < len(segment):
        tok = segment[idx]
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            env_assigns.append(tok)
            idx += 1
            continue
        name = Path(tok).name
        if name in WRAPPER_EXES:
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                idx += 1
            continue
        if name == "timeout":
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                idx += 1
            if idx < len(segment):
                idx += 1  # skip duration arg
            continue
        break
    if idx >= len(segment):
        return env_assigns, "", []
    exe = Path(segment[idx]).name
    return env_assigns, exe, segment[idx + 1 :]


PROTECTED_REVIEW_RE = re.compile(r"\breview-[A-Za-z0-9._-]+\.json\b")
REDIRECT_RE = re.compile(r"^\d*([<>&|]*>[<>&|]*)(.*)$", re.S)


def _protected_redirect_target(segment: list[str]) -> str | None:
    """Return the protected file kind an output redirection in `segment` writes to, if any.

    `>`, `>>`, `&>`, `>|` and `>&file` write to their target; `2>&1` and `>&-` only
    duplicate or close a file descriptor and write nothing. The target is the next token,
    or the rest of the same token when the split fallback leaves it glued (`>state.json`).
    """
    for i, tok in enumerate(segment):
        m = REDIRECT_RE.match(tok)
        if not m:
            continue
        op, target = m.group(1), m.group(2)
        if not target:
            if i + 1 >= len(segment):
                continue
            target = segment[i + 1]
        if op.endswith("&") and re.fullmatch(r"\d+-?|-", target):
            continue
        if "state.json" in target:
            return "state.json"
        if PROTECTED_REVIEW_RE.search(target):
            return "review-*.json"
    return None


def _extract_fixctl_subcommand(args: list[str]) -> str:
    """Skip top-level options (e.g. `--repo <path>`) and return the fixctl subcommand."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--repo":
            i += 2
            continue
        if tok.startswith("--repo="):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return ""


def _check_git_segment(args: list[str], default_branch: str = "main") -> str | None:
    # Block core.hooksPath override via `-c`
    for i, tok in enumerate(args):
        if tok == "-c" and i + 1 < len(args) and "hookspath" in args[i + 1].lower():
            return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."
        if tok.lower().startswith("-ccore.hookspath"):
            return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."

    git_args: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("-C", "-c", "--git-dir", "--work-tree"):
            i += 2
            continue
        if args[i].startswith("-"):
            i += 1
            continue
        git_args = args[i:]
        break
    if not git_args:
        return None

    gcmd = git_args[0]
    rest = git_args[1:]
    protected_branches = {"main", "master", default_branch}

    if gcmd == "push":
        for tok in rest:
            if tok in ("-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror", "--all"):
                return f"Refused `git push {tok}`: force/mirror/all push is prohibited in fixctl flows."
            if tok in ("-d", "--delete"):
                return "Refused `git push --delete`: deleting remote branches is prohibited."
            if tok.startswith("+") and len(tok) > 1:
                return f"Refused force refspec `git push {tok}`: force-pushing is prohibited."
            if tok.startswith(":") and len(tok) > 1:
                return f"Refused delete refspec `git push {tok}`: deleting remote branches is prohibited."
            if not tok.startswith("-"):
                target = tok.split(":", 1)[-1].removeprefix("refs/heads/")
                if target in protected_branches:
                    return f"Refused pushing directly to protected branch `{target}`: push to the ticket fix branch."

    if gcmd in ("commit", "push", "merge"):
        for tok in rest:
            if tok == "--no-verify" or (gcmd == "commit" and re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", tok)):
                return f"Refused `git {gcmd} {tok}`: bypassing git hooks is prohibited."

    if gcmd == "add":
        for tok in rest:
            if tok in ("-A", "--all", ".", "./", "-u", "--update"):
                return f"Refused `git add {tok}`: stage changed files explicitly by name."

    return None


def _check_shell_command_impl(command: str, default_branch: str, depth: int) -> str | None:
    if depth > 4:
        return "Refused deeply nested shell wrapper command."

    # Inspect heredoc bodies when piped directly into a shell/python interpreter
    for m in HEREDOC_RE.finditer(command):
        prefix_line = command[: m.start()].splitlines()[-1] if command[: m.start()] else ""
        body = m.group(4)
        if re.search(r"\b(?:sh|bash|zsh|eval)\b", prefix_line):
            nested = _check_shell_command_impl(body, default_branch, depth + 1)
            if nested:
                return nested
        elif re.search(r"\bpython[0-9.]*\b", prefix_line) and (
            "state.json" in body or re.search(r"review-[^\s'\"]+\.json", body)
        ):
            return "Refused python heredoc touching protected ticket state or review file."

    for seg in split_shell_segments(command):
        env_assigns, exe, args = _unwrap_cmd(seg)

        # 0. Block attempts to disable agent seals via inline env var
        for assign in env_assigns:
            if assign.startswith("FIXCTL_AGENT_SEALS="):
                return "Refused overriding `FIXCTL_AGENT_SEALS` in shell command."
        if exe == "export" and any(a.startswith("FIXCTL_AGENT_SEALS=") for a in args):
            return "Refused exporting `FIXCTL_AGENT_SEALS` in agent session."

        # 1. Recursively inspect shell `-c "..."`, `eval`, `uv run`, `xargs`
        if exe in SHELL_EXES:
            for i, tok in enumerate(args):
                if tok in ("-c", "-lc", "-ec") and i + 1 < len(args):
                    nested = _check_shell_command_impl(args[i + 1], default_branch, depth + 1)
                    if nested:
                        return nested
        if exe == "eval" and args:
            nested = _check_shell_command_impl(" ".join(args), default_branch, depth + 1)
            if nested:
                return nested
        if exe == "uv" and args and args[0] == "run":
            nested = _check_shell_command_impl(" ".join(args[1:]), default_branch, depth + 1)
            if nested:
                return nested
        if exe == "xargs" and args:
            nested = _check_shell_command_impl(" ".join(args), default_branch, depth + 1)
            if nested:
                return nested

        # 2. Human-only fixctl governance commands & forged hook invocation
        if exe == "fixctl":
            sub = _extract_fixctl_subcommand(args)
            if sub in FORBIDDEN_FIXCTL_SUBS:
                return (
                    f"Refused `fixctl {sub}`: agents may never invoke `{sub}` "
                    "(human governance or runtime-only hook)."
                )
        if exe.startswith("python") and "-m" in args:
            m_idx = args.index("-m")
            if m_idx + 1 < len(args) and args[m_idx + 1] == "fixctl":
                sub = _extract_fixctl_subcommand(args[m_idx + 2 :])
                if sub in FORBIDDEN_FIXCTL_SUBS:
                    return f"Refused `python -m fixctl {sub}`: agents may never invoke `{sub}`."

        joined = " ".join(args)

        # 3. Direct shell tampering with state.json or review-*.json
        writes_protected_state = "state.json" in joined
        writes_protected_review = bool(PROTECTED_REVIEW_RE.search(joined))
        if (writes_protected_state or writes_protected_review) and (
            exe in ("rm", "mv", "cp", "tee", "truncate", "dd", "python", "python3", "perl", "ruby", "node")
            or (exe == "sed" and "-i" in args)
        ):
            target_kind = "state.json" if writes_protected_state else "review-*.json"
            return f"Refused shell modification of `{target_kind}`."
        # Output redirection only counts when its target is a protected file, so read-only
        # commands such as `cat state.json 2>/dev/null` or `jq . state.json 2>&1` stay allowed.
        redirect_target = _protected_redirect_target(seg)
        if redirect_target:
            return f"Refused shell modification of `{redirect_target}`."

        # 4. Dangerous Git operations
        if exe == "git" and args:
            git_err = _check_git_segment(args, default_branch=default_branch)
            if git_err:
                return git_err

        # 5. Prohibiting agent from merging PRs directly (CLI or REST API)
        if exe == "gh":
            if re.search(r"\bpr\s+merge\b", joined):
                return "Refused `gh pr merge`: agents may never merge pull requests."
            if re.search(r"\bapi\b", joined) and re.search(r"/pulls/\d+/merge\b", joined):
                return "Refused merging PR via `gh api`: agents may never merge pull requests."

    return None


def check_shell_command(command: str, *, default_branch: str = "main") -> str | None:
    """Return a refusal reason if `command` violates any production guardrail, else None."""
    return _check_shell_command_impl(command, default_branch, depth=0)


def _extract_brief_ticket(brief: str, tickets_root: Path) -> TicketStore | None:
    # Match paths with spaces cleanly up to semicolon or newline
    m = re.search(r"\bticket\s+dir\s+([^;\n]+)", brief)
    if m:
        tdir = Path(m.group(1).strip()).resolve()
        if (tdir / "state.json").is_file():
            return TicketStore(tdir.name, tdir.parent)
    m2 = re.search(r"\bticket\s+([A-Za-z0-9._-]+)", brief)
    if m2:
        cand = TicketStore(m2.group(1), tickets_root)
        if cand.exists():
            return cand
    return None


def _extract_review_file(brief: str) -> str | None:
    m = re.search(r"\bwrite\s+([^;\n]+\.json)", brief)
    return Path(m.group(1).strip()).name if m else None


def handle_hook_event(event: dict[str, Any], repo_root: Path | None = None) -> tuple[int, str]:
    """Process a hook JSON payload from Claude Code / Codex / Antigravity.

    Returns `(exit_code, stderr_message)`. Exit 2 blocks a tool call or stop; exit 0 allows.
    """
    hook_name = str(event.get("hook_event_name") or event.get("event") or "")
    tool_name = str(event.get("tool_name") or "")
    raw_tool_input = event.get("tool_input")
    tool_input: dict[str, Any] = raw_tool_input if isinstance(raw_tool_input, dict) else {}

    # 1. PreToolUse
    if hook_name == "PreToolUse" or (not hook_name and tool_name):
        cfg = load_config(repo_root)
        if tool_name in ("Bash", "run_command", "shell", "exec"):
            cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
            refusal = check_shell_command(cmd, default_branch=cfg.default_branch)
            if refusal:
                return 2, refusal
        if tool_name in WRITE_TOOLS:
            raw_path = str(
                tool_input.get("file_path") or tool_input.get("Path") or tool_input.get("TargetFile") or ""
            )
            if raw_path:
                p = Path(raw_path).resolve()
                in_tickets = str(p).startswith(str(cfg.tickets_root)) or ".fixctl" in raw_path
                if p.name == "state.json" and in_tickets:
                    return 2, "Refused editing `state.json`: only `fixctl` may modify ticket state."
                agent_type = str(event.get("agent_type") or "main").lower()
                if re.match(r"^review-.*\.json$", p.name) and "reviewer" not in agent_type:
                    return (
                        2,
                        "Refused editing `review-*.json`: only an independent reviewer subagent may write review files.",
                    )
        return 0, ""

    # 2. SubagentStop -> record Agent Seals (supports Claude Code, Codex, and Antigravity payloads)
    if hook_name == "SubagentStop":
        cfg = load_config(repo_root)
        agent_type = str(
            event.get("agent_type")
            or event.get("subagent_type")
            or event.get("type_name")
            or event.get("agent_name")
            or event.get("role")
            or event.get("agent")
            or ""
        ).lower()
        agent_id = str(
            event.get("agent_id")
            or event.get("conversation_id")
            or event.get("subagent_id")
            or agent_type
            or "subagent"
        )
        brief = str(
            event.get("brief") or event.get("prompt") or event.get("task") or event.get("input") or ""
        )

        transcript_path = event.get("agent_transcript_path") or event.get("transcript_path")
        if not brief and isinstance(transcript_path, str) and Path(transcript_path).is_file():
            for line in Path(transcript_path).read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                # Claude Code / Codex transcript format
                if item.get("type") == "user":
                    msg = item.get("message") or {}
                    content = msg.get("content", "")
                    if isinstance(content, str):
                        brief = content
                    elif isinstance(content, list):
                        brief = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
                    if brief:
                        break
                # Antigravity transcript format (`source: "USER"` or `type: "USER_INPUT"`)
                if item.get("type") == "USER_INPUT" or item.get("source") == "USER":
                    raw_c = item.get("content") or item.get("text") or ""
                    if isinstance(raw_c, str) and raw_c.strip():
                        brief = raw_c
                        break
                    if isinstance(raw_c, list):
                        joined_c = " ".join(
                            str(b.get("text", "") if isinstance(b, dict) else b) for b in raw_c
                        ).strip()
                        if joined_c:
                            brief = joined_c
                            break

        store = _extract_brief_ticket(brief, cfg.tickets_root)
        if store is None:
            return 0, ""

        if "reviewer" in agent_type or "review" in agent_type:
            rev_file = _extract_review_file(brief)
            if rev_file and store.path(rev_file).is_file():
                record_file_seal(store, rev_file, agent=agent_id)
            else:
                # Fallback: seal any issued review file present on disk that has no seal yet
                state = store.read()
                sealed_files = state.seals.get("files") or {}
                for rev in state.reviews:
                    if rev.file not in sealed_files and store.path(rev.file).is_file():
                        record_file_seal(store, rev.file, agent=agent_id)
        elif "fixer" in agent_type or "fix" in agent_type:
            state = store.read()
            if state.worktree and Path(state.worktree).is_dir():
                head = current_head(Path(state.worktree))
                if head and head != state.base_sha:
                    record_head_seal(store, head, agent=agent_id)
        return 0, ""

    # 3. Stop -> prevent orchestrator abandoning an active unstopped ticket
    if hook_name == "Stop":
        cfg = load_config(repo_root)
        run_id = str(event.get("session_id") or event.get("run_id") or "")
        if run_id and cfg.tickets_root.is_dir():
            for tdir in sorted(cfg.tickets_root.iterdir()):
                if not (tdir / "state.json").is_file():
                    continue
                st = TicketStore(tdir.name, cfg.tickets_root).read()
                if st.run and st.run.get("id") == run_id and st.stopped is None:
                    return (
                        2,
                        f"Ticket {st.ticket} is still active without a STOP record. "
                        f"Run `fixctl next {st.ticket}` to continue or `fixctl stop {st.ticket} --reason ...` first.",
                    )
        return 0, ""

    return 0, ""


def run_hook_from_stdin(repo_root: Path | None = None) -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    code, msg = handle_hook_event(payload, repo_root=repo_root)
    if msg:
        print(msg, file=sys.stderr)
    return code
