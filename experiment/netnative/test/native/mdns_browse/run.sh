#!/usr/bin/env bash
# N75: build and run the mDNS browsing host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory>
#               <lwip-mdns-pending.patch> <lwip-mdns-search.patch> <work directory>
#
# Copies the pinned lwIP tree and applies the N74 pending-question timer patch
# and the N75 search patch (named instance ANY, host A, per-answer matching).
# Builds test_mdns_browse.c with firmware/net/mdns_browse.c and the patched
# lwIP core with IGMP and the real mDNS responder/search twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without them,
# and runs both. The lwIP options are this directory's include/, which adds
# IGMP, mDNS and the raised search request table to the N07 options. Then
# plants each mutant below into a copy of mdns_browse.c or the patched lwIP
# source and requires the named case to fail it, or a sanitizer or lwIP
# assertion to stop it. A mutant entry can name an optional case filter so
# a malformed-packet mutant is observed by its own named case. Last, compiles
# the file for the Cortex-M33 if arm-none-eabi-gcc is on PATH.
# Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
patchfile=$4
searchpatch=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
rm -rf "$work/lwip"
cp -R --no-preserve=mode "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/lwip" < "$patchfile"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/lwip" < "$searchpatch"
grep -q '^mdns_search_host(const char \*name' "$work/lwip/src/apps/mdns/mdns.c"
lwip=$work/lwip

