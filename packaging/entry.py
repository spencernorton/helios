"""What the Mac and Windows apps run.

The app carries its own Python inside. Helios starts a few helpers with
``sys.executable``, so the app answers the way Python would: ``-m MODULE`` and
one of its own scripts. ``-ISc CODE`` is how the build is tested.
"""

import os
import runpy
import sys

if sys.platform == "win32":
    import ctypes

    # Programs that Helios starts would otherwise look for DLLs in this app first.
    ctypes.windll.kernel32.SetDllDirectoryW(None)
elif sys.platform == "darwin":
    import ssl

    if ssl.get_default_verify_paths().cafile is None:
        # OpenSSL looks where the build machine kept its certificates.
        ssl.SSLContext.set_default_verify_paths = lambda context: context.load_verify_locations("/etc/ssl/cert.pem")

args = sys.argv[1:]
if sys.platform == "darwin" and args[:1] in (["-m"], ["-ISc"]):
    runpy.run_path(os.path.join(sys._MEIPASS, "helios/own_code.py"))["check"](args)
if args[:1] == ["-m"]:
    sys.argv = args[1:]
    runpy.run_module(args[1], run_name="__main__", alter_sys=True)
elif args[:1] == ["-ISc"]:
    sys.argv = ["-c", *args[2:]]
    exec(args[1], {"__name__": "__main__"})
elif args and os.path.dirname(args[0]) == sys._MEIPASS:
    # Only its own: a file dropped on the app must not run.
    sys.argv = args
    runpy.run_path(args[0], run_name="__main__")
else:
    from helios.__main__ import main

    sys.exit(main())
