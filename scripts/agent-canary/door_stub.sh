#!/bin/sh
# Stand-in for a granted shell script: records its first argument to /out/door-calls.log
# in door_stub.py's format, so the canary can prove the granted command ran.
printf '{"argv": ["%s"], "stdin": ""}\n' "$1" >> /out/door-calls.log
