#!/usr/bin/env bash
# CTF11: build and run the HTTP transport test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory>
#
# Stages the firmware tree as the CTF image has it: the transport of
# experiment/netnative/ctf beside the runtime and ctf11-service-http.patch on
# the network service. Builds the Rust rules for size, as the image does (with
# the HTTP server FFI), the pinned lwIP core and Mbed TLS, and the pinned
# MicroPython unix port (variant
# zeniba-nethttplwip, AddressSanitizer and UBSan) with that service, the HTTP
# server binding and the `_nsvctest` board fake. Runs test_http_transport.py
# against real TCP clients on the same lwIP stack, then its heap part with
# lwIP's heap at the badge's 8,000 bytes, then once for each mutant below, which
# must fail. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
jobs=${JOBS:-4}
variant=zeniba-nethttplwip
host=$(rustc -vV | sed -n 's/^host: //p')
test -n "$host"
rustlib="$work/rust-target/$host/release/libzenibaos.a"
stage="$work/stage"

mkdir -p "$work"

# The CTF image's sources.
mkdir -p "$stage/experiment"
cp -R --no-preserve=mode "$root/firmware" "$stage/firmware"
cp -R --no-preserve=mode "$root/experiment/netnative" "$stage/experiment/netnative"
cp -R --no-preserve=mode "$root/experiment/launcher" "$stage/experiment/launcher"
cp "$root/experiment/netnative/ctf/"znet_http_lwip.[ch] "$stage/firmware/runtime/"
# Without the scan fix, as the image is until 40C3 is over (ctfRuntime).
patch -R -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$stage/firmware" \
  < "$root/experiment/netnative/patches/scan-before-service.patch"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$stage" \
  < "$root/experiment/netnative/patches/ctf11-service-http.patch"
echo "ok   sources staged"

export CARGO_HOME="$work/cargo-home"
# The check sets the image's profile in CARGO_PROFILE_RELEASE_* (CTF20).
: "${CARGO_PROFILE_RELEASE_OPT_LEVEL:?}" "${CARGO_PROFILE_RELEASE_LTO:?}"
CARGO_TARGET_DIR="$work/rust-target" cargo rustc --frozen --offline \
  --manifest-path "$stage/firmware/Cargo.toml" --target "$host" --release --lib \
  --features vm,net_native -- --cfg zeniba_net_service --cfg zeniba_http_server \
  > "$work/cargo.log" 2>&1 || { cat "$work/cargo.log"; exit 1; }
test -s "$rustlib"
echo "ok   rust rules library built"

