"""bpdeploy.errors: exit codes and BpError (docs/contracts/exit-codes.md).

Messages and hints are Korean and must never contain secret values (use key names only).
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_VALIDATION = 2
EXIT_NO_INPUT = 3
EXIT_STEP_FAILED = 4
EXIT_LOCKED = 5
EXIT_PEER = 6
EXIT_OPERATOR = 7
EXIT_NEED_FORCE = 8

VALID_ERROR_CODES = (
    EXIT_VALIDATION,
    EXIT_NO_INPUT,
    EXIT_STEP_FAILED,
    EXIT_LOCKED,
    EXIT_PEER,
    EXIT_OPERATOR,
    EXIT_NEED_FORCE,
)


class BpError(Exception):
    """A user-facing failure with an exit code (2..8), a message (what + why) and a hint (next action)."""

    code: int
    message: str
    hint: str
    step: str | None

    def __init__(self, code: int, message: str, hint: str, *, step: str | None = None) -> None:
        if code not in VALID_ERROR_CODES:
            raise ValueError(f"invalid exit code: {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.step = step

    def format(self) -> str:
        """Three-line console form from exit-codes.md section 3."""
        head = f"[{self.step}] 실패 (종료 코드 {self.code})" if self.step else f"실패 (종료 코드 {self.code})"
        return f"{head}\n무엇이: {self.message}\n다음 할 일: {self.hint}"

    def __str__(self) -> str:
        return self.message
