"""Runtime guardrail hooks (`PreToolUse`, `SubagentStop`, `Stop`) for Claude Code / Codex / Antigravity."""

from __future__ import annotations

import json
import re
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, load_config, strip_dot_slash
from fixctl.core.engine import missing_prerequisites
from fixctl.core.git_ops import current_head, is_production_file
from fixctl.core.models import Step
from fixctl.core.seals import record_file_seal, record_head_seal
from fixctl.core.state import TicketStore, utc_now

SEPARATORS = frozenset({"&&", "||", ";", "|", "|&", "&", "(", ")", "\n"})
REDIR_OUT_OPS = frozenset({">", ">>", ">|", ">>|", "&>", "&>>", "&>|", ">&", ">>&", "<>"})
REDIR_OUT_GLUED_RE = re.compile(r"^(?:[0-9]+)?(&>>|&>\||>>\||>>&|>>|>\||&>|>&|<>|>)(\S+)$")
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)\n[ \t]*\2[ \t]*(?=\n|$)", re.S)
WRAPPER_EXES = frozenset({"env", "command", "sudo", "nohup", "exec", "nice", "time"})
ENV_OPTS_WITH_ARG = frozenset({"-u", "--unset", "-C", "--chdir", "-P", "-S", "--split-string"})
SUDO_OPTS_WITH_ARG = frozenset({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-T", "-U", "-D", "-R"})
NICE_OPTS_WITH_ARG = frozenset({"-n", "--adjustment"})
TIMEOUT_OPTS_WITH_ARG = frozenset({"-k", "--kill-after", "-s", "--signal"})
UV_TOP_OPTS_WITH_ARG = frozenset({"--directory", "--project", "--config-file", "--cache-dir", "--python"})
UV_RUN_OPTS_WITH_ARG = frozenset(
    {
        "-p",
        "--python",
        "-w",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--directory",
        "--project",
        "--package",
        "--extra",
        "--group",
        "--only-group",
        "--no-group",
        "--env-file",
        "-m",
        "--module",
    }
)
SHELL_EXES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
FILE_MUTATOR_EXES = frozenset({"rm", "mv", "cp", "tee", "truncate", "dd", "install", "ln", "unlink", "shred"})
SCRIPT_INTERPRETER_RE = re.compile(r"^(?:python[0-9.]*|perl[0-9.]*|ruby[0-9.]*|node|nodejs|bun|deno|php[0-9.]*)$")
STATE_PATH_RE = re.compile(
    r"([^\s'\"=:,;()]*[/\\]state\.json|(?<![A-Za-z0-9_.-])state\.json)(?=$|['\"\s,;:\)])"
)
REVIEW_PATH_RE = re.compile(
    r"([^\s'\"=:,;()]*[/\\]review-[A-Za-z0-9._-]+\.json|(?<![A-Za-z0-9_.-])review-[A-Za-z0-9._-]+\.json)(?=$|['\"\s,;:\)])"
)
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


def _extract_command_substitutions(command: str) -> list[str]:
    """Extract `$(...)` and backtick command substitutions outside single-quoted literals."""
    cleaned = HEREDOC_RE.sub(lambda m: "<<HEREDOC" + m.group(3), command)
    subs: list[str] = []
    i = 0
    n = len(cleaned)
    in_single = False
    in_double = False

    while i < n:
        ch = cleaned[i]
        if ch == "\\" and not in_single:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single and ch == "$" and i + 1 < n and cleaned[i + 1] == "(":
            start = i + 2
            j = start
            depth = 1
            sub_single = False
            sub_double = False
            while j < n and depth > 0:
                c = cleaned[j]
                if c == "\\" and not sub_single:
                    j += 2
                    continue
                if c == "'" and not sub_double:
                    sub_single = not sub_single
                elif c == '"' and not sub_single:
                    sub_double = not sub_double
                elif not sub_single and not sub_double:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                j += 1
            if depth == 0:
                inner = cleaned[start : j - 1].strip()
                if inner:
                    subs.append(inner)
                i = j
                continue
        if not in_single and ch == "`":
            start = i + 1
            j = start
            while j < n:
                if cleaned[j] == "\\":
                    j += 2
                    continue
                if cleaned[j] == "`":
                    inner = cleaned[start:j].strip()
                    if inner:
                        subs.append(inner)
                    i = j + 1
                    break
                j += 1
            else:
                i += 1
            continue
        i += 1
    return subs


def _unwrap_cmd(segment: list[str]) -> tuple[list[str], list[str], list[str], str, list[str]]:
    """Extract env assignments/unsets/nested payloads, unwrap launchers, and return
    `(env_assigns, env_unsets, extra_nested, exe, args)`."""
    env_assigns: list[str] = []
    env_unsets: list[str] = []
    extra_nested: list[str] = []
    idx = 0
    while idx < len(segment):
        tok = segment[idx]
        if "=" in tok and not tok.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            env_assigns.append(tok)
            idx += 1
            continue
        name = Path(tok).name
        if name == "env":
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                opt = segment[idx]
                if opt == "--":
                    idx += 1
                    break
                if opt in ("-u", "--unset") and idx + 1 < len(segment):
                    env_unsets.append(segment[idx + 1])
                    idx += 2
                    continue
                if opt.startswith("--unset="):
                    env_unsets.append(opt.split("=", 1)[1])
                    idx += 1
                    continue
                if opt.startswith("-u") and len(opt) > 2:
                    env_unsets.append(opt[2:])
                    idx += 1
                    continue
                if opt in ("-S", "--split-string") and idx + 1 < len(segment):
                    extra_nested.append(segment[idx + 1])
                    idx += 2
                    continue
                if opt.startswith("--split-string="):
                    extra_nested.append(opt.split("=", 1)[1])
                    idx += 1
                    continue
                if opt in ENV_OPTS_WITH_ARG and idx + 1 < len(segment):
                    idx += 2
                    continue
                idx += 1
            continue
        if name == "sudo":
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                opt = segment[idx]
                if opt == "--":
                    idx += 1
                    break
                if opt in SUDO_OPTS_WITH_ARG and idx + 1 < len(segment):
                    idx += 2
                    continue
                idx += 1
            continue
        if name == "nice":
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                opt = segment[idx]
                if opt == "--":
                    idx += 1
                    break
                if opt in NICE_OPTS_WITH_ARG and idx + 1 < len(segment):
                    idx += 2
                    continue
                idx += 1
            continue
        if name in WRAPPER_EXES:
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                if segment[idx] == "--":
                    idx += 1
                    break
                idx += 1
            continue
        if name == "timeout":
            idx += 1
            while idx < len(segment) and segment[idx].startswith("-"):
                opt = segment[idx]
                if opt == "--":
                    idx += 1
                    break
                if opt in TIMEOUT_OPTS_WITH_ARG and idx + 1 < len(segment):
                    idx += 2
                    continue
                idx += 1
            if idx < len(segment):
                idx += 1  # skip duration arg
            continue
        break
    if idx >= len(segment):
        return env_assigns, env_unsets, extra_nested, "", []
    exe = Path(segment[idx]).name
    return env_assigns, env_unsets, extra_nested, exe, segment[idx + 1 :]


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


def _extract_python_module_subcommand(args: list[str]) -> str:
    """Extract `fixctl` subcommand from `python -m fixctl ...` or `python -mfixctl ...`."""
    for i, tok in enumerate(args):
        if tok == "-m" and i + 1 < len(args):
            mod = args[i + 1]
            if mod in ("fixctl", "fixctl.cli", "fixctl.__main__"):
                return _extract_fixctl_subcommand(args[i + 2 :])
            return ""
        if tok.startswith("-m") and len(tok) > 2:
            mod = tok[2:]
            if mod in ("fixctl", "fixctl.cli", "fixctl.__main__"):
                return _extract_fixctl_subcommand(args[i + 1 :])
            return ""
    return ""


def _extract_shell_c_payload(args: list[str]) -> str | None:
    """Extract payload of `sh/bash/zsh -c ...` including combined short flags like `-xc`, `-ce`, `-euc`."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return None
        if not tok.startswith("-") and not tok.startswith("+"):
            return None
        if tok in ("-o", "+o"):
            i += 2
            continue
        if tok.startswith("-") and not tok.startswith("--") and tok[1:].isalpha():
            flags = tok[1:]
            if "c" in flags:
                # If `-o` is also clustered before/with `-c`, the option name comes before the command string.
                cmd_idx = i + 2 if "o" in flags else i + 1
                if cmd_idx < len(args):
                    return args[cmd_idx]
                return None
            if "o" in flags:
                i += 2
                continue
        i += 1
    return None


def _extract_uv_run_command(args: list[str]) -> list[str] | None:
    """Extract inner command tokens from `uv [top-opts] run [run-opts] <cmd...>`."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in UV_TOP_OPTS_WITH_ARG and i + 1 < len(args):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok != "run":
            return None
        i += 1
        break
    else:
        return None

    while i < len(args):
        tok = args[i]
        if tok == "--":
            return args[i + 1 :]
        if tok in UV_RUN_OPTS_WITH_ARG and i + 1 < len(args):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return args[i:]
    return None


def _is_sed_inplace(args: list[str]) -> bool:
    for tok in args:
        if tok == "--":
            break
        if tok == "--in-place" or tok.startswith("--in-place="):
            return True
        if (
            tok.startswith("-")
            and not tok.startswith("--")
            and (tok.startswith("-i") or (tok[1:].isalpha() and "i" in tok[1:]))
        ):
            return True
    return False


def _is_protected_state_ref(
    text: str,
    *,
    full_command: str,
    tickets_root: Path | None = None,
) -> bool:
    return any(
        _has_ticket_context(match.group(1), full_command=full_command, tickets_root=tickets_root)
        for match in STATE_PATH_RE.finditer(text)
    )


def _is_protected_review_ref(
    text: str,
    *,
    full_command: str,
    tickets_root: Path | None = None,
) -> bool:
    return any(
        _has_ticket_context(match.group(1), full_command=full_command, tickets_root=tickets_root)
        for match in REVIEW_PATH_RE.finditer(text)
    )


def _has_ticket_context(
    path_ref: str,
    *,
    full_command: str,
    tickets_root: Path | None = None,
) -> bool:
    """Return True if `path_ref` points inside `.fixctl` / `tickets_root` (or bare file in ticket cwd/command)."""
    cleaned = path_ref.strip("'\"")
    if ".fixctl" in cleaned:
        return True
    resolved_root = tickets_root.resolve() if tickets_root is not None else None
    if resolved_root is not None:
        root_str = str(resolved_root)
        if root_str in cleaned:
            return True
        if cleaned:
            try:
                cand = Path(cleaned).resolve()
                if cand.is_relative_to(resolved_root):
                    return True
            except OSError:
                pass

    # If `path_ref` has an explicit non-dot directory prefix (e.g. `fixtures/state.json`), it's outside ticket scope.
    if "/" in cleaned or "\\" in cleaned:
        parent = Path(cleaned).parent
        if str(parent) not in ("", "."):
            return False

    # Bare `state.json` / `./state.json`: protected if `.fixctl` / `tickets_root` appears in full command or cwd.
    if ".fixctl" in full_command:
        return True
    if resolved_root is not None and str(resolved_root) in full_command:
        return True
    try:
        cwd = Path.cwd().resolve()
        if ".fixctl" in cwd.parts:
            return True
        if resolved_root is not None and cwd.is_relative_to(resolved_root):
            return True
    except OSError:
        pass
    return False


def _redirected_protected_target(
    segment: list[str],
    *,
    full_command: str,
    tickets_root: Path | None = None,
) -> str | None:
    """Return `'state.json'` or `'review-*.json'` if `segment` redirects output into a protected ticket file.

    `>`, `>>`, `>|`, `&>`, `&>>`, `>&file`, `>>&file`, and `<>` write to their target;
    `2>&1`, `>&2`, and `>&-` only duplicate or close a file descriptor and write nothing.
    """
    for i, tok in enumerate(segment):
        op: str | None = None
        target: str | None = None
        if tok in REDIR_OUT_OPS and i + 1 < len(segment):
            op = tok
            target = segment[i + 1]
        else:
            m = REDIR_OUT_GLUED_RE.match(tok)
            if m:
                op, target = m.group(1), m.group(2)
        if not op or not target:
            continue
        if op.endswith("&") and re.fullmatch(r"\d+-?|-", target):
            continue
        if _is_protected_state_ref(target, full_command=full_command, tickets_root=tickets_root):
            return "state.json"
        if _is_protected_review_ref(target, full_command=full_command, tickets_root=tickets_root):
            return "review-*.json"
    return None


def _extract_gh_positionals(args: list[str]) -> list[str]:
    pos: list[str] = []
    i = 0
    opts_with_arg = {
        "-R",
        "--repo",
        "--hostname",
        "-H",
        "-F",
        "-f",
        "-X",
        "--method",
        "--jq",
        "-q",
        "-t",
        "--template",
        "-b",
        "--body",
        "--body-file",
        "--title",
    }
    while i < len(args):
        tok = args[i]
        if tok == "--":
            pos.extend(args[i + 1 :])
            break
        if tok in opts_with_arg and i + 1 < len(args):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    return pos


def _check_git_segment(args: list[str], default_branch: str = "main") -> str | None:
    # Block core.hooksPath override via `-c` or `--config-env`
    for i, tok in enumerate(args):
        low = tok.lower()
        if tok == "-c" and i + 1 < len(args) and "hookspath" in args[i + 1].lower():
            return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."
        if low.startswith("-ccore.hookspath") or (
            low.startswith("--config-env=") and "hookspath" in low
        ):
            return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."
        if tok == "--config-env" and i + 1 < len(args) and "hookspath" in args[i + 1].lower():
            return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."

    git_args: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--config-env"):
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

    if gcmd == "config":
        read_only_flags = {"--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin", "--show-scope"}
        if not any(t in read_only_flags for t in rest):
            pos = [t for t in rest if not t.startswith("-")]
            if len(pos) >= 2 and pos[0].lower() == "core.hookspath":
                return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."

    if gcmd == "push":
        for tok in rest:
            if (
                tok in ("-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror", "--all")
                or tok.startswith("--force-with-lease=")
            ):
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


def _check_shell_command_impl(
    command: str,
    default_branch: str,
    depth: int,
    tickets_root: Path | None = None,
) -> str | None:
    if depth > 4:
        return "Refused deeply nested shell wrapper command."

    # Inspect heredoc bodies when fed into a shell or scripting interpreter (before OR after `<<EOF`, e.g. `cat <<EOF | bash`)
    for m in HEREDOC_RE.finditer(command):
        prefix_line = command[: m.start()].splitlines()[-1] if command[: m.start()] else ""
        header_line = f"{prefix_line} {m.group(3)}"
        body = m.group(4)
        if re.search(r"\b(?:sh|bash|zsh|dash|ksh|eval)\b", header_line):
            nested = _check_shell_command_impl(body, default_branch, depth + 1, tickets_root=tickets_root)
            if nested:
                return nested
        elif re.search(r"\b(?:python[0-9.]*|node|nodejs|perl[0-9.]*|ruby[0-9.]*|bun|deno|php[0-9.]*)\b", header_line) and (
            _is_protected_state_ref(body, full_command=command, tickets_root=tickets_root)
            or _is_protected_review_ref(body, full_command=command, tickets_root=tickets_root)
        ):
            return "Refused script heredoc touching protected ticket state or review file."

    # Inspect command substitutions (`$(...)` and backticks) outside single-quoted literals
    for sub_cmd in _extract_command_substitutions(command):
        nested = _check_shell_command_impl(sub_cmd, default_branch, depth + 1, tickets_root=tickets_root)
        if nested:
            return nested

    for seg in split_shell_segments(command):
        # Check output redirections targeting protected files first (handles bare `> state.json` too)
        redir_target = _redirected_protected_target(seg, full_command=command, tickets_root=tickets_root)
        if redir_target:
            return f"Refused shell modification of `{redir_target}`."

        env_assigns, env_unsets, extra_nested, exe, args = _unwrap_cmd(seg)

        # 0. Block attempts to disable or unset agent seals
        for assign in env_assigns:
            if assign.startswith("FIXCTL_AGENT_SEALS="):
                return "Refused overriding `FIXCTL_AGENT_SEALS` in shell command."
        if "FIXCTL_AGENT_SEALS" in env_unsets:
            return "Refused unsetting `FIXCTL_AGENT_SEALS` in shell command."
        if exe == "unset" and any(a == "FIXCTL_AGENT_SEALS" for a in args):
            return "Refused unsetting `FIXCTL_AGENT_SEALS` in agent session."
        if exe in ("export", "declare", "typeset") and any(
            a.startswith("FIXCTL_AGENT_SEALS=") for a in args
        ):
            return "Refused exporting `FIXCTL_AGENT_SEALS` in agent session."

        for extra_cmd in extra_nested:
            nested = _check_shell_command_impl(extra_cmd, default_branch, depth + 1, tickets_root=tickets_root)
            if nested:
                return nested

        # 1. Recursively inspect shell `-c "..."`, `eval`, `uv run`, `xargs`
        if exe in SHELL_EXES:
            c_payload = _extract_shell_c_payload(args)
            if c_payload:
                nested = _check_shell_command_impl(c_payload, default_branch, depth + 1, tickets_root=tickets_root)
                if nested:
                    return nested
        if exe == "eval" and args:
            nested = _check_shell_command_impl(" ".join(args), default_branch, depth + 1, tickets_root=tickets_root)
            if nested:
                return nested
        if exe == "uv" and args:
            uv_inner = _extract_uv_run_command(args)
            if uv_inner:
                nested = _check_shell_command_impl(
                    " ".join(shlex.quote(t) for t in uv_inner),
                    default_branch,
                    depth + 1,
                    tickets_root=tickets_root,
                )
                if nested:
                    return nested
        if exe == "xargs" and args:
            nested = _check_shell_command_impl(" ".join(args), default_branch, depth + 1, tickets_root=tickets_root)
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
        if exe.startswith("python"):
            sub = _extract_python_module_subcommand(args)
            if sub in FORBIDDEN_FIXCTL_SUBS:
                return f"Refused `python -m fixctl {sub}`: agents may never invoke `{sub}`."

        # 3. Direct shell tampering with protected ticket state.json or review-*.json
        if (
            exe in FILE_MUTATOR_EXES
            or SCRIPT_INTERPRETER_RE.match(exe)
            or (exe == "sed" and _is_sed_inplace(args))
        ):
            touches_state = any(
                _is_protected_state_ref(tok, full_command=command, tickets_root=tickets_root) for tok in args
            )
            touches_review = any(
                _is_protected_review_ref(tok, full_command=command, tickets_root=tickets_root) for tok in args
            )
            if touches_state or touches_review:
                target_kind = "state.json" if touches_state else "review-*.json"
                return f"Refused shell modification of `{target_kind}`."

        # 4. Dangerous Git operations
        if exe == "git" and args:
            git_err = _check_git_segment(args, default_branch=default_branch)
            if git_err:
                return git_err

        # 5. Prohibiting agent from merging PRs directly (CLI, REST API, or GraphQL)
        if exe == "gh" and args:
            gh_pos = _extract_gh_positionals(args)
            if len(gh_pos) >= 2 and gh_pos[0] == "pr" and gh_pos[1] == "merge":
                return "Refused `gh pr merge`: agents may never merge pull requests."
            if gh_pos and gh_pos[0] == "api":
                if any(re.search(r"/pulls/\d+/merge\b", tok) for tok in gh_pos[1:]):
                    return "Refused merging PR via `gh api`: agents may never merge pull requests."
                if "graphql" in gh_pos[1:] and any("mergePullRequest" in tok for tok in args):
                    return "Refused merging PR via `gh api graphql`: agents may never merge pull requests."

    return None


def check_shell_command(
    command: str,
    *,
    default_branch: str = "main",
    tickets_root: Path | None = None,
) -> str | None:
    """Return a refusal reason if `command` violates any production guardrail, else None."""
    return _check_shell_command_impl(command, default_branch, depth=0, tickets_root=tickets_root)


def _extract_agent_type(event: dict[str, Any], *, default: str = "") -> str:
    for key in ("agent_type", "subagent_type", "type_name", "agent_name", "role", "agent"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    return default


def _is_reviewer_agent(agent_type: str) -> bool:
    return bool(re.search(r"(?:^|[^a-z0-9])review(?:er)?(?:$|[^a-z0-9])", agent_type))


def _is_fixer_agent(agent_type: str) -> bool:
    if agent_type in ("fix", "builder"):
        return True
    return bool(re.search(r"(?:^|[^a-z0-9])(?:fixer|builder)(?:$|[^a-z0-9])", agent_type))


def _is_in_tickets_root(raw_path: str, tickets_root: Path | None) -> bool:
    if not raw_path:
        return False
    p = Path(raw_path).resolve()
    if tickets_root is not None:
        try:
            if p.is_relative_to(tickets_root.resolve()):
                return True
        except ValueError:
            pass
    return ".fixctl" in p.parts


def _safe_load_full_config(repo_root: Path | None) -> FixctlConfig | None:
    try:
        return load_config(repo_root)
    except Exception:
        return None


def _check_worktree_write_gate(target_path: Path, cfg: FixctlConfig | None) -> str | None:
    """Enforce state-gated worktree edit permissions so Builder/Diagnoser/Scanner cannot edit code early.

    - Before `repro` passes: block production-file edits in the ticket worktree (test/repro edits allowed).
    - After `repro` passes and before `FIX` prerequisites (`diagnose`, `scope`, and any required `P1-plan`)
      pass: block ALL edits inside the ticket worktree until `fixctl done <T> scope` unlocks `FIX`.
    """
    if cfg is None:
        return None
    wt_root = cfg.worktrees_root.resolve()
    try:
        rel_from_wt_root = target_path.relative_to(wt_root)
    except ValueError:
        return None
    if len(rel_from_wt_root.parts) < 2:
        return None
    ticket = rel_from_wt_root.parts[0]
    rel_file = strip_dot_slash("/".join(rel_from_wt_root.parts[1:]))
    store = TicketStore(ticket, cfg.tickets_root)
    if not store.exists():
        return None
    try:
        state = store.read()
    except Exception:
        return None
    if state.conclusion is not None:
        return f"Refused editing worktree file `{rel_file}`: ticket {ticket} is classified as a non-code conclusion."

    missing = missing_prerequisites(state, Step.FIX, cfg)
    if not missing:
        return None
    if Step.REPRO.value in missing:
        pkg = cfg.package_for_file(rel_file)
        if is_production_file(rel_file, pkg.test_globs):
            return (
                f"Refused editing production file `{rel_file}` before `repro` passes "
                f"(missing prerequisites: {', '.join(missing)})."
            )
        return None
    return (
        f"Refused editing worktree file `{rel_file}` before prerequisite gate(s) pass: "
        f"{', '.join(missing)}. Run `fixctl done {ticket} <step>` to unlock worktree edits."
    )


def _safe_load_config(repo_root: Path | None) -> tuple[str, Path | None]:
    cfg = _safe_load_full_config(repo_root)
    if cfg is None:
        return "main", None
    return cfg.default_branch, cfg.tickets_root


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
    m = re.search(r"\bwrite\s+([^;\n]*?\breview-[A-Za-z0-9._-]+\.json)\b", brief)
    return Path(m.group(1).strip()).name if m else None


def _is_antigravity_payload(payload: dict[str, Any]) -> bool:
    return "hookEventName" in payload or "toolCall" in payload


def _find_fixctl_repo_dir(start: Path | None) -> Path | None:
    if start is None or not start.exists():
        return None
    cur = start.resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / ".fixctl.toml").is_file() or (candidate / ".fixctl").is_dir():
            return candidate
        if (candidate / ".git").exists():
            return None
    return None


def _normalize_hook_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], Path | None]:
    """Translate Antigravity camelCase protojson payloads into canonical hook fields."""
    if not _is_antigravity_payload(payload):
        return payload, None
    out = dict(payload)
    out.setdefault("hook_event_name", str(payload.get("hookEventName") or ""))
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    if tool_call:
        out.setdefault("tool_name", str(tool_call.get("name") or ""))
        if isinstance(tool_call.get("args"), dict):
            out.setdefault("tool_input", tool_call["args"])
    if payload.get("conversationId"):
        out.setdefault("session_id", str(payload["conversationId"]))
    cwd_raw = payload.get("cwd")
    if not cwd_raw:
        ws = payload.get("workspacePaths")
        if isinstance(ws, list) and ws and isinstance(ws[0], str):
            cwd_raw = ws[0]
    cwd_path = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else None
    return out, cwd_path