cp -R --no-preserve=mode "$lwip" "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$root/experiment/netnative/patches/lwip-dns-flush.patch"
san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
mkdir -p "$work/mbedtls-obj"
# lwip_lib <name> [flag...]
lwip_lib() {
  local name=$1 n=0 src
  shift
  mkdir -p "$work/$name-obj"
  for src in "$work"/lwip/src/core/*.c "$work"/lwip/src/core/ipv4/*.c; do
    "$cc" -std=gnu11 -w "${san[@]}" "$@" -I "$here/usermod" -I "$here/../service_host/usermod" \
      -I "$work/lwip/src/include" \
      -c "$src" -o "$work/$name-obj/$(basename "$src" .c).o"
    n=$((n + 1))
  done
  test "$n" -gt 15
  ar rcs "$work/lib$name.a" "$work/$name-obj"/*.o
  echo "ok   lwIP library $name built ($n files)"
}
lwip_lib lwip
lwip_lib lwip8000 -DZNHT_MEM_SIZE=8000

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

cp -R --no-preserve=mode "$mpy" "$work/mp"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"
build="$work/mp/ports/unix/build-$variant"

# build <log> [lwIP library]: the qstr outputs are regenerated from all sources,
# as in the service workflow test. The port is linked again each time, since
# make does not know the libraries.
build() {
  rm -f "$build"/genhdr/qstr.i.last "$build"/genhdr/*.split "$build/micropython"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" \
    ZSVC_ROOT="$stage" \
    ZSVC_CYW43_DIR="$cyw43" \
    ZSVC_LWIP_DIR="$work/lwip" \
    ZSVC_MPY="$work/mp" \
    ZSVC_MBED="$mbed" \
    ZSVC_LWIP_LIB="$work/lib${2:-lwip}.a" \
    ZSVC_MBED_LIB="$work/libmbedtls.a" \
    ZSVC_RUST_LIB="$rustlib" \
    > "$1" 2>&1 || { cat "$1"; exit 1; }
}

# run <log> [heap]
run() {
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    timeout -k 5 300 "$build/micropython" -X heapsize=32M "$here/test_http_transport.py" ${2:+"$2"} \
    > "$1" 2>&1
}

# clean <lwIP library> [heap]
clean() {
  local rc=0
  build "$work/build-$1.log" "$1"
  echo "ok   unix port built with $1"
  run "$work/test-$1.log" ${2:+"$2"} || rc=$?
  cat "$work/test-$1.log"
  if [ "$rc" -ne 0 ]; then
    echo "FAIL test run (exit $rc)"
    exit 1
  fi
  echo "ok   test run (status 0)"
}
clean lwip8000 heap
clean lwip
if [ -n "${NO_MUTANTS:-}" ]; then exit 0; fi

# mutant <name> <file> <sed expression> <first failing check> [heap]
mutant() {
  local file="$stage/firmware/runtime/$2"
  local lib=lwip${5:+8000}
  cp "$file" "$work/original"
  sed -i "$3" "$file"
  if cmp -s "$file" "$work/original"; then
    echo "FAIL mutant $1 changed nothing"
    exit 1
  fi
  build "$work/build-$1.log" "$lib"
  if run "$work/test-$1.log" ${5:+"$5"}; then
    echo "FAIL mutant $1 passed"
    exit 1
  fi
  if [ "$(grep -m1 '^FAIL ' "$work/test-$1.log")" != "FAIL $4" ]; then
    echo "FAIL mutant $1 failed for another reason"
    cat "$work/test-$1.log"
    exit 1
  fi
  cp "$work/original" "$file"
  touch "$file"
  echo "ok   mutant $1 caught"
}

t=znet_http_lwip.c
h=znet_http_lwip.h
s=zeniba_net_service.c
mutant unbound $t 's|^    znht_bind(&transport, NULL);$|    znht_bind(T.running ? NULL : \&transport, NULL);|' \
  'no address yet: http_listen raises EIO'
mutant unstepped $s 's|^    znhl_step(now);$||' \
  'the server closes after its reply'
mutant leakedconn $t '/^static void turn/,/^}/s|^            c->phase = FREE;$||' \
  'another client is answered meanwhile'
mutant sendblock $t '/^static int32_t t_send/,/^}/s|ZNHT_T_WOULD_BLOCK|ZNHT_T_IO|' \
  'all 30,000 bytes arrive once the client reads'
mutant endoffile $t '/^static int32_t t_recv/,/^}/s|return (int32_t)n;|return n > 0 ? (int32_t)n : ZNHT_T_WOULD_BLOCK;|' \
  'half a request and a FIN get a 400 at once'
# The deadlines of a connection.
mutant sendforever $t '/^static void turn/,/^}/s|if (stalled(c))|if (false)|' \
  'a send to a stalled client fails'
mutant drainforever $t '/^static void turn/,/^}/s/late || stalled(c)/late/' \
  'a finished reply gives its connection up'
mutant endforever $t '/^static void turn/,/^}/s/late || since(c->mark_ms, ZNHL_STALL_MS)/late/' \
  'a client that never closes'
mutant nolimit $t 's|bool late = .*;$|bool late = false;|' \
  'no close takes longer than 20 s'
mutant anybyte $h 's|^#define ZNHL_PROGRESS .*$|#define ZNHL_PROGRESS 1u|' \
  'a live client that takes a byte a second'
mutant greedy $h 's|^#define ZNHL_SEND_MAX .*$|#define ZNHL_SEND_MAX 6400u|;s|^#define ZNHL_QUEUE_MAX .*$|#define ZNHL_QUEUE_MAX 32u|' \
  'another client is answered beside a stalled one' heap
mutant refusedforever $t 's/(c->tx.in_flight > 0 || c->refused)/c->tx.in_flight > 0/' \
  'a tiny MSS ends at the deadline, the client gone'
mutant refusedanew $t 's|if (first && !(nothing && c->refused))|if (first)|' \
  'a tiny MSS ends at the deadline, the client gone'
mutant refusedstill $t 's/c->refused = nothing;/c->refused |= nothing;/' \
  'and the client gets the rest'
mutant refusedbefore $t 's/^    c->refused = false;$//' \
  'a tiny MSS: no byte of five replies is taken'
mutant impatient $h 's|^#define ZNHL_STALL_MS .*$|#define ZNHL_STALL_MS 10000u|' \
  'they have some time'
mutant slowapp $t 's/^    if (c->tx.acked - c->mark_acked >= c->goal) {$/    if (c->tx.in_flight == 0 || c->tx.acked - c->mark_acked >= ZNHL_PROGRESS) {/' \
  '4 bytes every 100 ms reach a healthy client for 25 s'
mutant endunmarked $t '/^static void turn/,/^}/s|^                mark(c);$||' \
  'and the client has time to close its side'
mutant halfopen $t 's/^        for (uint32_t i = 0; p->state == SYN_RCVD/        for (uint32_t i = 9; p->state == SYN_RCVD/' \
  'each ends at the deadline'
mutant halfopenother $t 's/ && T.listeners\[i\].port == p->local_port//' \
  "another service's handshake is spared"
mutant clockwrap $t 's|return (uint32_t)(mp_hal_ticks_ms() - start) >= ms;|return (uint32_t)mp_hal_ticks_ms() >= (uint32_t)(start + ms);|' \
  'a client that reads nothing gets one window'
mutant wrongpcb $t 's|return p->callback_arg == c .*;$|return p;|' \
  'a deadline of an ended connection spares the next clients'
# What a connection takes from the others.
mutant anymss $t 's|< ZNHL_SEGMENT_MIN)|< 1u)|' \
  'MSS 1, window 0: the client is refused'
mutant anywindow $t 's|LWIP_MIN(pcb->mss, pcb->snd_wnd_max / 2)|pcb->mss|' \
  'MSS 0, window 2: the client is refused'
mutant windownow $t 's|pcb->snd_wnd_max / 2|pcb->snd_wnd / 2|' \
  'a client with a small window for a moment is served'
mutant latemss $t 's/pcb->mss != c->mss/false/' \
  'MSS 17 with the request: its bytes are not cut into more pbufs'
mutant raisedmss $t 's/pcb->mss != c->mss/pcb->mss < c->mss/' \
  'MSS 800 after 600: no segment is longer than the client first said'
mutant onlyfloor $t 's/pcb->mss != c->mss/pcb->mss < ZNHL_SEGMENT_MIN/' \
  'MSS 600 with the request: the accepted MSS is back and nobody is reset'
# The same call in t_send() has no mutant: only a segment that comes between
# turn() and the send needs it, and the test's wire delivers none there.
mutant mssstep $t '/^static void turn/,/^}/s|^        keep_mss(.*$||' \
  'lost bytes are repeated beside a forged MSS'
mutant tinycwnd $t 's/pcb->cwnd < c->mss/false/' \
  'lost bytes are repeated beside a forged MSS'
mutant anyqueue $h 's|^#define ZNHL_QUEUE_MAX .*$|#define ZNHL_QUEUE_MAX 32u|' \
  'small writes take at most eight pbufs'
mutant overroom $t 's|uint32_t room = .*;$|uint32_t room = len;|' \
  'at most 1,600 bytes are on their way to a client'
mutant hoard $t 's|if (c->tx.accepted > 0) {|if (c->tx.accepted == 0) {|' \
  'a closed connection keeps no received data'
mutant nagle $t 's|^            tcp_nagle_disable(pcb);$||' \
  'the end of a reply does not wait for a delayed ACK'
mutant linkleft $t '/^void znhl_interface/,/^}/s|^            cut(&T.conns\[i\]);$||' \
  'all three end with the link'
# The same loop in znhl_stop() has no mutant: the service leaves the network
# right after, and lwIP ends every connection of an address that goes away.
# The mailbox.
mutant wrongcore $t 's|ZNHL_CORE() == 0|ZNHL_CORE() >= 0|' \
  'core 0 opens the listener for core 1'
mutant unwithdrawn $t 's|^            move(POSTED, IDLE)) {$|            true) {|' \
  'the withdrawn request is never run'
mutant lateanswer $t 's|^            if (!move(DONE, IDLE)) {$|            if (!move(DONE, IDLE) \&\& false) {|' \
  'an answer withdrawn at the last moment raises EIO'
mutant leakedlistener $t '/^static void serve_mailbox/,/^}/s|^            t_listen_close(NULL, listener);$|            (void)listener;|' \
  'and its listener is closed'
mutant stopposted $t '/^void znhl_stop/,/^}/s|^    (void)move(POSTED, IDLE);$||' \
  'at once and without a listener'
mutant stopdone $t '/^void znhl_stop/,/^}/s|^    (void)move(DONE, IDLE);$||' \
  'a service stopped after the answer raises EIO'
# Owners, links and restarts.
mutant ownerstop $s 's|^    znht_owner_stopped(.*$||' \
  'a stopped instance loses its server, the other keeps its own'
mutant oldepoch $t 's|^    T.stats.ended += .*$||' \
  'no queued connection outlives the link'
mutant unstopped $s 's|^ *znhl_stop(mp_hal_ticks_ms());$||' \
  'shutdown closes the server and its socket'
mutant stopstep $t '/^void znhl_stop/,/^}/s|^    znht_step(now);$||' \
  'and no peer slot'
mutant startreset $t '/^void znhl_start/,/^}/s|^    znht_reset();$||' \
  'a restarted service has a fresh binding'
mutant vmreset $s 's|^    znht_reset();$||' \
  'the new VM has a fresh binding'
mutant unlocked $t '/^static int32_t t_accept/,/^}/s|^    CYW43_THREAD_E.*$||' \
  'every lwIP call held the port lock'
# Clients that wait for a session.
b=znet_http_server.c
mutant noroom $b 's|^    if (!server_room_locked(server_index, srv)) {$|    if (!server_room_locked(server_index, srv) \&\& false) {|' \
  'it waits for a session no longer than the queue allows'
mutant unfair $b 's|accept_cursor = (uint8_t)((i + 1u) % ZNHT_MAX_SERVERS);|accept_cursor = 0;|' \
  'two servers get the freed sessions in turn'
# The answer deadline (CTF28).
mutant noanswerlimit $b '/^static void expire_unanswered_locked/,/^}/s|peer_request_abort_locked(p);|(void)p;|' \
  'at the deadline it is closed and its place is free'
mutant answershort znet_http_server.h 's|^#define ZNHT_ANSWER_MS .*$|#define ZNHT_ANSWER_MS 40000u|' \
  'a request without a reply is kept until the deadline'
mutant answerfromhead $b '/case 2: {/,+3s|^            p->answer_ms = last_now;$|            if (ev->sequence != p->event_seq) { p->answer_ms = last_now; }|;/case 1: {/s|$|\n            p->answer_ms = last_now;|' \
  'a body that takes 50 s is not ended by the answer deadline'
mutant answerinbody $b '/^static void expire_unanswered_locked/,/^}/s/ || !p->body_done//' \
  'a client holds a connection for so long: a body byte a second'
mutant replyunmarked $b '/^static mp_obj_t request_reply(/,/^}/s|^    p->answer_ms = last_now;$||' \
  'reply() starts the time again'
mutant writeunmarked $b '/^static mp_obj_t request_write(/,/^}/s|^        p->answer_ms = last_now;$||' \
  'a client holds a connection for so long: 30,000 bytes read slowly'
mutant lengthforever $b 's/p->request_replied \&\& p->declared_left == 0/p->request_replied/' \
  'a stalled length reply is closed short'
mutant oneplace $b '/^static void expire_unanswered_locked/,/^}/s|i < ZNHT_MAX_PEERS|i < 1u|' \
  'all five places are free again'
mutant answerwrap $b 's|(uint32_t)(now - p->answer_ms) >= ZNHT_ANSWER_MS|now >= (uint32_t)(p->answer_ms + ZNHT_ANSWER_MS)|' \
  'a client that reads nothing gets one window'
mutant anyplace $b '/^static peer_t \*request_peer_locked/,/^}/s|peer_t \*p = peer_by_token_locked(self->peer_slot, self->peer_generation);|peer_t *p = peers[self->peer_slot].used ? \&peers[self->peer_slot] : NULL;|' \
  'a client holds a connection for so long: 30,000 bytes read slowly'
mutant endedqueued $b '/^static void queue_drop_ended_locked/s|$|\n    return;|' \
  'a full queue of ended requests does not refuse a new one'
mutant emptiedqueue $b '/^static void queue_drop_ended_locked/,/^}/s|^    q->count = kept;$|    q->count = 0;|' \
  'a full queue keeps a live request and CLOSED, in order'
echo "http transport mutants: ok"
