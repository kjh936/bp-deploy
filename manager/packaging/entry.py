"""PyInstaller entry script (absolute imports only)."""

import os
import sys

# In the one-file exe, bpdeploy finds catalog/ next to its package inside the unpack directory.
if getattr(sys, "_MEIPASS", None):
    os.environ.setdefault("BP_DEPLOY_ROOT", sys._MEIPASS)  # type: ignore[attr-defined]

from manager.__main__ import main  # noqa: E402

main()
