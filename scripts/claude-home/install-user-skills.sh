#!/usr/bin/env bash
# install-user-skills.sh [--check] — converge this account's user-scope Claude
# Code skills (~/.claude/skills/<name>) on the ones declared in user-skills.txt,
# each a verbatim copy of its upstream directory at the one pinned commit
# (issue 943).
#
#   (default)  fetch the pinned commit and replace every declared skill whose
#              installed copy is missing or differs; prints one line per skill
#              it wrote, nothing when all match.
#   --check    write nothing; print one line per declared skill that is missing
#              or differs from the pin, and exit 1 if there is any.
#
# Only the declared skill directories are touched: every other skill under
# ~/.claude/skills stays as it is, and a skill dropped from the declaration is
# left installed (remove it by hand). Run it as the account whose user scope
# it is - no sudo; deploy.sh does not run it (docs/runbook.md "User-scope
# skills (pinned upstream)" gives the host step and how to bump the pin).
#
# An install records the checkout's commit as component user-skills for the
# release gauge (scripts/lib/install-stamp.sh: the account must be in the
# lifekit group); --check records nothing.
#
# Env overrides (tests): LIFEKIT_CLAUDE_HOME (default $HOME/.claude),
# LIFEKIT_USER_SKILLS_MANIFEST (default user-skills.txt beside this script).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="${LIFEKIT_USER_SKILLS_MANIFEST:-${HERE}/user-skills.txt}"
DST="${LIFEKIT_CLAUDE_HOME:-${HOME}/.claude}/skills"

check=0
case "${1:-}" in
  "") ;;
  --check) check=1 ;;
  *)
    echo "usage: $(basename "$0") [--check]" >&2
    exit 2
    ;;
esac

die() {
  echo "user skills: $*" >&2
  exit 1
}

repo=""
commit=""
names=()
paths=()
while read -r key value extra; do
  [[ -z "${key}" || "${key}" == \#* ]] && continue
  [[ -n "${value}" && -z "${extra}" ]] || die "${MANIFEST}: malformed line: ${key} ${value} ${extra}"
  case "${key}" in
    repo) repo="${value}" ;;
    commit) commit="${value}" ;;
    *)
      [[ "${key}" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "${MANIFEST}: bad skill name: ${key}"
      names+=("${key}")
      paths+=("${value}")
      ;;
  esac
done <"${MANIFEST}"
[[ -n "${repo}" ]] || die "${MANIFEST}: no repo line"
[[ "${commit}" =~ ^[0-9a-f]{40}$ ]] || die "${MANIFEST}: commit must be a full 40-hex SHA"
((${#names[@]} > 0)) || die "${MANIFEST}: no skills declared"

src="$(mktemp -d)"
trap 'rm -rf "${src}"' EXIT
git init -q "${src}"
git -C "${src}" fetch -q --depth 1 "${repo}" "${commit}" \
  || die "cannot fetch ${commit} from ${repo}"
[[ "$(git -C "${src}" rev-parse FETCH_HEAD)" == "${commit}" ]] \
  || die "${repo} served a different commit than ${commit}"
git -C "${src}" -c advice.detachedHead=false checkout -q FETCH_HEAD

drift=0
for i in "${!names[@]}"; do
  name="${names[$i]}"
  from="${src}/${paths[$i]}"
  [[ -f "${from}/SKILL.md" ]] || die "${paths[$i]} has no SKILL.md at ${commit}"
  to="${DST}/${name}"
  if [[ -d "${to}" ]] && diff -rq "${from}" "${to}" >/dev/null 2>&1; then
    continue
  fi
  if ((check)); then
    drift=1
    if [[ -e "${to}" ]]; then
      echo "user skills: ${to} differs from ${commit:0:7}"
    else
      echo "user skills: ${to} is missing (pinned at ${commit:0:7})"
    fi
    continue
  fi
  mkdir -p "${DST}"
  tmp="${DST}/.${name}.new.$$"
  rm -rf "${tmp}"
  cp -R "${from}" "${tmp}"
  rm -rf "${to}"
  mv "${tmp}" "${to}"
  echo "user skills: wrote ${to} (${commit:0:7})"
done
((check)) && exit "${drift}"

# Record the installed commit (issue 689; the release gauge reads it).
bash "${HERE}/../lib/install-stamp.sh" user-skills
