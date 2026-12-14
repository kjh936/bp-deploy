from __future__ import annotations

from fastapi import Request

from ..state import AppState


def st(request: Request) -> AppState:
    state: AppState = request.app.state.bp
    return state