def _record_main_session_from_cmd(cmd: str, session_id: str, tickets_root: Path | None) -> None:
    """Bind the orchestrator's session ID to `state.run` on `fixctl next|done|resume|revise` calls."""
    if not session_id or tickets_root is None or not tickets_root.is_dir():
        return
    m = re.search(r"\bfixctl\b[^\n;|&]*?\b(?:next|done|resume|revise|rebase)\s+([A-Za-z0-9._-]+)", cmd)
    if not m:
        return
    try:
        store = TicketStore(m.group(1), tickets_root)
        if not store.exists():
            return
        with store.transaction() as st:
            if st.run is None:
                st.run = {"id": session_id, "claimed_at": utc_now()}
    except Exception:
        return


def _session_authorized_for_review_file(
    review_path: Path, session_id: str, tickets_root: Path | None
) -> bool:
    """Runtime-agnostic reviewer authorization for runtimes that omit `agent_type` (e.g. Antigravity).

    Fail-closed: requires a non-empty `session_id` strictly distinct from `state.run.id` (main),
    plus either an active unexpired `reviewer` lease or an issued, unsealed `ReviewIssue` for `review_path.name`.
    """
    if not session_id:
        return False
    tdir = review_path.parent
    if not (tdir / "state.json").is_file():
        return False
    if tickets_root is not None:
        try:
            if not review_path.resolve().is_relative_to(tickets_root.resolve()):
                return False
        except ValueError:
            return False
    try:
        state = TicketStore(tdir.name, tdir.parent).read()
    except Exception:
        return False

    main_id = str((state.run or {}).get("id", "")).strip()
    if main_id and session_id == main_id:
        return False

    now = datetime.now(UTC)
    raw_leases = state.facts.get("role_leases")
    if isinstance(raw_leases, list):
        for lease in raw_leases:
            if not isinstance(lease, dict) or str(lease.get("role", "")).lower() != "reviewer":
                continue
            exp_raw = str(lease.get("expires_at", ""))
            try:
                exp = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if exp <= now:
                continue
            lease_file = str(lease.get("file", "")).strip()
            if lease_file and lease_file != review_path.name:
                continue
            lease_sid = str(lease.get("session_id", "")).strip()
            if lease_sid and lease_sid == session_id:
                return True
            if not lease_sid and main_id and session_id != main_id:
                return True

    # Auto-recognize an independent subagent session (`session_id != main_id`) writing its issued, unsealed review
    if main_id and session_id != main_id:
        sealed_files = state.seals.get("files") if isinstance(state.seals, dict) else {}
        if isinstance(sealed_files, dict) and review_path.name in sealed_files:
            return False
        issued = state.facts.get("issued_evidence", {})
        if issued.get("head") == state.head_sha and issued.get("file") == review_path.name:
            return True
        if any(r.file == review_path.name for r in state.reviews):
            return True
    return False


