#!/usr/bin/env bash
# N29: build and run the time query host harness.
#
# usage: run.sh <firmware/net> <firmware/src/net/sntp.rs> <pinned lwIP> <lwip-dns-flush.patch> <work directory>
#
# Builds sntp_rules.rs with an unchanged copy of sntp.rs as a static library
# (rustc on PATH). Copies the pinned lwIP tree and applies the N23 flush
# patch. Builds harness.c with firmware/net/time_query.c, resolver.c and
# udp.c unchanged, the rules library and the patched lwIP core twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. Checks that time_query.o calls nothing but the
# resolver, the UDP table and two string functions, so no clock or RTC
# write can hide in it. Then plants each mutant below into a copy of
# time_query.c and requires the named case to fail it. With ARM_CC set,
# also compiles time_query.c for the Cortex-M33 with the soft-float ABI.
# Writes only below the work directory.
set -euo pipefail

net=$1
sntp=$2
lwip=$3
patchfile=$4
work=$5
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work/rules"
cp "$here/sntp_rules.rs" "$sntp" "$work/rules/"
chmod u+w "$work/rules/"*
rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
  -o "$work/rules/libsntp_rules.a" "$work/rules/sntp_rules.rs"
echo "ok   rules library from sntp.rs"

rm -rf "$work/lwip"
cp -r "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$patchfile"
mapfile -t srcs < <(find "$work/lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$work/lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$here/include" -I "$net" -I "$work/lwip/src/include")

build() { # name, time_query.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/harness.c" "$src" \
    "$net/resolver.c" "$net/udp.c" "${srcs[@]}" \
    "$work/rules/libsntp_rules.a" -lpthread -ldl -lm
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-600}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then grep -v '^note ' "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $name /" || true
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

build sanitized "$net/time_query.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/time_query.c" -O2
run plain

# What time_query.c may call. Anything else, a clock setter or an RTC
# write included, fails here.
"$cc" "${common[@]}" -O2 -c -o "$work/time_query.o" "$net/time_query.c"
allowed='^(memcpy|memset|__stack_chk_fail|zn_resolver_(start|take|cancel)|zn_udp_(open|connect|send|recv|close))$'
calls=$(nm -u "$work/time_query.o" | awk '{print $NF}' | sort -u)
extra=$(grep -Ev "$allowed" <<< "$calls" || true)
if [ -z "$extra" ]; then
  echo "ok   time_query.o calls only the resolver, the UDP table and string functions"
else
  echo "FAIL time_query.o calls: $extra"; status=1
fi

# Each mutant: the first case that must catch it, the text it replaces and
# the replacement. sed -z lets a pattern span lines.
mutants=(
  "good query|if (start != 0 \\&\\& start == t->id) {|if (t->id != 0) {"
  "good query|        zn_status_t rc = zn_udp_close(t->udp, \\&t->identity);|        zn_status_t rc = ZN_STATUS_OK;"
  "foreign datagrams are ignored|#define READ_MAX (ZN_TIME_MESSAGE + 1u)|#define READ_MAX ZN_TIME_MESSAGE"
  "failures release everything|t->rules.lookup_refused(t->rules.ctx, t->id, detail_of(rc));|t->rules.lookup_failed(t->rules.ctx, t->id, detail_of(rc), now(t));"
  "deadline covers the lookup|        if (zn_resolver_cancel(t->resolver, \\&t->identity, t->operation) != ZN_STATUS_OK) {|        if (0) {"
  "good query|            t->counted = true;\\n||"
  "leave, join and shutdown end it at once|    t->left = true;\\n    t->rules.link_ended(t->rules.ctx, link);\\n    settle(t);|    t->left = true;\\n    t->rules.link_ended(t->rules.ctx, link);"
  "interface epoch ends the old work|} else if (rc == ZN_STATUS_CANCELLED) {|} else if (0) {"
  "link not up sends nothing|int down = (!up \\|\\| t->left) ? (int)link : -1;|int down = !up ? (int)link : -1;"
  "arguments|            c = (char)(c - 'A' + 'a');|            c = c;"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  sed -z "s|$from|$to|" "$net/time_query.c" > "$work/mutant$m/time_query.c"
  if cmp -s "$net/time_query.c" "$work/mutant$m/time_query.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" "$work/mutant$m/time_query.c" -O1 -Wno-unused-variable \
    -Wno-unused-but-set-variable -Wno-unused-value -Wno-unused-function -Wno-self-assign
  rc=0
  timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m/run" > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$work/mutant$m.log" || true)
    if [[ "$caught" == "FAIL $expect:"* ]]; then
      echo "ok   mutant $m caught by: $expect"
    else
      cat "$work/mutant$m.log"
      echo "FAIL mutant $m failed elsewhere: $caught"; status=1
    fi
  fi
done

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
       -mfloat-abi=soft -I "$here/include" -I "$net" -I "$work/lwip/src/include" \
       -c -o "$work/time_query-arm.o" "$net/time_query.c"; then
    echo "ok   build arm (cortex-m33, soft-float, $(arm-none-eabi-size -B "$work/time_query-arm.o" | awk 'NR==2 {print "text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL build arm"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "time query harness: ok"
fi
exit "$status"
