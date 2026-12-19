#!/usr/bin/env bash
# N74: build and run the mDNS publication host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory>
#               <lwip-mdns-pending.patch> <work directory>
#
# Copies the pinned lwIP tree and applies the N74 pending-question timer
# patch. Builds test_mdns_publish.c with firmware/net/mdns_publish.c and the
# patched lwIP core with IGMP and the lwIP mDNS responder twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. The lwIP options are this directory's include/, which
# adds IGMP and mDNS to the N07 options (the lwipopts directory argument).
# Then plants each mutant below into a copy of mdns_publish.c and requires
# the named case to fail it, or a sanitizer or lwIP assertion to stop it.
# Last, compiles the file for the Cortex-M33 if arm-none-eabi-gcc is on PATH.
# Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
patchfile=$4
work=$5
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
rm -rf "$work/lwip"
cp -R --no-preserve=mode "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/lwip" < "$patchfile"
grep -q '^mdns_resp_cancel_pending_questions(struct netif \*netif)$' \
  "$work/lwip/src/apps/mdns/mdns.c"
lwip=$work/lwip

# Each mutant: the case that must catch it, then a sed expression.
mutants=(
  "a netif the port did not add is added and removed again|/sys_untimeout(mdns_multicast_timeout_25ttl_reset_ipv4, n);/d"
  "a netif the port did not add is added and removed again|s/mdns_resp_netif_active(n) \&\& remove_responder(n) == ERR_OK/0/"
  "a netif the port did not add is added and removed again|s/    if (mdns_resp_netif_active(n))\$/    if (0)/"
  "names, types and TXT are validated and bounded|s/        if (n == ZN_MDNS_NAME_MAX || c < 0x20 || c > 0x7e || c == '.')/        if (n == ZN_MDNS_NAME_MAX || c < 0x20 || c > 0x7e)/"
  "names, types and TXT are validated and bounded|s/    if (n < 2 || s\[1\] == '-' || s\[n - 1\] == '-')/    if (n < 2)/"
  "names, types and TXT are validated and bounded|s/            if (key_equal(txt + key_at\[i\], key_len\[i\], txt + pos, k))/            if (0)/"
  "names, types and TXT are validated and bounded|s/        if (n == 0 || n > ZN_MDNS_TXT_ITEM_MAX || pos + n > len ||/        if (n == 0 || pos + n > len ||/"
  "a 63-byte TXT item is published intact and 64 is rejected|s/n > ZN_MDNS_TXT_ITEM_MAX || //"
  "a pending question timer is removed on release|s/        mdns_resp_cancel_pending_questions(n);/        (void)n;/"
  "names, types and TXT are validated and bounded|s/    if (len > ZN_MDNS_TXT_BYTES)/    if (len > 255)/"
  "nothing is published until a caller asks|s/        if (!is_alnum(s\[n\]) \&\& s\[n\] != '-')/        if (!is_alnum(s[n]))/"
  "names, types and TXT are validated and bounded|s/    if (n == 0 || s\[0\] == '-' || s\[n - 1\] == '-')/    if (n == 0)/"
  "names, types and TXT are validated and bounded|s/            if (txt\[pos + k\] < 0x20 || txt\[pos + k\] > 0x7e)/            if (0)/"
  "bad arguments, stale identities and dead listeners are refused|s/    if (listener->state != ZN_TCP_LISTEN_OPEN)/    if (0)/"
  "bad arguments, stale identities and dead listeners are refused|s/ || listener->address != ip4_addr_get_u32(netif_ip4_addr(n)))/)/"
  "bad arguments, stale identities and dead listeners are refused|s/    if (id->interface_epoch != interface_epoch)\$/    if (0)/"
  "a host name is held by one owner and restored on release|s/    if (t->host.owned \&\& !identity_equal(\&t->host.owner, id))\$/    if (0)/"
  "a host name is held by one owner and restored on release|s/        mdns_resp_rename_netif(n, h->name);/        (void)n;/"
  "a host name is held by one owner and restored on release|s/        if (!(h->added \&\& !t->service.used))/        if (0)/"
  "a host name conflict renames the name and probes again|s/name\[n++\] = (char)('1' + renames);/name[n++] = (char)('0' + renames);/"
  "a host name conflict renames the name and probes again|s/        mdns_resp_rename_netif(netif, h->name);/        (void)netif;/"
  "a host name that keeps conflicting fails after the renames|s/        if (h->renames >= ZN_MDNS_RENAMES) {/        if (h->renames > ZN_MDNS_RENAMES) {/"
  "a service name conflict renames the instance and probes again|s/        mdns_resp_rename_service(netif, (u8_t)s->lwip_slot, s->name);/        (void)netif;/"
  "a service that keeps conflicting is removed and can be registered again|s/            mdns_resp_del_service(netif, (u8_t)s->lwip_slot);/            (void)netif;/"
  "a service that keeps conflicting is removed and can be registered again|s/        if (s->renames >= ZN_MDNS_RENAMES) {/        if (s->renames > ZN_MDNS_RENAMES) {/"
  "results for nothing this table tracks are counted and ignored|s/s->lwip_slot == slot - 1 \&\&/1 \&\&/"
  "a service for a live listener is announced and withdrawn|s/        mdns_resp_add_service_txtitem(srv, (const char \*)\&s->txt\[pos\], n);//"
  "a service for a live listener is announced and withdrawn|/^            s->state = ZN_MDNS_ACTIVE;\$/d"
  "a service for a live listener is announced and withdrawn|s/            mdns_resp_del_service(n, (u8_t)s->lwip_slot);/            (void)n;/"
  "a service for a live listener is announced and withdrawn|s/    s->port = listener->port;/    s->port = 80;/"
  "one service per table and lwIP's own limit are reported|s/    if (s->used)\$/    if (0)/"
  "one service per table and lwIP's own limit are reported|s/        return slot == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_INVALID;/        return ZN_STATUS_INVALID;/"
  "interface epoch, VM reset and release withdraw cleanly|s/    if (t->service.used \&\& t->service.interface_epoch != interface_epoch) {/    if (t->service.used) {/"
  "interface epoch, VM reset and release withdraw cleanly|s/    if (t->host.owned \&\& t->host.interface_epoch != interface_epoch) {/    if (0) {/"
  "interface epoch, VM reset and release withdraw cleanly|s/    if (t->service.used \&\& t->service.owner.vm_epoch != vm_epoch) {/    if (t->service.used) {/"
  "interface epoch, VM reset and release withdraw cleanly|s/    if (t->host.owned \&\& t->host.owner.vm_epoch != vm_epoch)/    if (t->host.owned)/"
  "random operations match a model and leave nothing behind|s/a->index == b->index \&\& //"
  "a netif that is gone at withdrawal is not called|s/        struct netif \*n = tracked_netif(t, s->netif_index);/        struct netif *n = \&netif_list[0];/"
  "allocation failures leave nothing registered|s/        memset(s, 0, sizeof(\*s));\$/        s->used = 1;/"
  "nothing is published until a caller asks|s/    registered = t;/    registered = t; mdns_resp_add_service(netif_get_by_index(1), \"demo\", \"_http\", DNSSD_PROTO_TCP, 80, NULL, NULL);/"
)

mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/apps/mdns" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 18

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$here/include" -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_calloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, mdns_publish.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_mdns_publish.c" "$src" "${srcs[@]}"
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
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

build sanitized "$net/mdns_publish.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/mdns_publish.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cp --no-preserve=mode "$net/mdns_publish.c" "$dir/"
  sed "$edit" "$net/mdns_publish.c" > "$dir/mdns_publish.c"
  if cmp -s "$net/mdns_publish.c" "$dir/mdns_publish.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  if ! build "mutant$m" "$dir/mdns_publish.c" -Wno-unused-variable -Wno-unused-function \
    -Wno-unused-but-set-variable -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all; then
    echo "FAIL mutant $m does not compile"; status=1; continue
  fi
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  elif grep -q "runtime error\|AddressSanitizer\|lwIP assertion" "$work/mutant$m.log" \
       && grep -q "^ok   " "$work/mutant$m.log"; then
    echo "ok   mutant $m stopped by a sanitizer or lwIP assertion in or after: $expect"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if command -v arm-none-eabi-gcc > /dev/null; then
  if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
       -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os -I "$here/include" -I "$opts" -I "$net" \
       -I "$lwip/src/include" -c "$net/mdns_publish.c" -o "$work/mdns_publish.arm.o"; then
    echo "note arm $(arm-none-eabi-size -B "$work/mdns_publish.arm.o" | awk 'NR==2 {print "mdns_publish text " $1 " data " $2 " bss " $3}')"
    echo "ok   arm compile"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "mdns publish host tests: ok"
fi
exit "$status"
