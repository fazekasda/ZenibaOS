# ZenibaOS P07 network service (task P07).
#
# image:     the P04 experiment image plus the `_zeniba_net` user C module
#            (DNS, and the Wi-Fi scan of task SET05 with its optional
#            helper zeniba_wifiscan.py), the frozen network service and one
#            patch to the pinned
#            extmod/modlwip.c (non-blocking TCP send never waits for lwIP
#            queue space), with main.py running the P07 experiment. Everything
#            P04 builds or patches is reused unchanged.
# hostTests: the non-blocking DNS table and the patched lwip_tcp_send()
#            against a scripted lwIP, the service unit tests, and the P07
#            cases against the P06 fixture on loopback, once under CPython and
#            once under the MicroPython unix port with the badge's device port
#            and mbedTLS.
# check:     artifact audit of the image, including a comparison with P04.
#
# docs/network-service.md describes the service, the tests and the bench
# procedure.
{
  pkgs,
  experiment,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;

  netSrc = fs.toSource {
    root = ./.;
    fileset = fs.unions [
      ./c/micropython.cmake
      ./c/modzeniba_net.c
      ./c/zeniba_dns.c
      ./c/zeniba_dns.h
      ./c/zeniba_dns_lwip.h
      ./c/zeniba_scan.c
      ./c/zeniba_scan.h
      ./c/zeniba_scan_cyw43.h
    ];
  };

  # Applied with `patch -p1` inside the pinned micropython tree, by the image
  # build and by the host test that runs the patched function.
  lwipPatch = ./c/modlwip-nonblocking-send.patch;

  # The patched lwip_tcp_send() and the two error-check macros it uses, cut
  # out of the patched modlwip.c. Fails if the vendor file changes shape.
  extractLwipSend = ''
    awk '/^#define STREAM_ERROR_CHECK\(socket\)/{f=1} f{print} f&&/^static mp_uint_t lwip_tcp_send\(/{g=1} g&&/^}$/{exit}' \
      "$1" > "$2"
    grep -q '^static mp_uint_t lwip_tcp_send(' "$2"
    grep -q 'ZenibaOS P07: a non-blocking socket does not wait' "$2"
    test "$(grep -c '^}$' "$2")" -eq 1
  '';

  # Compares cyw43_ev_scan_result_t in the host stub with the pinned driver.
  scanStructSame = ''
    struct() {
      sed -n '/^typedef struct _cyw43_ev_scan_result_t {/,/^} cyw43_ev_scan_result_t;/p' "$1" \
        | sed 's|///<.*||; s|[[:space:]]||g' | grep -v '^$'
    }
    struct ${experiment.src}/micropython/lib/cyw43-driver/src/cyw43_ll.h > scan-struct-pinned
    struct test/scan_stub/zeniba_scan_cyw43.h > scan-struct-stub
    test "$(wc -l < scan-struct-pinned)" -ge 10
    cmp scan-struct-pinned scan-struct-stub
    echo "== cyw43_ev_scan_result_t matches the pinned driver" >> test-log
  '';

  modules = [
    ./zeniba_net.py
    ./zeniba_net_device.py
    ./zeniba_net_cases.py
    ./zeniba_net_experiment.py
    ./zeniba_wifiscan.py
  ];

  image = experiment.overrideAttrs (old: {
    pname = "tufty2350-zeniba-p07-experiment";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-p07";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-p07";
    objectSeed = experiment.objects;

    passthru = old.passthru // {
      inherit netSrc;
      p04 = experiment;
    };

    # Runs after the P04 edits, so every P04 check and patch still applies.
    postUnpack = old.postUnpack + ''

      # ZenibaOS P07: rename the image, add the DNS module, freeze the
      # service and run its experiment at boot.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS P04 experiment)"|"Pimoroni Tufty 2350 (ZenibaOS P07 experiment)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS P07 experiment' $board/mpconfigboard.h
      cat >> $board/usermodules.cmake <<EOF

      # ZenibaOS P07 network service: non-blocking lwIP DNS.
      include(${netSrc}/c/micropython.cmake)
      EOF

      # A non-blocking TCP send under lwIP queue pressure (tcp_write ERR_MEM)
      # returns EAGAIN instead of retrying 200 x 50 ms on core 0. Blocking
      # and timed sockets keep the vendor loop. test/host_lwip_send.c runs
      # this exact function; the audit checks the linked code.
      need $mp/extmod/modlwip.c '    // committed to being able to write the data.'
      patch -d $mp -p1 --forward --no-backup-if-mismatch < ${lwipPatch}
      need $mp/extmod/modlwip.c '    // ZenibaOS P07: a non-blocking socket does not wait. It flushes what is'
      if grep -q 'committed to being able to write the data' $mp/extmod/modlwip.c; then
        echo "modlwip.c patch did not apply" >&2
        exit 1
      fi

      # The service drives the vendor's network (CYW43), socket (lwIP) and
      # tls (mbedTLS) modules. Fail the build if the pinned image stops
      # providing them or the calls the device port relies on.
      need $mp/extmod/modtls_mbedtls.c '        ret = mbedtls_ssl_set_hostname(&o->ssl, sni);'
      need $mp/extmod/modtls_mbedtls.c '        self->authmode = MBEDTLS_SSL_VERIFY_REQUIRED;'
      need $mp/extmod/modtls_mbedtls.c '    if (ret == MBEDTLS_ERR_SSL_WANT_READ) {'
      need $mp/ports/rp2/mbedtls/mbedtls_config_port.h '#define MBEDTLS_PLATFORM_TIME_MACRO rp2_rtctime_seconds'
      need $mp/extmod/mbedtls/mbedtls_config_common.h '#define MBEDTLS_HAVE_TIME_DATE'
      need $mp/extmod/modlwip.c '            *_errno = MP_EAGAIN;'
      need $mp/extmod/modlwip.c '                        mp_raise_OSError(MP_EINPROGRESS);'
      need $mp/ports/rp2/mpnetworkport.c 'void lwip_lock_acquire(void) {'
      need $mp/ports/rp2/mpnetworkport.c '    pendsv_suspend();'
      need $mp/lib/lwip/src/include/lwip/dns.h 'err_t            dns_gethostbyname(const char *hostname, ip_addr_t *addr,'
      grep -q '^set(MICROPY_PY_NETWORK_CYW43 ON)' $board/mpconfigboard.cmake

      # SET05: zeniba_scan.c drives the escan through the driver's own scan
      # state (c/zeniba_scan_cyw43.h). Fail the build if the pinned driver
      # changes how that state is set, read or cleared.
      cy=$mp/lib/cyw43-driver/src
      need $cy/cyw43.h '    volatile uint32_t wifi_scan_state;'
      need $cy/cyw43.h '    void *wifi_scan_env;'
      need $cy/cyw43.h '    int (*wifi_scan_cb)(void *, const cyw43_ev_scan_result_t *);'
      need $cy/cyw43.h '    return self->wifi_scan_state == 1;'
      need $cy/cyw43.h 'extern cyw43_t cyw43_state;'
      need $cy/cyw43_ctrl.c '    if (ev->event_type == CYW43_EV_ESCAN_RESULT && self->wifi_scan_state == 1) {'
      need $cy/cyw43_ctrl.c '            int ret = self->wifi_scan_cb(self->wifi_scan_env, &ev->u.scan_result);'
      need $cy/cyw43_ctrl.c '            self->wifi_scan_state = 2;'
      need $cy/cyw43_ctrl.c '    self->wifi_scan_state = 1;'
      need $cy/cyw43_ctrl.c '    self->wifi_scan_env = env;'
      need $cy/cyw43_ctrl.c '    self->wifi_scan_cb = result_cb;'
      need $cy/cyw43_ctrl.c '    ret = cyw43_ll_wifi_scan(&self->cyw43_ll, opts);'
      need $cy/cyw43_ll.c '    ev->u.scan_result.channel &= 0xff;'
      need $cy/cyw43_ll.c '    if (scan_res->bss.capability & DOT11_CAP_PRIVACY) {'
      need $mp/extmod/cyw43_config_common.h '#define CYW43_THREAD_ENTER              MICROPY_PY_LWIP_ENTER'
      need $mp/ports/rp2/mphalport.h '#define MICROPY_PY_LWIP_ENTER   lwip_lock_acquire();'
      # Only init, start and completion write the state.
      test "$(grep -c 'wifi_scan_state = ' $cy/cyw43_ctrl.c)" -eq 3

      ${lib.concatMapStringsSep "\n" (
        m: "install -Dm644 ${m} tufty2350/modules/zeniba/${baseNameOf m}"
      ) modules}
      install -m644 ${./main.py} tufty2350/modules/common/main.py
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      install -Dm444 $b/firmware.elf $out/zenibaos-p07-experiment.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-p07-experiment.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-p07-experiment.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-p07-experiment.uf2
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The P04 image's notices: ZenibaOS and the reference build's
      # third-party licenses. P07 adds no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${experiment}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS P04 runtime and the P07 network service";
    };
  });

  # The unix port runs zeniba_net_device.Port with real sockets and mbedTLS
  # (test/test_micropython_port.py). Only the binary is needed. Its own
  # test suite has had sandbox failures and says nothing about P07.
  micropython = pkgs.micropython.overrideAttrs { doCheck = false; };

  hostTests = pkgs.stdenv.mkDerivation {
    name = "network-service-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./audit.py
        ./c
        ./test
        ./zeniba_net.py
        ./zeniba_net_cases.py
        ./zeniba_net_device.py
        ./zeniba_wifiscan.py
        ../../tools/paced-fixture/fixture.py
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    dontConfigure = true;
    # -O0 is one of the tested levels, and fortify warns without optimization.
    hardeningDisable = [ "fortify" ];
    nativeBuildInputs = [
      pkgs.python3
      pkgs.openssl
      pkgs.patch
      micropython
    ];
    buildPhase = ''
      runHook preBuild
      cd experiment/network-service
      for opt in -O0 -O2; do
        $CC -std=c11 -Wall -Wextra -Werror $opt -fsanitize=address,undefined -fno-sanitize-recover=all \
          -Itest/dns_stub -Ic c/zeniba_dns.c test/host_dns.c -o host_dns
        echo "== host_dns $opt" >> test-log
        ./host_dns >> test-log
      done
      # The scan table against a scripted driver. Its result struct must be
      # the pinned driver's, comments and spacing aside.
      ${scanStructSame}
      for opt in -O0 -O2; do
        $CC -std=c11 -Wall -Wextra -Werror $opt -fsanitize=address,undefined -fno-sanitize-recover=all \
          -Itest/scan_stub -Ic c/zeniba_scan.c test/host_scan.c -o host_scan
        echo "== host_scan $opt" >> test-log
        ./host_scan >> test-log
      done
      # lwip_tcp_send() from the image's own source: the pinned modlwip.c
      # with the P07 patch applied the same way the image build applies it.
      mkdir -p lwip/extmod
      install -m644 ${experiment.src}/micropython/extmod/modlwip.c lwip/extmod/modlwip.c
      patch -d lwip -p1 --forward --no-backup-if-mismatch < ${lwipPatch}
      set -- lwip/extmod/modlwip.c lwip/lwip_tcp_send.inc
      ${extractLwipSend}
      for opt in -O0 -O2; do
        # The vendor function compares a signed constant with mp_uint_t.
        $CC -std=c11 -Wall -Wextra -Werror -Wno-sign-compare $opt -fsanitize=address,undefined \
          -fno-sanitize-recover=all -Ilwip test/host_lwip_send.c -o host_lwip_send
        echo "== host_lwip_send $opt" >> test-log
        ./host_lwip_send >> test-log
      done
      status=0
      python3 -m unittest discover -s test -v >> test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-p07-experiment"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --p04 ${experiment} --out "$out"
      '';
in
{
  inherit image hostTests check;
}
