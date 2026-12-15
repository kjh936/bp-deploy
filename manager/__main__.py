"""Entry point: pick a free port on 127.0.0.1, make a new token, open the browser."""

from __future__ import annotations

import logging
import os
import socket
import threading
import webbrowser
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

import uvicorn

from .app import create_app
from .security import new_token


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "bp-deploy-manager" / "logs"


def main() -> None:
    logs = log_dir()
    logs.mkdir(parents=True, exist_ok=True)
    handler = TimedRotatingFileHandler(logs / "manager.log", when="midnight", backupCount=30, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger("bp-deploy-manager").addHandler(handler)
    logging.getLogger("bp-deploy-manager").setLevel(logging.INFO)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    token = new_token()
    app = create_app(token, port, logs)
    # access_log off: the first request URL carries the token.
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    app.state.on_shutdown = lambda: setattr(server, "should_exit", True)
    url = f"http://127.0.0.1:{port}/?token={token}"
    logging.getLogger("bp-deploy-manager").info("started %s", datetime.now().isoformat(timespec="seconds"))
    print(f"배포 관리자가 시작되었습니다: http://127.0.0.1:{port}/ (브라우저가 열립니다)")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    server.run(sockets=[sock])


if __name__ == "__main__":
    main()
