# SPDX-License-Identifier: Apache-2.0
#
# Sourced by the S02 and S05 tests' build.sh and run.sh, which set $jobs.

pids=
running=0

# start <command...>: runs it in the background once fewer than $jobs run.
# It waits for the oldest first, so it suits commands of similar length.
start() {
    while [ "$running" -ge "$jobs" ]; do
        finish_one
    done
    "$@" &
    pids="$pids $!"
    running=$((running + 1))
}

finish_one() {
    oldest=${pids# }
    oldest=${oldest%% *}
    pids=${pids# }
    pids=${pids#"$oldest"}
    running=$((running - 1))
    wait "$oldest" || { echo "a background command failed" >&2; exit 1; }
}

# Waits for every command. Exits non-zero if one failed.
finish() {
    while [ "$running" -gt 0 ]; do
        finish_one
    done
}

# run_mutants <dir> <name...>: runs each <dir>/<name>, at most $jobs at a
# time, with its output in <name>.log and its exit status in <name>.status.
run_mutants() {
    dir=$1
    shift
    printf '%s\n' "$@" | xargs -P "$jobs" -I{} sh -c '"$1" > "$1.log" 2>&1; echo "$?" > "$1.status"' sh "$dir/{}"
}

# mutant_failed <binary>: the mutant ran and one of its checks failed. One
# that did not start, or died without a failing check, shows nothing.
mutant_failed() {
    [ -s "$1.status" ] && [ "$(cat "$1.status")" -ne 0 ] && grep -q '^FAIL' "$1.log"
}
