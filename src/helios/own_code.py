"""Whether the Mac app may run what it was asked to run. packaging/entry.py runs this file.

The user can let Helios use other apps, and macOS gives that to whatever code runs as
Helios. An agent could open the app with code of its own to borrow it. So when macOS
counts this process as Helios itself, only Helios's own modules run. If a shell or an
agent started it, it has their permissions and there is nothing to borrow.

Known gap: a program that may change files in the Helios app can change this one too.
"""

import ctypes
import os
import sys

def check(args: list[str]) -> None:
    """``args`` are ``-m MODULE ...`` or ``-ISc CODE ...``."""
    if args[0] == "-m" and "".join(args[1:2]).split(".")[0] == "helios":
        return
    if ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid(os.getpid()) == os.getpid():
        sys.exit("Helios does not run other code with its own permissions.")