def handle_hook_event(event: dict[str, Any], repo_root: Path | None = None) -> tuple[int, str]:
    """Process a hook JSON payload from Claude Code / Codex / Antigravity.

    Returns `(exit_code, stderr_message)`. Exit 2 blocks a tool call or stop; exit 0 allows.
    """
    event, agy_cwd = _normalize_hook_payload(event)
    if repo_root is None and agy_cwd is not None:
        repo_root = _find_fixctl_repo_dir(agy_cwd) or agy_cwd

    hook_name = str(event.get("hook_event_name") or event.get("event") or "")
    tool_name = str(event.get("tool_name") or "")
    raw_tool_input = event.get("tool_input")
    tool_input: dict[str, Any] = raw_tool_input if isinstance(raw_tool_input, dict) else {}
    session_id = str(event.get("session_id") or event.get("conversationId") or event.get("run_id") or "")

    # 1. PreToolUse
    if hook_name == "PreToolUse" or (not hook_name and tool_name):
        default_branch, tickets_root = _safe_load_config(repo_root)
        if tool_name in ("Bash", "run_command", "shell", "exec"):
            cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
            refusal = check_shell_command(cmd, default_branch=default_branch, tickets_root=tickets_root)
            if refusal:
                return 2, refusal
            _record_main_session_from_cmd(cmd, session_id, tickets_root)
        if tool_name in WRITE_TOOLS:
            raw_path = str(
                tool_input.get("file_path") or tool_input.get("Path") or tool_input.get("TargetFile") or ""
            )
            if raw_path:
                p = Path(raw_path).resolve()
                in_tickets = _is_in_tickets_root(raw_path, tickets_root)
                if p.name == "state.json" and in_tickets:
                    return 2, "Refused editing `state.json`: only `fixctl` may modify ticket state."
                agent_type = _extract_agent_type(event, default="main")
                if (
                    re.match(r"^review-.*\.json$", p.name)
                    and in_tickets
                    and not _is_reviewer_agent(agent_type)
                    and not _session_authorized_for_review_file(p, session_id, tickets_root)
                ):
                    return (
                        2,
                        "Refused editing `review-*.json`: only an independent reviewer subagent may write review files.",
                    )
                wt_err = _check_worktree_write_gate(p, _safe_load_full_config(repo_root))
                if wt_err:
                    return 2, wt_err
        return 0, ""

    # 2. SubagentStop -> record Agent Seals (supports Claude Code, Codex, and Antigravity payloads)
    if hook_name == "SubagentStop":
        _, tickets_root = _safe_load_config(repo_root)
        if tickets_root is None:
            return 0, ""
        agent_type = _extract_agent_type(event, default="")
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

        store = _extract_brief_ticket(brief, tickets_root)
        if store is None:
            return 0, ""

        if _is_reviewer_agent(agent_type):
            rev_file = _extract_review_file(brief)
            if rev_file and store.path(rev_file).is_file():
                record_file_seal(store, rev_file, agent=agent_id)
            else:
                # Fallback: seal any issued review file present on disk that has no seal yet
                state = store.read()
                sealed_files = state.seals.get("files") or {}
                issued = state.facts.get("issued_evidence", {})
                name = issued.get("file")
                if (
                    name
                    and issued.get("head") == state.head_sha
                    and name not in sealed_files
                    and store.path(name).is_file()
                ):
                    record_file_seal(store, name, agent=agent_id)
                for rev in state.reviews:
                    if rev.file not in sealed_files and store.path(rev.file).is_file():
                        record_file_seal(store, rev.file, agent=agent_id)
        elif _is_fixer_agent(agent_type):
            state = store.read()
            if state.worktree and Path(state.worktree).is_dir():
                head = current_head(Path(state.worktree))
                if head and head != state.base_sha:
                    record_head_seal(store, head, agent=agent_id)
        return 0, ""

    # 3. Stop -> prevent orchestrator abandoning an active unstopped ticket
    if hook_name == "Stop":
        _, tickets_root = _safe_load_config(repo_root)
        run_id = str(event.get("session_id") or event.get("run_id") or "")
        if run_id and tickets_root is not None and tickets_root.is_dir():
            for tdir in sorted(tickets_root.iterdir()):
                if not (tdir / "state.json").is_file():
                    continue
                try:
                    st = TicketStore(tdir.name, tickets_root).read()
                except Exception:
                    continue
                if st.run and st.run.get("id") == run_id and st.stopped is None:
                    return (
                        2,
                        f"Ticket {st.ticket} is still active without a STOP record. "
                        f"Run `fixctl next {st.ticket}` to continue or `fixctl stop {st.ticket} --reason ...` first.",
                    )
        return 0, ""

    return 0, ""


