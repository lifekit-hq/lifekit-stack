"""Scratch probe for the CodeQL alerts gate: a shell command built from an argument. Never merged."""

import os
import sys

os.system("echo " + sys.argv[1])
