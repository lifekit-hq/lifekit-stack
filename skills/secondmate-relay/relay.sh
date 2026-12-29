#!/bin/sh
# relay.sh - Kit's client for the kit-relay forced command on the host.
#   relay.sh note <body-file> [ENVELOPE]
#                                        send the file's bytes, unchanged, to the
#                                        Infinitary Inbox
#   relay.sh hold <item-file> ENVELOPE --fingerprint F --thread T
#                                        send a held item that names a task for
#                                        another owner, as a note with source kit-held
#   relay.sh receipts [<cursor>]         notes sent from here, waiting or handled;
#                                        the Inbox sends no replies
#   relay.sh steps [<YYYY-MM>]           how many of the fleet's steps Infinitary
#                                        closed in that month (default last month)
#                                        and the month before; a read, sends nothing
#   relay.sh day [<YYYY-MM-DD>]          how many cards the owner answered that day
#                                        (default today) and how many of the fleet's
#                                        changes merged; a read, sends nothing
#   relay.sh app [status|restart]        whether the Infinitary app runs and its door
#                                        answers (status, the default), or the host's
#                                        keepalive run now (restart): it starts a stopped
#                                        app and restarts only one whose door is silent
# The request id is derived from the body and the UTC day, so a retry of the same text is a replay, never a second note.
#
# ENVELOPE is --origin O --owner W --class C --acceptance A [--thread T]
# [--fingerprint F] (class: dev | ops | finance | life | unclear). With any of
# them the note body starts with the envelope as a leading block, the request id
# comes from the thread (default: the body's digest) instead of the day, so a
# note with the same thread is a replay of the first, never a second note, and
# a third line follows the host's two: the receipt {"id","url","state"}, state
# submitted for a new note and working for a thread already open. The relay's
# fingerprint is the thread. Docs: docs/runbook.md, "Envelope and receipt".
#
# hold takes the whole envelope, all six fields, and sends the item the moment
# Kit holds it instead of leaving it in a daily note (lifekit-stack#684). Owner
# kit (a reminder to Kit itself) is refused - that stays in the daily note. It
# prints the same three lines as an enveloped note. Docs: docs/runbook.md,
# "Held items".
set -eu
CONF=/run/lifekit/kit-relay/ssh_config
USAGE="usage: relay.sh note <body-file> [--origin O --owner W --class C --acceptance A [--thread T]] | hold <item-file> --origin O --owner W --class C --acceptance A --thread T --fingerprint F | receipts [<cursor>] | steps [<YYYY-MM>] | day [<YYYY-MM-DD>] | app [status|restart]"
NO_HOME="relay.sh: notes go to the Infinitary Inbox and take no home word; leave it off"

# Sends $2 as note $1 and prints the host's two lines, then the receipt: the id
# the Inbox returned, in the A2A state names. A replay answers state working.
send_with_receipt() {
  st=0
  out=$(ssh -F "$CONF" relay note "$1" <"$2") || st=$?
  [ -z "$out" ] || printf '%s\n' "$out"
  nid=$(printf '%s\n' "$out" | sed -n 's/.*"id": *"\([A-Za-z0-9._:-]*\)".*/\1/p' | tail -n 1)
  if [ -n "$nid" ]; then
    case "$out" in
      *'"outcome":'*'"replay"'*) state=working ;;
      *) state=submitted ;;
    esac
    printf '{"id":"%s","url":"relay.sh receipts","state":"%s"}\n' "$nid" "$state"
  fi
  return "$st"
}

case "${1-}" in
  note | hold)
    verb=$1
    shift
    env_origin='' env_owner='' env_class='' env_acceptance='' env_thread='' env_fp=''
    enveloped='' pos=0 body=''
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --origin | --owner | --class | --acceptance | --thread | --fingerprint)
          [ "$#" -ge 2 ] || { echo "$USAGE" >&2; exit 64; }
          case "$2" in
            *'
