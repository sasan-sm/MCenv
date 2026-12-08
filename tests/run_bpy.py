# SPDX-License-Identifier: GPL-3.0-or-later
"""Run one regression with PyPI bpy, avoiding its process-finalizer deadlock.

Usage: python tests/run_bpy.py tests/blender_210.py
This is a test-process-only exit; the installed addon never calls os._exit.
A traceback or failed assertion produces exit code 1, never a false pass.
"""

import os
import runpy
import sys
import traceback

try:
    runpy.run_path(sys.argv[1], run_name="__main__")
except BaseException:
    traceback.print_exc()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1)
else:
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
