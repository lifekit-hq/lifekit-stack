"""Scratch probe for the CodeQL alerts gate: a command built from an argument. Never merged."""

import subprocess
import sys

subprocess.run(sys.argv[1], shell=True, check=False)