'*) echo "relay.sh: envelope values are one line" >&2; exit 64 ;;
          esac
          v=$(printf '%s' "$2" | tr -s ' \t' ' ')
          enveloped=1
          case "$1" in
            --origin) env_origin=$v ;;
            --owner) env_owner=$v ;;
            --class) env_class=$v ;;
            --acceptance) env_acceptance=$v ;;
            --thread) env_thread=$v ;;
            --fingerprint) env_fp=$v ;;
          esac
          shift 2
          ;;
        --*) echo "$USAGE" >&2; exit 64 ;;
        *)
          pos=$((pos + 1))
          case "$pos" in
            1) body=$1 ;;
            *) echo "$NO_HOME" >&2; exit 64 ;;
          esac
          shift
          ;;
      esac
    done
    [ -s "$body" ] || { echo "relay.sh: body file missing or empty" >&2; exit 64; }
    if [ "$verb" = hold ]; then
      missing=
      [ -n "$env_origin" ] || missing="$missing origin"
      [ -n "$env_owner" ] || missing="$missing owner"
      [ -n "$env_class" ] || missing="$missing class"
      [ -n "$env_fp" ] || missing="$missing fingerprint"
      [ -n "$env_acceptance" ] || missing="$missing acceptance"
      [ -n "$env_thread" ] || missing="$missing thread"
      [ -z "$missing" ] || { echo "relay.sh: envelope missing:$missing" >&2; exit 64; }
      case "$env_class" in
        dev | ops | finance | life | unclear) ;;
        *) echo "relay.sh: envelope class must be dev, ops, finance, life or unclear" >&2; exit 64 ;;
      esac
      case "$(printf '%s' "$env_owner" | tr '[:upper:]' '[:lower:]')" in
        kit | me | self | myself)
          echo "relay.sh: a reminder to Kit itself is not filed; keep it in the daily note" >&2
          exit 65
          ;;
      esac
      sent=$(mktemp)
      trap 'rm -f "$sent"' EXIT
      {
        printf -- '---\norigin: %s\nowner: %s\nclass: %s\nfingerprint: %s\nacceptance: %s\nthread: %s\n---\n' \
          "$env_origin" "$env_owner" "$env_class" "$env_fp" "$env_acceptance" "$env_thread"
        cat "$body"
      } >"$sent"
      # Same text the same UTC day is a replay (no second count); a repeat on
      # a later day, or in other words, counts.
      rid="kit-held-$(sha256sum "$sent" | cut -c1-16)-$(date -u +%Y%m%d)"
      # No exec: the EXIT trap removes the temp file.
      st=0
      send_with_receipt "$rid" "$sent" || st=$?
      exit "$st"
    fi
    if [ -z "$enveloped" ]; then
      rid="kit-$(date -u +%Y%m%d)-$(sha256sum "$body" | cut -c1-16)"
      exec ssh -F "$CONF" relay note "$rid" <"$body"
    fi
    # A door refuses an item missing a field.
    missing=
    [ -n "$env_origin" ] || missing="$missing origin"
    [ -n "$env_owner" ] || missing="$missing owner"
    [ -n "$env_class" ] || missing="$missing class"
    [ -n "$env_acceptance" ] || missing="$missing acceptance"
    [ -z "$missing" ] || { echo "relay.sh: envelope missing:$missing" >&2; exit 64; }
    case "$env_class" in
      dev | ops | finance | life | unclear) ;;
      *) echo "relay.sh: envelope class must be dev, ops, finance, life or unclear" >&2; exit 64 ;;
    esac
    [ -n "$env_thread" ] || env_thread="kit-$(sha256sum "$body" | cut -c1-16)"
    # The relay's fingerprint is the thread id.
    env_fp=$env_thread
    case "$env_thread" in
      *[!A-Za-z0-9._:\ -]*) echo "relay.sh: thread: letters, digits, space and ._:- only" >&2; exit 64 ;;
    esac
    rid="kit-thread-$(printf '%s' "$env_thread" | sha256sum | cut -c1-16)"
    sent=$(mktemp)
    trap 'rm -f "$sent"' EXIT
    {
      printf -- '---\norigin: %s\nowner: %s\nclass: %s\nfingerprint: %s\nacceptance: %s\nthread: %s\n---\n' \
        "$env_origin" "$env_owner" "$env_class" "$env_fp" "$env_acceptance" "$env_thread"
      cat "$body"
    } >"$sent"
    st=0
    send_with_receipt "$rid" "$sent" || st=$?
    exit "$st"
    ;;
  receipts)
    [ "$#" -le 2 ] || { echo "$NO_HOME" >&2; exit 64; }
    cursor=${2-}
    case "$cursor" in
      *[!0-9]*) echo "$NO_HOME" >&2; exit 64 ;;
    esac
    exec ssh -F "$CONF" relay receipts ${cursor:+"$cursor"} </dev/null
    ;;
  steps)
    [ "$#" -le 2 ] || { echo "$USAGE" >&2; exit 64; }
    month=${2-}
    case "$month" in
      '' | [0-9][0-9][0-9][0-9]-[0-9][0-9]) ;;
      *) echo "relay.sh: steps takes a month as YYYY-MM, or none for last month" >&2; exit 64 ;;
    esac
    exec ssh -F "$CONF" relay steps ${month:+"$month"} </dev/null
    ;;
  day)
    [ "$#" -le 2 ] || { echo "$USAGE" >&2; exit 64; }
    day=${2-}
    case "$day" in
      '' | [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
      *) echo "relay.sh: day takes a date as YYYY-MM-DD, or none for today" >&2; exit 64 ;;
    esac
    exec ssh -F "$CONF" relay day ${day:+"$day"} </dev/null
    ;;
  app)
    [ "$#" -le 2 ] || { echo "$USAGE" >&2; exit 64; }
    case "${2-status}" in
      status | restart) ;;
      *) echo "relay.sh: app takes status or restart, or none for status" >&2; exit 64 ;;
    esac
    exec ssh -F "$CONF" relay app "${2-status}" </dev/null
    ;;
  *)
    echo "$USAGE" >&2
    exit 64
    ;;
esac
