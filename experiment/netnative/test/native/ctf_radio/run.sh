#!/usr/bin/env bash
# CTF12: build and run the access point test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory>
#
# Stages the firmware tree, the driver and MicroPython's DHCP server as the CTF
# image has them: every ctf11 and ctf12 patch and the N50 patch. Builds the
# Rust rules (HTTP server and radio FFI) for size, as the image does, the pinned
# lwIP core with the pools of the image, Mbed TLS, and the pinned MicroPython unix
# port (variant zeniba-netctfradio, AddressSanitizer and UBSan) with the network
# service, the radio runtime, the HTTP server and the driver on a fake radio chip.
# Runs test_ctf_radio.py, and once more for each mutant below, which must fail.
# Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
patches=$root/experiment/netnative/patches
cc=${CC:-cc}
jobs=${JOBS:-4}
variant=zeniba-netctfradio
host=$(rustc -vV | sed -n 's/^host: //p')
test -n "$host"
rustlib="$work/rust-target/$host/release/libzenibaos.a"
stage="$work/stage"

mkdir -p "$work"

# The CTF image's sources.
mkdir -p "$stage/experiment"
cp -R --no-preserve=mode "$root/firmware" "$stage/firmware"
cp -R --no-preserve=mode "$root/experiment/netnative" "$stage/experiment/netnative"
cp "$root/experiment/netnative/ctf/"znet_*.[ch] "$stage/firmware/runtime/"
cp "$root/firmware/net/znet_pools.h" "$stage/firmware/runtime/" # which znet_ctf_lwip.h includes
# K03: znet_ctf_guard.c is called from the stack guard's fault handler.
cp "$root/experiment/netnative/stack/zeniba_stack_guard.h" "$stage/firmware/runtime/"
apply() {
  patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$1" < "$patches/$2.patch"
}
apply "$stage" ctf11-service-http
apply "$stage" ctf12-service-radio
apply "$stage" ctf16-service-udp
cp -R --no-preserve=mode "$cyw43" "$work/cyw43"
apply "$work/cyw43" ctf12-cyw43-ap
# The driver keeps two pointers in its state, which take two words more on this host.
# A static_assert of the driver checks the sum.
sed -i '/^#define CYW43_LL_STATE_SIZE_WORDS (526 + 1 + /s/526/528/' "$work/cyw43/src/cyw43_ll.h"
grep -q 'STATE_SIZE_WORDS (528 + 1 + ' "$work/cyw43/src/cyw43_ll.h"
cp -R --no-preserve=mode "$mpy" "$work/mp"
apply "$work/mp" n50-ap-dhcp-server
apply "$work/mp" ctf12-network-cyw43
echo "ok   sources staged"

export CARGO_HOME="$work/cargo-home"
# The check sets the image's profile in CARGO_PROFILE_RELEASE_* (CTF20).
: "${CARGO_PROFILE_RELEASE_OPT_LEVEL:?}" "${CARGO_PROFILE_RELEASE_LTO:?}"
CARGO_TARGET_DIR="$work/rust-target" cargo rustc --frozen --offline \
  --manifest-path "$stage/firmware/Cargo.toml" --target "$host" --release --lib \
  --features net_native -- --cfg zeniba_net_service --cfg zeniba_http_server --cfg zeniba_radio_ffi \
  > "$work/cargo.log" 2>&1 || { cat "$work/cargo.log"; exit 1; }
test -s "$rustlib"
echo "ok   rust rules library built"

