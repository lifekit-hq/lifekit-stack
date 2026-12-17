#!/bin/sh
# `gh` in the gateway image (issue 935): runs the real CLI with the read-only
# GitHub App token that the box's minter keeps in the mounted directory
# (docs/runbook.md "GitHub App tokens").
#
# The file is read on every call: the minter replaces it every 15 minutes and a
# token lives an hour. GH_TOKEN and GITHUB_TOKEN from the caller are dropped, so
# with no token file gh is signed out instead of running as someone else.
# The two LIFEKIT_ variables exist for scripts/tests/test_gateway_github_token.py.
token_file="${LIFEKIT_GH_TOKEN_FILE:-/run/lifekit/github-app/gateway.token}"
real_gh="${LIFEKIT_GH_BIN:-/usr/lib/lifekit-gh/gh}"

unset GH_TOKEN GITHUB_TOKEN
token=""
if [ -r "$token_file" ]; then
  read -r token <"$token_file"
fi
if [ -n "$token" ]; then
  GH_TOKEN="$token"
  export GH_TOKEN
fi
exec "$real_gh" "$@"
