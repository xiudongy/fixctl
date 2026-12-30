"""Recovery information shared by command failures and hook refusals."""

import subprocess


class Blocked(ValueError):
    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


def diagnostic(exc: Exception) -> dict[str, str]:
    code, action = "INVALID_INPUT", "Inspect the reported input and retry."
    if isinstance(exc, Blocked):
        code, action = exc.code, exc.action
    elif isinstance(exc, BlockingIOError):
        code, action = "TICKET_BUSY", "Use fixctl next N --wait 60 before retrying."
    elif isinstance(exc, subprocess.TimeoutExpired):
        return dict(
            code="TIMEOUT",
            message="Command exceeded its execution budget",
            next_action="Inspect fixctl next N --failed and check the environment.",
        )
    elif isinstance(exc, FileNotFoundError):
        code, action = "NOT_FOUND", "Check the path and installed tools with fixctl init --check."
    elif isinstance(exc, OSError):
        code, action = "IO_ERROR", "Check the reported path or resource and retry."
    return dict(code=code, message=str(exc), next_action=action)