# Each mutant: the case that must catch it, then a sed expression.
mutants=(
  "types, arguments and stale identities are refused|s/    if (n < 2 || s\[1\] == '-' || s\[n - 1\] == '-')/    if (n < 2)/"
  "types, arguments and stale identities are refused|s/        if (n == ZN_MDNS_BROWSE_TYPE_MAX)/        if (n == 10)/"
  "types, arguments and stale identities are refused|s/    if (id->interface_epoch != interface_epoch)/    if (0)/"
  "types, arguments and stale identities are refused|s/    if (n == NULL || ip4_addr_isany_val(\*netif_ip4_addr(n)))/    if (n == NULL)/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/    if (n < 0 || !domain_is_service(labels, n, b) ||/    if (n < 0 ||/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/    uint16_t port = (uint16_t)(((uint8_t)varpart\[4\] << 8) | (uint8_t)varpart\[5\]);/    uint16_t port = 80;/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/        memcpy(&address, varpart, 4);/        address = 0;/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/        memcpy(e->txt, varpart, (size_t)varlen);/        (void)varpart;/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/mdns_search_service(NULL, b->type, DNSSD_PROTO_TCP, n, browse_result, b, &rid)/mdns_search_service(NULL, b->type, DNSSD_PROTO_UDP, n, browse_result, b, \&rid)/"
  "repeated answers update in place and only changed data bumps the sequence|s/    int changed = !e->has_txt || e->txt_len != (uint8_t)varlen ||/    int changed = 1 ||/"
  "repeated answers update in place and only changed data bumps the sequence|s/    int changed = !e->has_a || e->address != address;/    int changed = 1;/"
  "repeated answers update in place and only changed data bumps the sequence|s/    int changed = host_changed || e->port != port;/    int changed = 1;/"
  "repeated answers update in place and only changed data bumps the sequence|s/    int idx = find_entry(b, labels\[0\]);/    int idx = -1;/"
  "repeated answers update in place and only changed data bumps the sequence|s/        if (str_ieq(b->entries\[i\].instance, instance))/        if (0)/"
  "a 63-byte TXT item is accepted and 64 is rejected|s/n > ZN_MDNS_BROWSE_TXT_ITEM_MAX || //"
  "a 63-byte TXT item is accepted and 64 is rejected|s/    if (len > ZN_MDNS_BROWSE_TXT_BYTES)/    if (len > 255)/"
  "TTL expiry and goodbye remove entries|s/    if (expired(now, e->ptr_deadline)) {/    if (0) {/"
  "TTL expiry and goodbye remove entries|s/        if (answer->ttl == 0) {/        if (0) {/"
  "TTL expiry and goodbye remove entries|s/        if (e->has_txt && expired(now, e->txt_deadline))/        if (0)/"
  "TTL expiry and goodbye remove entries|s/        if (e->has_a && expired(now, e->a_deadline))/        if (0)/"
  "a full instance table refuses new instances without overwriting|s/    if (count >= ZN_MDNS_BROWSE_ENTRIES) {/    if (0) {/"
  "a full instance table refuses new instances without overwriting|s/        b->overflow++;/        /"
  "a full instance table refuses new instances without overwriting|s/    zn_mdns_browse_entry_t \*e = &b->entries\[count\];/    zn_mdns_browse_entry_t *e = \&b->entries[0];/"
  "malformed and oversized records are ignored|s/    if (port == 0) {/    if (0) {/"
  "malformed and oversized records are ignored|s/        if (varpart == NULL || varlen != 4) {/        if (varpart == NULL) {/"
  "malformed and oversized records are ignored|s/    if (hn < 0 || !domain_is_host(hlabels, hn) || host_len(hlabels\[0\]) == 0) {/    if (hn < 0) {/"
  "cancel stops searches and leaves no timer@@mdns@@s/    clear_slot_requests(b);/    (void)b;/@@cancel stops searches and leaves no timer"
  "cancel stops searches and leaves no timer@@mdns@@s/    sync_timer(t);/    (void)t;/@@cancel stops searches and leaves no timer"
  "cancel stops searches and leaves no timer@@mdns@@s/    t->timer_armed = 0;/    (void)t;/@@cancel stops searches and leaves no timer"
  "cancel stops searches and leaves no timer@@mdns@@s/    clear_slot(b);/    (void)b;/@@cancel stops searches and leaves no timer"
  "interface epoch and address changes invalidate every result|s/        if (!slot_address_valid(b)) {/        if (0) {/"
  "interface epoch and address changes invalidate every result|s/        if (b->used && b->interface_epoch != interface_epoch) {/        if (b->used) {/"
  "interface epoch and address changes invalidate every result|s/           ip4_addr_get_u32(netif_ip4_addr(n)) == b->address;/           1;/"
  "owner cancel, VM reset and re-registration clean up|s/        if (b->used && b->owner.vm_epoch != vm_epoch) {/        if (0) {/"
  "owner cancel, VM reset and re-registration clean up|/^uint32_t zn_mdns_browse_reset/,/^}/ s/    return n;/    return 0;/"
  "owner cancel, VM reset and re-registration clean up|s/    b->used = 1;/    b->used = 0;/"
  "concurrent browses keep separate results and respect the limit|s/    if (slot == ZN_MDNS_BROWSE_MAX)/    if (slot > ZN_MDNS_BROWSE_MAX)/"
  "concurrent browses keep separate results and respect the limit|s/        if (t->browses\[i\].used && identity_equal(&t->browses\[i\].owner, id))/        if (0)/"
  "a browse collects PTR, SRV, TXT and A from one packet|s/    if (index >= entry_count(b))/    if (index > entry_count(b))/"
  "nothing is browsed until a caller asks|s/    t->signal = signal;/    t->signal = signal; mdns_search_service(NULL, \"_http\", DNSSD_PROTO_TCP, netif_get_by_index(1), browse_result, \&t->browses[0], \&t->reserved[0]);/"
  "DNS-SD names match without regard to case|s/        if (str_ieq(b->entries\[i\].instance, instance))/        if (strcmp(b->entries[i].instance, instance) == 0)/"
  "a compression loop in a PTR rdata name is ignored@@lwip:src/apps/mdns/mdns.c@@s/        if (len == MDNS_READNAME_ERROR) {/        if (0) {/@@a compression loop in a PTR rdata name is ignored"
  "a compression pointer outside the packet is ignored@@lwip:src/apps/mdns/mdns_domain.c@@s/jumpaddr >= SIZEOF_DNS_HDR && jumpaddr < p->tot_len/jumpaddr >= SIZEOF_DNS_HDR/@@a compression pointer outside the packet is ignored"
  "a DNS-SD label longer than 63 bytes is ignored@@lwip:src/apps/mdns/mdns_domain.c@@s/  if (len > MDNS_LABEL_MAXLEN) {/  if (len > 64) {/; s/    if (c <= MDNS_LABEL_MAXLEN) {/    if (c <= 64) {/@@a DNS-SD label longer than 63 bytes is ignored"
  "a DNS-SD name longer than 255 bytes is ignored@@lwip:src/include/lwip/apps/mdns.h@@s/#define MDNS_DOMAIN_MAXLEN 256/#define MDNS_DOMAIN_MAXLEN 512/@@a DNS-SD name longer than 255 bytes is ignored"
  "a truncated mDNS header is ignored@@lwip:src/apps/mdns/mdns.c@@s/  struct dns_hdr hdr;/  struct dns_hdr hdr = {0};/; s/pbuf_copy_partial(p, \&hdr, SIZEOF_DNS_HDR, offset) < SIZEOF_DNS_HDR/pbuf_copy_partial(p, \&hdr, SIZEOF_DNS_HDR, offset) < 4/@@a truncated mDNS header is ignored"
  "header counts larger than the packet are ignored@@lwip:src/apps/mdns/mdns.c@@s/  while (total_answers_left) {/  while (total_answers_left \&\& pkt->parse_offset < pkt->pbuf->tot_len) {/@@header counts larger than the packet are ignored"
  "PTR and SRV records whose rd_length runs past the packet end are rejected@@lwip:src/apps/mdns/mdns.c@@s/    if ((u32_t)pkt->parse_offset + answer->rd_length > pkt->pbuf->tot_len) {/    if (0) {/@@PTR and SRV records whose rd_length runs past the packet end are rejected"
  "A and TXT records whose rd_length runs past the packet end are rejected@@lwip:src/apps/mdns/mdns.c@@s/    if ((u32_t)pkt->parse_offset + answer->rd_length > pkt->pbuf->tot_len) {/    if (0) {/@@A and TXT records whose rd_length runs past the packet end are rejected"
  "an SRV record shorter than 6 bytes with a bad name is ignored@@lwip:src/apps/mdns/mdns.c@@s/        if (ans.rd_length < off) {/        if (0) {/@@an SRV record shorter than 6 bytes with a bad name is ignored"
)

mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/apps/mdns" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 18

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$here/include" -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_calloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, mdns_browse.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_mdns_browse.c" "$src" "${srcs[@]}"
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

build sanitized "$net/mdns_browse.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/mdns_browse.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  if [[ "$entry" == *"@@"* ]]; then
    IFS=$'\t' read -r expect target edit filter <<< "${entry//@@/$'\t'}"
  else
    expect=${entry%%|*}
    edit=${entry#*|}
    target=mdns
    filter=""
  fi
  if [ "$target" = mdns ]; then
    dir="$work/mutant$m-src"
    mkdir -p "$dir"
    cp --no-preserve=mode "$net/mdns_browse.c" "$dir/"
    sed "$edit" "$net/mdns_browse.c" > "$dir/mdns_browse.c"
    if cmp -s "$net/mdns_browse.c" "$dir/mdns_browse.c"; then
      echo "FAIL mutant $m did not apply"; status=1; continue
    fi
    if ! build "mutant$m" "$dir/mdns_browse.c" -Wno-unused-variable -Wno-unused-function \
      -Wno-unused-but-set-variable -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all; then
      echo "FAIL mutant $m does not compile"; status=1; continue
    fi
  else
    lwip_target=${target#lwip:}
    backup="$work/mutant$m-target.orig"
    cp "$lwip/$lwip_target" "$backup"
    sed "$edit" "$backup" > "$lwip/$lwip_target"
    if cmp -s "$backup" "$lwip/$lwip_target"; then
      cp "$backup" "$lwip/$lwip_target"
      echo "FAIL mutant $m did not apply"; status=1; continue
    fi
    if ! build "mutant$m" "$net/mdns_browse.c" -Wno-unused-variable -Wno-unused-function \
      -Wno-unused-but-set-variable -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all; then
      cp "$backup" "$lwip/$lwip_target"
      echo "FAIL mutant $m does not compile"; status=1; continue
    fi
    cp "$backup" "$lwip/$lwip_target"
  fi
  rc=0
  if [ -n "$filter" ]; then
    ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" "$filter" \
      > "$work/mutant$m.log" 2>&1 || rc=$?
  else
    ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
      > "$work/mutant$m.log" 2>&1 || rc=$?
  fi
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  elif grep -q "runtime error\|AddressSanitizer\|lwIP assertion" "$work/mutant$m.log" \
       && { grep -q "^ok   " "$work/mutant$m.log" || [ -n "$filter" ]; }; then
    echo "ok   mutant $m stopped by a sanitizer or lwIP assertion in or after: $expect"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if command -v arm-none-eabi-gcc > /dev/null; then
  if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
       -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os -I "$here/include" -I "$opts" -I "$net" \
       -I "$lwip/src/include" -c "$net/mdns_browse.c" -o "$work/mdns_browse.arm.o"; then
    echo "note arm $(arm-none-eabi-size -B "$work/mdns_browse.arm.o" | awk 'NR==2 {print "mdns_browse text " $1 " data " $2 " bss " $3}')"
    echo "ok   arm compile"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "mdns browse host tests: ok"
fi
exit "$status"
