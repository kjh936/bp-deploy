"""Error type and JSON error format (docs/contracts/manager-api.md section 1)."""

from __future__ import annotations

from typing import Any


class ManagerError(Exception):
    """An error shown to the user. message and hint are Korean, secrets never included."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        hint: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint
        self.extra = extra or {}

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": {"code": self.code, "message": self.message, "hint": self.hint}}
        out.update(self.extra)
        return out


def not_implemented(what: str) -> ManagerError:
    return ManagerError(
        501,
        "not_implemented",
        f"{what} 기능은 아직 구현되지 않았습니다.",
        "다음 단계 구현 후 사용할 수 있습니다.",
    )


def no_project() -> ManagerError:
    return ManagerError(409, "no_project", "열린 프로젝트가 없습니다.", "1단계에서 프로젝트를 만들거나 여세요.")
