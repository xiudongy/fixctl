"""Host tool guards. Keep the tested shell grammar separate from ticket decisions."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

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
SCRIPT_INTERPRETER_RE = re.compile(
    r"^(?:python[0-9.]*|perl[0-9.]*|ruby[0-9.]*|node|nodejs|bun|deno|php[0-9.]*)$"
)
STATE_PATH_RE = re.compile(
    r"([^\s'\"=:,;()]*[/\\](?:state|issue|evidence)\.json|(?<![A-Za-z0-9_.-])(?:state|issue|evidence)\.json)(?=$|['\"\s,;:\)])"
)
REVIEW_PATH_RE = re.compile(
    r"([^\s'\"=:,;()]*[/\\]review(?:-[A-Za-z0-9._-]+)?\.json|(?<![A-Za-z0-9_.-])review(?:-[A-Za-z0-9._-]+)?\.json)(?=$|['\"\s,;:\)])"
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
        if low.startswith("-ccore.hookspath") or (low.startswith("--config-env=") and "hookspath" in low):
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
        read_only_flags = {
            "--get",
            "--get-all",
            "--get-regexp",
            "--list",
            "-l",
            "--show-origin",
            "--show-scope",
        }
        if not any(t in read_only_flags for t in rest):
            pos = [t for t in rest if not t.startswith("-")]
            if len(pos) >= 2 and pos[0].lower() == "core.hookspath":
                return "Refused overriding `core.hooksPath`: bypassing git hooks is prohibited."

    if gcmd == "push":
        for tok in rest:
            if tok in (
                "-f",
                "--force",
                "--force-with-lease",
                "--force-if-includes",
                "--mirror",
                "--all",
            ) or tok.startswith("--force-with-lease="):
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
        elif re.search(
            r"\b(?:python[0-9.]*|node|nodejs|perl[0-9.]*|ruby[0-9.]*|bun|deno|php[0-9.]*)\b", header_line
        ) and (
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
        if exe in ("export", "declare", "typeset") and any(a.startswith("FIXCTL_AGENT_SEALS=") for a in args):
            return "Refused exporting `FIXCTL_AGENT_SEALS` in agent session."

        for extra_cmd in extra_nested:
            nested = _check_shell_command_impl(
                extra_cmd, default_branch, depth + 1, tickets_root=tickets_root
            )
            if nested:
                return nested

        # 1. Recursively inspect shell `-c "..."`, `eval`, `uv run`, `xargs`
        if exe in SHELL_EXES:
            c_payload = _extract_shell_c_payload(args)
            if c_payload:
                nested = _check_shell_command_impl(
                    c_payload, default_branch, depth + 1, tickets_root=tickets_root
                )
                if nested:
                    return nested
        if exe == "eval" and args:
            nested = _check_shell_command_impl(
                " ".join(args), default_branch, depth + 1, tickets_root=tickets_root
            )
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
            nested = _check_shell_command_impl(
                " ".join(args), default_branch, depth + 1, tickets_root=tickets_root
            )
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