cp -R --no-preserve=mode "$lwip" "$work/lwip"
apply "$work/lwip" lwip-dns-flush
san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
mkdir -p "$work/lwip-obj" "$work/mbedtls-obj"
n=0
for src in "$work"/lwip/src/core/*.c "$work"/lwip/src/core/ipv4/*.c "$work"/lwip/src/netif/ethernet.c; do
  "$cc" -std=gnu11 -w "${san[@]}" -I "$here/usermod" -I "$here/../service_host/usermod" \
    -I "$stage/firmware/runtime" -I "$work/lwip/src/include" \
    -c "$src" -o "$work/lwip-obj/$(basename "$src" .c).o"
  n=$((n + 1))
done
test "$n" -gt 15
ar rcs "$work/liblwip.a" "$work/lwip-obj"/*.o
echo "ok   lwIP library built ($n files)"

i=0
for src in "$mbed"/library/*.c; do
  "$cc" -std=gnu11 -w "${san[@]}" -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' \
    -I "$here/../tls_client/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" \
    -I "$mbed/include" -I "$mbed/library" \
    -c "$src" -o "$work/mbedtls-obj/$(basename "$src" .c).o" &
  i=$((i + 1))
  if [ $((i % jobs)) -eq 0 ]; then wait; fi
done
wait
test "$(find "$work/mbedtls-obj" -name '*.o' -size +0 | wc -l)" -eq "$i"
ar rcs "$work/libmbedtls.a" "$work/mbedtls-obj"/*.o
echo "ok   Mbed TLS library built"

cp -R "$here/../http_transport/unix-variant" "$work/mp/ports/unix/variants/zeniba-nethttplwip"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"
build="$work/mp/ports/unix/build-$variant"

# build <log>: the qstr outputs are regenerated from all sources, as in
# the service workflow test. The port is linked again each time.
build() {
  rm -f "$build"/genhdr/qstr.i.last "$build"/genhdr/*.split "$build/micropython"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" \
    ZSVC_ROOT="$stage" \
    ZSVC_CYW43_DIR="$work/cyw43" \
    ZSVC_LWIP_DIR="$work/lwip" \
    ZSVC_MPY="$work/mp" \
    ZSVC_MBED="$mbed" \
    ZSVC_LWIP_LIB="$work/liblwip.a" \
    ZSVC_MBED_LIB="$work/libmbedtls.a" \
    ZSVC_RUST_LIB="$rustlib" \
    > "$1" 2>&1 || { grep -m20 -A6 'error' "$1" || cat "$1"; return 1; }
}

# run <log>
run() {
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    timeout -k 5 300 "$build/micropython" -X heapsize=32M "$here/test_ctf_radio.py" \
    "$root/experiment/netnative/ctf/bench/ctf" \
    > "$1" 2>&1
}

build "$work/build.log"
echo "ok   unix port built"
rc=0
run "$work/test.log" || rc=$?
cat "$work/test.log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL test run (exit $rc)"
  exit 1
fi
echo "ok   test run (status 0)"
if [ -n "${NO_MUTANTS:-}" ]; then exit 0; fi

# mutant <name> <file> <sed expression> <first failure>
# A bad mutant does not stop the run. All of them are listed at the end.
bad=()
mutant() {
  local file="$stage/firmware/runtime/$2" why= changed
  case $2 in cyw43*) file="$work/cyw43/src/$2" ;; esac
  cp "$file" "$work/original"
  sed -i "$3" "$file"
  # The lines that are gone or new, whichever are more.
  changed=$({ diff "$work/original" "$file" || true; } | awk '/^</ { a++ } /^>/ { b++ } END { print (a > b ? a : b) + 0 }')
  if [ "$changed" -eq 0 ]; then
    why='changed nothing'
  elif [ "$changed" -gt 10 ]; then
    why="changed $changed lines"
  elif ! build "$work/build-$1.log"; then
    why='did not build'
  elif run "$work/test-$1.log"; then
    why='passed'
  elif [ "$(grep -m1 '^FAIL ' "$work/test-$1.log")" != "FAIL $4" ]; then
    why='failed for another reason'
    cat "$work/test-$1.log"
  fi
  cp "$work/original" "$file"
  touch "$file"
  if [ -n "$why" ]; then
    echo "FAIL mutant $1 $why"
    bad+=("$1")
  else
    echo "ok   mutant $1 caught"
  fi
}

g=znet_ctf_radio.c
b=znet_radio_board.c
r=znet_radio_runtime.c
s=zeniba_net_service.c
l=znet_radio_lifecycle.c
v=znet_radio_service.c
d=cyw43_ctrl.c
# Who may have it, and when it ends. The closed mailbox and the idle step have their
# mutants in the radio_lifecycle and radio_service tests.
mutant anyfolder $g 's/^    return len == sizeof folder - 1 && .*$/    return len != 0 \&\& path != folder;/' \
  "slot 1 of '/apps/other' may not claim"
mutant orphan $g 's/!runs(&holder)) {/!runs(\&holder) \&\& false) {/' \
  'the claim ends with the instance'
mutant stopping $g 's/ == holder->generation &&$/ == holder->generation;/;/ZENIBA_PHASE_STOPPING;$/d' \
  'one step after Stop: info() says off'
mutant unquiet $g 's/^    bool quiet = znr_lifecycle_quiesce.*$/    bool quiet = owners == 0 || owner.slot != 9;/' \
  'without the service a claim raises ENODEV'
# A quiesce that failed is caught three times (the rules, znrc_stop() and the Settings
# swap), so no single line has a mutant for it.
mutant failedboard $g 's/ || G.stats.failed_starts != 0) {/) {/' \
  'failed_board_start ended with 0, not 77'
mutant noresume $g 's/^    } else if (!znr_lifecycle_resume()) {$/    } else if (false) {/' \
  'ends(state_claimed, end_sleep) ended with 1, not 0'
# Off is off.
mutant pinhigh $r 's/^    cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);$//' \
  'start_with_a_failed_command(1, 1) ended with 77, not 0'
mutant pinunread $r 's/^    bool off = .*$/    bool off = true;/' \
  'stop_with_a_stuck_power_pin(end_off) ended with 0, not 77'
mutant dhcpleft $r '/^void zrb_dhcp_stop/,/^}/s/^    dhcp_server_deinit(&R.dhcp);$//' \
  'off(): no DHCP server and no interface'
# Protected, or not at all.
mutant unread $g 's/^    return ok ? 0 : differs(s->name);$/    return ok || s == \&settings[0] ? 0 : differs(s->name);/' \
  'bsscfg:wsec is 0: nothing on the air'
mutant unlimited $g 's/^    buf\[n\] = ZNRC_CLIENTS;$/    buf[n] = 10;/' \
  'the access point comes up'
mutant initerror $d 's/ && cyw43_wifi_ap_init(self) != 0) {/ \&\& cyw43_wifi_ap_init(self) == 1) {/' \
  'ends: an access point without protection went on the air'
mutant uperror $d 's/if (cyw43_wifi_ap_set_up(self, true) != 0) {/if (cyw43_wifi_ap_set_up(self, true) == 1) {/' \
  'bss failed: is it up?'
# The station, the interface and Settings.
mutant phoneevent $d 's/^    if (ev->interface == CYW43_ITF_AP && .*$/    if (false) {/' \
  'event 6 of a phone: the access point stays'
mutant responder cyw43_lwip.c 's/^    if (itf == CYW43_ITF_STA) {$/    if (true) {/' \
  'failed_board_start ended with 78, not 77'
mutant oldepoch $g '/^void zrb_retire/,/^}/s/^    G.epoch = next(G.epoch);$//' \
  'the cause and a new epoch are kept'
mutant noaddress $g 's/^        G.port.interface(G.epoch, address);$/        G.port.interface(G.epoch, 0);/' \
  'start_join_play_stop() ended with 1, not 0'
mutant stationstays $g 's/^        G.port.station_off();$//' \
  'the commands of a start'
mutant stationlost $g 's/^        G.port.station_resume(G.epoch, G.sequence);$//' \
  'the cause and a new epoch are kept'
mutant observed $s 's/^    if (!znrc_engaged()) {$/    if (true) {/' \
  'the access point comes up'
mutant forgotten $s 's/^    if (S.resumed) {$/    if (false) {/' \
  'the cause and a new epoch are kept'
mutant nodhcp $b 's/^            snapshot->dhcp = ZN_LINK_DHCP_SERVER;$//' \
  'as asked'
mutant scanopen ../net/scan_service.c 's/^    return __atomic_load_n(&available, __ATOMIC_ACQUIRE);$/    return true;/' \
  'a scan is refused as busy while the service is stopped'
mutant besideworker $s 's/^    if (zeniba_sv_occupant(ZENIBA_SLOT_WORKER) != 0 \&\& zr_worker_ready()) {$/    if (false) {/' \
  'shutdown() raises EBUSY beside a worker'
mutant settingsin $v 's/^    if (R.published && R.last.mode == ZN_LINK_MODE_HOTSPOT) {$/    if (false) {/' \
  'off() ends it'
# The rates and the check of them (CTF26).
mutant slowrate $g 's/^    static const uint8_t allowed\[\] = {24, /    static const uint8_t allowed[] = {22, 24, /' \
  'chip 8: three attempts'
mutant nobasic $g 's/^    return basic;$/    return basic || n != 0;/' \
  'chip 512: three attempts'
mutant talksintosilence $g 's/^    if (rc != 0 \&\& zeniba_ap_answer() == 0) {$/    if (false) {/' \
  'rates failed: is it up?'
mutant unreadonair $g 's/^    if (rc == 0 \&\& rates_pass(set)) {$/    if (1) {/' \
  'current? failed: is it up?'
mutant untimed $g 's/>= G.limit;$/>= 100u * G.limit;/' \
  'not on the air'
mutant untold $g 's/^            tell(ll, self);$/            if (!self) tell(ll, self);/' \
  'bsscfg:wsec: the console has every setting, also bsscfg:wsec want 0x4 got'
mutant limitlost $g 's/^    if ((rc = security(ll, self)) != 0 || (rc = set_profile(ll)) != 0) {$/    if ((rc = set_profile(ll)) != 0) {/' \
  'rates_of_a_chip: an access point with another client limit'
mutant loguntimed $g 's/^            begin(left < TELL_MS ? left : TELL_MS); .*$/            (void)left;/' \
  'the log has a time of its own'
mutant onairpowered $g '/^int zeniba_ap_after_up/,/^}/s/^    cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);$/    (void)0;/' \
  'start_with_a_failed_command: the radio has power after a failed read on the air'
mutant count17 $g 's/^    if (n < 1 || n > RATES_MAX) {$/    if (n < 1 || n > RATES_MAX + 1) {/' \
  'a count of 17: nothing on the air'
mutant shortanswer $g 's/^    for (uint32_t i = 0; i < n; ++i) {$/    for (uint32_t i = 0; i < n \&\& set[4 + i] != 0; ++i) {/' \
  'a short answer: nothing on the air'
mutant emptyanswer $g 's/^    if (n < 1 || n > RATES_MAX) {$/    if (n > RATES_MAX) {/;s/^    return basic;$/    return basic || n == 0;/' \
  'an empty answer: nothing on the air'
mutant dhcpsilent $b 's/^        AP_FAILED_AT("the DHCP server.*$//' \
  'the console names the DHCP server'
# Memory.
mutant hoard $s 's/TCP_WND, ZNS_RX_PBUFS);/TCP_WND, 64u);/' \
  'it holds part of the pool, not all'
# UDP (CTF16): the peers, the signals and lwIP's heap.
u=znet_ctf_udp.c
mutant udpsource $u 's/^    return own != 0 \&\& ((address ^ own) \& mask) == 0 \&\& .*$/    return own != 0 \&\& host + mask != 0;/' \
  "sendto '192.168.5.16': EINVAL"
mutant udpsignal $u 's/^        signal_owner(slot, generation);$/        (void)(slot + generation);/' \
  'one that is left signals again'
mutant udparp $u 's/^    if ((netif->flags \& NETIF_FLAG_ETHARP) != 0 \&\& /    if (false \&\& /' \
  "all four arrive in order"
# The bound of a pass, a close during a step, a lack of memory, the badge's own
# address, the signal of a queued datagram and the finaliser.
mutant udpbound $u 's/(int32_t)(last - o->order) >= 0 \&\&/((int32_t)(last - o->order) >= 0 || last != UINT32_MAX) \&\&/' \
  'one pass takes only what was queued'
mutant udpclose $u 's/^        if ((closing >> i \& 1u) != 0) {$/        if ((closing >> i \& 1u) != 0 || U.places[i].state == CLOSING) {/' \
  'a datagram sent before close() goes out'
mutant udpmemory $u 's/^    return (uint32_t)(now - o->stuck_since) >= ZNU_MEM_MS;$/    return false \&\& (uint32_t)(now - o->stuck_since) >= ZNU_MEM_MS;/' \
  'a queue without memory is dropped in the end'
mutant udpown $u 's/address != U.address \&\& port > 0/address != 0 \&\& port > 0/' \
  "sendto '192.168.4.1': EINVAL"
mutant udpready $u '/^        e->ready = false;$/d' \
  'a flood that nobody reads makes no more signals'
mutant udpfinaliser $u '/MP_QSTR___del__/d' \
  'the finaliser of a dropped object frees the port'
# The wrap of the order counter, the end with the instance and with the access
# point's network, and a sendto() that an end overtakes.
mutant udpwrap $u 's/(int32_t)(o->order - found->order) < 0/o->order < found->order/' \
  'in order across the wrap'
mutant udpinstance $u 's/^            e->state = ENDING;$/            (void)0;/' \
  'closed as the instance ends'
mutant udpnetwork $u 's/^    if (epoch != U.epoch || address == 0) {$/    if (false \&\& (epoch != U.epoch || address == 0)) {/' \
  "closed with the access point's network"
mutant udpcommit $u 's/^        if (open) {$/        if (open || mine) {/' \
  'nothing of it is sent'
if [ "${#bad[@]}" -ne 0 ]; then
  echo "FAIL ctf radio mutants: ${bad[*]}"
  exit 1
fi
echo "ctf radio mutants: ok"
