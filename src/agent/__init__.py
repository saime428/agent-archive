"""Minimal Python CLI agent core."""

import os

# CreateProcess searches the process's current directory before PATH, so a bare `git` started
# inside an untrusted repository could run its planted git.exe; children inherit this too.
if os.name == "nt":
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

__version__ = "2.2.0"