def _touches_fixctl_payload(tool_name: str, tool_input: dict[str, Any]) -> bool:
    if tool_name in ("run_command", "Bash", "shell", "exec"):
        cmd = str(tool_input.get("CommandLine") or tool_input.get("command") or "")
        return "fixctl" in cmd or ".fixctl" in cmd
    raw_path = str(
        tool_input.get("Path") or tool_input.get("file_path") or tool_input.get("TargetFile") or ""
    )
    return ".fixctl" in raw_path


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

    is_agy = _is_antigravity_payload(payload)
    if is_agy:
        norm, agy_cwd = _normalize_hook_payload(payload)
        ev_name = str(norm.get("hook_event_name") or "")
        fixctl_repo = _find_fixctl_repo_dir(repo_root or agy_cwd)
        if ev_name == "PreToolUse":
            tname = str(norm.get("tool_name") or "")
            raw_targs = norm.get("tool_input")
            targs: dict[str, Any] = raw_targs if isinstance(raw_targs, dict) else {}
            if fixctl_repo is None and not _touches_fixctl_payload(tname, targs):
                print(json.dumps({"decision": "allow"}))
                return 0
            code, msg = handle_hook_event(payload, repo_root=fixctl_repo or repo_root or agy_cwd)
            if code == 2:
                print(
                    json.dumps(
                        {"decision": "deny", "reason": msg or "Blocked by fixctl guardrail."},
                        ensure_ascii=False,
                    )
                )
                return 0
            print(json.dumps({"decision": "allow"}))
            return 0
        if ev_name == "Stop":
            # Allow turn handoff when background subagents/tasks are still running (`fullyIdle: false`)
            # or after a Stop continuation already fired (`continuationActive: true`), per Antigravity hooks spec.
            if (
                fixctl_repo is None
                or payload.get("fullyIdle") is False
                or payload.get("continuationActive") is True
            ):
                print(json.dumps({"decision": ""}))
                return 0
            code, msg = handle_hook_event(payload, repo_root=fixctl_repo)
            if code == 2:
                print(
                    json.dumps(
                        {
                            "decision": "continue",
                            "reason": msg or "Active fixctl ticket requires STOP record.",
                        },
                        ensure_ascii=False,
                    )
                )
                return 0
            print(json.dumps({"decision": ""}))
            return 0
        print(json.dumps({"decision": "allow"}))
        return 0

    code, msg = handle_hook_event(payload, repo_root=repo_root)
    if msg:
        print(msg, file=sys.stderr)
    return code
