# ZenibaOS native networking experiment (started in N03, wired in N45).
#
# image:     the experimental native-networking image. It links the
#            production native service, the firmware/src/net/ffi layer, the
#            network leaves, the legacy facade, the handover and the native
#            Settings and time modules; it is not a rename-only V1 build.
#            `renamed` is the rename-only V1 image kept for the port lock
#            and isolation checks. Nothing here changes the default V1
#            package, the benchmark image list or any V1 artifact.
# ctfImage:  the image plus the HTTP server (N68) and its lwIP transport
#            (ctf/znet_http_lwip.c), under its own name (CTF11), and the
#            game's access point (CTF12). docs/ctf-network.md has the figures. CTF20 builds its
#            Rust library for size and leaves out frozen Python that nothing
#            reaches (docs/ctf-flash.md).
# ctfCheck:  audit.py --ctf on that image: identity, linked and absent
#            symbols, pinned figures, the computed reserve verdict, and
#            three mutants. ctf/ap.py: the access point's code, which the
#            other images do not have, port 67, lwIP's memory and core 0's
#            stack, and two mutants. Then ctf/frozen.py on its frozen sources.
# ctfRadioTests: that access point on the host, with a model of the radio chip.
# ctfRustTests: the crate's tests and the supervisor's C host tests with the
#            patch and settings of that image's Rust library.
# check:     test/audit/test_audit.py, then audit.py against this image
#            and the V1 candidate it derives from: distinct identity in
#            the picotool info and the ELF,
#            the V1 flash layout on both images, and V1 digest stability
#            (the candidate digests to the value
#            docs/v1-qualification.md records; the netnative digest
#            differs). The N06 budget: lwIP defines and pools, TLS
#            record sizes, static SRAM, GC and stack boundaries, partition
#            use and frozen modules, with the netnative deltas. The N46
#            final module audit: replaced Python modules absent from the
#            ELF frozen table, native built-ins and facade present, SDK
#            and dependency pins equal and reported, both floors at their
#            boundaries, the V1 digest and the net flash/frozen/GC delta
#            and native floor margin reported.
# abiCheck:  the ABI baseline of the image. It verifies that the Rust
#            library the image carries is the runtime build for its
#            recorded target, that every exported symbol is defined, and
#            that the ELF header and attributes match the V1 candidate's.
# crateCheck: the opt-in net_native crate and the C/Rust ABI layout
#            (N04c): host tests, an Arm release build and the layout
#            probes in test/abi. No image links that archive.
# hostTests: the fixtures in test/native on their own unix port (N05),
#            built with the fake clock and port and the sanitizers, and
#            the N01 and N02 replays of V1 traces (N05c).
# lwipTests: the pinned raw lwIP core on the host with a fake netif,
#            clock and allocator (N07), sanitized and plain, plus
#            mutants of each fake that must fail. Separate from
#            hostTests: it needs no unix port.
# profileTests: the N18 profile storage adapter, firmware/net/profile_vfs.c,
#            on its own unix ports (netprofile with the S06 FAT patch and
#            netprofileControl without it). Separate from hostTests so the
#            N11 queue tests and this row register independently.
# trustTests: the N34 trust anchor reader, firmware/net/trust.c, on its
#            own unix port (nettrust).
# tlsBioTests: firmware/net/tls_bio.c, the nonblocking Mbed TLS transport
#            (N35), over the pinned Mbed TLS with the rp2 configuration and
#            the N30 to N33 stream files over the pinned lwIP core: ASan and
#            UBSan and plain, a random echo check, planted mutants and an
#            Arm compile.
# tlsClientTests: firmware/net/tls_client.c, the verified TLS client (N36),
#            over N35 and the stream files with the pinned Mbed TLS and its
#            rp2 configuration against a certificate server on the pinned
#            lwIP core. OpenSSL makes the fixtures at build time: valid,
#            wrong name, expired, future, wrong CA, bad anchors, unset
#            clock, no fallback, planted mutants and an Arm compile.
# transferTests: firmware/src/net/transfer.rs (N40) as a test static
#            library over tls_client.c, tls_bio.c and the stream files with
#            the pinned Mbed TLS and lwIP: verified paced transfers, refused
#            certificates, backpressure, drain, cancel and mutants.
# poolsTests: lwIP pool figures (N55): stock and proposed pools, plus a
#            16 kB heap, under synthetic raw TCP peers and two N40 verified
#            transfers, with peaks, the eviction rule and mutants.
# dhcpTests: patches/n50-ap-dhcp-server.patch, the AP-only DHCP server
#            (N50), on a copy of the pinned netutils server over the pinned
#            lwIP core, IPv4 only and dual stack: bind failure, AP scope,
#            options, lease reuse, saturation, leases of clients that
#            left, redaction, deinit, malformed
#            input, long idle expiry, the lwIP DHCP client, a differential
#            against the stock server, Arm compiles against the pico-sdk
#            clock and mutants. Only the CTF images apply the patch.
# queueTests: firmware/net/queue.c, the guest to core 0 command queue
#            (N11), under ASan and UBSan, TSan and plain, plus planted
#            mutants of the queue that named cases must catch.
# resolverTests: firmware/net/resolver.c (N23) over the pinned lwIP core
#            with experiment/netnative/patches/lwip-dns-flush.patch, a
#            fake netif, clock, lock and DNS server, sanitized and plain,
#            a control build on the unpatched lwIP that must show the
#            stale paths, an Arm compile and mutants that must fail.
# stationTests: firmware/net/station.c (N22) against the pinned CYW43
#            headers and lwIP core with its DHCP client, a fake driver,
#            lock and DHCP server, sanitized and plain, an Arm compile and
#            mutants of station.c that must fail. Its own check, so the
#            registrations of other C rows stay separate.
# apTests:   firmware/net/ap.c (N49), the access point adapter, against
#            the pinned CYW43 headers and lwIP core with a fake driver and
#            lock, sanitized and plain, an Arm compile and mutants of ap.c
#            that must fail.
# ipconfigTests: firmware/net/ipconfig.c (N48) with station.c and
#            resolver.c over the pinned CYW43 headers and the lwIP core
#            with the N23 flush patch: DHCP to static and back, checks
#            before any change, the resolver across the epoch change, a
#            differential of the checks, an Arm compile and mutants of
#            ipconfig.c and station.c that must fail.
# scanTests: firmware/net/scan.c (N25), the SET05 scan table plus the
#            BSSID projection: its own harness, the unchanged SET05
#            host_scan.c, a differential against the SET05 table, an Arm
#            compile against the pinned cyw43.h with a reference check, and
#            mutants that named cases must catch.
# scanServiceTests: firmware/net/scan_service.c, the scan binding (N26),
#            with the rules of firmware/src/net/scan.rs through a test-only
#            Rust shim, over the real scan.c and the SET05 driver stub:
#            ASan and UBSan and plain, a differential against the V1
#            Scanner of zeniba_wifiscan.py, an Arm compile with a reference
#            check and mutants of both files that named cases must catch.
# stepTests: firmware/net/net_step.c, the core 0 driver step (N15), over
#            the real queue: ASan and UBSan, TSan and plain, planted
#            mutants that named cases must catch, and an Arm compile.
# tcpConnectTests: firmware/net/tcp_connect.c, the raw TCP client connect
#            (N30), over the pinned lwIP core with the N07 options: ASan and
#            UBSan and plain, planted mutants and an Arm compile.
# tcpRxTests: firmware/net/tcp_rx.c, raw TCP stream receive (N31), with
#            tcp_connect.c and tcp_tx.c over the pinned lwIP core: ASan
#            and UBSan and plain, planted mutants and an Arm compile.
# tcpCloseTests: firmware/net/tcp_close.c, raw TCP stream close (N33),
#            with tcp_rx.c, tcp_connect.c and tcp_tx.c over the pinned lwIP
#            core: ASan and UBSan and plain, a random model check, planted
#            mutants and an Arm compile.
# tcpListenTests: firmware/net/tcp_listen.c, the raw TCP listener (N54),
#            with tcp_rx.c, tcp_close.c and tcp_connect.c over the pinned
#            lwIP core: ASan and UBSan and plain, a random model check,
#            planted mutants and two Arm compiles.
# udpTests: firmware/net/udp.c, raw UDP endpoints (N27), over the pinned
#            lwIP core with the N07 options: ASan and UBSan and plain, a
#            model differential, planted mutants and an Arm compile.
# portalDnsTests: firmware/net/portal_dns.c, the AP-only portal DNS
#            responder (N77), with the N27 UDP endpoints over the pinned
#            lwIP core: ASan and UBSan and plain, active-AP and interface-
#            epoch checks, EDNS ARCOUNT handling, planted mutants and an
#            Arm compile.
# tcpTxTests: firmware/net/tcp_tx.c, the raw TCP stream send (N32), over
#            the pinned lwIP core with the N07 options and a real N30
#            connect: ASan and UBSan and plain, a differential against V1
#            modlwip with P07, planted mutants and an Arm compile.
# netOpsTests: firmware/runtime/zeniba_net_ops.c, readiness watches on
#            operation handles (N12), linked with the real zeniba_ops.c,
#            under the same three builds, plus planted mutants.
# netLifeTests: firmware/runtime/zeniba_net_life.c, stop and soft reset of
#            network resources (N13), linked with the real zeniba_ops.c and
#            zeniba_net_ops.c under the same three builds, plus planted
#            mutants, and patches/n13-runtime-net-life.patch checked
#            against zeniba_runtime.c for the order of its calls. The
#            patch is not applied to any image yet.
# multicastTests: firmware/net/multicast.c, IPv4 group membership (N53),
#            with the multicast opt-in of udp.c, over the pinned lwIP core
#            with IGMP and its mDNS responder added to the N07 options:
#            ASan and UBSan and plain, a model differential, planted
#            mutants and an Arm compile.
# mdnsPublishTests: firmware/net/mdns_publish.c, mDNS host name, one DNS-SD
#            service and clean withdrawal on the port's lwIP responder
#            (N74), over the pinned lwIP core with IGMP and the real mDNS
#            responder: ASan and UBSan and plain, injected name conflicts,
#            allocation failures, a model differential, planted mutants,
#            an Arm compile and source greps for a second stack.
# mdnsBrowseTests: firmware/net/mdns_browse.c, bounded DNS-SD browsing and
#            resolution (N75), over the pinned lwIP core with IGMP and the
#            real mDNS responder/search code and two small search patches
#            applied to a copy: PTR/SRV/TXT/A in one packet and split,
#            duplicate updates, expiry and goodbye, table overflow,
#            malformed records, cancel with pending timers, epoch/address
#            invalidation, owner reset and concurrent browses, with ASan
#            and UBSan and plain, planted mutants, an Arm compile and source
#            greps for a second stack.
# discoveryTests: firmware/runtime/znet_discovery.c, the mDNS / DNS-SD
#            discovery binding of znet (N76): Server.advertise/withdraw and
#            znet.browse on its own unix port with the real N74 mdns_publish.c
#            and N75 mdns_browse.c over the pinned lwIP core with IGMP, the
#            mDNS responder and search and both staged mDNS patches applied
#            to a staged copy with --fuzz=0; advertise from the design
#            example (PTR/SRV/TXT/A on the wire), collision renames and
#            exhaustion, capacity refusals, refused advertise without a live
#            listener or on a closed server, withdrawal on server close, owner
#            stop, reset, epoch and address change, browse results, updates,
#            expiry and invalidation, worker/core 0 deferral, full-queue
#            ending events, batch requeue on a raise, the design example
#            watch callback, lock coverage, mutants and source greps for
#            automatic publication data. The patches stay out of every image.
# portLockLink: patches/n14a-runtime-port-lock.patch, the port lock of
#            zeniba_net_ops.h in zeniba_runtime.c (N14a). Applies the N13
#            and N14a patches to a copy of the runtime, adds
#            zeniba_net_ops.c, zeniba_net_life.c and the N14b modznet.c to
#            its CMake sources and builds the netnative firmware from them,
#            then checks the ELF symbols. A check only: the image, the V1
#            candidate and `image` above stay unpatched.
# modznetTests: firmware/runtime/modznet.c, the znet base module and its
#            bounded event batch (N14b), on its own unix port (netznet in
#            experiment/unix-ports.nix) with the real zeniba_ops.c and
#            zeniba_net_ops.c and a test binding that plays the runtime.
# serviceRestartTests: firmware/runtime/zeniba_net_service.c with modznet.c
#            and the Rust station machine and C ABI layer, on the host with
#            stubbed leaves: stop a started service, start it again in the
#            same VM, and require the published interface epoch and sequence
#            to be strictly newer; a mutant seeded at 1, 1 must fail.
# serviceHostTests: the production zeniba_netsvc service on the pinned unix
#            port with the real station rules, Settings binding, resolver,
#            lwIP core and Mbed TLS; only the board I/O is substituted by the
#            `_nsvctest` usermod (dummy network.WLAN, fake cyw43 driver, wire
#            with DHCP/DNS peers, deterministic clock and entropy). A saved
#            test network and the test CA on a RAM FAT volume; start, join,
#            DHCP, DNS for tls.test, published up link and clean shutdown with
#            one start, one shutdown and no live TLS/TCP. ASan and UBSan.
#            Then the watchdog cover's own test on fake registers, and
#            test_shutdown_join.py: a Ctrl-C pending in the driver's power-up
#            and join waits is raised after zeniba_wifi.start() returns and the
#            soft reset after it finishes; Service.shutdown, the VM end and the
#            soft reset while joining hold the cover and end it; a guest's
#            watchdog is restored; a hang is reported once. Mutants without the
#            cover and with MicroPython's default cyw43 wait hook must fail.
# serviceWorkflowTests: the N45 patched shell and the production zeniba_netsvc
#            service on the pinned unix port: a RAM FAT test volume with the
#            real apps/clock and apps/minutely (url.txt on tls.test), a saved
#            network and the test CA; the worker starts before networking,
#            handover delivers EV_NET once before any IP address, station,
#            DHCP and DNS complete, and a paced verified-TLS HTTPS peer serves
#            the 65,536-byte fixture body while the foreground changes through
#            Home and the launcher. Requires one GET, the expected request
#            bytes and Minutely digest, one status-0 result, no repeat in the
#            60 s period and a clean shutdown, with V1 modules absent. Then
#            plants two mutants of firmware/runtime/zeniba_net_service.c in a
#            writable copy and rebuilds the port incrementally: disabling
#            znx_xfer_poll() in step() must fail the workflow at the paced
#            response/GET check, and disabling znh_step() in step() must fail
#            it at the handover EV_NET check. Both mutant runs must exit
#            nonzero with that first FAIL line, not a build error.
# httpTransportTests: the CTF image's service, HTTP server binding, Rust
#            rules and lwIP transport (CTF11) on their own unix port with
#            TCP clients over a fake netif, a part with lwIP's heap at the
#            badge's 8,000 bytes, and 62 mutants.
# legacyTests: firmware/runtime/zeniba_net_legacy.c, the native legacy network
#            facade (N41), on its own unix port (variant zeniba-netlegacy,
#            AddressSanitizer and UBSan) with the real zeniba_ops.c and a test
#            binding that plays the runtime. The service behind it is the
#            real firmware/src/net/transfer.rs (N40) and legacy.rs, built
#            unchanged as a test static library over a scripted network.
#            Directed cases (direct events with all eight operation entries
#            used, the optional callback path, an owner that stops with
#            nothing to post), a differential against the V1 service and
#            facade modules, and mutants of the facade that named cases must
#            catch. No image links the facade; N44 installs it.
# radioTests: firmware/runtime/znet_radio.c, the radio control binding of znet
#            (info, capabilities, claims, hotspot, connect, off, release,
#            clients, configure and the published link snapshot) (N52), on its
#            own unix port (variant zeniba-netradio, AddressSanitizer and
#            UBSan) with modznet.c, the real zeniba_ops.c and a test binding
#            that plays the runtime. The service behind it is the real
#            claim.rs (N47), mode.rs (N51) and scan.rs (N26), built unchanged
#            as a test static library over a scripted driver. Cases for
#            claims, takeover, ordered transitions, a stalled scan, owner stop,
#            clean release and rejoin, failed cleanup and reboot, and mutants
#            of the binding and the machines that named cases must catch. No
#            image links the binding; N45 enables it with ZNET_WITH_RADIO.
# wlanTests: firmware/runtime/znet_wlan.c, the familiar WLAN aliases of znet
#            (WLAN objects, status, config, ifconfig, ipconfig, connect,
#            scan tuples, pending results and the authority check of every
#            setter) (N59), on its own unix port (variant zeniba-netwlan,
#            AddressSanitizer and UBSan) beside the N52 radio binding and
#            modznet.c, with the real claim.rs, mode.rs and scan.rs behind
#            the radio service and the real scan.c and scan_service.c over
#            the N26 scripted driver. Cases for stale and foreign grants,
#            a new generation of a slot, scan ownership and cancellation,
#            owner stop, VM reset and redaction of synthetic keys, and
#            mutants of the binding and of scan.rs that named cases must
#            catch. No image links the binding; N45 enables it with
#            ZNET_WITH_WLAN.
# socketTests: firmware/runtime/znet_socket.c, the nonblocking stream and
#            datagram socket objects of the `_znet_socket` module (N57), on
#            its own unix port (variant zeniba-netsocket, AddressSanitizer and
#            UBSan) with a test binding that plays the bound instance and a
#            model of the service behind the sockets: the udp.h endpoints, the
#            tcp_listen.h queue, the N53 group records and the N56 admission
#            caps, from their headers. Directed cases and planted mutants. No
#            image carries the module; N45 wires it, and the model also answers
#            the readiness of N58.
# httpClientTests: firmware/runtime/znet_http_client.c, the `znet.request`
#            HTTP/HTTPS client binding (N64), on its own unix port (variant
#            zeniba-nethttp) with a real plain HTTP and verified-TLS server
#            on the pinned lwIP core and Mbed TLS, the production N30 to N36
#            transport leaves and the N62 serializer / N63 parser through
#            firmware/src/net/ffi/http.rs. Cases for plain and TLS requests,
#            headers, non-200, HEAD, partial upload writer and download,
#            chunked and close-delimited bodies, cancel, timeout, methods and
#            framing, one request per call and fail-closed TLS/clock/anchor
#            cases, plus planted mutants of the binding and FFI.
# pollTests: firmware/runtime/znet_poll.c, the poll ioctl of those sockets and
#            the `_znet_poll` poller (N58), on its own unix port (variant
#            zeniba-netpoll) over the same model, whose poll() is written from
#            the readiness contract of znet_socket.h. Directed cases, the
#            vendor select.poll over the same sockets, and planted mutants.
#            The model is checked against the header, not the transport rows.
# portalTests: firmware/runtime/znet_portal.c and the portal method of
#            znet_http_server.c (N78), on its own unix port (variant
#            zeniba-netportal, AddressSanitizer and UBSan) with modznet.c
#            (ZNET_WITH_HTTP_SERVER, ZNET_WITH_PORTAL), the real N65 to N67
#            HTTP server rules, portal.rs and ffi/portal.rs, and a
#            scripted service/transport model. Cases for the atomic enable
#            transaction with port 80/DNS/DHCP rollback, probe and Host
#            handling with the fixed local destination, app routes, DHCP
#            offer/ACK/renewal DNS advertisement, AP-only DNS state, no TLS
#            port 443 and teardown on every trigger, plus mutants, and a
#            native real-lwIP check of portal_dns with the N50 DHCP patch.
#            No image links the binding while ZNET_WITH_PORTAL is off.
# httpServerTests: firmware/runtime/znet_http_server.c, the HTTP server binding
#            of znet (N68), on its own unix port (variant zeniba-nethttp,
#            AddressSanitizer and UBSan) with modznet.c and a test binding
#            that plays the runtime and a scripted TCP transport, over the
#            real N65 parser, N66 reply writer, N67 session scheduler and
#            ffi/http_server.rs built as a test static library. Cases for the
#            design web-service example, method/path/header/body access
#            (chunked and Content-Length streamed through readinto with a
#            2 KiB per-peer buffer, None readiness and watch re-signal), small, HEAD,
#            bodyless and length-declared streamed replies with short
#            writes, malformed requests, four concurrent peers plus
#            transient slot refusal, stale replies across a service restart
#            and after peer close, keep-alive and pipelining, finalisers,
#            teardown, bounded events and cross-core interleaving under the
#            port lock, plus mutants. No image links the binding while
#            ZNET_WITH_HTTP_SERVER is off.
# wsTests:    firmware/runtime/znet_ws.c and the Request.upgrade_websocket hook
#            of znet_http_server.c (N72), on its own unix port (variant
#            zeniba-netws, ASan and UBSan) with modznet.c
#            (ZNET_WITH_HTTP_SERVER and ZNET_WITH_WS), the real N65 to N71
#            Rust rules and ffi/http_server.rs and ffi/ws.rs, plus the scripted
#            peers. Cases for the RFC 6455 vector, leftover frame bytes, the
#            same PCB/slot reused across upgrades (tstats and hstats counts), the
#            2048/2049 message limit and exact payload copy, queue overflow
#            keeping CLOSED/WRITABLE events, stale-event re-signal, four
#            independent peers echoing text and binary, a slow reader's EAGAIN
#            and stall deadline without delaying the others, fragmented UTF-8
#            and invalid UTF-8 (1007), unmasked frames (1002), native ping/pong,
#            close handshake and deadline, every failed upgrade refusal
#            (including body/no-common-protocol and Request staleness), stale
#            sends across close, service restart and slot reuse, Server.close
#            CLOSED events, live Peer finaliser, orphan listener fallback, plus
#            mutants and a no-outbound-client grep. No image links any of it
#            while ZNET_WITH_WS is off.
# guestResolverTests: patches/n60-guest-resolver.patch, the guest resolver seam
#            of zeniba_loader.c (N60) staged with --fuzz=0 and kept out of
#            every image: managed network, socket and select imports for bound
#            guests in both slots, package shadowing where the pin allows it,
#            unbound stock imports, per-instance caches, and numeric or pending
#            named getaddrinfo over the real N23 resolver, plus mutants.
# examplesTests: the N61 TCP echo and UDP multicast echo apps in
#            examples/, on a unix port (variant zeniba-netexamples, ASan and
#            UBSan) through the staged N60 seam and the real N14 znet module:
#            nonblocking listener and poll(0) callbacks, short writes with kept
#            tails, several peers, EOF and reset, a stalled peer closed at its
#            idle deadline while another keeps echoing, setup failure cleanup,
#            UDP unicast/multicast echo with join and leave counts, bounded
#            service calls on idle callbacks and no calls without a
#            notification, plus mutants.
# liveExampleTests: the N73 live WebSocket example app in examples/live on a
#            unix port (variant zeniba-netlive, ASan and UBSan) over the real
#            znet HTTP server and WebSocket bindings, the N65 to N71 Rust rules
#            and the shared N72 scripted TCP transport: the self-contained page
#            with no external http(s), script, link or import reference, text
#            and binary echoes, an ordered slow-drain burst, EAGAIN
#            backpressure with a pending tail and bounded send attempts,
#            reconnect, four peers plus a bounded fifth refusal, slow-reader
#            isolation with ticks at the stall deadline, Origin and route
#            refusals, clean stop teardown, and eight example mutants.
# timeQueryTests: firmware/net/time_query.c, the system time query (N29),
#            with the real resolver.c and udp.c and the rules of
#            firmware/src/net/sntp.rs through a test-only Rust shim, over
#            the pinned lwIP core with the N23 DNS flush patch: ASan and
#            UBSan and plain, the V1 time fixture beside a simulated
#            download, a differential against a V1 model, a symbol check
#            that time_query.o writes no clock, planted mutants and an Arm
#            compile.
#
# wifiNativeTests: firmware/runtime/zeniba_wifi_native.c, the native Settings
#            and time surface (N43): the modules zeniba_wifi and
#            zeniba_wifiscan and the system time query, on their own unix
#            port (netwifi in experiment/unix-ports.nix) with the rules of
#            join.rs and profile_edit.rs as a Rust library, the real profile
#            adapter on a FAT volume, a scripted network service and a
#            scripted scan C API, under AddressSanitizer and UBSan. The real
#            Wi-Fi, Date & time, Power and System pages call it. Nothing
#            links the binding into an image yet; N45 wires it.
# lifecycleTests: test/native/lifecycle, the native owner lifecycle on the
#            radio binding (N80) with its eleven mutants, on its own unix port
#            (variant zeniba-netlifecycle, AddressSanitizer and UBSan). The
#            Processes stop gap is recorded in its README, not tested here.
# lifecycleReplays: the N01 legacy and N02 system replays of test/native/run.py,
#            run on their own with their replay mutants (N80).
#
# docs/network-implementation-plan.md row N03 assigns this skeleton.
{
  pkgs,
  rust,
  candidate,
  reference,
  netconfig,
  ctf,
}:
let
  fs = pkgs.lib.fileset;
  cand = candidate.image;
  ports = import ../unix-ports.nix { inherit pkgs reference; };
  # V1 unix ports used to run the V1 traces inside the parity check.
  v1Ports = import ../unix-ports.nix { inherit pkgs reference rust; };
  # The lwIP tree the reference image builds from, by the same pin.
  pinned = import ../../reference/tufty2350/sources.nix { inherit (pkgs) fetchFromGitHub fetchurl; };
  lwipSrc = pinned.lwip;
  cyw43Src = pinned."cyw43-driver";
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  # N46: input-set audit over each image derivation as a whole. Take the
  # string context of every derivation attribute (src, every phase,
  # postUnpack, patches, flags, env vars, build inputs, ...) and of the
  # buildRoot source derivation, so the manifest records the full sorted
  # set of input .drv and source paths each image actually passes to Nix.
  # The five reference pin lines carry the exact upstream drvPath/outPath
  # required in both images. Any netnative-only input is checked against
  # audit.py's explicit allow-list; a different lwIP injected through an
  # env var or flag appears as a new input even though the shared src is
  # unchanged.
  pinNames = [ "micropython" "pico-sdk" "lwip" "mbedtls" "cyw43-driver" ];
  pinSources = {
    micropython = pinned.micropython;
    pico-sdk = pinned."pico-sdk";
    lwip = pinned.lwip;
    mbedtls = pinned.mbedtls;
    cyw43-driver = pinned."cyw43-driver";
  };
  imageInputSet = img:
    let
      imageCtx = builtins.getContext (builtins.toJSON img.drvAttrs);
      srcCtx = builtins.getContext (builtins.toJSON img.src.drvAttrs);
      paths = builtins.sort builtins.lessThan
        (builtins.attrNames (imageCtx // srcCtx));
      isDrv = path: builtins.match ''.*/[^/]+\.drv'' path != null;
      drvs = builtins.filter isDrv paths;
      sources = builtins.filter (path: !(isDrv path)) paths;
      pinLine = name:
        let pin = pinSources.${name};
        in "pin ${name} ${pin.rev} ${pin.drvPath} ${pin.outPath}";
      # Exact repo-built drvPaths for the two allow-listed netnative-only
      # input derivations. audit.py matches a derivation entry by store name
      # and also requires its path to equal the reference recorded here.
      refLines = [
        "ref netnative-n45-runtime ${netRuntime.drvPath}"
        "ref zenibaos-runtime-net ${netRuntimeLib.drvPath}"
      ];
    in
    builtins.unsafeDiscardStringContext (
      builtins.concatStringsSep "\n" (
        [ "# image drvAttrs context + buildRoot drvAttrs context"
          "# image-src-drv ${img.src.drvPath}" ]
        ++ map pinLine pinNames
        ++ refLines
        ++ map (path: "drv ${path}") drvs
        ++ map (path: "src ${path}") sources
      ) + "\n");
  # Every attribute of drvAttrs, as JSON with string context discarded
  # (strings, lists, numbers, booleans and nested sets). audit.py serializes
  # strings to lines and lists to one element per line, diffs all
  # attributes in both directions, and checks every added or removed line
  # against the reviewed exact allow-list in audit_allow.json.
  drvAttrsForImage = name: img:
    pkgs.writeText "netnative-drvattrs-${name}.json"
      (builtins.unsafeDiscardStringContext (builtins.toJSON img.drvAttrs));
  # The runtime library the images carry: soft-float like the vendor port.
  runtimeLib = cand.passthru.runtimeLib;
  rustTarget = cand.passthru.rustTarget;

  # The V1 candidate under the netnative name (N03). The port lock link check
  # (N14a) and the isolation checks start from it; `image` below is the image
  # N45 wires.
  renamed = cand.overrideAttrs (old: {
    pname = "tufty2350-zeniba-netnative";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-netnative";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-netnative";
    # Start from the candidate's compiled objects; the board and version
    # headers are the only inputs that differ until later rows add code.
    objectSeed = cand.objects;
    passthru = old.passthru // {
      candidate = cand;
    };
    # Runs after every V1 edit.
    postUnpack = old.postUnpack + ''

      # ZenibaOS N03: rename the image. No netnative module exists yet;
      # the rename is the whole change until later rows add code, and
      # audit.py checks the result against the candidate it derives from.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"|"Pimoroni Tufty 2350 (ZenibaOS netnative)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS netnative' $board/mpconfigboard.h
      test ! -e tufty2350/modules/zeniba/zeniba_netnative.py
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-v1-candidate" ] [ "zenibaos-netnative" ]
        old.installPhase;
    meta = old.meta // {
      description = "The V1 candidate renamed for the native networking experiment (N03); no netnative code frozen yet";
    };
  });

  # ---- N45: the wired image -------------------------------------------------

  # The runtime library with the production exports of the native rules
  # (firmware/src/net/ffi): the same crate and target, built with the opt-in
  # net_native feature and --cfg zeniba_net_service, and with the znx_ symbols
  # kept next to the zeniba_sv_ ones. The V1 library is untouched, so the
  # default image and its derivation do not move. `cargo rustc` passes the cfg
  # to the crate only and leaves the profile alone.
  netRuntimeLib = runtimeLib.overrideAttrs (old: {
    pname = "zenibaos-runtime-net-${rustTarget}";
    src = fs.toSource {
      root = ../../firmware;
      fileset = fs.unions [
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    buildPhase =
      assert pkgs.lib.hasInfix "cargo build --frozen --release --features vm --target ${rustTarget} --target-dir \"$TMPDIR/target\"\n" old.buildPhase;
      assert pkgs.lib.hasInfix "$3 ~ /^zeniba_sv_/" old.buildPhase;
      builtins.replaceStrings
        [
          "cargo build --frozen --release --features vm --target ${rustTarget} --target-dir \"$TMPDIR/target\"\n"
          "$3 ~ /^zeniba_sv_/"
        ]
        [
          "cargo rustc --frozen --release --lib --features vm,net_native,panic_record --target ${rustTarget} --target-dir \"$TMPDIR/target\" -- --cfg zeniba_net_service\n"
          "$3 ~ /^(zeniba_sv_|znx_)/"
        ]
        old.buildPhase;
  });

  # The runtime directory of the wired image and the leaves it links, side by
  # side because the runtime sources reach the leaves as ../net/. The N13,
  # N14a and N45 patches and the watchdog cover of the soft reset's network
  # end apply to the runtime copy; the C modules of the service join the user
  # module. The N52 binding (znet_radio.c) is not in
  # it: N45 enables no radio claim, and ZNET_WITH_RADIO stays off.
  netRuntime =
    pkgs.runCommand "netnative-n45-runtime"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ../../firmware/runtime
            ./patches/n13-runtime-net-life.patch
            ./patches/n14a-runtime-port-lock.patch
            ./patches/n45-runtime-service.patch
            ./patches/runtime-shutdown-cover.patch
            ./patches/k03-runtime-stack.patch
            ./patches/k03-http-header.patch
            ./patches/k11-runtime-panic.patch
            ./patches/launch-pending-runtime.patch
            ./patches/k16-runtime-stuck.patch
            ./stuck
            ./stack
            ./panic/zeniba_panic.c
            ./panic/zeniba_panic.h
          ];
        };
        nativeBuildInputs = [ pkgs.patch ];
      }
      ''
        mkdir -p "$out/runtime" "$out/net"
        cp -r "$src/firmware/runtime/." "$out/runtime/"
        cp -r "$src/firmware/net/." "$out/net/"
        chmod -R u+w "$out"
        rm -rf "$out/runtime/tests"
        cp "$src/firmware/net/net_abi.h" "$out/runtime/"
        for p in n13-runtime-net-life n14a-runtime-port-lock n45-runtime-service runtime-shutdown-cover; do
          (cd "$out/runtime" && patch -s -p3 --no-backup-if-mismatch < "$src/experiment/netnative/patches/$p.patch")
        done
        # K03: the guard below core 0's stack and what reports it, and Request.header()'s
        # buffer off that stack.
        cp "$src/experiment/netnative/stack/"zeniba_stack_guard.[ch] "$out/runtime/"
        for p in k03-runtime-stack k03-http-header; do
          (cd "$out/runtime" && patch -s -p3 --fuzz=0 --no-backup-if-mismatch < "$src/experiment/netnative/patches/$p.patch")
        done
        # K11: a Rust panic reboots the badge and the next boot reports it.
        cp "$src/experiment/netnative/panic/"zeniba_panic.[ch] "$out/runtime/"
        (cd "$out/runtime" && patch -s -p3 --fuzz=0 --no-backup-if-mismatch < "$src/experiment/netnative/patches/k11-runtime-panic.patch")
        # A pending launch blocks only the registry entry that it uses.
        (cd "$out/runtime" && patch -s -p3 --fuzz=0 --no-backup-if-mismatch < "$src/experiment/netnative/patches/launch-pending-runtime.patch")
        grep -q 'zeniba_sv_launch_pending_for((uint32_t)app)' "$out/runtime/zeniba_runtime.c"
        # K16: a held HOME interrupts a stuck app.
        cp "$src/experiment/netnative/stuck/"zeniba_stuck*.[ch] "$out/runtime/"
        (cd "$out/runtime" && patch -s -p3 --fuzz=0 --no-backup-if-mismatch < "$src/experiment/netnative/patches/k16-runtime-stuck.patch")
        grep -q 'zns_vm_start();' "$out/runtime/zeniba_runtime.c"
        grep -q 'zns_vm_end();' "$out/runtime/zeniba_runtime.c"
        test "$(grep -c 'znlg_owner_stopped(' "$out/runtime/zeniba_runtime.c")" -eq 2
        test "$(grep -c '^    znb_reset();' "$out/runtime/zeniba_runtime.c")" -ge 2
        grep -q '^    znc_arm(ZNC_CALLER_SOFT_RESET);$' "$out/runtime/zeniba_runtime.c"
        test "$(sed -n '/^void zeniba_soft_reset_begin(void) {$/,/^}$/p' "$out/runtime/zeniba_runtime.c" \
          | grep -c '^    znc_disarm();$')" -eq 1
        cat >> "$out/runtime/micropython.cmake" <<'CMAKE'

# ZenibaOS N45: the native network service.
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_ops.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_life.c
    ''${CMAKE_CURRENT_LIST_DIR}/modznet.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_legacy.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_handover.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_wifi_native.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_service.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_cover.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_cyw43_hook.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_stack_guard.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_files_guard.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_panic.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_stuck.c
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_stuck_rp2.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/station.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/ipconfig.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/resolver.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/udp.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/time_query.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/scan.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/scan_service.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_connect.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_rx.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_tx.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_close.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tls_bio.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tls_client.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/trust.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/profile_vfs.c
)
target_include_directories(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/../net
    ''${MICROPY_DIR}/lib/cyw43-driver/src)
# zeniba_wifi and the facade of the apps raise one NetError.
target_compile_definitions(usermod_zeniba INTERFACE ZWN_NETERROR_FROM_LEGACY)
# Core 0 holds the loader's files lock with the scheduler locked (zeniba_files_guard.c).
target_link_options(usermod_zeniba INTERFACE
    "LINKER:--wrap=zl_port_files_lock"
    "LINKER:--wrap=zl_port_files_unlock"
)
CMAKE
        # One core at a time in FatFs and littlefs. The file names what it wraps.
        # ctfRuntime takes this block out again, so it stays the last one.
        wraps=$(sed -n 's/^WRAP([a-z0-9_A-Z]*, \([a-z0-9_]*\), (.*$/    "LINKER:--wrap=\1"/p' "$out/runtime/zeniba_fs_guard.c")
        test "$(printf '%s\n' "$wraps" | grep -c wrap=)" -eq "$(grep -c '^WRAP(' "$out/runtime/zeniba_fs_guard.c")"
        cat >> "$out/runtime/micropython.cmake" <<CMAKE

# ZenibaOS filesystem lock (zeniba_fs_guard.c).
target_sources(usermod_zeniba INTERFACE \''${CMAKE_CURRENT_LIST_DIR}/zeniba_fs_guard.c)
target_link_options(usermod_zeniba INTERFACE
$wraps
)
CMAKE
      '';

  # The frozen modules the native service replaces. The shell patch and the
  # volume patch are the only edits to the ones that stay.
  replacedFrozen = [
    "zeniba_net.py"
    "zeniba_net_device.py"
    "zeniba_netapi.py"
    "zeniba_wifi.py"
    "zeniba_wifiscan.py"
    # Lab drivers of the V1 service that the candidate also freezes. Nothing
    # imports them; they cannot run without the service they drive.
    "zeniba_p08.py"
    "zeniba_s02.py"
    "zeniba_net_cases.py"
    "zeniba_net_experiment.py"
    # K02: bench modules of P04, P05 and P08. No shipped path imports them.
    # They made room in the firmware partition.
    "zeniba_experiment.py"
    "zeniba_p05.py"
    "zeniba_p08_apps.py"
    "zeniba_p08_trace.py"
  ];

  image = renamed.overrideAttrs (old: {
    # No seed: a CI job that only runs this image need not build V1 for it.
    objectSeed = null;
    passthru = old.passthru // {
      inherit netRuntime netRuntimeLib renamed;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS N45: the native network service replaces the V1 Python
      # service in this image only.
      #
      # The runtime include and the Rust library name the wired copies.
      inc=$(grep -o 'include(/nix/store/[^)]*/micropython.cmake)' $board/usermodules.cmake \
        | while read -r l; do d=''${l#include(}; d=''${d%/micropython.cmake)}; \
            if [ -e "$d/zeniba_runtime.c" ]; then echo "$l"; fi; done)
      test "$(printf '%s\n' "$inc" | grep -c .)" -eq 1
      substituteInPlace $board/usermodules.cmake --replace-fail "$inc" \
        "include(${netRuntime}/runtime/micropython.cmake)"
      substituteInPlace $board/usermodules.cmake --replace-fail \
        'set(ZENIBA_RUST_LIB ${runtimeLib}/lib/libzenibaos.a)' \
        'set(ZENIBA_RUST_LIB ${netRuntimeLib}/lib/libzenibaos.a)'
      grep -qF 'set(ZENIBA_RUST_LIB ${netRuntimeLib}/lib/libzenibaos.a)' $board/usermodules.cmake
      ! grep -qF '${runtimeLib}' $board/usermodules.cmake

      # The V1 C module _zeniba_net (DNS and scan) goes: the native scan.c
      # defines the same zn_scan_ symbols, and nothing else imports it.
      v1=$(grep -o 'include(/nix/store/[^)]*/micropython.cmake)' $board/usermodules.cmake \
        | while read -r l; do d=''${l#include(}; d=''${d%/micropython.cmake)}; \
            if [ -e "$d/modzeniba_net.c" ]; then echo "$l"; fi; done)
      test "$(printf '%s\n' "$v1" | grep -c .)" -eq 1
      grep -vF "$v1" $board/usermodules.cmake > usermodules.new
      cat usermodules.new > $board/usermodules.cmake
      ! grep -q 'modzeniba_net' $board/usermodules.cmake
      rm usermodules.new

      # lwIP learns to flush its DNS table for a change of interface epoch
      # (N23); resolver.c calls it.
      dns=$(find . -path '*lwip/src/core/dns.c' | head -1)
      test -n "$dns"
      lwip=$(dirname $(dirname $(dirname "$dns")))
      patch -s -p1 -d "$lwip" < ${./patches/lwip-dns-flush.patch}
      grep -q 'dns_flush_all' "$dns"

      # The cyw43 driver's wait hook raises nothing and runs no Python here:
      # its callers hold locks across the wait (zeniba_cyw43_hook.c).
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/cyw43-event-hook.patch}
      grep -q '^#define CYW43_EVENT_POLL_HOOK zeniba_cyw43_event_hook()$' micropython/extmod/cyw43_config_common.h

      # K16: a VM abort that waits for the scheduler's unlock, block devices
      # that raise nothing, and the abort itself.
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/k16-vm-abort-gate.patch}
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/k16-flash-events.patch}
      printf '%s\n' '#define MICROPY_ENABLE_VM_ABORT (1)' '#define MICROPY_PYEXEC_ENABLE_VM_ABORT (1)' >> $board/mpconfigboard.h
      # K03: 14 KiB more stack for core 0, below Python's limit.
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/k03-port-stack.patch}
      # What two cores share above the filesystem lock: relative paths on
      # littlefs, the current volume and the mount table (docs/file-access.md).
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/fs-shared-path.patch}
      # A read-only volume refuses an erase, so a late close cannot reach the volume
      # that a format put in its place (docs/file-access.md). ctfImage takes it out.
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/readonly-erase.patch}

      # K06: the receive pool holds what the receive table may keep, and
      # segments out of order have a limit. The CTF image puts its own figures
      # in front of these.
      cp ${netRuntime}/net/znet_pools.h micropython/ports/rp2/lwip_inc/znet_pools.h
      substituteInPlace micropython/ports/rp2/lwip_inc/lwipopts.h --replace-fail \
        '#include "pico/rand.h"' '#include "pico/rand.h"
      #include "znet_pools.h"'
      grep -qx '#include "znet_pools.h"' micropython/ports/rp2/lwip_inc/lwipopts.h

      # The Python orchestration the native service replaces.
      for m in ${pkgs.lib.concatStringsSep " " replacedFrozen}; do
        if [ "$m" = zeniba_net_device.py ]; then rm -f tufty2350/modules/zeniba/$m; continue; fi
        test -f tufty2350/modules/zeniba/$m
        rm tufty2350/modules/zeniba/$m
      done
      # What stays: the shell starts the service by name and the volume
      # owner tells it when /system comes and goes.
      patch -s tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/n45-shell-native-service.patch}
      patch -s tufty2350/modules/zeniba/zeniba_volumes.py < ${./patches/n45-volumes-attach.patch}
      # K09, on the N45 shell; the V1 images keep the shell without it.
      patch -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/k09-shell-tick.patch}
      patch -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_power.py < ${./patches/k09-power-message.patch}
      # K16, on the K09 shell: the stuck app and worker screens.
      patch -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/k16-shell-stuck.patch}
      # A pending launch refuses only its own reference (launch-pending-runtime.patch).
      patch -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/launch-pending-shell.patch}
      # A format stops the apps and closes their files first. ctfImage takes this one out.
      patch -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/format-stops-apps.patch}
      # Nothing that stays imports what went. Apps import zeniba_net, which
      # the worker handover (N44) gives them; the module imports above are
      # the ones that reach the V1 service. zeniba_wifi and zeniba_wifiscan are
      # native modules of the same name now.
      for m in ${pkgs.lib.concatStringsSep " " (builtins.filter (m: !(builtins.elem m [ "zeniba_net.py" "zeniba_wifi.py" "zeniba_wifiscan.py" ])) replacedFrozen)}; do
        if grep -rqE "^[[:space:]]*(import|from) ''${m%.py}( |$)" tufty2350/modules; then
          echo "$m is still imported:"; grep -rnE "^[[:space:]]*(import|from) ''${m%.py}( |$)" tufty2350/modules; false
        fi
      done
      grep -q 'import zeniba_netsvc as zn' tufty2350/modules/zeniba/zeniba_shell.py
      grep -q 'def _znet(' tufty2350/modules/zeniba/zeniba_volumes.py
      if grep -rn '_zeniba_net\|zeniba_net_device\|import zeniba_net as' tufty2350/modules/zeniba; then echo 'a frozen module still reaches the V1 service'; false; fi
    '';
    installPhase = builtins.replaceStrings [ "${runtimeLib}" ] [ "${netRuntimeLib}" ] old.installPhase;
    meta = old.meta // {
      description = "The V1 candidate with the native network service wired in (N45); an experimental image, never the default";
    };
  });

  # ---- N81: the full image ---------------------------------------------------

  # The native features that can be linked into one image together: the HTTP
  # server (N68), the WebSocket server (N72), mDNS publish and browse (N76),
  # and the portal DNS and portal binding (N77, N78). The radio binding (N52),
  # WLAN (N59), the owner lifecycle that runs on the radio binding (N80) and
  # the walk-up app (N79, which claims the radio) are NOT in this image: the
  # radio service table that znet_radio.h expects (znr_service) exists only as
  # the test bridge test/native/radio/radio_bridge.rs, and no production
  # service or Rust FFI for claim and mode is written. Linking znet_wlan.c
  # fails on the undefined znw_port_now_ms. Writing that service is a firmware
  # row, not a flag. The N45 runtime stays as it is; this copy appends the
  # feature sources and their compile definitions. The feature flags are the
  # image's own (modznet.c reads them); the test macros ZNHT_TEST, ZND_TEST and
  # ZNR_TEST_HEADER are left out.
  netFullRuntime = pkgs.runCommand "netnative-n81-runtime" { } ''
    mkdir -p "$out"
    cp -r ${netRuntime}/runtime ${netRuntime}/net "$out/"
    chmod -R u+w "$out"
    cat >> "$out/runtime/micropython.cmake" <<'CMAKE'

# ZenibaOS N81: the full feature set, one image (without the radio binding).
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/znet_http_server.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_ws.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_portal.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_discovery.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/mdns_publish.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/mdns_browse.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/portal_dns.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/ap.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/multicast.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_listen.c
)
target_compile_definitions(usermod_zeniba INTERFACE
    ZNET_WITH_HTTP_SERVER ZNET_WITH_WS ZNET_WITH_PORTAL ZNET_WITH_DISCOVERY
    LWIP_MDNS_SEARCH=1)
# The qstr pass (py/mkrules.cmake) preprocesses the usermod sources with
# MICROPY_CPP_DEF_EXTRA only, not with the interface definitions above, so the
# same definitions must be listed there for its module tables to see them.
list(APPEND MICROPY_CPP_DEF_EXTRA
    ZNET_WITH_HTTP_SERVER ZNET_WITH_WS ZNET_WITH_PORTAL ZNET_WITH_DISCOVERY
    LWIP_MDNS_SEARCH=1)
# The HTTP server flags item.tr, item.ctx and item.listener as maybe-uninitialized
# at -O, in close_pending_listeners: item is set on the path that sets have, and
# the image builds with -Werror. The source is unchanged here (a firmware row can
# initialise item); the warning is only downgraded for this one file.
set_source_files_properties(''${CMAKE_CURRENT_LIST_DIR}/znet_http_server.c PROPERTIES
    COMPILE_OPTIONS "-Wno-error=maybe-uninitialized")
CMAKE
  '';

  # The runtime library with the HTTP server, WebSocket and portal FFI
  # enabled as well (ffi/mod.rs gates each on its own cfg).
  netFullRuntimeLib = netRuntimeLib.overrideAttrs (old: {
    pname = "zenibaos-runtime-net-full-${rustTarget}";
    buildPhase =
      assert pkgs.lib.hasInfix "-- --cfg zeniba_net_service\n" old.buildPhase;
      builtins.replaceStrings
        [ "-- --cfg zeniba_net_service\n" ]
        [ "-- --cfg zeniba_net_service --cfg zeniba_http_server --cfg zeniba_ws --cfg zeniba_portal\n" ]
        old.buildPhase;
  });

  # The full image: the N45 image with the full runtime and library. The lwIP
  # tree takes the two mDNS patches that the discovery harness stages (N74,
  # N75). Nothing else of the N45 image changes.
  fullImage = image.overrideAttrs (old: {
    objectSeed = image.objects;
    passthru = old.passthru // {
      inherit netFullRuntime netFullRuntimeLib;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS N81: the full feature set.
      substituteInPlace $board/usermodules.cmake --replace-fail \
        "include(${netRuntime}/runtime/micropython.cmake)" \
        "include(${netFullRuntime}/runtime/micropython.cmake)"
      substituteInPlace $board/usermodules.cmake --replace-fail \
        'set(ZENIBA_RUST_LIB ${netRuntimeLib}/lib/libzenibaos.a)' \
        'set(ZENIBA_RUST_LIB ${netFullRuntimeLib}/lib/libzenibaos.a)'
      grep -qF 'set(ZENIBA_RUST_LIB ${netFullRuntimeLib}/lib/libzenibaos.a)' $board/usermodules.cmake
      grep -qF '${netFullRuntime}/runtime/micropython.cmake' $board/usermodules.cmake
      ! grep -qF '${netRuntime}/runtime/micropython.cmake' $board/usermodules.cmake

      lwipmdns=$(find . -path '*lwip/src/apps/mdns/mdns.c' | head -1)
      test -n "$lwipmdns"
      lwip=$(dirname $(dirname $(dirname $(dirname "$lwipmdns"))))
      patch -s -p1 --fuzz=0 -d "$lwip" < ${./patches/lwip-mdns-pending.patch}
      patch -s -p1 --fuzz=0 -d "$lwip" < ${./patches/lwip-mdns-search.patch}
    '';
    installPhase = builtins.replaceStrings [ "${netRuntimeLib}" ] [ "${netFullRuntimeLib}" ] old.installPhase;
    meta = old.meta // {
      description = "The native image with every feature enabled together (N81); an experimental image, never the default";
    };
  });

  # ---- CTF11: the HTTP subset image ------------------------------------------

  # The N45 runtime plus the HTTP server (N68) and nothing else of the full
  # image: no WebSocket, mDNS, portal, discovery or radio source. The server
  # binding needs a transport, which no other image has: ctf/znet_http_lwip.c
  # binds it to the lwIP leaves, and two patches call it from the network
  # service and the supervisor's Stop. They apply to this copy only, so the
  # N45 and full images and their derivations do not move.
  ctfRuntime = pkgs.runCommand "netnative-ctf11-runtime" { nativeBuildInputs = [ pkgs.patch ]; } ''
    mkdir -p "$out"
    cp -r ${netRuntime}/runtime ${netRuntime}/net "$out/"
    chmod -R u+w "$out"
    # DELIBERATE EXCEPTION, 26 December 2026: this image goes without the fix for
    # a scan or a soft reset while the network service does not run, so that it
    # stays the image that was tested for 40C3. Here a saved app that scans in
    # start() stops the badge at boot. After Sleep it can stop the badge as well,
    # or leave every later scan busy (docs/network-native-reference.md). After
    # 40C3, delete this block, the patch and its use in the run.sh of the
    # ctf_radio and http_transport tests, and record the new digest of the CTF
    # image.
    patch -R -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$out" < ${./patches/scan-before-service.patch}
    ! grep -q 'ready()' "$out/net/scan_service.c"
    ! grep -q 'zn_scansvc_open\|ZENIBA_SLOT_WORKER' "$out/runtime/zeniba_net_service.c"
    # DELIBERATE EXCEPTION, 26 December 2026: this image goes without the lock
    # around FatFs and littlefs, so that it stays the image that was tested for
    # 40C3. HOME while a worker loads can fail the load here and can damage memory
    # (docs/file-access.md). After 40C3, delete this block and record the new
    # digest of the CTF image. ctfImage has a second block, for MicroPython.
    sed -i '/^# ZenibaOS filesystem lock/,$d' "$out/runtime/micropython.cmake"
    rm "$out/runtime/zeniba_fs_guard.c"
    ! grep -q 'fs_guard\|wrap=f_open' "$out/runtime/micropython.cmake"
    cp ${./ctf/znet_http_lwip.c} "$out/runtime/znet_http_lwip.c"
    cp ${./ctf/znet_http_lwip.h} "$out/runtime/znet_http_lwip.h"
    for p in ${./patches/ctf11-service-http.patch} ${./patches/ctf11-runtime-http.patch}; do
      patch -s -p3 --fuzz=0 --no-backup-if-mismatch -d "$out/runtime" < "$p"
    done
    # CTF12: the access point of the game. ctf/znet_ctf_radio.c hands the radio
    # from the station of the network service to the radio runtime and back.
    cp ${./ctf/znet_ctf_radio.c} "$out/runtime/znet_ctf_radio.c"
    cp ${./ctf/znet_ctf_radio.h} "$out/runtime/znet_ctf_radio.h"
    cp ${./ctf/znet_ctf_guard.c} "$out/runtime/znet_ctf_guard.c"
    cp ${./ctf/znet_ctf_guard.h} "$out/runtime/znet_ctf_guard.h"
    for p in ${./patches/ctf12-service-radio.patch} ${./patches/ctf12-runtime-radio.patch}; do
      patch -s -p3 --fuzz=0 --no-backup-if-mismatch -d "$out/runtime" < "$p"
    done
    # CTF16: UDP on that access point, znet.udp_listen().
    cp ${./ctf/znet_ctf_udp.c} "$out/runtime/znet_ctf_udp.c"
    cp ${./ctf/znet_ctf_udp.h} "$out/runtime/znet_ctf_udp.h"
    for p in ${./patches/ctf16-service-udp.patch} ${./patches/ctf16-runtime-udp.patch}; do
      patch -s -p3 --fuzz=0 --no-backup-if-mismatch -d "$out/runtime" < "$p"
    done
    test "$(grep -c '^ *znu_owner_stopped(cmd->slot, ' "$out/runtime/zeniba_runtime.c")" -eq 2
    for call in 'znu_start();' 'znu_stop();' 'znu_step(now);' 'znu_interface(epoch, address);'; do
      sed 's/^ *//' "$out/runtime/zeniba_net_service.c" | grep -xF "$call" > /dev/null
    done
    # Every caller duty that znet_radio_lifecycle.h lists has its call.
    for call in 'znrc_start(&radio_port);' 'znrc_stop();' 'znrc_step();'; do
      test "$(sed 's/^ *//' "$out/runtime/zeniba_net_service.c" | grep -cxF "$call")" -eq 1
    done
    for call in znr_lifecycle_boot znr_lifecycle_resume znr_lifecycle_quiesce \
      znr_lifecycle_poll znr_radio_service_step; do
      test "$(grep -c "$call(" "$out/runtime/znet_ctf_radio.c")" -eq 1
    done
    # Every caller duty that znet_http_server.h lists has its call.
    test "$(grep -c '^ *znht_owner_stopped(cmd->slot, ' "$out/runtime/zeniba_runtime.c")" -eq 2
    test "$(grep -c '^    znht_owner_stopped(' "$out/runtime/zeniba_net_service.c")" -eq 1
    for call in 'znhl_start(&http);' 'znhl_stop(mp_hal_ticks_ms());' 'znhl_step(now);' \
      'znhl_interface(S.epoch, address);' 'znht_reset();'; do
      sed 's/^ *//' "$out/runtime/zeniba_net_service.c" | grep -xF "$call" > /dev/null
    done
    cat >> "$out/runtime/micropython.cmake" <<'CMAKE'

# ZenibaOS CTF11: the HTTP server and its lwIP transport.
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/znet_http_server.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_http_lwip.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/tcp_listen.c
)
target_compile_definitions(usermod_zeniba INTERFACE ZNET_WITH_HTTP_SERVER ZNHT_ANSWER_DEADLINE)
# For the qstr pass and for the one downgraded warning, see netFullRuntime.
list(APPEND MICROPY_CPP_DEF_EXTRA ZNET_WITH_HTTP_SERVER)
set_source_files_properties(''${CMAKE_CURRENT_LIST_DIR}/znet_http_server.c PROPERTIES
    COMPILE_OPTIONS "-Wno-error=maybe-uninitialized")

# ZenibaOS CTF12: the access point's radio runtime. The definitions hold for the
# whole image: the adapter, the Settings service and the driver must agree.
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_dispatch.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_service.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_board.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_runtime.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_lifecycle.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_radio_admission.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_saved_join.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_ctf_radio.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_ctf_guard.c
    ''${CMAKE_CURRENT_LIST_DIR}/znet_ctf_udp.c
    ''${CMAKE_CURRENT_LIST_DIR}/../net/ap.c
)
target_include_directories(usermod_zeniba INTERFACE ''${MICROPY_DIR}/shared/netutils)
target_compile_definitions(usermod_zeniba INTERFACE
    ZNET_WITH_RADIO ZNR_RADIO_LIFECYCLE=1 ZNR_HOTSPOT_ONLY=1 ZRB_STOCK_AP_DHCP_OFF=1)
list(APPEND MICROPY_CPP_DEF_EXTRA
    ZNET_WITH_RADIO ZNR_RADIO_LIFECYCLE=1 ZNR_HOTSPOT_ONLY=1 ZRB_STOCK_AP_DHCP_OFF=1)
CMAKE
  '';

  # CTF20: how the CTF image's Rust library is built. For size, as one unit
  # with link-time optimization. The other images keep Cargo.toml's profile.
  # With one unit the Wi-Fi calls also need less stack than there. "z" would
  # save 4 KB more and needs more stack (docs/ctf-flash.md).
  ctfRustProfile = {
    CARGO_PROFILE_RELEASE_OPT_LEVEL = "s";
    CARGO_PROFILE_RELEASE_CODEGEN_UNITS = "1";
    CARGO_PROFILE_RELEASE_LTO = "fat";
  };

  # The runtime library with the HTTP server and radio FFI and no other
  # optional one.
  # CTF20: built with that profile, which holds for this library only.
  ctfRuntimeLib = netRuntimeLib.overrideAttrs (old: ctfRustProfile // {
    pname = "zenibaos-runtime-net-ctf-${rustTarget}";
    buildPhase =
      assert pkgs.lib.hasInfix "-- --cfg zeniba_net_service\n" old.buildPhase;
      builtins.replaceStrings
        [ "-- --cfg zeniba_net_service\n" ]
        [ "-- --cfg zeniba_net_service --cfg zeniba_http_server --cfg zeniba_radio_ffi\n" ]
        old.buildPhase;
  });

  # CTF20: the frozen Python that nothing in this image reaches. An app never
  # sees a frozen module, so only the firmware's own Python and the console
  # could. ctf/frozen.py follows the imports of what stays and fails the build
  # when a module here is needed or when one comes back. docs/ctf-flash.md
  # lists them.
  ctfUnfrozen = [
    # The vendor's launcher library and helpers. badgeware needs the vendor's
    # display module, which no ZenibaOS image has.
    "common/badgeware"
    "common/board.py"
    "common/easing.py"
    "common/fetch.py"
    "common/lsm6ds3.py"
    "common/pimoroni.py"
    "common/qwstpad.py"
    "common/screenshot.py"
    "common/secrets.py"
    "common/wifi.py"
    "python/hardware_test.py"
  ];
  # The manifest without micropython-lib and asyncio.
  ctfManifest = pkgs.writeText "manifest.py" ''
    # ZenibaOS CTF20: the rp2 module, the vendor's two folders as far as they
    # are left, and the firmware's own modules.
    freeze("$(PORT_DIR)/modules", "rp2.py")
    freeze("../modules/python/")
    freeze("../modules/common/")
    freeze("../modules/zeniba/")
  '';

  # The N45 image with that runtime and library under its own board name,
  # version and file names, so neither the image nor a running badge can be
  # taken for the netnative candidate.
  ctfImage = image.overrideAttrs (old: {
    pname = "tufty2350-zeniba-ctf";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-ctf-20261223.1";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-ctf-20261223.1";
    objectSeed = image.objects;
    passthru = old.passthru // {
      inherit ctfRuntime ctfRuntimeLib;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS CTF11: the HTTP subset.
      substituteInPlace $board/usermodules.cmake --replace-fail \
        "include(${netRuntime}/runtime/micropython.cmake)" \
        "include(${ctfRuntime}/runtime/micropython.cmake)"
      substituteInPlace $board/usermodules.cmake --replace-fail \
        'set(ZENIBA_RUST_LIB ${netRuntimeLib}/lib/libzenibaos.a)' \
        'set(ZENIBA_RUST_LIB ${ctfRuntimeLib}/lib/libzenibaos.a)'
      # DELIBERATE EXCEPTION, 26 December 2026: this image goes without the lock
      # of FatFs and littlefs (ctfRuntime) and so without what belongs to it above
      # the libraries (docs/file-access.md). After 40C3, delete this block too.
      patch -R -s -p1 --fuzz=0 -d micropython < ${./patches/fs-shared-path.patch}
      ! grep -q ZenibaOS micropython/extmod/vfs.c micropython/extmod/vfs_lfs*.c
      ! grep -qF -e '${netRuntime}/' -e '${netRuntimeLib}/' $board/usermodules.cmake
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS netnative)"|"Pimoroni Tufty 2350 (ZenibaOS CTF)"|' $board/mpconfigboard.h
      grep -q '"Pimoroni Tufty 2350 (ZenibaOS CTF)"' $board/mpconfigboard.h

      # ZenibaOS CTF12: one way to start an access point, and one DHCP server.
      # The driver starts it with WPA2 only and after a hook that checks the radio
      # (ctf/znet_ctf_radio.c), and it starts no DHCP server at all.
      # Python has no access point interface and no raw driver call.
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/n50-ap-dhcp-server.patch}
      patch -s -p1 --fuzz=0 -d micropython < ${./patches/ctf12-network-cyw43.patch}
      patch -s -p1 --fuzz=0 -d micropython/lib/cyw43-driver < ${./patches/ctf12-cyw43-ap.patch}
      ! grep -q 'dhcp_server_init' micropython/lib/cyw43-driver/src/*.c

      # ZenibaOS CTF12: lwIP's pools and heap of this image alone.
      cp ${./ctf/znet_ctf_lwip.h} micropython/ports/rp2/lwip_inc/znet_ctf_lwip.h
      substituteInPlace micropython/ports/rp2/lwip_inc/lwipopts.h --replace-fail \
        '#include "pico/rand.h"' '#include "pico/rand.h"
      #include "znet_ctf_lwip.h"'
      grep -qx '#include "znet_ctf_lwip.h"' micropython/ports/rp2/lwip_inc/lwipopts.h
      # ZenibaOS CTF20: leave out the frozen Python that nothing reaches. The
      # manifest must still be the one that ctfManifest was made from.
      for m in ${pkgs.lib.concatStringsSep " " ctfUnfrozen}; do
        test -e tufty2350/modules/$m
        rm -r tufty2350/modules/$m
      done
      test "$(tr -d '\r' < $board/manifest.py | grep -E '^[a-z]')" = 'require("bundle-networking")
      require("urllib.urequest")
      require("umqtt.simple")
      require("aioble")
      freeze("$(PORT_DIR)/modules", "rp2.py")
      include("$(MPY_DIR)/extmod/asyncio")
      require("datetime")
      freeze("../modules/python/")
      freeze("../modules/common/")
      freeze("../modules/zeniba/")'
      cp ${ctfManifest} $board/manifest.py

      # ZenibaOS CTF19: freeze the store and the mailbox and attach them.
      ${pkgs.lib.concatMapStrings (m: ''
        test ! -e tufty2350/modules/zeniba/${baseNameOf m}
        install -m644 ${m} tufty2350/modules/zeniba/${baseNameOf m}
      '') ctf.modules}
      # DELIBERATE EXCEPTION, 26 December 2026: this image goes without the
      # change to the two formats, in the shell and in MicroPython, so that it
      # stays the image that was tested for 40C3. After 40C3, delete this block and
      # record the new digest. These build the CTF shell from lists of patches of
      # their own, and then need format-stops-apps.patch as well:
      # tests/ctf/image.nix, tests/citizen/inbox.nix and tools/sim/smoke.nix
      # (ctfScreens). Then correct experiment/netnative/README.md,
      # docs/file-access.md and docs/launcher.md.
      patch -R -s --fuzz=0 --no-backup-if-mismatch tufty2350/modules/zeniba/zeniba_shell.py < ${./patches/format-stops-apps.patch}
      patch -R -s -p1 --fuzz=0 -d micropython < ${./patches/readonly-erase.patch}
      ! grep -q ZenibaOS micropython/extmod/vfs_blockdev.c
      ${ctf.patchShell "tufty2350/modules/zeniba/zeniba_shell.py"}
    '';
    # The sources and the built-in names go beside the image, so that the
    # check can plant defects in a copy.
    installPhase =
      builtins.replaceStrings
        [
          "zenibaos-netnative"
          "${netRuntimeLib}"
          "runHook preInstall\n"
        ]
        [
          "zenibaos-ctf"
          "${ctfRuntimeLib}"
          ''
            runHook preInstall
            frozen=$out/share/zenibaos/frozen
            mkdir -p $frozen
            cp -R tufty2350/modules/{python,common,zeniba}/. micropython/ports/rp2/modules/rp2.py $frozen/
            find $frozen -type f ! -name '*.py' -delete
            grep -oE 'MP_ROM_QSTR\(MP_QSTR_\w+\)' build-tufty/genhdr/moduledefs.h \
              | sed 's/.*MP_QSTR_//;s/)//' | sort -u > $out/share/zenibaos/builtins.txt
            python3 -I ${./ctf/frozen.py} --sources $frozen --builtins $out/share/zenibaos/builtins.txt \
              --mpy build-tufty/frozen_mpy
          ''
        ]
        old.installPhase;
    meta = old.meta // {
      description = "The native image with the HTTP server, the access point and the CTF's store and mailbox (CTF11, CTF12, CTF19); an experimental image, never the default";
    };
  });

  # ---- TEST ONLY: the CTF image with the parser's arena back ------------------

  # The CTF image without the candidate's hf16-parse-arena.patch. It shows that the emulator's
  # smoke check catches the boot freeze (tools/sim/README.md). Nothing depends
  # on it, and CI does not build it.
  ctfArenaImage = ctfImage.overrideAttrs (old: {
    pname = "tufty2350-zeniba-ctf-test-parse-arena";
    postUnpack = old.postUnpack + ''

      # TEST ONLY: the arena again, and a board name that says so.
      patch -R -s -p1 --fuzz=0 -d micropython < ${../candidate/patches/hf16-parse-arena.patch}
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS CTF)"|"Pimoroni Tufty 2350 (ZenibaOS CTF TEST parse arena)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS CTF TEST parse arena' $board/mpconfigboard.h
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-ctf" ] [ "zenibaos-ctf-test-parse-arena" ] old.installPhase;
    meta = old.meta // {
      description = "TEST ONLY: the CTF image with the parser's arena back, which freezes at boot; for the emulator's smoke check";
    };
  });

  # ---- TEST ONLY: a network shutdown that never returns ----------------------

  # The bench uses this image to prove that the watchdog cover of the network
  # shutdown (firmware/runtime/zeniba_net_cover.h) reboots the badge from a
  # soft reset, Sleep and USB disk mode. Every covered shutdown records the
  # step "test stall" and spins. The switch is the compile definition
  # ZNC_TEST_STUCK_SHUTDOWN, set only in this runtime copy: no other image
  # compiles the stall, nothing can turn it on at run time, and no default or
  # release package depends on this one. serviceLink checks that the normal
  # and full images do not contain it. Never flash it for anything but that
  # bench run.
  stuckShutdownRuntime = pkgs.runCommand "netnative-test-stuck-shutdown-runtime" { } ''
    mkdir -p "$out"
    cp -r ${netRuntime}/runtime ${netRuntime}/net "$out/"
    chmod -R u+w "$out"
    cat >> "$out/runtime/micropython.cmake" <<'CMAKE'

# TEST ONLY (tufty2350-netnative-test-stuck-shutdown): every covered network
# shutdown stalls inside the watchdog cover.
target_compile_definitions(usermod_zeniba INTERFACE ZNC_TEST_STUCK_SHUTDOWN)
CMAKE
  '';

  stuckShutdownImage = image.overrideAttrs (old: {
    pname = "tufty2350-zeniba-netnative-test-stuck-shutdown";
    objectSeed = image.objects;
    passthru = old.passthru // {
      inherit stuckShutdownRuntime;
    };
    postUnpack = old.postUnpack + ''

      # TEST ONLY: the stuck network shutdown, and a board name that says so.
      substituteInPlace $board/usermodules.cmake --replace-fail \
        "include(${netRuntime}/runtime/micropython.cmake)" \
        "include(${stuckShutdownRuntime}/runtime/micropython.cmake)"
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS netnative)"|"Pimoroni Tufty 2350 (ZenibaOS netnative TEST stuck shutdown)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS netnative TEST stuck shutdown' $board/mpconfigboard.h
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-netnative" ] [ "zenibaos-netnative-test-stuck-shutdown" ]
        old.installPhase;
    meta = old.meta // {
      description = "TEST ONLY: the native image with a network shutdown that never returns, for the watchdog cover bench run";
    };
  });

  # ---- TEST ONLY: an injected Rust panic (K11) -------------------------------

  # The bench image of panic recovery: the module _zeniba_panic_test and the
  # Rust function it calls exist in this runtime copy and library alone.
  # serviceLink and fullServiceLink check that the normal, full, CTF and stuck-shutdown images have neither.
  panicTestRuntime = pkgs.runCommand "netnative-test-panic-runtime" { } ''
    mkdir -p "$out"
    cp -r ${netRuntime}/runtime ${netRuntime}/net "$out/"
    chmod -R u+w "$out"
    cp ${./panic/zeniba_panic_test.c} "$out/runtime/zeniba_panic_test.c"
    cat >> "$out/runtime/micropython.cmake" <<'CMAKE'

# TEST ONLY (tufty2350-netnative-test-panic): an injected Rust panic.
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_panic_test.c
)
CMAKE
  '';

  panicTestLib = netRuntimeLib.overrideAttrs (old: {
    pname = "zenibaos-runtime-net-test-panic-${rustTarget}";
    buildPhase =
      assert pkgs.lib.hasInfix "net_native,panic_record " old.buildPhase;
      assert pkgs.lib.hasInfix "(zeniba_sv_|znx_)/" old.buildPhase;
      builtins.replaceStrings
        [ "net_native,panic_record " "(zeniba_sv_|znx_)/" ]
        [ "net_native,panic_test " "(zeniba_sv_|znx_|zeniba_panic_test_inject$)/" ]
        old.buildPhase;
  });

  panicTestImage = image.overrideAttrs (old: {
    pname = "tufty2350-zeniba-netnative-test-panic";
    objectSeed = image.objects;
    postUnpack = old.postUnpack + ''

      # TEST ONLY: the panic injector, and a board name that says so.
      substituteInPlace $board/usermodules.cmake --replace-fail \
        "include(${netRuntime}/runtime/micropython.cmake)" \
        "include(${panicTestRuntime}/runtime/micropython.cmake)"
      substituteInPlace $board/usermodules.cmake --replace-fail \
        'set(ZENIBA_RUST_LIB ${netRuntimeLib}/lib/libzenibaos.a)' \
        'set(ZENIBA_RUST_LIB ${panicTestLib}/lib/libzenibaos.a)'
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS netnative)"|"Pimoroni Tufty 2350 (ZenibaOS netnative TEST Rust panic)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS netnative TEST Rust panic' $board/mpconfigboard.h
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-netnative" "${netRuntimeLib}" ]
        [ "zenibaos-netnative-test-panic" "${panicTestLib}" ]
        old.installPhase;
    meta = old.meta // {
      description = "TEST ONLY: the native image with an injected Rust panic, for the K11 bench run";
    };
  });

  # N46 wiring negative test (a): a netnative-only different lwIP input
  # injected through an env attribute on the image derivation, not through
  # src. The shared src still carries the pinned lwIP, so the pin itself is
  # present; the extra input must fail the input-set allow-list rule only.
  lwipPinMutantSrc = pkgs.runCommand "lwip-pin-override-source" { } ''
    mkdir -p "$out"
    echo "netnative-only lwIP input override for the N46 wiring test" > "$out/README"
  '';
  lwipPinMutantImage = image.overrideAttrs (old: {
    ZENIBA_LWIP_OVERRIDE = "${lwipPinMutantSrc}";
  });
  lwipPinMutantInputs = pkgs.writeText "mutant-lwip-inputs.txt"
    (imageInputSet lwipPinMutantImage);

  # N46 wiring negative test (h): a same-named lwip-dns-flush.patch with
  # different content. The input allow-list matches its store name but pins
  # its plain SHA-256, so only the content-hash rule may fail.
  lwipContentMutantPatch = pkgs.writeText "lwip-dns-flush.patch"
    (builtins.readFile ./patches/lwip-dns-flush.patch
      + "\n# N46 wiring test: extra hunk changes the patch content\n");

  # N46 wiring negative test (b): an un-allow-listed patch file added via
  # the derivation's patches list. It shows up as a netnative-only input
  # source and must fail only the input-set allow-list rule.
  patchesAttrMutantPatch = pkgs.writeText "evil-patches-attr.patch" ''
    --- a/src/core/dns.c
    +++ b/src/core/dns.c
    @@ -1 +1 @@
    -/* placeholder */
    +/* N46 wiring test: un-allow-listed patches attribute file */
  '';
  patchesAttrMutantImage = image.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ patchesAttrMutantPatch ];
  });
  patchesAttrMutantInputs = pkgs.writeText "mutant-patches-attr-inputs.txt"
    (imageInputSet patchesAttrMutantImage);

  # N46 wiring negative test (c): an added postPatch line touching a
  # dependency tree. It is caught by the all-attribute exact diff and must
  # fail only the added-line allow-list rule.
  postPatchMutantImage = image.overrideAttrs (old: {
    postPatch = (old.postPatch or "") + ''
      sed -i 's|dns_flush_all|dns_flush_all|' micropython/lib/lwip/src/core/dns.c
    '';
  });
  postPatchMutantAttrs = drvAttrsForImage "postpatch-mutant" postPatchMutantImage;

  # N46 wiring negative test (e): a list-valued flags attribute adds one
  # line. The all-attribute diff must see list elements too and fail only
  # the added-line allow-list rule.
  listAttrMutantImage = image.overrideAttrs (old: {
    cmakeFlags = (old.cmakeFlags or [ ]) ++ [ "-DZENIBA_N46_UNLISTED=ON" ];
  });
  listAttrMutantAttrs = drvAttrsForImage "list-attr-mutant" listAttrMutantImage;

  # N46 wiring negative test (f): an added $mp/... shell alias edit line.
  # It has no dependency-path marker resolution in rule B any more, so it
  # must fail only the exact added-line allow-list rule.
  aliasMutantImage = image.overrideAttrs (old: {
    postPatch = (old.postPatch or "") + ''
      sed -i 's|foo|bar|' $mp/ports/rp2/main.c
    '';
  });
  aliasMutantAttrs = drvAttrsForImage "alias-mutant" aliasMutantImage;
  netnativeInputSet = pkgs.writeText "netnative-input-set.txt" (imageInputSet image);
  candidateInputSet = pkgs.writeText "candidate-input-set.txt" (imageInputSet cand);
  netnativeAttrs = drvAttrsForImage "netnative" image;
  candidateAttrs = drvAttrsForImage "candidate" cand;

  # N81: the full-image audit, tufty2350-netnative-full. It runs the audit's
  # unit tests, then the full checks on the full image. Two real-artifact
  # mutants must fail: the N45 image in the full image's place (no feature
  # symbol is linked), and the full image's map with 1 KiB more WebSocket
  # static SRAM (the pinned measurement changes).
  fullCheck =
    pkgs.runCommand "check-tufty2350-netnative-full"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.python3
        ];
      }
      ''
        ${auditParts}
        unit_tests() {
          python3 -I ${./test/audit/test_audit.py} --audit ${./audit.py} > audit-tests.txt \
            || { cat audit-tests.txt; exit 1; }
        }
        full_audit() {
        python3 -I ${./audit.py} --full --full-image ${fullImage} --image ${image} \
          --candidate ${cand} --source ${image.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --out full-out > full-out.txt 2>&1 \
          || { cat full-out.txt; exit 1; }
        cat full-out.txt
        python3 -I ${./fs_guard.py} ${fullImage}/zenibaos-netnative.{dis,elf,elf.map} > fs-guard.txt \
          || { cat fs-guard.txt; exit 1; }
        }
        feature_mutant() {
        if python3 -I ${./audit.py} --full --full-image ${image} --image ${image} \
          --candidate ${cand} --source ${image.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --out mutant-features > mutant-features.txt 2>&1; then
          echo "the N45 image passed as the full image"; cat mutant-features.txt; exit 1
        fi
        grep -qx 'FAIL  full: HTTP server reply is linked  symbol znx_http_server_reply' mutant-features.txt
        }
        ws_mutant() {
        mkdir mutant-map
        cp ${fullImage}/zenibaos-netnative.uf2 ${fullImage}/zenibaos-netnative.elf mutant-map/
        cat ${fullImage}/zenibaos-netnative.elf.map > mutant-map/zenibaos-netnative.elf.map
        printf ' .bss           0x20000000      0x400 mutant/znet_ws.c.o\n' >> mutant-map/zenibaos-netnative.elf.map
        if python3 -I ${./audit.py} --full --full-image mutant-map --image ${image} \
          --candidate ${cand} --source ${image.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --out mutant-ws > mutant-ws.txt 2>&1; then
          echo "1 KiB more WebSocket SRAM passed the full-image audit"; cat mutant-ws.txt; exit 1
        fi
        grep -q '^FAIL  full: ws_static is the pinned measurement' mutant-ws.txt
        }
        part unit_tests
        part full_audit
        part feature_mutant
        part ws_mutant
        finish_parts
        mkdir "$out"
        cp audit-tests.txt full-out.txt "$out/"
        cp full-out/report.txt "$out/full-report.txt"
        cp full-out/budget.txt "$out/full-budget.txt"
        cp full-out/picotool.txt "$out/full-picotool.txt"
        cp mutant-features.txt "$out/mutant-features.txt"
        cp mutant-ws.txt "$out/mutant-ws.txt"
      '';

  # An audit check runs every part, so a failing part (a size pin, say) cannot
  # hide the result of a later one. Each part runs under errexit in its own
  # subshell; finish_parts fails the build if any of them failed.
  auditParts = ''
    failed=
    part() {
      echo "=== $1"
      set +e
      (set -e; "$1")
      status=$?
      set -e
      [ "$status" -eq 0 ] || { echo "=== $1 failed"; failed="$failed $1"; }
    }
    finish_parts() {
      [ -z "$failed" ] || { echo "failed parts:$failed"; exit 1; }
    }
  '';

  # The audit of the access point (CTF12), with its stack reader beside it.
  # ctf/stack.py also reads the station image (K03).
  # The CTF image's lwIP options and the pool rule it includes (K06), side by
  # side as in the image.
  ctfLwip = pkgs.runCommand "netnative-ctf-lwip" { } ''
    mkdir "$out"
    cp ${./ctf/znet_ctf_lwip.h} "$out/znet_ctf_lwip.h"
    cp ${../../firmware/net/znet_pools.h} "$out/znet_pools.h"
  '';

  ctfAudit = fs.toSource {
    root = ./ctf;
    fileset = fs.unions [
      ./ctf/ap.py
      ./ctf/stack.py
      ./ctf/stack_natives.py
    ];
  };

  # K03: the guard below core 0's stack on QEMU's Cortex-M33, with planted
  # defects (test/stack_guard/run.sh).
  # K16: the hold and worker timing, the reboot record, and a real VM abort on
  # the unix port.
  stuckAppTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-stuck-app-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/stuck
        ./test/native/unix-variant
        ./test/native/shutdown_cover/fakehw
        ./stuck
        ./patches/k16-vm-abort-gate.patch
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/stuck/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/stuck" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in stuck_and_caught responsive_long_press release native_reboot spans timer_wrap worker record \
        abort_loop abort_after_caught_interrupt abort_deferred_while_locked scheduled_span_balanced usable_after_abort; do
        grep -qx "case $c: ok" test-log
      done
      grep -qx 'vm_abort: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 13
      test "$(tail -n 1 test-log)" = "stuck app tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # The lock around FatFs and littlefs on the unix port with threads: every
  # call of both filesystems, two cores at once, an exception, a callback and
  # a VM abort in the middle of a call. Then what the cores share above the lock
  # (patches/fs-shared-path.patch). 25 mutants.
  fsGuardTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-fs-guard-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/fs_guard
        ./test/native/stuck/usermod
        ./stuck
        ./test/native/unix-variant
        ./patches/k16-vm-abort-gate.patch
        ./patches/fs-shared-path.patch
        ../../firmware/runtime/zeniba_fs_guard.c
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/fs_guard/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/fs-guard" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in held exclusive_fat exclusive_lfs nested exception interrupt callback_waits abort_waits core1_scheduler paths rename busy cwd cwd_race cwd_volume mounts memory both_work collect plain_names; do
        grep -qx "case $c: ok" test-log
      done
      grep -qx 'fs_guard: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 25
      test "$(tail -n 1 test-log)" = "filesystem lock tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  stackGuardTests =
    pkgs.runCommand "check-netnative-stack-guard"
      {
        nativeBuildInputs = [
          pkgs.gcc-arm-embedded
          pkgs.qemu
        ];
      }
      ''
        bash ${./test/stack_guard}/run.sh ${./stack}/zeniba_stack_guard.c work > test-log || { cat test-log; exit 1; }
        cat test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  # CTF11: the HTTP subset image against the N45 image and the V1 candidate.
  # Three mutants must fail: the N45 image and the full image under the CTF
  # file names, and a map with 1 KiB more HTTP server SRAM.
  # CTF12: ctf/ap.py on this image, and on the others for none of its access point. A
  # frame of 4,000 bytes in the DHCP server must fail, and so must an open call
  # through a pointer.
  # CTF20: the frozen sources of the image with ctf/frozen.py, and six defects in a
  # copy.
  ctfCheck =
    pkgs.runCommand "check-tufty2350-ctf"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.python3
        ];
      }
      ''
        ${auditParts}
        unit_tests() {
          python3 -I ${./test/audit/test_audit.py} --audit ${./audit.py} > audit-tests.txt \
            || { cat audit-tests.txt; exit 1; }
        }
        ap_tests() {
          python3 -I ${./test/audit/test_ap.py} --ctf ${ctfAudit} > ap-tests.txt || { cat ap-tests.txt; exit 1; }
        }
        audit() {
          python3 -I ${./audit.py} --ctf --ctf-image "$1" --image ${image} \
            --candidate ${cand} --source ${image.src} \
            --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
            --lwip-options ${ctfLwip}/znet_ctf_lwip.h --out "$2" > "$2.txt" 2>&1
        }
        # mutant NAME LABEL...: the audit must fail, on each of these labels.
        mutant() {
          name=$1; shift
          if audit "mutant-$name" "out-$name"; then
            echo "the CTF audit passed the mutant $name"; cat "out-$name.txt"; exit 1
          fi
          for label in "$@"; do
            grep -qF "FAIL  ctf: $label" "out-$name.txt" \
              || { echo "mutant $name: no failure of: $label"; cat "out-$name.txt"; exit 1; }
          done
        }
        ctf_audit() {
          audit ${ctfImage} ctf-out || { cat ctf-out.txt; exit 1; }
          cat ctf-out.txt
        }
        ctf_audit_mutants() {
        for f in uf2 elf elf.map; do
          install -Dm644 ${image}/zenibaos-netnative.$f mutant-n45/zenibaos-ctf.$f
          install -Dm644 ${fullImage}/zenibaos-netnative.$f mutant-full/zenibaos-ctf.$f
          install -Dm644 ${ctfImage}/zenibaos-ctf.$f mutant-map/zenibaos-ctf.$f
        done
        printf ' .bss           0x20000000      0x400 mutant/znet_http_server.c.o\n' \
          >> mutant-map/zenibaos-ctf.elf.map
        mutant n45 "the ELF carries the CTF board name" "HTTP server reply is linked" \
          "transport start is linked" "no frozen module that was left out is back" \
          "the HTTP session table is in .bss"
        # The full image has the server and no transport behind it.
        mutant full "transport start is linked" "transport step is linked" \
          "no WebSocket symbol is linked" "no mDNS symbol is linked" \
          "no portal symbol is linked" "no discovery symbol is linked" \
          "no frozen module that was left out is back" \
          "the image keeps 384 KiB free, less the stated shortfall"
        if grep -qF 'FAIL  ctf: HTTP server reply is linked' out-full.txt; then
          echo "mutant full: the audit did not find the HTTP server reply in the full image"; exit 1
        fi
        mutant map "http_static is the pinned measurement"
        test "$(grep -c '^FAIL' out-map.txt)" -eq 1
        # One byte behind the payload of the first UF2 block, which no board reads.
        for f in uf2 elf elf.map; do
          install -Dm644 ${ctfImage}/zenibaos-ctf.$f mutant-digest/zenibaos-ctf.$f
        done
        printf '\001' | dd of=mutant-digest/zenibaos-ctf.uf2 bs=1 seek=400 conv=notrunc status=none
        mutant digest "the UF2 is the image tested for 40C3"
        test "$(grep -c '^FAIL' out-digest.txt)" -eq 1
        }

        # ap DIRECTORY [ARGUMENT...]
        ap() {
          dir=$1; shift
          python3 -I ${ctfAudit}/ap.py --image "$dir" --name zenibaos-ctf \
            --audit ${./audit.py} --lwip-options ${ctfLwip}/znet_ctf_lwip.h "$@"
        }
        ap_audit() {
        ap ${ctfImage} --without ${cand}/zenibaos-v1-candidate.elf \
          --without ${image}/zenibaos-netnative.elf --without ${fullImage}/zenibaos-netnative.elf \
          > ap.txt || { cat ap.txt; exit 1; }
        cat ap.txt
        }
        # ap_mutant NAME LABEL: ap.py must fail on ap-planted/zenibaos-ctf.*, with this alone.
        ap_mutant() {
          if ap ap-planted > "ap-$1.txt"; then
            echo "ap.py passed the mutant $1"; cat "ap-$1.txt"; exit 1
          fi
          test "$(grep -c '^FAIL' "ap-$1.txt")" -eq 1 && grep -qF "FAIL  zenibaos-ctf: $2" "ap-$1.txt" \
            || { echo "mutant $1: not $2 alone"; cat "ap-$1.txt"; exit 1; }
        }
        ap_mutants() {
        mkdir ap-planted
        cp ${ctfImage}/zenibaos-ctf.elf ${ctfImage}/zenibaos-ctf.elf.map ap-planted/
        awk '/<dhcp_server_process>:$/ { on = 1 }
             on && sub(/sub(\.w|w)?[ \t]+sp, sp, #[0-9]+/, "sub.w\tsp, sp, #4000") { on = 0; done = 1 }
             { print } END { exit !done }' ${ctfImage}/zenibaos-ctf.dis > ap-planted/zenibaos-ctf.dis
        ap_mutant frame "core 0's stack is within its limits"
        grep -q 'PendSV, access point takes' ap-frame.txt
        awk '/<zrb_dhcp_start>:$/ { on = 1 }
             on && sub(/bl[ \t]+[0-9a-f]+ <dhcp_server_init>/, "blx\tr3") { on = 0; done = 1 }
             { print } END { exit !done }' ${ctfImage}/zenibaos-ctf.dis > ap-planted/zenibaos-ctf.dis
        if ap ap-planted > ap-pointer.txt; then echo "ap.py passed an open pointer call"; exit 1; fi
        grep -q 'zrb_dhcp_start calls through a pointer that CALLS does not name' ap-pointer.txt
        grep -q 'FAIL  zenibaos-ctf: only the radio runtime starts a DHCP server' ap-pointer.txt
        }

        # The frozen modules, by their imports.
        frozen() {
          python3 -I ${./ctf/frozen.py} --sources "$1" \
            --builtins ${ctfImage}/share/zenibaos/builtins.txt
        }
        # CTF19: the frozen store and mailbox are the tested sources.
        frozen_audit() {
        ${pkgs.lib.concatMapStrings (m: ''
          cmp ${m} ${ctfImage}/share/zenibaos/frozen/${baseNameOf m}
        '') ctf.modules}
        frozen ${ctfImage}/share/zenibaos/frozen > frozen.txt || { cat frozen.txt; exit 1; }
        }
        frozen_mutants() {
        : > frozen-mutants.txt
        # planted FILE LINE PROBLEM: that line at the end of a copy of FILE.
        planted() {
          rm -rf planted
          cp -R --no-preserve=mode ${ctfImage}/share/zenibaos/frozen planted
          if [ "$2" = gone ]; then rm "planted/$1"; else printf '%s\n' "$2" >> "planted/$1"; fi
          if frozen planted > planted.txt; then echo "frozen.py passed: $1: $2"; exit 1; fi
          grep -qF "FAIL  $3" planted.txt || { echo "frozen.py: no failure of: $3"; cat planted.txt; exit 1; }
          echo "ok   $1: $2: $3" >> frozen-mutants.txt
        }
        planted datetime.py "import time" "datetime is frozen and nothing reaches it"
        planted zeniba_shell.py "import asyncio" "zeniba_shell imports asyncio, which is neither frozen nor built in"
        planted zeniba_files.py "__import__('date' + 'time')" "zeniba_files: an import by a computed name"
        planted zeniba_files.py "exec('import datetime')" "zeniba_files: exec() in line"
        planted zeniba_keyboard.py gone "zeniba_wifi_page imports zeniba_keyboard, which is neither frozen nor built in"
        planted _msc.py gone "_msc is not frozen"
        cat frozen-mutants.txt
        }
        for p in unit_tests ap_tests ctf_audit ctf_audit_mutants ap_audit ap_mutants frozen_audit frozen_mutants; do
          part $p
        done
        finish_parts
        mkdir "$out"
        cp frozen.txt frozen-mutants.txt "$out/"
        cp ap-tests.txt ap.txt ap-frame.txt ap-pointer.txt "$out/"
        cp audit-tests.txt ctf-out.txt out-n45.txt out-full.txt out-map.txt "$out/"
        cp ctf-out/report.txt "$out/ctf-report.txt"
        cp ctf-out/budget.txt "$out/ctf-budget.txt"
        cp ctf-out/picotool.txt "$out/ctf-picotool.txt"
      '';

  check =
    pkgs.runCommand "check-tufty2350-netnative"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.python3
        ];
      }
      ''
        ${auditParts}
        unit_tests() {
          python3 -I ${./test/audit/test_audit.py} --audit ${./audit.py} > audit-tests.txt \
            || { cat audit-tests.txt; exit 1; }
        }
        # Keep the repo patch store paths that audit.py hashes by content in
        # this derivation's inputs, plus the content-mutant test input.
        test -f ${./patches/lwip-dns-flush.patch}
        test -f ${./patches/n45-shell-native-service.patch}
        test -f ${./patches/n45-volumes-attach.patch}
        test -f ${./patches/k09-shell-tick.patch}
        test -f ${./patches/k09-power-message.patch}
        test -f ${./patches/k16-shell-stuck.patch}
        test -f ${./patches/launch-pending-shell.patch}
        test -f ${./patches/format-stops-apps.patch}
        test -f ${./patches/k16-vm-abort-gate.patch}
        test -f ${./patches/k16-flash-events.patch}
        test -f ${./patches/cyw43-event-hook.patch}
        test -f ${./patches/k03-port-stack.patch}
        test -f ${./patches/fs-shared-path.patch}
        test -f ${./patches/readonly-erase.patch}
        test -f ${lwipContentMutantPatch}
        python3 -I ${./audit.py} --extract-pins \
          --elf ${image}/zenibaos-netnative.elf --inputs ${netnativeInputSet} > netnative-pins.txt \
          || { cat netnative-pins.txt; exit 1; }
        python3 -I ${./audit.py} --extract-pins \
          --elf ${cand}/zenibaos-v1-candidate.elf --inputs ${candidateInputSet} > candidate-pins.txt \
          || { cat candidate-pins.txt; exit 1; }
        native_audit() {
        python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${netnativeAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt \
          --candidate-pins candidate-pins.txt \
          --out "$out"
        cp audit-tests.txt netnative-pins.txt candidate-pins.txt "$out/"

        # K03: core 0's stack, its guard and the frame limit, and a planted
        # frame of 4,000 bytes that must fail.
        stack() {
          python3 -I ${ctfAudit}/stack.py --station "$1" \
            ${image}/zenibaos-netnative.elf ${image}/zenibaos-netnative.elf.map
        }
        stack ${image}/zenibaos-netnative.dis > stack.txt || { cat stack.txt; exit 1; }
        cat stack.txt
        awk '/<znx_wifi_forget_all>:$/ { on = 1 }
             on && sub(/sub(\.w|w)?[ \t]+sp, (sp, )?#[0-9]+/, "sub.w\tsp, sp, #4000") { on = 0; done = 1 }
             { print } END { exit !done }' ${image}/zenibaos-netnative.dis > planted.dis
        if stack planted.dis > stack-planted.txt; then
          echo "stack.py passed a frame of 4000 bytes"; cat stack-planted.txt; exit 1
        fi
        grep -q '^FAIL znx_wifi_forget_all takes a frame of' stack-planted.txt
        cp stack.txt stack-planted.txt "$out/"

        # K05: every use of the loader's files lock goes through the scheduler
        # lock of zeniba_files_guard.c.
        callers() {
          awk -v to="<$1>" '/^[0-9a-f]+ <.*>:$/ { from = $2 } $NF == to && /\t(bl|b|b\.w|b\.n)\t/ { print from }' \
            ${image}/zenibaos-netnative.dis | sort -u
        }
        for f in zl_port_files_lock zl_port_files_unlock; do
          [ "$(callers $f)" = "<__wrap_$f>:" ] || { echo "$f is called past the guard: $(callers $f)"; exit 1; }
          [ -n "$(callers __wrap_$f)" ] || { echo "nothing calls __wrap_$f"; exit 1; }
        done

        # Every call into FatFs and littlefs takes the lock of zeniba_fs_guard.c.
        fs_guard() {
          python3 -I ${./fs_guard.py} "$1" ${image}/zenibaos-netnative.elf ${image}/zenibaos-netnative.elf.map
        }
        fs_guard ${image}/zenibaos-netnative.dis > fs-guard.txt || { cat fs-guard.txt; exit 1; }
        cat fs-guard.txt
        # One call past it must fail, with this alone. The V1 image has no lock.
        awk '/^[0-9a-f]+ <fat_vfs_import_stat>:$/ { on = 1 }
             on && /\tbl\t[0-9a-f]+ <__wrap_f_stat>/ { sub(/[0-9a-f]+ <__wrap_f_stat>/, at " <f_stat>"); on = 0; done = 1 }
             { print } END { exit !done }' \
          at="$(sed -n 's/^\([0-9a-f]*\) <f_stat>:$/\1/p' ${image}/zenibaos-netnative.dis)" \
          ${image}/zenibaos-netnative.dis > fs-planted.dis
        if fs_guard fs-planted.dis > fs-guard-planted.txt; then echo "fs_guard.py passed a call past the lock"; exit 1; fi
        [ "$(cat fs-guard-planted.txt)" = "FAIL  fat_vfs_import_stat calls f_stat past the lock" ] \
          || { cat fs-guard-planted.txt; exit 1; }
        # And one call of the block device through a pointer built in code.
        at="$(sed -n 's/^\([0-9a-f]*\) <mp_vfs_blockdev_read>:$/\1/p' ${image}/zenibaos-netnative.dis)"
        awk -v lo="$((0x$at % 65536 + 1))" -v hi="$((0x$at / 65536))" '{ print }
             /^[0-9a-f]+ <fat_vfs_import_stat>:$/ { print "0:\t0000 0000 \tmovw\tr3, #" lo; print "0:\t0000 0000 \tmovt\tr3, #" hi }' \
          ${image}/zenibaos-netnative.dis > fs-planted.dis
        if fs_guard fs-planted.dis > fs-guard-device.txt; then echo "fs_guard.py passed a pointer to the block device"; exit 1; fi
        [ "$(cat fs-guard-device.txt)" = "FAIL  fat_vfs_import_stat points to mp_vfs_blockdev_read past the libraries" ] \
          || { cat fs-guard-device.txt; exit 1; }
        # So must a pointer past it: the table entry of os.stat() for FAT, and a
        # word between the instructions of a function.
        python3 -I - ${image}/zenibaos-netnative.dis ${image}/zenibaos-netnative.elf <<'PYFS'
import re, struct, sys
dis = open(sys.argv[1]).read()
word = lambda name: struct.pack("<I", int(re.search(r"^([0-9a-f]{8}) <%s>:$" % name, dis, re.M).group(1), 16) | 1)
blob = open(sys.argv[2], "rb").read()
assert blob.count(word("fat_vfs_stat")) >= 1
blob = bytearray(blob.replace(word("fat_vfs_stat"), word("f_stat")))
literal = int(re.search(r"^mp_vfs_mount>:$.*?^([0-9a-f]{8}):\t[0-9a-f]{8} \t\.word\t", dis.replace(" <", "\n"), re.M | re.S).group(1), 16)
phoff, = struct.unpack_from("<I", blob, 28)
size, count = struct.unpack_from("<HH", blob, 42)
for i in range(count):
    kind, off, addr, _, length = struct.unpack_from("<5I", blob, phoff + i * size)
    if kind == 1 and addr <= literal < addr + length:
        blob[off + literal - addr:off + literal - addr + 4] = word("f_stat")
open("fs-planted.elf", "wb").write(blob)
open("fs-literal", "w").write("FAIL  a word at %08x points to f_stat, past the lock\n" % literal)
PYFS
        if python3 -I ${./fs_guard.py} ${image}/zenibaos-netnative.dis fs-planted.elf ${image}/zenibaos-netnative.elf.map > fs-guard-pointer.txt; then
          echo "fs_guard.py passed a pointer past the lock"; exit 1
        fi
        if grep -v ' points to f_stat, past the lock$' fs-guard-pointer.txt; then exit 1; fi
        grep -qxFf fs-literal fs-guard-pointer.txt
        [ "$(wc -l < fs-guard-pointer.txt)" -ge 2 ]
        if python3 -I ${./fs_guard.py} ${cand}/zenibaos-v1-candidate.{dis,elf,elf.map} > fs-guard-v1.txt; then
          echo "fs_guard.py passed the V1 image, which has no lock"; exit 1
        fi
        grep -qx 'FAIL  mp_os_sync calls disk_ioctl past the lock' fs-guard-v1.txt
        cp fs-guard.txt fs-guard-planted.txt "$out/"

        cp ${netnativeInputSet} "$out/netnative-input-set.txt"
        cp ${candidateInputSet} "$out/candidate-input-set.txt"
        }
        mutant_audits() {
        mkdir -p "$out"

        # N46 wiring negative test (h): same-named lwip-dns-flush.patch with
        # different content must fail exactly the source content-hash rule.
        sed 's|^src .*-lwip-dns-flush\.patch$|src ${lwipContentMutantPatch}|' \
          ${netnativeInputSet} > lwip-content-mutant-inputs.txt
        grep -qF "src ${lwipContentMutantPatch}" lwip-content-mutant-inputs.txt \
          || { echo "lwip content mutant manifest did not replace the patch path"; exit 1; }
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs lwip-content-mutant-inputs.txt \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${netnativeAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out lwip-content-mutant-out; then
          echo "changed lwip-dns-flush.patch content did not fail the input audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' lwip-content-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  input lwip-dns-flush\.patch: allow-listed source content SHA-256 matches' lwip-content-mutant-out/report.txt; then
          cat lwip-content-mutant-out/report.txt; exit 1
        fi
        cp lwip-content-mutant-out/report.txt "$out/lwip-content-mutant-report.txt"

        # N46 wiring negative test: change one version identifier in a real
        # built ELF, extract its manifest with the same command, and prove
        # the extracted manifest differs and the pin audit fails. This
        # would not catch a manifest read from a shared passthru.
        cp ${cand}/zenibaos-v1-candidate.elf mutant.elf
        chmod u+w mutant.elf
        python3 -I - <<'PY'
import pathlib
p = pathlib.Path("mutant.elf")
b = p.read_bytes()
old = b"Mbed TLS 3.6.6\0"
new = b"Mbed TLS 3.6.7\0"
if b.count(old) != 1:
    raise SystemExit("expected one Mbed TLS version string in the candidate ELF")
p.write_bytes(b.replace(old, new, 1))
PY
        python3 -I ${./audit.py} --extract-pins \
          --elf mutant.elf --inputs ${candidateInputSet} > mutant-pins.txt \
          || { cat mutant-pins.txt; exit 1; }
        if cmp -s candidate-pins.txt mutant-pins.txt; then
          echo "mutant ELF produced the same pin manifest"; exit 1
        fi
        grep -q '^mbedtls .* banner=3\.6\.7$' mutant-pins.txt \
          || { echo "mutant pin manifest lacks the changed Mbed TLS version"; cat mutant-pins.txt; exit 1; }
        mkdir mutant-candidate
        cp ${cand}/zenibaos-v1-candidate.uf2 mutant-candidate/
        cp mutant.elf mutant-candidate/zenibaos-v1-candidate.elf
        if python3 -I ${./audit.py} --image ${image} --candidate mutant-candidate \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${netnativeAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins mutant-pins.txt \
          --out mutant-out; then
          echo "mutant candidate ELF did not fail the pin audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  pin mbedtls: native and V1 match' mutant-out/report.txt; then
          cat mutant-out/report.txt; exit 1
        fi
        cp mutant-pins.txt "$out/"
        cp mutant-out/report.txt "$out/pin-mutant-report.txt"

        # N46 wiring negative test (a): a different lwIP injected through
        # an env attribute. The input-set diff sees the extra input and
        # must fail only the input-set allow-list rule.
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${lwipPinMutantInputs} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${netnativeAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out lwip-mutant-out; then
          echo "lwIP-overridden image did not fail the input audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' lwip-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  input .*lwip-pin-override-source.* is allow-listed' lwip-mutant-out/report.txt; then
          cat lwip-mutant-out/report.txt; exit 1
        fi
        cp lwip-mutant-out/report.txt "$out/lwip-input-mutant-report.txt"

        # N46 wiring negative test (b): a new patch file added through the
        # patches attribute. It must fail only the input-set allow-list rule.
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${patchesAttrMutantInputs} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${netnativeAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out patches-attr-out; then
          echo "patches-attribute mutant did not fail the input audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' patches-attr-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  input .*evil-patches-attr\.patch.* is allow-listed' patches-attr-out/report.txt; then
          cat patches-attr-out/report.txt; exit 1
        fi
        cp patches-attr-out/report.txt "$out/patches-attr-mutant-report.txt"

        # N46 wiring negative test (c): a postPatch line touching a
        # dependency tree. The all-attribute exact diff sees the added
        # line and must fail only the added-line allow-list rule.
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${postPatchMutantAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out postpatch-mutant-out; then
          echo "postPatch dependency-line mutant did not fail the script audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' postpatch-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  netnative: added line in postPatch is allow-listed' postpatch-mutant-out/report.txt; then
          cat postpatch-mutant-out/report.txt; exit 1
        fi
        cp postpatch-mutant-out/report.txt "$out/postpatch-mutant-report.txt"

        # N46 wiring negative test (e): a list-valued flags attribute adds
        # one line. Rule B must diff list elements and fail exactly one
        # unlisted added line.
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${listAttrMutantAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out list-attr-mutant-out; then
          echo "list-attribute mutant did not fail the attribute diff audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' list-attr-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  netnative: added line in cmakeFlags is allow-listed' list-attr-mutant-out/report.txt; then
          cat list-attr-mutant-out/report.txt; exit 1
        fi
        cp list-attr-mutant-out/report.txt "$out/list-attr-mutant-report.txt"

        # N46 wiring negative test (f): an added $mp/... edit line. With the
        # exact diff it fails only the added-line allow-list rule.
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs ${aliasMutantAttrs} \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out alias-mutant-out; then
          echo "alias edit mutant did not fail the attribute diff audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' alias-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  netnative: added line in postPatch is allow-listed' alias-mutant-out/report.txt \
          || ! grep -q '\$mp/ports/rp2/main.c' alias-mutant-out/report.txt; then
          cat alias-mutant-out/report.txt; exit 1
        fi
        cp alias-mutant-out/report.txt "$out/alias-mutant-report.txt"

        # N46 wiring negative test (g): remove the inherited
        # modlwip-nonblocking-send.patch block from the real netnative
        # drvAttrs manifest. Rule B must report removed lines and fail
        # exactly one removed-line allow-list check.
        cp ${netnativeAttrs} removed-block-attrs.json
        chmod u+w removed-block-attrs.json
        python3 -I - <<'PYMUT'
import json
import pathlib
p = pathlib.Path("removed-block-attrs.json")
data = json.loads(p.read_text())
text = data["postUnpack"]
lines = text.splitlines()
start = next(i for i, line in enumerate(lines)
             if "non-blocking TCP send under lwIP queue pressure" in line)
end = next(i for i in range(start + 1, len(lines)) if lines[i] == "fi")
del lines[start:end + 1]
data["postUnpack"] = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
p.write_text(json.dumps(data, sort_keys=True))
PYMUT
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs removed-block-attrs.json \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out modlwip-removed-out; then
          echo "removed modlwip block mutant did not fail the attribute diff audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' modlwip-removed-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  netnative: removed V1 line in postUnpack is allow-listed' modlwip-removed-out/report.txt; then
          cat modlwip-removed-out/report.txt; exit 1
        fi
        cp modlwip-removed-out/report.txt "$out/modlwip-removed-report.txt"

        # N46 wiring negative test (i): duplicate an allow-listed postUnpack
        # line. Rule B is count-aware (multiset), so the extra occurrence must
        # fail exactly the added-line rule.
        cp ${netnativeAttrs} duplicate-attrs.json
        chmod u+w duplicate-attrs.json
        python3 -I - ${./audit_allow.json} <<'PYDUP'
import json, pathlib, sys
allow = json.loads(pathlib.Path(sys.argv[1]).read_text())
p = pathlib.Path("duplicate-attrs.json")
data = json.loads(p.read_text())
text = data["postUnpack"]
lines = text.splitlines()
chosen = None
for entry in allow["entries"]:
    if entry["attr"] != "postUnpack":
        continue
    for item in entry["lines"]:
        line = item if isinstance(item, str) else item["line"]
        count = 1 if isinstance(item, str) else item.get("count", 1)
        if count == 1 and line and lines.count(line) == 1:
            chosen = line
            break
    if chosen is not None:
        break
if chosen is None:
    raise SystemExit("no unique allow-listed postUnpack line to duplicate")
data["postUnpack"] = text + ("" if text.endswith("\n") else "\n") + chosen + "\n"
p.write_text(json.dumps(data, sort_keys=True))
PYDUP
        if python3 -I ${./audit.py} --image ${image} --candidate ${cand} \
          --source ${image.src} --candidate-source ${cand.src} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --netnative-inputs ${netnativeInputSet} \
          --candidate-inputs ${candidateInputSet} \
          --netnative-attrs duplicate-attrs.json \
          --candidate-attrs ${candidateAttrs} \
          --allow-list ${./audit_allow.json} \
          --pins netnative-pins.txt --candidate-pins candidate-pins.txt \
          --out duplicate-line-mutant-out; then
          echo "duplicated allowed line did not fail the attribute diff audit"; exit 1
        fi
        if [ "$(grep -c '^FAIL  ' duplicate-line-mutant-out/report.txt)" -ne 1 ] \
          || ! grep -q '^FAIL  netnative: added line in postUnpack is allow-listed' duplicate-line-mutant-out/report.txt; then
          cat duplicate-line-mutant-out/report.txt; exit 1
        fi
        cp duplicate-line-mutant-out/report.txt "$out/duplicate-line-mutant-report.txt"
        }
        part unit_tests
        part native_audit
        part mutant_audits
        finish_parts
      '';

  # The ABI baseline of the image: it carries the runtime library built
  # for its recorded target, every symbol the runtime exports is defined
  # in that archive, and the ELF header and attributes match the V1
  # candidate's. crateCheck compares the C and Rust layouts.
  abiCheck =
    pkgs.runCommand "check-netnative-abi"
      {
        nativeBuildInputs = [
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        nn=${image}
        cd=${cand}
        lib=share/zenibaos/libzenibaos-${rustTarget}.a
        elf_n=$nn/zenibaos-netnative.elf
        elf_c=$cd/zenibaos-v1-candidate.elf
        : > report.txt
        say() { echo "$@" | tee -a report.txt; }

        say "netnative ABI baseline (N03 registration point for N04)"

        # The archive the image carries is the runtime build for the target.
        test -f "$nn/$lib"
        cmp "$nn/$lib" ${netRuntimeLib}/lib/libzenibaos.a
        say "ok   image carries $lib, byte-identical to the ${rustTarget} runtime build"

        # Every symbol the runtime exports is defined in the archive.
        exports=${netRuntimeLib}/share/zenibaos/exports
        arm-none-eabi-nm -g --defined-only "$nn/$lib" | awk '{print $3}' | sort -u > defined
        missing=$(comm -23 <(sort "$exports") defined)
        test -z "$missing"
        say "ok   all $(wc -l < "$exports") runtime exports are defined in the archive"

        # The architecture and ABI match the V1 candidate: same ELF class,
        # encoding, type, machine, entry point and flags, and the same
        # attributes. File offsets and sizes can differ by the identity
        # strings, which is the rename, not the ABI. The image must also
        # name Arm and the soft-float ABI itself, and must not set the
        # hard-float flag (0x400): that is the vendor calling convention
        # the runtime library is built for.
        elf_key() {
          awk '/^[[:space:]]*(Class|Data|ELF|Type|Machine|Entry point|Flags)/ {print}' "$1"
        }
        arm-none-eabi-readelf -h "$elf_n" > nn-header
        arm-none-eabi-readelf -h "$elf_c" > cd-header
        elf_key nn-header > nn-key; elf_key cd-header > cd-key
        diff nn-key cd-key
        flags=$(awk '/Flags:/{print $2; exit}' nn-header | tr -d ',')
        if [ $((flags)) -ne $((flags & ~0x400)) ]; then
          say "FAIL hard-float flag set in ELF header ($flags)"
          exit 1
        fi
        grep -Eq 'Machine:[[:space:]]+ARM' nn-header
        grep -q 'soft-float ABI' nn-header
        say "ok   ELF header matches the V1 candidate ($flags), Arm, soft-float ABI"
        arm-none-eabi-readelf -A "$elf_n" > nn-attrs
        arm-none-eabi-readelf -A "$elf_c" > cd-attrs
        diff nn-attrs cd-attrs
        say "ok   ELF attributes match the V1 candidate"

        mkdir "$out"
        cp report.txt "$out/"
      '';

  # The whole crate, net_native sources included. runtimeLib and the
  # supervisor-tests check cover the builds with the feature off.
  crateSrc = fs.toSource {
    root = ../../firmware;
    fileset = fs.unions [
      ../../firmware/Cargo.toml
      ../../firmware/Cargo.lock
      ../../firmware/src
    ];
  };

  # The C header, the Rust module and the layout probes, at their
  # repository paths because check.sh changes to the repository root.
  abiSrc = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ../../firmware/net
      ../../firmware/src/net
      ./test/abi
    ];
  };

  # CTF20: the supervisor and the network rules as the CTF image builds them,
  # with its profile. The crate's tests, then the C host tests
  # of the supervisor, the relay, the safepoint, the heap sampling, the
  # operation table and the IPC table that runtime-host-abi runs on the
  # default build.
  ctfRustTests = pkgs.stdenv.mkDerivation (ctfRustProfile // {
    name = "check-netnative-ctf-rust-tests";
    src = ../../firmware;
    nativeBuildInputs = [ rust ];
    dontConfigure = true;
    buildPhase = ''
      export CARGO_HOME="$TMPDIR/cargo-home"
      if ! cargo test --offline --locked --release --features net_native \
        --target-dir "$TMPDIR/target" > test-log 2>&1; then
        cat test-log
        exit 1
      fi
      grep -Eq '^test result: ok\. [1-9][0-9]* passed; 0 failed' test-log
      cargo rustc --offline --locked --release --lib --features vm,net_native \
        --target-dir "$TMPDIR/target" -- --cfg zeniba_net_service --cfg zeniba_http_server \
        --cfg zeniba_radio_ffi
      lib="$TMPDIR/target/release/libzenibaos.a"
      host() {
        t=$1
        shift
        $CC -std=c11 -Wall -Wextra -Werror -Iruntime "runtime/tests/$t.c" "$@" -Wl,--gc-sections -o "$t"
        "./$t" | tee -a test-log
      }
      host host_supervisor "$lib"
      host host_relay runtime/zeniba_relay.c "$lib"
      host host_safepoint
      host host_heapsample
      host host_ops runtime/zeniba_ops.c "$lib"
      host host_ipc runtime/zeniba_ipc.c runtime/zeniba_ops.c "$lib"
      test "$(grep -c ': ok$' test-log)" -eq 6
      cat test-log
    '';
    # Without the order of the tests, the times and the build messages, so that
    # a rebuild gives the same file.
    installPhase = ''
      mkdir "$out"
      grep '^test .* ok$' test-log | sort > "$out/test-log"
      sed -n 's/; finished in .*//; /^test result: /p; /^host_/p' test-log >> "$out/test-log"
    '';
  });

  # Separate from abiCheck because it needs no firmware image. CI does not
  # store images, so inside abiCheck every edit to these sources would
  # rebuild two of them. rustTarget is a plain string and adds no
  # dependency.
  # runCommandCC: the host tests and probes use the host C compiler.
  crateCheck =
    pkgs.runCommandCC "check-netnative-crate"
      {
        nativeBuildInputs = [
          rust
          pkgs.gcc-arm-embedded
        ];
      }
      ''
        : > report.txt
        say() { echo "$@" | tee -a report.txt; }

        say "netnative crate and ABI layout check (N04c)"

        # The crate with net_native on. The sources stay read-only in the
        # store; Cargo writes only below the temporary directory. The
        # dep-info greps prove that the feature compiled the net module.
        export CARGO_HOME="$TMPDIR/cargo-home"
        target="$TMPDIR/target"
        manifest=${crateSrc}/Cargo.toml
        if ! cargo test --offline --locked --features net_native \
          --manifest-path "$manifest" --target-dir "$target" > test-log 2>&1; then
          cat test-log
          exit 1
        fi
        cat test-log
        result=$(grep -Eo '^test result: ok\. [1-9][0-9]* passed; 0 failed' test-log)
        grep -q 'src/net/abi\.rs' "$target"/debug/deps/zenibaos-*.d || {
          echo "FAIL the host tests did not compile src/net/abi.rs"
          exit 1
        }
        say "ok   host cargo test --features net_native: $result"

        # N68/N64 FFI coexistence: the HTTP server (ffi/http_server.rs) and,
        # when it is on the base, the HTTP client (ffi/http.rs) build together
        # with their distinct cfgs and symbol prefixes. cargo build (not check)
        # runs codegen and links the staticlib, so duplicate #[no_mangle]
        # exports would fail here. The release profile keeps panic=abort, which
        # the staticlib target needs.
        http_target="$TMPDIR/target-http"
        if [ -f "${crateSrc}/src/net/ffi/http.rs" ]; then
          if ! RUSTFLAGS="--cfg zeniba_net_service --cfg zeniba_http_server --cfg zeniba_net_http" \
            cargo build --release --offline --locked --features net_native \
            --manifest-path "$manifest" --target-dir "$http_target" > http-log 2>&1; then
            cat http-log
            exit 1
          fi
          test -s "$http_target/release/libzenibaos.a" || {
            echo "FAIL the dual HTTP FFI build did not produce libzenibaos.a"
            exit 1
          }
          cat "$http_target"/release/deps/zenibaos-*.d | grep -q 'src/net/ffi/http_server\.rs' || {
            echo "FAIL the dual HTTP FFI build did not compile src/net/ffi/http_server.rs"
            exit 1
          }
          cat "$http_target"/release/deps/zenibaos-*.d | grep -q 'src/net/ffi/http\.rs' || {
            echo "FAIL the dual HTTP FFI build did not compile src/net/ffi/http.rs"
            exit 1
          }
          say "ok   HTTP client and server FFI cfgs build and link together"
        else
          if ! RUSTFLAGS="--cfg zeniba_net_service --cfg zeniba_http_server" \
            cargo build --release --offline --locked --features net_native \
            --manifest-path "$manifest" --target-dir "$http_target" > http-log 2>&1; then
            cat http-log
            exit 1
          fi
          test -s "$http_target/release/libzenibaos.a" || {
            echo "FAIL the HTTP server FFI build did not produce libzenibaos.a"
            exit 1
          }
          cat "$http_target"/release/deps/zenibaos-*.d | grep -q 'src/net/ffi/http_server\.rs' || {
            echo "FAIL the HTTP server FFI build did not compile src/net/ffi/http_server.rs"
            exit 1
          }
          say "ok   N68 HTTP server FFI builds and links; N64 ffi/http.rs not on this base so dual cfg build is skipped"
        fi

        cargo build --offline --locked --release --features vm,net_native \
          --target ${rustTarget} --manifest-path "$manifest" --target-dir "$target"
        test -s "$target/${rustTarget}/release/libzenibaos.a"
        grep -q 'src/net/abi\.rs' "$target/${rustTarget}"/release/deps/zenibaos-*.d || {
          echo "FAIL the ${rustTarget} build did not compile src/net/abi.rs"
          exit 1
        }
        say "ok   release build --features vm,net_native for ${rustTarget}"

        # The C11, C++11 and Rust probes give the same layout words for the
        # host and Arm. The script writes only to its own mktemp directory.
        if ! bash ${abiSrc}/experiment/netnative/test/abi/check.sh > layout-log 2>&1; then
          cat layout-log
          exit 1
        fi
        cat layout-log
        result=$(grep '^abi layout: ok, ' layout-log)
        say "ok   C and Rust ABI layout: ''${result#abi layout: ok, }"

        mkdir "$out"
        cp report.txt "$out/"
      '';

  # Needs no firmware image, like crateCheck. The replays copy this subset
  # of the repository: the N01 and N02 fixtures and the V1 sources, fakes
  # and harnesses they load, all at their repository paths. The log
  # replays read the S06 log of netconfig-tests, a host check that needs no
  # image either. The greps name what must have run, so an empty table in
  # run.py cannot pass.
  hostSrc = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      (fs.difference ./test/native (
        fs.unions [
          ./test/native/unix-variant
          ./test/native/usermod
        ]
      ))
      ./test/legacy
      ./test/system
      (fs.fileFilter (f: f.hasExt "py") ../network-service)
      ../refapps
      ../launcher/zeniba_shell.py
      ../launcher/zeniba_ui.py
      ../launcher/zeniba_icons.py
      ../netconfig/main.py
      ../netconfig/zeniba_wifi.py
      ../netconfig/test/s06_harness.py
      ../volumes/_boot_fat.py
      ../volumes/zeniba_volumes.py
      ../volumes/zeniba_settings.py
      ../volumes/zeniba_recovery.py
      ../volumes/test/s03_harness.py
      ../volumes/test/fake
      ../storage/zeniba_storage.py
      ../storage/test/gen_layout.py
      ../storage/test/fake/rp2.py
      ../../apps/minutely
      ../../tools/paced-fixture/fixture.py
      ../../firmware/storage/zeniba_layout.h
    ];
  };

  hostTests =
    pkgs.runCommand "check-netnative-host-tests"
      {
        # openssl: the P06 fixture of the legacy replay makes throwaway
        # certificates with it.
        nativeBuildInputs = [
          pkgs.python3
          pkgs.openssl
        ];
        src = hostSrc;
      }
      ''
        status=0
        python3 -I "$src/experiment/netnative/test/native/run.py" \
          --upy ${ports.netnative}/bin/micropython \
          --netcfg-upy ${ports.netcfg}/bin/micropython \
          --netconfig-log ${netconfig.hostTests}/logs/wifi_network.log \
          --repo "$src" --jobs "$NIX_BUILD_CORES" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        grep -qx 'ok   fixture smoke (status 0)' test-log
        grep -qx 'ok   fixture fake (status 0)' test-log
        test "$(grep -c '^ok   mutant ' test-log)" -eq 8
        for r in legacy clock_sync handover_queue owner_stop home sleep reconnect \
          save_during_download trial_failed usb; do
          grep -qx "ok   replay $r (status 0)" test-log
        done
        test "$(grep -c '^ok   replay mutant ' test-log)" -eq 10
        grep -qx 'netnative host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. The greps name every case and
  # mutant: 9 cases in the sanitized run, 2 builds and 4 mutants.
  lwipTests =
    pkgs.runCommandCC "check-netnative-lwip-tests"
      {
        src = fs.toSource {
          root = ./test/lwip;
          fileset = ./test/lwip;
        };
      }
      ''
        status=0
        bash "$src/run.sh" ${lwipSrc} "$TMPDIR/lwip" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 15
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 4
        grep -qx 'lwip raw harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  profileTests =
    pkgs.runCommand "check-netnative-profile-tests"
      {
        env = {
          MICROPYPATH = "";
          ASAN_OPTIONS = "detect_leaks=0:exitcode=1";
          UBSAN_OPTIONS = "halt_on_error=1:print_stacktrace=1";
        };
      }
      ''
        fixture=${./test/profile/profile_vfs.py}
        status=0
        ${ports.netprofile}/bin/micropython "$fixture" patched > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(tail -n 1 test-log)" = "profile_vfs: ok"
        ! grep -q '^FAIL ' test-log
        test "$(grep -c '^ok   ' test-log)" -eq 103
        status=0
        ${ports.netprofileControl}/bin/micropython "$fixture" control > control-log 2>&1 || status=$?
        cat control-log
        [ "$status" -eq 0 ]
        test "$(tail -n 1 control-log)" = "profile_vfs control: hazard shown"
        mkdir "$out"
        cp test-log control-log "$out/"
      '';

  trustTests =
    pkgs.runCommand "check-netnative-trust-tests"
      {
        env = {
          MICROPYPATH = "";
          ASAN_OPTIONS = "detect_leaks=0:exitcode=1";
          UBSAN_OPTIONS = "halt_on_error=1:print_stacktrace=1";
        };
      }
      ''
        status=0
        ${ports.nettrust}/bin/micropython ${./test/trust/trust.py} > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(tail -n 1 test-log)" = "trust: ok"
        ! grep -q '^FAIL ' test-log
        test "$(grep -c '^ok   ' test-log)" -eq 96
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N35: firmware/net/tls_bio.c, the nonblocking Mbed TLS transport, over
  # the pinned Mbed TLS built with MicroPython's rp2 configuration
  # unchanged, and the N30 to N33 stream files over the pinned lwIP core.
  # Needs no image and no unix port. 12 cases, 2 builds, 27 mutants and the
  # Arm compile. No image links tls_bio.c; the TLS client (N36) does.
  tlsBioTests =
    pkgs.runCommandCC "check-netnative-tls-bio-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tls_bio
          ];
        };
      }
      ''
        status=0
        JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/tls_bio/run.sh" \
          "$src/firmware/net" ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          ${pinned.mbedtls} ${pinned.micropython} "$TMPDIR/tls" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 42
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b random: 8 seeds, [0-9]* bytes echoed, [0-9]* write blocks, 0 mismatches" test-log
          grep -qx "note $b event-driven: 6 runs, [0-9]* BUSY answered by the holder, 0 stalls" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 27
        grep -q '^ok   arm compile ' test-log
        test "$(tail -n 1 test-log)" = "tls bio host tests: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N36: firmware/net/tls_client.c, the verified TLS client, over N35 and
  # the N30 to N33 stream files with the pinned Mbed TLS built with the rp2
  # configuration unchanged, against a server with a real certificate on
  # the pinned lwIP core. gen.sh makes synthetic fixtures with OpenSSL at
  # build time; nothing is committed. Needs no image and no unix port. No
  # image links tls_client.c; transferTests drives it from the N40 Rust
  # transfer on the host only, and linking it into an image belongs to the
  # image rows.
  tlsClientTests =
    pkgs.runCommandCC "check-netnative-tls-client-tests"
      {
        nativeBuildInputs = [
          pkgs.gcc-arm-embedded
          pkgs.openssl
        ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tls_client
          ];
        };
      }
      ''
        status=0
        JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/tls_client/run.sh" \
          "$src/firmware/net" ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          ${pinned.mbedtls} ${pinned.micropython} "$TMPDIR/tls" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 39
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b allocations: [0-9]* client allocations, [0-9]* failed closed, [0-9]* verified anyway" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 18
        grep -q '^ok   arm compile ' test-log
        test "$(tail -n 1 test-log)" = "tls client host tests: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N40: firmware/src/net/transfer.rs, unchanged, as a test static library
  # (transfer_bridge.rs) driving the N36 client, N35 and the N30 to N33
  # stream files on the pinned lwIP core against HTTPS servers on the same
  # stack, with the N36 harness and fixtures. One and two paced transfers
  # with request counts and digests, refused certificates with no request,
  # the clock rule, backpressure, drain and cancel, sanitized and plain,
  # and 6 mutants of transfer.rs. Needs no image and no unix port.
  transferTests =
    pkgs.runCommandCC "check-netnative-transfer-tests"
      {
        nativeBuildInputs = [
          rust
          pkgs.openssl
        ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ../../firmware/src/net/abi.rs
            ../../firmware/src/net/schedule.rs
            ../../firmware/src/net/transfer.rs
            ../../firmware/src/net/http/body.rs
            ../../firmware/src/net/http/head.rs
            ../../firmware/src/net/http/legacy.rs
            ./test/lwip/include
            ./test/native/tls_client
            ./test/native/transfer
          ];
        };
      }
      ''
        status=0
        JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/transfer/run.sh" \
          "$src" ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          ${pinned.mbedtls} ${pinned.micropython} "$TMPDIR/transfer" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 18
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b two concurrent verified paced transfers: 2 transfers, [0-9]* handshake calls, [0-9]* busy, [0-9]* passes with all in body" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 6
        test "$(tail -n 1 test-log)" = "transfer integration tests: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N55: stock, proposed and 16 kB heap lwIP pool figures under synthetic
  # raw TCP peers and two actual N40 transfers (pools/test_pools.c includes
  # the N40 cases). Peaks of PCBs, pbufs, segments and heap, the eviction
  # rule, the stalled reader limits and 8 mutants. Needs no image and no
  # unix port; changes no build output.
  poolsTests =
    pkgs.runCommandCC "check-netnative-pools-tests"
      {
        nativeBuildInputs = [
          rust
          pkgs.openssl
        ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ../../firmware/src/net/abi.rs
            ../../firmware/src/net/schedule.rs
            ../../firmware/src/net/transfer.rs
            ../../firmware/src/net/http/body.rs
            ../../firmware/src/net/http/head.rs
            ../../firmware/src/net/http/legacy.rs
            ./test/lwip/include
            ./test/native/tls_client
            ./test/native/transfer
            ./pools
          ];
        };
      }
      ''
        status=0
        JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/pools/run.sh" \
          "$src" ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          ${pinned.mbedtls} ${pinned.micropython} "$TMPDIR/pools" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        ! grep -q '^FAIL ' test-log
        test "$(grep -c '^ok   ' test-log)" -eq 77
        for c in stock proposed heap16; do
          for b in sanitized plain; do
            grep -qx "ok   build $c-$b (status 0)" test-log
          done
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 8
        test "$(tail -n 1 test-log)" = "pools host tests: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N50: patches/n50-ap-dhcp-server.patch, the AP-only DHCP server, applied
  # to a copy of the pinned shared/netutils/dhcpserver.c and run over the
  # pinned lwIP core. Needs no image and no unix port. 3 source checks, 14
  # cases in the sanitized run, 3 builds (IPv4 sanitized and plain, dual
  # stack sanitized), the differential against the stock server, 2 Arm
  # compiles against the pico-sdk clock and 30 mutants. Only the CTF images
  # apply the patch (CTF12).
  dhcpTests =
    pkgs.runCommandCC "check-netnative-dhcp-tests"
      {
        # The harness renames printf in the server; fortify would wrap it.
        hardeningDisable = [
          "fortify"
          "fortify3"
        ];
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ./patches/n50-ap-dhcp-server.patch
            ./test/dhcp
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/dhcp/run.sh" \
          ${pinned.micropython} ${lwipSrc} "$src/experiment/netnative/patches/n50-ap-dhcp-server.patch" \
          "$TMPDIR/dhcp" ${pinned."pico-sdk"} > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        ! grep -q '^FAIL ' test-log
        test "$(grep -c '^ok   ' test-log)" -eq 53
        grep -qx 'dhcp host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        grep -q '^ok   differential: 200 seeds, ' test-log
        grep -qx 'ok   build dual stack sanitized (status 0)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float, LWIP_IPV6 0, pico-sdk clock)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float, LWIP_IPV6 1, pico-sdk clock)' test-log
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 30
        grep -qx 'dhcp harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  # Needs no image and no unix port. 13 cases in the sanitized run, 2
  # control cases, 4 builds and 9 mutants.
  resolverTests =
    pkgs.runCommandCC "check-netnative-resolver-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./patches/lwip-dns-flush.patch
            ./test/resolver
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/resolver/run.sh" \
          "$src/firmware/net" ${lwipSrc} "$src/experiment/netnative/patches/lwip-dns-flush.patch" \
          "$TMPDIR/resolver" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 28
        grep -qx 'resolver host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        grep -qx 'ok   control: epoch: old cache' test-log
        grep -qx 'ok   control: epoch: in-flight same name' test-log
        grep -qx 'ok   build control (unpatched lwIP shows both stale paths)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float)' test-log
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 9
        grep -qx 'resolver harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  # Needs no unix port or image: only the queue sources and its test.
  queueTests =
    pkgs.runCommandCC "check-netnative-queue-tests"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/native/queue
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/queue/run.sh" "$src/firmware/net" \
          "$TMPDIR/queue" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 24
        for b in sanitized thread plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 8
        grep -qx 'queue host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 11 cases in the sanitized run, 3
  # builds and 8 mutants.
  stationTests =
    pkgs.runCommandCC "check-netnative-station-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/station
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/station/run.sh" \
          "$src/firmware/net" ${cyw43Src} ${lwipSrc} "$TMPDIR/station" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 47
        grep -qx 'station host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float)' test-log
        test "$(grep -c '^ok   mutant [0-9][0-9]* caught by: ' test-log)" -eq 21
        grep -qx 'station harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 10 cases in the sanitized run, 3
  # builds and 13 mutants.
  apTests =
    pkgs.runCommandCC "check-netnative-ap-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/ap
            ./test/station/include
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/ap/run.sh" \
          "$src/firmware/net" ${cyw43Src} ${lwipSrc} "$TMPDIR/ap" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 26
        grep -qx 'ap host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float)' test-log
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 13
        grep -qx 'ap harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 11 cases in the sanitized run, 3
  # builds and 15 mutants.
  ipconfigTests =
    pkgs.runCommandCC "check-netnative-ipconfig-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./patches/lwip-dns-flush.patch
            ./test/ipconfig
            ./test/station/include
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/ipconfig/run.sh" \
          "$src/firmware/net" ${cyw43Src} ${lwipSrc} \
          "$src/experiment/netnative/patches/lwip-dns-flush.patch" \
          "$TMPDIR/ipconfig" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 29
        grep -qx 'ipconfig host tests: ok' test-log
        grep -q '^     differential: 400000 configurations, 400000 agree, 0 differ;' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float)' test-log
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 15
        grep -qx 'ipconfig harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  scanTests =
    pkgs.runCommandCC "check-netnative-scan-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/scan
            ./test/station/include
            ../network-service/c/zeniba_scan.c
            ../network-service/c/zeniba_scan.h
            ../network-service/test/host_scan.c
            ../network-service/test/scan_stub
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/scan/run.sh" "$src" \
          ${cyw43Src} ${lwipSrc} "$TMPDIR/scan" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 26
        grep -qx 'scan host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        test "$(grep -c '^ok   SET05 host_scan .* (18 cases)' test-log)" -eq 2
        grep -q '^ok   differential against SET05: 8 seeds' test-log
        grep -qx 'ok   build arm (cortex-m33, soft-float, pinned cyw43.h)' test-log
        grep -q '^ok   arm references: ' test-log
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 9
        grep -qx 'scan harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 13 cases, 2 builds, the V1
  # differential, the Arm compile and 21 mutants.
  scanServiceTests =
    pkgs.runCommandCC "check-netnative-scan-service-tests"
      {
        nativeBuildInputs = [
          rust
          pkgs.python3
          pkgs.gcc-arm-embedded
        ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ../../firmware/src/net/scan.rs
            ./test/scan_service
            ../network-service/zeniba_wifiscan.py
            ../network-service/c/zeniba_scan.c
            ../network-service/c/zeniba_scan.h
            ../network-service/test/scan_stub
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/scan_service/run.sh" "$src" \
          "$TMPDIR/scan_service" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 40
        grep -qx 'scan service host tests: ok' test-log
        grep -qx 'ok   build sanitized (status 0)' test-log
        grep -qx 'ok   build plain (status 0)' test-log
        test "$(grep -c '^note differential seed [0-9]: 250 scripts, 15000 events, 0 differences' test-log)" -eq 8
        grep -qx 'ok   build arm (cortex-m33, soft-float)' test-log
        grep -q '^ok   arm references: ' test-log
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 21
        grep -qx 'scan service harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no unix port or image: only the driver and queue sources.
  stepTests =
    pkgs.runCommandCC "check-netnative-step-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/native/step
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/step/run.sh" "$src/firmware/net" \
          "$TMPDIR/step" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 25
        for b in sanitized thread plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 9
        grep -q '^ok   arm compile ' test-log
        grep -qx 'step host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 13 cases, 2 builds, 9 mutants and
  # the Arm compile.
  tcpConnectTests =
    pkgs.runCommandCC "check-netnative-tcp-connect-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tcp_connect
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/tcp_connect/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/tcp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 25
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 9
        grep -q '^ok   arm compile ' test-log
        grep -qx 'tcp connect host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 12 cases, 2 builds, 14 mutants and
  # the Arm compile.
  tcpRxTests =
    pkgs.runCommandCC "check-netnative-tcp-rx-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tcp_rx
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/tcp_rx/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/tcp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 29
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 14
        grep -q '^ok   arm compile ' test-log
        grep -q '^note plain random: 12 seeds, [0-9]* bytes, 0 differences$' test-log
        grep -qx 'tcp rx host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # K06. The receive pool and out-of-order limit of znet_pools.h: 5 cases,
  # 2 builds and 4 mutants. Needs no image and no unix port.
  rxPoolTests =
    pkgs.runCommandCC "check-netnative-rx-pool-tests"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/pool
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/pool/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/native/pool/include" "$TMPDIR/pool" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 11
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 4
        grep -qx 'pool host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 20 cases, 2 builds, 21 mutants and
  # two Arm compiles.
  tcpCloseTests =
    pkgs.runCommandCC "check-netnative-tcp-close-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tcp_close
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/tcp_close/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/tcp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 47
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b random: 8 seeds, 1200 steps, [0-9]* streams, 0 mismatches" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 22
        test "$(grep -c '^ok   arm compile ' test-log)" -eq 2
        grep -qx 'tcp close host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 13 cases, 2 builds, 18 mutants and
  # two Arm compiles.
  tcpListenTests =
    pkgs.runCommandCC "check-netnative-tcp-listen-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tcp_listen
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/tcp_listen/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/tcp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 38
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b random: 8 seeds, 600 steps, [0-9]* accepted, 0 mismatches" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 20
        test "$(grep -c '^ok   arm compile ' test-log)" -eq 2
        grep -qx 'tcp listen host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 14 cases, 2 builds, 12 mutants and
  # the Arm compile.
  udpTests =
    pkgs.runCommandCC "check-netnative-udp-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/udp
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/udp/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/udp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 29
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 12
        grep -q '^note sanitized differential: 16 seeds, 32000 operations, 0 differences$' test-log
        grep -q '^ok   arm compile ' test-log
        grep -qx 'udp host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 18 cases, 2 builds, 25 mutants and the
  # Arm compile.
  portalDnsTests =
    pkgs.runCommandCC "check-netnative-portal-dns-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/portal_dns
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/portal_dns/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/portal_dns" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 46
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 25
        grep -q '^ok   arm compile ' test-log
        grep -qx 'portal dns host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 23 cases, 2 builds, the symbol
  # check, 10 mutants and the Arm compile.
  timeQueryTests =
    pkgs.runCommandCC "check-netnative-time-query-tests"
      {
        nativeBuildInputs = [
          rust
          pkgs.gcc-arm-embedded
        ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ../../firmware/src/net/sntp.rs
            ./patches/lwip-dns-flush.patch
            ./test/time_query
          ];
        };
      }
      ''
        status=0
        ARM_CC=arm-none-eabi-gcc bash "$src/experiment/netnative/test/time_query/run.sh" \
          "$src/firmware/net" "$src/firmware/src/net/sntp.rs" ${lwipSrc} \
          "$src/experiment/netnative/patches/lwip-dns-flush.patch" "$TMPDIR/time" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 38
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
          grep -qx "note $b differential: 16 seeds, 24000 events, 0 differences" test-log
        done
        grep -q '^ok   time_query.o calls only ' test-log
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 10
        grep -q '^ok   build arm ' test-log
        grep -qx 'time query host tests: ok' test-log
        grep -qx 'time query harness: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 7 cases, 2 builds, 9 mutants and the
  # Arm compile. Its own check, so tcpConnectTests stays unchanged.
  tcpTxTests =
    pkgs.runCommandCC "check-netnative-tcp-tx-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/tcp_tx
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/tcp_tx/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/tcp" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 19
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9] caught by: ' test-log)" -eq 9
        grep -q '^note sanitized differential .* differ 0$' test-log
        grep -q '^ok   arm compile ' test-log
        grep -qx 'tcp tx host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no unix port or image: the two runtime sources, the ABI header
  # and the test.
  netOpsTests =
    pkgs.runCommandCC "check-netnative-net-ops-tests"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net/net_abi.h
            ../../firmware/runtime/zeniba_ops.c
            ../../firmware/runtime/zeniba_ops.h
            ../../firmware/runtime/zeniba_net_ops.c
            ../../firmware/runtime/zeniba_net_ops.h
            ./test/native/net_ops
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/net_ops/run.sh" "$src/firmware/runtime" \
          "$src/firmware/net" "$TMPDIR/net_ops" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 33
        for b in sanitized thread plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 15
        grep -qx 'net ops host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  netLifeTests =
    pkgs.runCommandCC "check-netnative-net-life-tests"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net/net_abi.h
            ../../firmware/runtime/zeniba_ops.c
            ../../firmware/runtime/zeniba_ops.h
            ../../firmware/runtime/zeniba_net_ops.c
            ../../firmware/runtime/zeniba_net_ops.h
            ../../firmware/runtime/zeniba_net_life.c
            ../../firmware/runtime/zeniba_net_life.h
            ../../firmware/runtime/zeniba_runtime.c
            ./patches/n13-runtime-net-life.patch
            ./test/native/net_life
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/net_life/run.sh" "$src/firmware/runtime" \
          "$src/firmware/net" "$src/experiment/netnative/patches/n13-runtime-net-life.patch" \
          "$TMPDIR/net_life" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 36
        for b in sanitized thread plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 13
        grep -qx 'net life host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 12 cases, 2 builds, 19 mutants and
  # the Arm compile.
  multicastTests =
    pkgs.runCommandCC "check-netnative-multicast-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./test/lwip/include
            ./test/native/multicast
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/multicast/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" "$TMPDIR/multicast" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        test "$(grep -c '^ok   ' test-log)" -eq 34
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 19
        grep -q '^note sanitized differential: 16 seeds, 32000 operations, 0 differences$' test-log
        grep -qx 'ok   guest groups live beside the lwIP mDNS responder' test-log
        grep -qx 'ok   arm compile' test-log
        grep -qx 'multicast host tests: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 20 cases, 2 builds, the mutants and the
  # Arm compile. The greps check the source for what the module must not
  # contain: a second responder, UDP PCB or group join, and any read of
  # profile, IPC, settings or wearer data.
  mdnsPublishTests =
    pkgs.runCommandCC "check-netnative-mdns-publish-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./patches/lwip-mdns-pending.patch
            ./test/lwip/include
            ./test/native/mdns_publish
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/mdns_publish/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          "$src/experiment/netnative/patches/lwip-mdns-pending.patch" "$TMPDIR/mdns" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* ' test-log)" -eq 40
        test "$(grep -c '^ok   [a-z]' test-log | tr -d ' ')" -eq 63
        grep -q '^note sanitized differential: 16 seeds, 4800 operations, 0 differences$' test-log
        grep -qx 'ok   nothing is published until a caller asks' test-log
        grep -qx 'ok   a service for a live listener is announced and withdrawn' test-log
        grep -qx 'ok   a netif the port did not add is added and removed again' test-log
        grep -qx 'ok   a 63-byte TXT item is published intact and 64 is rejected' test-log
        grep -qx 'ok   a pending question timer is removed on release' test-log
        grep -qx 'ok   arm compile' test-log
        grep -qx 'mdns publish host tests: ok' test-log
        if grep -Eiq '\b(mdns_resp_init|udp_new|udp_bind|udp_recv|igmp_[a-z]+|dns_[a-z]+|profile|ipc|settings|wearer|netcfg)\b' \
            "$src/firmware/net/mdns_publish.c"; then
          echo "FAIL mdns_publish.c uses a second stack or reads automatic data"
          exit 1
        fi
        test "$(grep -c 'mdns_resp_add_service(' "$src/firmware/net/mdns_publish.c")" -eq 1
        mkdir "$out"
        cp test-log "$out/"
      '';
  # Needs no image and no unix port. 22 cases, 2 builds, 50 mutants and the
  # Arm compile. The greps check the source for what the module must not
  # contain: a second responder, UDP PCB or group join, and any read of
  # profile, IPC, settings or wearer data; it drives lwIP search only.
  mdnsBrowseTests =
    pkgs.runCommandCC "check-netnative-mdns-browse-tests"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net
            ./patches/lwip-mdns-pending.patch
            ./patches/lwip-mdns-search.patch
            ./test/lwip/include
            ./test/native/mdns_browse
          ];
        };
      }
      ''
        status=0
        bash "$src/experiment/netnative/test/native/mdns_browse/run.sh" "$src/firmware/net" \
          ${lwipSrc} "$src/experiment/netnative/test/lwip/include" \
          "$src/experiment/netnative/patches/lwip-mdns-pending.patch" \
          "$src/experiment/netnative/patches/lwip-mdns-search.patch" "$TMPDIR/mdns-browse" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        for b in sanitized plain; do
          grep -qx "ok   build $b (status 0)" test-log
        done
        test "$(grep -c '^ok   mutant [0-9]* ' test-log)" -eq 50
        test "$(grep -c '^ok   [a-z]' test-log | tr -d ' ')" -eq 71
        grep -qx 'ok   a browse collects PTR, SRV, TXT and A from one packet' test-log
        grep -qx 'ok   repeated answers update in place and only changed data bumps the sequence' test-log
        grep -qx 'ok   a 63-byte TXT item is accepted and 64 is rejected' test-log
        grep -qx 'ok   TTL expiry and goodbye remove entries' test-log
        grep -qx 'ok   a full instance table refuses new instances without overwriting' test-log
        grep -qx 'ok   malformed and oversized records are ignored' test-log
        grep -qx 'ok   cancel stops searches and leaves no timer' test-log
        grep -qx 'ok   interface epoch and address changes invalidate every result' test-log
        grep -qx 'ok   owner cancel, VM reset and re-registration clean up' test-log
        grep -qx 'ok   concurrent browses keep separate results and respect the limit' test-log
        grep -qx 'ok   DNS-SD names match without regard to case' test-log
        grep -qx 'ok   a compression loop in a PTR rdata name is ignored' test-log
        grep -qx 'ok   a compression pointer outside the packet is ignored' test-log
        grep -qx 'ok   a DNS-SD label longer than 63 bytes is ignored' test-log
        grep -qx 'ok   a DNS-SD name longer than 255 bytes is ignored' test-log
        grep -qx 'ok   a truncated mDNS header is ignored' test-log
        grep -qx 'ok   header counts larger than the packet are ignored' test-log
        grep -qx 'ok   PTR and SRV records whose rd_length runs past the packet end are rejected' test-log
        grep -qx 'ok   A and TXT records whose rd_length runs past the packet end are rejected' test-log
        grep -qx 'ok   an SRV record shorter than 6 bytes with a bad name is ignored' test-log
        grep -qx 'ok   arm compile' test-log
        grep -qx 'mdns browse host tests: ok' test-log
        if grep -Eiq '\b(mdns_resp_init|udp_new|udp_bind|udp_recv|igmp_[a-z]+|profile|ipc|settings|wearer|netcfg)\b' \
            "$src/firmware/net/mdns_browse.c"; then
          echo "FAIL mdns_browse.c uses a second stack or reads automatic data"
          exit 1
        fi
        test "$(grep -c 'mdns_search_service(' "$src/firmware/net/mdns_browse.c")" -eq 3
        test "$(grep -c 'mdns_search_host(' "$src/firmware/net/mdns_browse.c")" -eq 1
        test "$(grep -c 'mdns_search_stop(' "$src/firmware/net/mdns_browse.c")" -eq 1
        mkdir "$out"
        cp test-log "$out/"
      '';
  # N76: test/native/discovery on its own unix port with the real lwIP
  # responder. The discovery binding and the HTTP server binding with
  # modznet.c (ZNET_WITH_HTTP_SERVER, ZNET_WITH_DISCOVERY), the real N74
  # mdns_publish.c and N75 mdns_browse.c, the N65 to N68 HTTP server Rust
  # library, the pinned lwIP core with IGMP, responder and search and the two
  # staged mDNS patches applied to a staged copy with --fuzz=0 (neither image
  # applies them).
  discoveryTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-discovery-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/discovery
        ./patches/lwip-mdns-pending.patch
        ./patches/lwip-mdns-search.patch
        ./test/lwip/include
        ../../firmware/net
        ../../firmware/runtime/znet_discovery.c
        ../../firmware/runtime/znet_discovery.h
        ../../firmware/runtime/znet_http_server.c
        ../../firmware/runtime/znet_http_server.h
        ../../firmware/runtime/znet_http_client.h
        ../../firmware/runtime/znet_ws.c
        ../../firmware/runtime/znet_ws.h
        ../../firmware/runtime/znet_portal.c
        ../../firmware/runtime/znet_portal.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/admission.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/http/server_parse.rs
        ../../firmware/src/net/http/reply.rs
        ../../firmware/src/net/http/session.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http_server.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/discovery/run.sh" \
        "$src" ${reference.sources.micropython} ${lwipSrc} \
        "$src/experiment/netnative/test/lwip/include" \
        "$src/experiment/netnative/patches/lwip-mdns-pending.patch" \
        "$src/experiment/netnative/patches/lwip-mdns-search.patch" \
        "$TMPDIR/discovery" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in silent_until_asked advertise_example collision_rename_surfaced \
        collision_exhaust_and_reregister advertise_arguments closed_server \
        no_live_listener listener_lost_withdraws server_close_withdraws \
        owner_stop_withdraws reset_withdraws epoch_change_withdraws \
        address_change_withdraws capacity_refusals withdraw_explicit foreign_owner \
        browse_basics browse_updates_and_expiry browse_close_cancels \
        browse_close_worker_gc browse_capacity \
        browse_invalidation worker_and_core0 queue_full_ending events_requeue_on_raise \
        http_and_discovery_requeue_on_raise advertisement_getter \
        sync_failures_and_revalidation design_example_watch no_automatic_publication; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   lwIP staged with the pending and search patches' test-log
      grep -qE '^ok   lwIP library built \([0-9]+ files\)$' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'ok   modznet.c compiles with ZNET_WITH_DISCOVERY' test-log
      grep -qx 'ok   modznet.c and znet_http_server.c compile with all feature flags' test-log
      grep -qx 'discovery: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 27
      test "$(tail -n 1 test-log)" = "discovery host tests: ok"
      test "$(grep -c '^patch -s -p1 --fuzz=0' \
        "$src/experiment/netnative/test/native/discovery/run.sh")" -eq 2
      if grep -v '^#include' "$src/firmware/runtime/znet_discovery.c" | \
          grep -Eiq '\b(profile|ipc|settings|wearer|netcfg|ssid|secret)\b'; then
        echo "FAIL znet_discovery.c reads automatic data or publishes it"
        exit 1
      fi
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N14b: test/native/modznet/test_modznet.py on the netznet unix port, the
  # znet module with the real operation and watch tables. The greps name
  # every case, so an empty run cannot pass.
  modznetTests =
    pkgs.runCommand "check-netnative-modznet-tests"
      {
        src = fs.toSource {
          root = ../..;
          fileset = ./test/native/modznet/test_modznet.py;
        };
      }
      ''
        status=0
        ${ports.netznet}/bin/micropython "$src/experiment/netnative/test/native/modznet/test_modznet.py" \
          > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        for c in register_before_service error_snapshot watch_after_service publish_races_watch coalescing \
          bounded_batch no_retained_buffer failed_rooting failed_take_restores \
          cancel_and_unwatch generation_isolation reset last_published; do
          grep -qx "case_$c: ok" test-log
        done
        grep -qx 'modznet: ok' test-log
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N45: the production service stopped and started again in one VM. The
  # harness includes zeniba_net_service.c unchanged, links the real modznet.c
  # and the Rust station machine and C ABI layer, and stubs the hardware and
  # network leaves. The mutant seeds start_service() at 1, 1.
  serviceRestartTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-service-restart-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/service
        ./test/native/shutdown_cover/fakehw
        ../../firmware/net
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/zeniba_net_handover.h
        ../../firmware/runtime/zeniba_net_legacy.h
        ../../firmware/runtime/zeniba_relay.h
        ../../firmware/runtime/zeniba_net_life.h
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_net_cover.c
        ../../firmware/runtime/zeniba_net_cover.h
        ../../firmware/runtime/zeniba_net_service.c
        ../../firmware/runtime/zeniba_net_service.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_relay.h
        ../../firmware/runtime/zeniba_supervisor.h
        ../../firmware/runtime/zeniba_wifi_native.h
        ../../firmware/runtime/znet_radio_lifecycle.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/station.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/station.rs
      ];
    };
    nativeBuildInputs = [ rust ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/service/run.sh" "$src" "$TMPDIR/service" \
        > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      grep -qx 'ok   service restart test (status 0)' test-log
      grep -qx 'ok   mutant seeding 1, 1 caught by: service_restart' test-log
      grep -qx 'ok   mutant without the stop cut caught by: service_restart' test-log
      grep -qx 'ok   mutant without the power off caught by: radio_recovery' test-log
      grep -qx 'ok   mutant without the resume caught by: resumable_shutdown' test-log
      grep -qx 'ok   a pool of 16 does not compile' test-log
      grep -qx 'service restart host tests: ok' test-log
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N45: the production service on the pinned MicroPython unix port with
  # the real Rust rules, network leaves, lwIP core and Mbed TLS, and only
  # the board I/O faked by `_nsvctest`.
  serviceHostTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-service-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/service_host
        ./test/native/shutdown_cover
        ./test/native/tls_client
        ./test/profile/usermod/zpvtest/modzpvtest.c
        ./patches/lwip-dns-flush.patch
        ../../firmware/net
        ../../firmware/runtime
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.openssl
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      work="$TMPDIR/service-host"
      repo="$work/repo"
      mkdir -p "$work"
      cp -RL --no-preserve=mode "$src" "$repo"

      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_host/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      grep -qx 'shutdown cover: ok (57 checks)' test-log
      grep -qx 'ok   cover mutant spent caught by: USB disk eject, first soft reset: the cover loads its full time' test-log
      grep -qx 'ok   rust rules library built' test-log
      grep -qE '^ok   lwIP library built \([0-9]+ files\)$' test-log
      grep -qx 'ok   Mbed TLS library built' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'service host workflow: ok (97 checks)' test-log
      grep -qx 'ok   test run (status 0)' test-log
      grep -qx 'ZenibaOS: network shutdown (shutdown) hung at step leave; the watchdog rebooted' test-log
      test "$(grep -c 'hung at step' test-log)" -eq 1
      grep -qx 'shutdown during join: ok (302 checks)' test-log
      grep -qx 'ok   shutdown during join (status 0)' test-log

      # Mutant 1: Service.shutdown() and the VM end run without the watchdog
      # cover.
      service="$repo/firmware/runtime/zeniba_net_service.c"
      cp "$service" "$work/zeniba_net_service.c.orig"
      substituteInPlace "$service" \
        --replace-fail '    znc_arm(ZNC_CALLER_SHUTDOWN);' '    (void)0;' \
        --replace-fail '    znc_arm(ZNC_CALLER_VM_END);' '    (void)0;'
      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_host/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" nocover > mutant-nocover.log 2>&1 || status=$?
      cat mutant-nocover.log
      [ "$status" -ne 0 ]
      grep -qx 'ok   unix port rebuilt for mutant nocover' mutant-nocover.log
      test "$(grep -m1 '^FAIL ' mutant-nocover.log)" = \
        "FAIL Service.shutdown's cover is armed in the radio leave"
      ! grep -qE 'AddressSanitizer|runtime error:' mutant-nocover.log
      cp "$work/zeniba_net_service.c.orig" "$service"
      touch "$service"

      # Mutant 2: the cyw43 wait hook is MicroPython's default again, which
      # runs the scheduler and raises a pending exception inside the driver.
      hook="$repo/firmware/runtime/zeniba_cyw43_hook.c"
      substituteInPlace "$hook" \
        --replace-fail '#include "py/mpstate.h"' '#include "py/mpstate.h"
      #include "py/runtime.h"' \
        --replace-fail 'void zeniba_cyw43_event_hook(void) {' 'void zeniba_cyw43_event_hook(void) {
          mp_event_handle_nowait();'
      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_host/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" oldhook > mutant-oldhook.log 2>&1 || status=$?
      cat mutant-oldhook.log
      [ "$status" -ne 0 ]
      grep -qx 'ok   unix port rebuilt for mutant oldhook' mutant-oldhook.log
      test "$(grep -m1 '^FAIL ' mutant-oldhook.log)" = \
        'FAIL the interrupt in the power-up wait is raised after zeniba_wifi.start() returned'
      grep -qx 'FAIL the port lock is free after an interrupt in the power-up wait' mutant-oldhook.log
      ! grep -qE 'AddressSanitizer|runtime error:' mutant-oldhook.log

      # Mutants 3 to 5: a stop leaves the scan service open, a start opens it
      # before it has begun, and shutdown() does not look at the worker slot.
      # Mutant 6: shutdown() takes a slot from before a soft reset for a worker.
      for mutant in scanopen scanearly scanworker scanstale; do
        cp "$work/zeniba_net_service.c.orig" "$service"
        if [ "$mutant" = scanopen ]; then
          substituteInPlace "$service" --replace-fail '    zn_scansvc_close();' '    (void)0;'
          expect='FAIL Scanner refuses as busy after a stop'
        elif [ "$mutant" = scanworker ]; then
          substituteInPlace "$service" \
            --replace-fail '    if (zeniba_sv_occupant(ZENIBA_SLOT_WORKER) != 0 && zr_worker_ready()) {' '    if (false) {'
          expect='FAIL Service.shutdown raises EBUSY while the worker slot is occupied'
        elif [ "$mutant" = scanstale ]; then
          substituteInPlace "$service" \
            --replace-fail '(ZENIBA_SLOT_WORKER) != 0 && zr_worker_ready()) {' '(ZENIBA_SLOT_WORKER) != 0) {'
          expect='FAIL a slot left over from before a soft reset does not refuse shutdown'
        else
          substituteInPlace "$service" \
            --replace-fail '    if (!start_service()) {' '    zn_scansvc_open();
          if (!start_service()) {'
          expect='FAIL Scanner refuses as busy while the service starts'
        fi
        status=0
        JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_host/run.sh" \
          "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
          ${pinned.mbedtls} "$work" $mutant > mutant-$mutant.log 2>&1 || status=$?
        cat mutant-$mutant.log
        [ "$status" -ne 0 ]
        grep -qx "ok   unix port rebuilt for mutant $mutant" mutant-$mutant.log
        test "$(grep -m1 '^FAIL ' mutant-$mutant.log)" = "$expect"
      done

      echo 'ok   mutants nocover, oldhook, scanopen, scanearly, scanworker and scanstale caught'
      mkdir "$out"
      cp test-log mutant-*.log "$out/"
    '';
  };

  # N45: the patched shell and the production service together, with the
  # real Rust rules and supervisor, the station, resolver, lwIP and Mbed TLS.
  serviceWorkflowTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-service-workflow";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/service_workflow
        ./test/native/service_host
        ./test/native/shutdown_cover
        ./test/native/tls_client
        ./test/profile/usermod/zpvtest/modzpvtest.c
        ./patches/lwip-dns-flush.patch
        ./patches/n45-shell-native-service.patch
        ./patches/k09-shell-tick.patch
        ./patches/n45-volumes-attach.patch
        ./patches/k16-shell-stuck.patch
        ./patches/launch-pending-shell.patch
        ./patches/format-stops-apps.patch
        ./test/shell/k16_fake.py
        ../netconfig/c/vfs-fat-close-invalidates.patch
        ../launcher/main.py
        ../launcher/zeniba_shell.py
        ../launcher/zeniba_ui.py
        ../launcher/zeniba_icons.py
        ../launcher/test/shellkit.py
        ../launcher/test/fake
        ../volumes/test/fake
        ../usbdisk/test/fake/rp2.py
        ../launcher/test/unix/zsv
        ../packages/zeniba_packages.py
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../usbdisk/zeniba_disk.py
        ../usbdisk/test/fake/rp2.py
        ../../apps/clock/main.py
        ../../apps/minutely/app.json
        ../../apps/minutely/worker.py
        ../../firmware/net
        ../../firmware/runtime
        ../../firmware/usbdisk
        ../../firmware/storage
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.openssl
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      work="$TMPDIR/service-workflow"
      repo="$work/repo"
      mkdir -p "$work"
      cp -RL --no-preserve=mode "$src" "$repo"

      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_workflow/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      grep -qx 'ok   rust rules and supervisor library built' test-log
      grep -qE '^ok   lwIP library built \([0-9]+ files\)$' test-log
      grep -qx 'ok   Mbed TLS library built' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'service workflow: ok' test-log
      grep -qx 'ok   test run (status 0)' test-log

      service="$repo/firmware/runtime/zeniba_net_service.c"
      cp "$service" "$work/zeniba_net_service.c.orig"

      # Mutant 1: step() no longer polls the native transfer machine.
      substituteInPlace "$service" \
        --replace-fail '    znx_xfer_poll(link, now);' '    (void)0;'
      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_workflow/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" polling > mutant-polling.log 2>&1 || status=$?
      cat mutant-polling.log
      [ "$status" -ne 0 ]
      grep -qx 'ok   unix port rebuilt for mutant polling' mutant-polling.log
      test "$(grep -m1 '^FAIL ' mutant-polling.log)" = \
        'FAIL the paced HTTPS response is in progress after association, DHCP and DNS'
      ! grep -qE 'AddressSanitizer|runtime error:' mutant-polling.log

      # Mutant 2: step() no longer advances the worker handover.
      cp "$work/zeniba_net_service.c.orig" "$service"
      touch "$service"
      substituteInPlace "$service" \
        --replace-fail '    znh_step();' '    (void)0;'
      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/native/service_workflow/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" handover > mutant-handover.log 2>&1 || status=$?
      cat mutant-handover.log
      [ "$status" -ne 0 ]
      grep -qx 'ok   unix port rebuilt for mutant handover' mutant-handover.log
      test "$(grep -m1 '^FAIL ' mutant-handover.log)" = \
        'FAIL the production handover delivered EV_NET to the worker'
      ! grep -qE 'AddressSanitizer|runtime error:' mutant-handover.log

      echo 'ok   mutants polling and handover caught'
      mkdir "$out"
      cp test-log mutant-polling.log mutant-handover.log "$out/"
    '';
  };

  # CTF12: the access point of the CTF image on the unix port: the network service, the radio runtime, the rules, the HTTP server, lwIP,
  # the DHCP server and the driver, all with the image's patches, on a model of the
  # radio chip with phones. run.sh builds and catches the mutants.
  ctfRadioTests = pkgs.stdenv.mkDerivation (ctfRustProfile // {
    name = "check-netnative-ctf-radio-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./ctf
        ./stack/zeniba_stack_guard.h
        ./patches/ctf11-service-http.patch
        ./patches/ctf12-service-radio.patch
        ./patches/ctf16-service-udp.patch
        ./patches/ctf12-cyw43-ap.patch
        ./patches/ctf12-network-cyw43.patch
        ./patches/n50-ap-dhcp-server.patch
        ./patches/lwip-dns-flush.patch
        ./patches/scan-before-service.patch
        ./test/native/ctf_radio
        ./test/native/http_transport
        ./test/native/service_host
        ./test/native/service_workflow/usermod
        ./test/native/shutdown_cover
        ./test/native/tls_client/shim
        ./test/profile/usermod/zpvtest/modzpvtest.c
        ../launcher/test/unix/zsv
        ../../firmware/net
        ../../firmware/runtime
        ../../firmware/usbdisk
        ../../firmware/storage
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash experiment/netnative/test/native/ctf_radio/run.sh \
        "$PWD" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$TMPDIR/ctf-radio" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      grep -qE '^ctf radio: ok \(408 scenarios, ' test-log
      test "$(grep -c '^ok   mutant [a-z0-9]* caught$' test-log)" -eq 50
      grep -qx 'ctf radio mutants: ok' test-log
      mkdir "$out"
      cp test-log "$out/"
    '';
  });

  # CTF11: the HTTP server of the CTF image end to end on the unix port: the
  # patched network service, the binding, the Rust session rules, the lwIP
  # transport and real TCP clients. run.sh builds and catches the mutants.
  httpTransportTests = pkgs.stdenv.mkDerivation (ctfRustProfile // {
    name = "check-netnative-http-transport-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./ctf
        ./patches/ctf11-service-http.patch
        ./patches/lwip-dns-flush.patch
        ./patches/scan-before-service.patch
        ./test/native/http_transport
        ./test/native/service_host
        ./test/native/service_workflow/usermod
        ./test/native/shutdown_cover
        ./test/native/tls_client/shim
        ./test/profile/usermod/zpvtest/modzpvtest.c
        ../launcher/test/unix/zsv
        ../../firmware/net
        ../../firmware/runtime
        ../../firmware/usbdisk
        ../../firmware/storage
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash experiment/netnative/test/native/http_transport/run.sh \
        "$PWD" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$TMPDIR/http-transport" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      grep -qxE 'http transport: ok \([0-9]+ checks\)' test-log
      grep -qxE 'http transport heap: ok \([0-9]+ checks\)' test-log
      grep -qx 'http transport mutants: ok' test-log
      mkdir "$out"
      cp test-log "$out/"
    '';
  });

  # N46: the N45 production-service workflow port drives the same scenarios
  # as the N01 legacy replay and the N02 system traces, plus the Settings,
  # two-transfer, time-beside-transfer and TLS fail-closed cases. Each trace
  # is compared field by field with the freshly regenerated V1 traces; every
  # difference must be listed with its exact values in test/parity/compare.py
  # and in the expected-differences table in experiment/netnative/README.md.
  # One port build serves every scenario; five planted mutants (V1 trace edit,
  # duplicate EV_END, double handover retry, stale EV_READABLE after close and
  # a double service start at wake) must fail for their intended reason.
  # Needs no image; V1 host checks are untouched.
  parityTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-parity";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/parity
        ./test/legacy
        ./test/system
        ./test/native/service_workflow
        ./test/native/service_host
        ./test/native/shutdown_cover
        ./test/native/tls_client
        ../network-service/zeniba_net.py
        ../network-service/zeniba_net_device.py
        ../network-service/zeniba_net_cases.py
        ../network-service/test
        ../refapps/zeniba_netapi.py
        ../netconfig/main.py
        ../netconfig/zeniba_wifi.py
        ../netconfig/test
        ../../tools/paced-fixture/fixture.py
        ./test/profile/usermod/zpvtest/modzpvtest.c
        ./patches/lwip-dns-flush.patch
        ./patches/n45-shell-native-service.patch
        ./patches/k09-shell-tick.patch
        ./patches/k16-shell-stuck.patch
        ./patches/launch-pending-shell.patch
        ./patches/format-stops-apps.patch
        ./test/shell/k16_fake.py
        ./patches/n45-volumes-attach.patch
        ../netconfig/c/vfs-fat-close-invalidates.patch
        ../launcher/main.py
        ../launcher/zeniba_shell.py
        ../launcher/zeniba_ui.py
        ../launcher/zeniba_icons.py
        ../launcher/test/shellkit.py
        ../launcher/test/fake
        ../launcher/test/unix/zsv
        ../packages/zeniba_packages.py
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../usbdisk/zeniba_disk.py
        ../usbdisk/test/fake/rp2.py
        ../../apps/clock/main.py
        ../../apps/minutely/app.json
        ../../apps/minutely/worker.py
        ../../firmware/net
        ../../firmware/runtime
        ../../firmware/usbdisk
        ../../firmware/storage
        ../../firmware/Cargo.toml
        ../../firmware/Cargo.lock
        ../../firmware/src
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.openssl
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      work="$TMPDIR/parity"
      repo="$work/repo"
      mkdir -p "$work"
      cp -RL --no-preserve=mode "$src" "$repo"
      status=0
      JOBS=$NIX_BUILD_CORES bash "$repo/experiment/netnative/test/parity/run.sh" \
        "$repo" ${reference.sources.micropython} ${lwipSrc} ${cyw43Src} \
        ${pinned.mbedtls} "$work" ${v1Ports.netcfg}/bin/micropython \
        ${v1Ports.shell}/bin/micropython > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      # Each expected difference is pinned to its exact (V1, native) values.
      grep -qx "note expected difference clock_sync /events/1/peer/0 (fixture-dns): V1='10.0.0.2' native='10.0.0.100'" test-log
      grep -qx 'note expected difference handover_queue /events/2/posts (handover-retry): V1=1 native=2' test-log
      grep -qx 'note expected difference handover_queue /result/posts_same_generation (handover-retry): V1=1 native=2' test-log
      grep -qx 'note expected difference handover_queue /counters/posts (handover-retry): V1=2 native=3' test-log
      grep -qx 'note expected difference handover_queue /counters/accepted (handover-retry): V1=1 native=2' test-log
      test "$(grep -c '^note expected difference ' test-log)" -eq 5
      # Every planted mutant must fail for its intended reason.
      grep -q '^FAIL compare legacy_good: undocumented difference at /result/status' test-log
      grep -q '^FAIL compare legacy_good: undocumented difference at /after_close/' test-log
      grep -q "^FAIL compare handover_queue: expected-difference values changed at /counters/accepted (handover-retry): expected V1=1 native=2, got V1=1 native=3" test-log
      grep -q '^FAIL compare legacy_cancelled: undocumented difference at /after_close/' test-log
      grep -q '^FAIL compare wake: undocumented difference at /counters/start_sequence/len: V1=2 native=3' test-log
      grep -qx 'parity compare: ok' test-log
      test "$(grep -c '^ok parity scenario ' test-log)" -eq 20
      test "$(grep -c '^ok compare ' test-log)" -eq 20
      test "$(grep -c '^ok parity mutant caught by: ' test-log)" -eq 5
      grep -qx 'ok parity mutant caught by: v1 trace edit' test-log
      grep -qx 'ok parity mutant caught by: legacy_good' test-log
      grep -qx 'ok parity mutant caught by: handover retry twice' test-log
      grep -qx 'ok parity mutant caught by: stale EV_READABLE after close' test-log
      grep -qx 'ok parity mutant caught by: wake starts twice' test-log
      grep -qx 'parity: ok' test-log
      mkdir "$out"
      cp test-log "$out/"
      cp "$work/v1-build.log" "$out/v1-build.log"
      cp "$work/compare.log" "$out/compare.log"
      cp "$work/mutant-v1-compare.log" "$out/mutant-v1-compare.log"
      cp "$work/mutant-compare.log" "$out/mutant-compare.log"
      cp "$work/mutant-handover-compare.log" "$out/mutant-handover-compare.log"
      cp "$work/mutant-stale-compare.log" "$out/mutant-stale-compare.log"
      cp "$work/mutant-wake-compare.log" "$out/mutant-wake-compare.log"
    '';
  };

  # N41: test/native/legacy on its own unix port, built here and not in
  # unix-ports.nix because the mutants rebuild it with a changed
  # zeniba_net_legacy.c. run.sh builds the Rust bridge (the real transfer.rs
  # and legacy.rs, unchanged), the port with zeniba_net_legacy.c, zeniba_ops.c
  # and the _zlgtest binding, runs test_legacy.py with the V1 service and
  # facade as the oracle, then plants the mutants. Needs no image. The greps
  # name every case and the result counts, so an empty run cannot pass.
  legacyTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-legacy-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/legacy
        ../../firmware/runtime/zeniba_net_legacy.c
        ../../firmware/runtime/zeniba_net_legacy.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/transfer.rs
        ../../firmware/src/net/http/body.rs
        ../../firmware/src/net/http/head.rs
        ../../firmware/src/net/http/legacy.rs
        ../network-service/zeniba_net.py
        ../refapps/zeniba_netapi.py
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/legacy/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/legacy" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in shape_and_ticks download_events chunked_and_drain direct_events_with_eight_entries \
        callback_path callback_open_failures stopped_owner_without_a_post stale_post_ends_silently \
        full_queue_retries link_loss_and_errors close_semantics owner_rules limits_and_ids \
        readinto_shapes object_failure_rolls_back properties_are_read_only shutdown_codes \
        differential_arguments differential_sequences; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   bridge library from transfer.rs' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qE '^note differential arguments: [0-9]+ open calls compared with V1, 0 differences$' test-log
      grep -qE '^note differential sequences: 400 sequences, [0-9]+ calls compared with V1, 0 differences$' test-log
      grep -qx 'legacy: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 12
      test "$(tail -n 1 test-log)" = "legacy facade host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N44: test/native/handover on its own unix port, built here for the same
  # reason as legacyTests (the mutants rebuild it). The worker handover
  # (zeniba_net_handover.c) with the real facade object, zeniba_ops.c and a
  # binding that plays the supervisor, the worker's dispatcher and the module
  # cache; the V1 hand_over() of zeniba_netapi.py is the oracle.
  handoverTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-handover-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/handover
        ../../firmware/runtime/zeniba_net_handover.c
        ../../firmware/runtime/zeniba_net_handover.h
        ../../firmware/runtime/zeniba_net_legacy.c
        ../../firmware/runtime/zeniba_net_legacy.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/zeniba_supervisor.h
        ../network-service/zeniba_net.py
        ../refapps/zeniba_netapi.py
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/handover/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/handover" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in install_then_post other_slot_and_modules_untouched early_worker full_queue_retries \
        full_queue_blocks_install_event replacement service_epoch wake operation_entries open_failure \
        install_failure lost_entry post_recheck system_calls_do_not_raise differential_sequences; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qE '^note differential sequences: 300 sequences, [0-9]+ observations compared with V1, 0 differences$' test-log
      grep -qx 'handover: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 12
      test "$(tail -n 1 test-log)" = "handover host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N52: test/native/radio on its own unix port, built here and not in
  # unix-ports.nix because the mutants rebuild it with a changed
  # znet_radio.c, mode.rs or claim.rs. run.sh builds the Rust bridge (the
  # real claim.rs, mode.rs and scan.rs, unchanged), the port with
  # znet_radio.c, modznet.c (with ZNET_WITH_RADIO), zeniba_ops.c and the
  # _znrtest binding, runs test_radio.py, then plants the mutants. Needs no
  # image. The greps name every case and the result counts, so an empty run
  # cannot pass.
  radioTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio
        ../../firmware/net/net_abi.h
        ../../firmware/runtime/znet_radio.c
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/claim.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/mode.rs
        ../../firmware/src/net/scan.rs
        ../../firmware/src/net/station.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/radio/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/radio" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in info_and_capabilities no_service claim_rules argument_rules stale_clients_authorization hotspot_open_and_protected \
        never_open_on_failure takeover_rules station_connect_and_fresh_address \
        ordered_transitions_and_events stalled_scan owner_stop_behind_stalled_scan \
        clean_release_rejoins_saved owner_stop_and_crash failed_cleanup_reboots system_priority \
        vm_reset configure clients object_failure_rolls_back no_secret_leaks; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   bridge library from claim.rs, mode.rs and scan.rs' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'radio: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 21
      test "$(tail -n 1 test-log)" = "radio binding host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N59: test/native/wlan on its own unix port, built here for the same reason
  # as radioTests: the mutants rebuild it with a changed znet_wlan.c or scan.rs.
  # run.sh builds one Rust library (radio_bridge.rs of the N52 test, which
  # includes the real claim.rs, mode.rs and scan.rs, and scan_rules.rs of the
  # N26 test over an unchanged scan.rs), the port with znet_wlan.c,
  # znet_radio.c, modznet.c (with ZNET_WITH_RADIO and ZNET_WITH_WLAN), the
  # real scan.c and scan_service.c and the _znrtest and _znwtest bindings,
  # and runs test_wlan.py. The greps name every case and the result counts.
  wlanTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-wlan-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/wlan
        ./test/native/radio
        ./test/scan_service
        ../network-service/test/scan_stub
        ../../firmware/net/net_abi.h
        ../../firmware/net/scan.c
        ../../firmware/net/scan.h
        ../../firmware/net/scan_service.c
        ../../firmware/net/scan_service.h
        ../../firmware/runtime/znet_radio.c
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/znet_wlan.c
        ../../firmware/runtime/znet_wlan.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/claim.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/mode.rs
        ../../firmware/src/net/scan.rs
        ../../firmware/src/net/station.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/wlan/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/wlan" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in constants_and_aliases queries_need_no_claim authority_each_setter stale_and_foreign_grants key_rules \
        sta_active_connect_disconnect ap_staging staged_claim_isolation config_rules ifconfig_ipconfig \
        stations_authority status_values scan_pending_and_results scan_filters_and_arguments scan_ownership \
        scan_cancel_and_errors owner_stop_and_reset redaction; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   bridge library from claim.rs, mode.rs and scan.rs' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'wlan: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 25
      test "$(tail -n 1 test-log)" = "wlan binding host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N57: test/native/socket on its own unix port, built here for the same
  # reason as handoverTests (the mutants rebuild it). The socket objects
  # (znet_socket.c) with a binding that plays the bound instance and a model of
  # the service; see test/native/socket/usermod/zstest.c for what it models.
  socketTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-socket-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/socket
        ../../firmware/runtime/znet_socket.c
        ../../firmware/runtime/znet_socket.h
        ../../firmware/runtime/znet_poll.c
        ../../firmware/runtime/znet_poll.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/net/net_abi.h
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/socket/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/socket" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in constructor nonblocking_modes addresses listen_accept foreign_instance admission_fifth_peer \
        partial_write recv_and_eof connect_flow error_table service_defects datagram_boundaries \
        datagram_empty_and_large datagram_truncation options multicast multicast_lifetime close finaliser \
        owner_stop_and_shutdown interface_epoch service_failures attributes bad_arguments; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'socket: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 22
      test "$(tail -n 1 test-log)" = "socket host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N58: test/native/poll on its own unix port. The poll ioctl and the poller
  # (znet_poll.c) over the socket objects (znet_socket.c) and the model of the
  # service of test/native/socket/usermod/zstest.c, which answers poll() from
  # the readiness contract in znet_socket.h. The run also compares the vendor
  # select.poll on the same sockets and plants mutants.
  pollTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-poll-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/poll
        ./test/native/socket/usermod
        ../../firmware/runtime/znet_socket.c
        ../../firmware/runtime/znet_socket.h
        ../../firmware/runtime/znet_poll.c
        ../../firmware/runtime/znet_poll.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/net/net_abi.h
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/poll/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/poll" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in module object_results zero_time blocking_waits masks states error_and_hangup no_idle_spin \
        stale_handles service_defects lifecycle reentrancy; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'poll: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 21
      test "$(tail -n 1 test-log)" = "poll host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N68: test/native/http_server on its own unix port. The HTTP server
  # binding (znet_http_server.c) with modznet.c (ZNET_WITH_HTTP_SERVER), the
  # real N65 to N67 Rust modules and the thin ffi/http_server.rs compiled as a test
  # static library, and a scripted TCP transport in _zhtest.
  httpServerTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-http-server-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/http_server
        ../../firmware/runtime/znet_http_server.c
        ../../firmware/runtime/znet_http_server.h
        ../../firmware/runtime/znet_http_client.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/net/net_abi.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/admission.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/http/server_parse.rs
        ../../firmware/src/net/http/reply.rs
        ../../firmware/src/net/http/session.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http_server.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/http_server/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/http_server" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in design_example method_path_headers_and_body replies_head_and_bodyless \
        malformed_request concurrency_and_transient stale_generations_and_peer_close \
        reply_headers server_close_frees_peers arguments_and_lifecycle keep_alive_and_pipelining \
        streamed_close_and_finalisers body_size_and_413 events_overflow_and_resignal \
        cross_core_interleave teardown_lifecycle peer_slot_reuse transport_reentry \
        body_backpressure_and_chunked lock_coverage listener_close_overflow \
        listener_close_orphan events_requeue_on_raise; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'ok   modznet.c compiles with ZNET_WITH_HTTP and ZNET_WITH_HTTP_SERVER' test-log
      grep -qx 'http server: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 42
      test "$(tail -n 1 test-log)" = "http server host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N78: test/native/portal on its own unix port. The portal binding
  # (znet_portal.c) and the portal hook of znet_http_server.c with modznet.c
  # (ZNET_WITH_HTTP_SERVER, ZNET_WITH_PORTAL), the real N65 to N68 HTTP
  # server Rust rules, portal.rs and ffi/portal.rs compiled as a test static
  # library, and a scripted TCP transport and portal service in _zptest.
  portalTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-portal-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/portal
        ./test/dhcp
        ./patches/n50-ap-dhcp-server.patch
        ../../firmware/runtime/znet_portal.c
        ../../firmware/net
        ../../firmware/runtime/znet_portal.h
        ../../firmware/runtime/znet_http_server.c
        ../../firmware/runtime/znet_http_server.h
        ../../firmware/runtime/znet_http_client.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/net/net_abi.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/admission.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/portal.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/http/server_parse.rs
        ../../firmware/src/net/http/reply.rs
        ../../firmware/src/net/http/session.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http_server.rs
        ../../firmware/src/net/ffi/portal.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/portal/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/portal" \
        ${lwipSrc} "$src/experiment/netnative/patches/n50-ap-dhcp-server.patch" \
        "$src/experiment/netnative/test/dhcp" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in enable_and_rollback rollback_every_step epoch_change_before_dns_open \
        probes_fixed_local_url dhcp_dns_lifecycle teardown_on_each_trigger \
        op_finaliser_pending op_finaliser_reuse publication_race_revalidation \
        queued_enable_link_race finaliser_teardown worker_portal_on_core0 \
        pending_then_close stale_portal_result redirected_slow_body_deadline \
        redirected_pipelined_bytes arguments_and_ownership; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'portal: ok' test-log
      grep -qx 'portal host tests: ok' test-log
      grep -qx 'ok   native N50 patch applies' test-log
      grep -qx 'portal net host tests: ok' test-log
      grep -qx 'ok   native portal net build sanitized (status 0)' test-log
      grep -qx 'ok   native portal net build plain (status 0)' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 26
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N72: test/native/ws on its own unix port. The WebSocket server binding
  # (znet_ws.c) and the Request.upgrade_websocket hook of znet_http_server.c
  # with modznet.c (ZNET_WITH_WS and ZNET_WITH_HTTP_SERVER), the real N65 to
  # N71 Rust modules and the thin ffi/http_server.rs and ffi/ws.rs compiled as
  # a test static library, and the scripted TCP transport in _zhtest.
  wsTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-ws-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/ws
        ../../firmware/runtime/znet_http_server.c
        ../../firmware/runtime/znet_http_server.h
        ../../firmware/runtime/znet_ws.c
        ../../firmware/runtime/znet_ws.h
        ../../firmware/runtime/znet_http_client.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/net/net_abi.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/admission.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/http/server_parse.rs
        ../../firmware/src/net/http/reply.rs
        ../../firmware/src/net/http/session.rs
        ../../firmware/src/net/ws/digest.rs
        ../../firmware/src/net/ws/frame.rs
        ../../firmware/src/net/ws/output.rs
        ../../firmware/src/net/ws/upgrade.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http_server.rs
        ../../firmware/src/net/ffi/ws.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/ws/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/ws" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in rfc6455_handshake upgrade_reuses_slot leftover_frame_bytes \
        message_limit_2048 event_overflow_closed control_full_closed \
        append_fail_mixed append_reentry read_backpressure stale_event_resignal \
        four_peers_echo slow_reader_isolation fragmented_utf8_and_invalid \
        unmasked_frame_closes_1002 ping_pong_native close_handshake_and_deadline \
        failed_upgrades stale_sends server_close_closed_events peer_finaliser \
        blocked_101_stall_and_close upgrade_capacity_refusal close_both_orders \
        orphan_listener_fallback; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'ok   modznet.c compiles with ZNET_WITH_HTTP, ZNET_WITH_HTTP_SERVER and ZNET_WITH_WS' test-log
      grep -qx 'ok   no outbound WebSocket client' test-log
      grep -qx 'ws: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 27
      test "$(tail -n 1 test-log)" = "ws server host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N60: test/native/guest_resolver on its own unix port. A staged copy of
  # zeniba_loader.c with patches/n60-guest-resolver.patch and its znet_guest.c
  # seam, the real N23 resolver over a scripted DNS client, and the real
  # N59/N57/N58 module globals; forward and worker slots, package shadowing,
  # unbound stock imports, cache isolation, numeric and pending named lookup,
  # and mutants. The patch is not applied to V1 or any image.
  guestResolverTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-guest-resolver-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/guest_resolver
        ./patches/n60-guest-resolver.patch
        ../../firmware/runtime/zeniba_loader.c
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/znet_socket.c
        ../../firmware/runtime/znet_socket.h
        ../../firmware/runtime/znet_poll.c
        ../../firmware/runtime/znet_poll.h
        ../../firmware/runtime/znet_wlan.c
        ../../firmware/runtime/znet_wlan.h
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/runtime/tests/unix/zeniba/zltest.c
        ../../firmware/net/net_abi.h
        ../../firmware/net/resolver.c
        ../../firmware/net/resolver.h
        ../../firmware/net/scan.h
        ../../firmware/net/scan_service.h
      ];
    };
    nativeBuildInputs = [
      pkgs.python3
      pkgs.patch
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/guest_resolver/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/guest_resolver" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in standard_imports package_shadowing unbound_system_imports cache_isolation \
        numeric_lookup named_lookup teardown_cancels reset_cancels worker_lookup rebind_cancels \
        lookup_errors; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   loader staged with the guest resolver patch' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'guest resolver: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 15
      test "$(tail -n 1 test-log)" = "guest resolver host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N61: test/native/examples on its own unix port. The example apps in
  # examples/tcp and examples/udp through the staged N60 guest resolver seam
  # and the real N14 znet base module, over the N57/N58 socket and poll
  # bindings, the N57 service model (zstest.c), the N60 DNS fixture (zngtest.c)
  # and the N14 runtime fixture (zntest.c). Callback echo with forced short
  # writes, several peers, EOF/reset, stalled-peer deadline, setup failure
  # cleanup, UDP multicast join/leave, no busy loop, and mutants.
  examplesTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-examples-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./examples
        ./test/native/examples
        ./test/native/socket/usermod
        ./test/native/guest_resolver/usermod
        ./test/native/guest_resolver/include
        ./test/native/modznet/usermod
        ./patches/n60-guest-resolver.patch
        ../../firmware/runtime/zeniba_loader.c
        ../../firmware/runtime/zeniba_loader.h
        ../../firmware/runtime/znet_socket.c
        ../../firmware/runtime/znet_socket.h
        ../../firmware/runtime/znet_poll.c
        ../../firmware/runtime/znet_poll.h
        ../../firmware/runtime/znet_wlan.c
        ../../firmware/runtime/znet_wlan.h
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/tests/unix/zeniba/zltest.c
        ../../firmware/net/net_abi.h
        ../../firmware/net/resolver.c
        ../../firmware/net/resolver.h
        ../../firmware/net/scan.h
        ../../firmware/net/scan_service.h
      ];
    };
    nativeBuildInputs = [
      pkgs.python3
      pkgs.patch
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/examples/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/examples" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in seam_imports tcp_echo_short_writes tcp_several_peers tcp_eof_and_reset \
        tcp_eagain_bound tcp_idle_deadline setup_failure_cleanup \
        udp_unicast_and_multicast no_busy_loop; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   loader staged with the guest resolver patch' test-log
      grep -qx 'ok   unix port built' test-log
      grep -qx 'examples: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 4
      test "$(tail -n 1 test-log)" = "examples host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N79: the walk-up example app on a plain unix port (variant zeniba-walkup,
  # ASan and UBSan). examples/walkup/main.py runs against stub znet, _zeniba
  # and display seams; the cases cover claim, hotspot, listener, portal enable
  # and disable, link loss, listener close, stop() called directly (the Processes
  # call site is not wired; see examples/walkup/README.md), release retry and
  # reboot-needed, refusals with unwind, and stale events after a teardown.
  # Each mutant of the app must fail its named case.
  walkupTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-walkup-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./examples/walkup
        ./test/native/walkup
      ];
    };
    nativeBuildInputs = [
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/walkup/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/walkup" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in open_portal_on portal_disabled toggle_portal protected_key \
        refused_empty_key stop_processes release_failure release_retry busy_claim \
        port_busy watch_refused timer_refused link_loss_restores listener_closed \
        link_down_drops_op stale_link_up_after_port_busy stale_link_down_after_reboot \
        stale_link_up_after_reboot portal_refused portal_result_failure \
        render_without_shell; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 16
      test "$(tail -n 1 test-log)" = "walkup host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N79: the walk-up status screens, rendered from examples/walkup/main.py
  # through the recording sh of walkup-preview/render.py. Every state must fit
  # the 160 by 120 panel, and the committed previews must match byte for byte.
  walkupPreview = pkgs.stdenv.mkDerivation {
    name = "check-netnative-walkup-preview";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./examples/walkup
        ./walkup-preview
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontBuild = true;
    dontStrip = true;
    doCheck = true;
    checkPhase = ''
      python3 -I "$src/experiment/netnative/walkup-preview/render.py" "$src" "$TMPDIR/previews" \
        | tee render-log
      grep -qx 'walkup previews: 10 states' render-log
      diff -r "$src/experiment/netnative/walkup-preview/previews" "$TMPDIR/previews"
    '';
    installPhase = ''
      mkdir "$out"
      cp -r "$TMPDIR/previews" "$out/"
    '';
  };

  # N80: test/native/lifecycle on the zeniba-netlifecycle unix port (ASan and
  # UBSan): the N52 radio binding with the real claim, mode and scan rules
  # through the radio bridge, and the lifecycle cases of the walk-up owner,
  # a worker beside a held foreground, a forced takeover switch, failed cleanup,
  # USB handoff and wake, and a callback from an ended VM. Each of the eleven
  # mutants of the binding, the rules and the test binding must fail its case.
  lifecycleTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-lifecycle-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/lifecycle
        ./test/native/radio/radio_bridge.rs
        ../../firmware/net/net_abi.h
        ../../firmware/runtime/znet_radio.c
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/claim.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/mode.rs
        ../../firmware/src/net/scan.rs
        ../../firmware/src/net/station.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/lifecycle/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/lifecycle" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in walkup_stop_releases_and_rejoins crash_takes_the_stop_path \
        protected_stop_rejoins stale_generation_stop_ignored \
        home_hold_keeps_claim owned_worker_stop forced_switch_by_takeover \
        failed_cleanup_on_stop_reboots usb_handoff_offline \
        wake_rejoins_saved_selection stale_callback_after_reset; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 11
      test "$(tail -n 1 test-log)" = "lifecycle host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N80: the N01 legacy replay and the N02 system replays (test/native/run.py,
  # the same scripts and mutants as netnative-host-tests), run on their own so
  # the lifecycle row names them. Needs the netcfg port and the S06 log.
  lifecycleReplays = pkgs.runCommand "check-netnative-lifecycle-replays"
    {
      nativeBuildInputs = [
        pkgs.python3
        pkgs.openssl
      ];
      src = hostSrc;
    }
    ''
      status=0
      python3 -I "$src/experiment/netnative/test/native/run.py" \
        --netcfg-upy ${ports.netcfg}/bin/micropython \
        --netconfig-log ${netconfig.hostTests}/logs/wifi_network.log \
        --repo "$src" --jobs "$NIX_BUILD_CORES" \
        --only legacy clock_sync handover_queue owner_stop home sleep reconnect \
          save_during_download trial_failed usb > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      for r in legacy clock_sync handover_queue owner_stop home sleep reconnect \
        save_during_download trial_failed usb; do
        grep -qx "ok   replay $r (status 0)" test-log
      done
      test "$(grep -c '^ok   replay mutant ' test-log)" -eq 10
      grep -qx 'netnative host tests: ok' test-log
      mkdir "$out"
      cp test-log "$out/"
    '';

  # N73: test/native/live on its own unix port. The live WebSocket example
  # app in examples/live over the real N68 HTTP server and N72 WebSocket
  # bindings, the N65 to N71 Rust rules and the shared N72 scripted TCP
  # transport (_zhtest), with scripted HTTP/1.1 and RFC 6455 wire peers and
  # example mutants built in place in one stable copy.
  liveExampleTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-live-example-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./examples/live
        ./test/native/live
        ./test/native/ws
        ../../firmware/runtime/znet_http_server.c
        ../../firmware/runtime/znet_http_server.h
        ../../firmware/runtime/znet_ws.c
        ../../firmware/runtime/znet_ws.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/runtime/zeniba_op_open.h
        ../../firmware/net/net_abi.h
        ../../firmware/src/net/abi.rs
        ../../firmware/src/net/admission.rs
        ../../firmware/src/net/handles.rs
        ../../firmware/src/net/schedule.rs
        ../../firmware/src/net/http/server_parse.rs
        ../../firmware/src/net/http/reply.rs
        ../../firmware/src/net/http/session.rs
        ../../firmware/src/net/ws/digest.rs
        ../../firmware/src/net/ws/frame.rs
        ../../firmware/src/net/ws/output.rs
        ../../firmware/src/net/ws/upgrade.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http_server.rs
        ../../firmware/src/net/ffi/ws.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.python3
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/live/run.sh" \
        "$src" ${reference.sources.micropython} "$TMPDIR/live" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in page_fetch text_binary_echo burst_ordered_echo eagain_backpressure \
        reconnect_after_close fifth_peer_refused slow_reader_isolation \
        origin_route_refused clean_teardown_on_stop; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'live: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 8
      test "$(tail -n 1 test-log)" = "live example host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N64: the znet.request HTTP/HTTPS client binding, firmware/runtime/
  # znet_http_client.c with modznet.c (ZNET_WITH_HTTP), the N62 request
  # serializer and N63 response parser through firmware/src/net/ffi/http.rs,
  # and the real lwIP/TLS fixture on a unix port with ASan and UBSan. No image
  # links it.
  httpClientTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-http-client-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/http_client
        ./test/native/tls_client
        ./test/lwip/include
        ../../firmware/net
        ../../firmware/runtime/znet_http_client.c
        ../../firmware/runtime/znet_http_client.h
        ../../firmware/runtime/modznet.c
        ../../firmware/runtime/modznet.h
        ../../firmware/runtime/zeniba_ops.c
        ../../firmware/runtime/zeniba_ops.h
        ../../firmware/runtime/zeniba_net_ops.c
        ../../firmware/runtime/zeniba_net_ops.h
        ../../firmware/runtime/zeniba_ipc_py.h
        ../../firmware/src/net/http/body.rs
        ../../firmware/src/net/http/head.rs
        ../../firmware/src/net/http/request.rs
        ../../firmware/src/net/http/response.rs
        ../../firmware/src/net/ffi/sync.rs
        ../../firmware/src/net/ffi/http.rs
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.openssl
      pkgs.python3
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      JOBS=$NIX_BUILD_CORES bash "$src/experiment/netnative/test/native/http_client/run.sh" \
        "$src" ${reference.sources.micropython} ${lwipSrc} ${pinned.mbedtls} "$TMPDIR/http" \
        > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      ! grep -q '^FAIL ' test-log
      for c in plain_get verified_tls non_200_body head_response partial_upload_writer \
        upload_writer_errors upload_read_writer headers_mutation_gc \
        head_then_bad_body_same_packet head_then_truncated_eof \
        owner_stop_releases_parsers http_reset_releases_parsers \
        http_shutdown_releases_parsers lifetime_close_cancel \
        partial_download chunked_download close_delimited cancel_mid_download \
        cancel_mid_upload timeout headers_validation methods_and_framing \
        one_request_per_call wrong_name_fail_closed untrusted_chain_fail_closed \
        expired_cert_fail_closed unset_clock_fail_closed bad_anchor_fail_closed; do
        grep -qx "case_$c: ok" test-log
      done
      grep -qx 'ok   unix port built' test-log
      grep -qx 'http client: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught by: ' test-log)" -eq 10
      test "$(tail -n 1 test-log)" = "http client host tests: ok"
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # The runtime directory the link check builds from: the image's runtime
  # sources with the N13 and N14a patches applied and the two network
  # tables and the N14b znet module (modznet.c) added to the user C module,
  # and the N41 facade (zeniba_net_legacy.c) and the N44 worker handover
  # (zeniba_net_handover.c). Nothing in the image calls them before N45, so
  # the link keeps them with --undefined and every port symbol they use must
  # resolve.
  # zeniba_net_ops.h and modznet.h need net_abi.h.
  portLockRuntime =
    pkgs.runCommand "netnative-n14a-runtime"
      {
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ../../firmware/net/scan.h
            ../../firmware/net/scan_service.h
            ../../firmware/net/net_abi.h
            ../../firmware/runtime
            ./patches/n13-runtime-net-life.patch
            ./patches/n14a-runtime-port-lock.patch
          ];
        };
        nativeBuildInputs = [ pkgs.patch ];
      }
      ''
        cp -r "$src/firmware/runtime" "$out"
        chmod -R u+w "$out"
        cp "$src/firmware/net/net_abi.h" "$out/"
        cp "$src/firmware/net/scan.h" "$src/firmware/net/scan_service.h" "$out/"
        (cd "$out" && patch -s -p3 --no-backup-if-mismatch < "$src/experiment/netnative/patches/n13-runtime-net-life.patch")
        (cd "$out" && patch -s -p3 --no-backup-if-mismatch < "$src/experiment/netnative/patches/n14a-runtime-port-lock.patch")
        grep -q '^uint32_t zno_port_lock(void) {$' "$out/zeniba_runtime.c"
        # init() claims the net lock after box_lock and before the tables
        # reset: zo_reset() and the N13 znl_reset() follow the claim.
        sed -n '/^static mp_obj_t zeniba_init(/,/^}/p' "$out/zeniba_runtime.c" > init-body
        claim=$(grep -n 'net_lock = spin_lock_instance' init-body | cut -d: -f1)
        box=$(grep -n 'box_lock = spin_lock_instance' init-body | cut -d: -f1)
        zr=$(grep -n '^    zo_reset();' init-body | cut -d: -f1)
        znl=$(grep -n '^    znl_reset();' init-body | cut -d: -f1)
        test -n "$claim" && test "$box" -lt "$claim" && test "$claim" -lt "$zr" && test "$zr" -lt "$znl"
        substituteInPlace "$out/micropython.cmake" --replace-fail \
          '    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_ops.c' \
          '    ''${CMAKE_CURRENT_LIST_DIR}/zeniba_ops.c
            ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_ops.c
            ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_life.c
            ''${CMAKE_CURRENT_LIST_DIR}/modznet.c
            ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_legacy.c
            ''${CMAKE_CURRENT_LIST_DIR}/zeniba_net_handover.c
            ''${CMAKE_CURRENT_LIST_DIR}/znet_radio.c
            ''${CMAKE_CURRENT_LIST_DIR}/znet_wlan.c'
        # Keep them with --undefined: the linker would otherwise drop what
        # nothing references, and an unresolved symbol in it would pass.
        cat >> "$out/micropython.cmake" <<'CMAKE'
target_link_options(usermod_zeniba INTERFACE
    "LINKER:--undefined=znh_step"
    "LINKER:--undefined=znh_reset"
    "LINKER:--undefined=znh_service_started"
    "LINKER:--undefined=znh_service_stopped"
    "LINKER:--undefined=znh_stats"
    "LINKER:--undefined=znlg_bind"
    "LINKER:--undefined=znlg_notify"
    "LINKER:--undefined=znlg_owner_stopped"
    "LINKER:--undefined=znlg_shutdown"
    "LINKER:--undefined=znlg_reset"
    "LINKER:--undefined=znlg_stats"
    "LINKER:--undefined=znlg_facade"
)
CMAKE
        # N57: the socket objects (znet_socket.c). The module table keeps the
        # module; --undefined keeps the functions the runtime calls from N45.
        cat >> "$out/micropython.cmake" <<'CMAKE'
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/znet_socket.c
)
target_link_options(usermod_zeniba INTERFACE
    "LINKER:--undefined=znsk_bind"
    "LINKER:--undefined=znsk_owner_stopped"
    "LINKER:--undefined=znsk_shutdown"
    "LINKER:--undefined=znsk_reset"
    "LINKER:--undefined=znsk_stats"
    "LINKER:--undefined=znsk_error_from_status"
    "LINKER:--undefined=znsk_identity"
)
CMAKE
        # N58: the poll ioctl and the poller (znet_poll.c). znet_socket.c calls
        # znpl_socket_poll and znet_poll.c calls znsk_ready, so each side is
        # linked against the other.
        cat >> "$out/micropython.cmake" <<'CMAKE'
target_sources(usermod_zeniba INTERFACE
    ''${CMAKE_CURRENT_LIST_DIR}/znet_poll.c
)
target_link_options(usermod_zeniba INTERFACE
    "LINKER:--undefined=znpl_stats"
    "LINKER:--undefined=znpl_reset"
    "LINKER:--undefined=znsk_ready"
)
CMAKE
      '';

  # The netnative firmware built from portLockRuntime. Never installed or
  # exported: only portLockLink reads it.
  portLockImage = renamed.overrideAttrs (old: {
    pname = "tufty2350-zeniba-netnative-n14a-link";
    postUnpack = old.postUnpack + ''

      # ZenibaOS N14a link check: point the runtime include at the patched
      # copy. Exactly one include names the runtime directory.
      inc=$(grep -o 'include(/nix/store/[^)]*/micropython.cmake)' $board/usermodules.cmake \
        | while read -r l; do d=''${l#include(}; d=''${d%/micropython.cmake)}; \
            if [ -e "$d/zeniba_runtime.c" ]; then echo "$l"; fi; done)
      test "$(printf '%s\n' "$inc" | grep -c .)" -eq 1
      substituteInPlace $board/usermodules.cmake --replace-fail "$inc" \
        "include(${portLockRuntime}/micropython.cmake)"
      grep -qF 'include(${portLockRuntime}/micropython.cmake)' $board/usermodules.cmake
    '';
  });

  portLockLink =
    pkgs.runCommand "check-netnative-port-lock-link"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
      }
      ''
        say() { echo "$@" | tee -a test-log; }
        elf=$(echo ${portLockImage}/*.elf)
        test -f "$elf"
        arm-none-eabi-nm "$elf" > syms
        # Defined in text: the port lock, the tables and every N13 seam the
        # runtime calls. An undefined symbol would have failed the link.
        for f in zno_port_lock zno_port_unlock zno_reset \
                 znl_reset znl_stop_slot znl_held znl_begin; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined in $elf"; exit 1; }
          say "ok   $f defined"
        done
        # N14b: the znet module and its three functions are linked; the
        # module table keeps them. znb_publish and znb_reset have no caller
        # before N45, so the linker drops them.
        grep -qE " R znet_module\$" syms || { say "FAIL znet_module not in $elf"; exit 1; }
        say "ok   znet_module defined"
        for f in znet_watch znet_events znet_unwatch; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined in $elf"; exit 1; }
          say "ok   $f defined"
        done
        # N41 and N44: --undefined kept the facade and the worker handover,
        # so the link resolved every port symbol they use: the supervisor,
        # the loader's module cache, the bound instance and the operation
        # table. znlg_port_post is supplied by the handover.
        for f in znh_step znh_reset znh_service_started znh_service_stopped znh_stats \
                 znlg_bind znlg_notify znlg_owner_stopped znlg_shutdown znlg_reset znlg_stats \
                 znlg_facade znlg_port_post \
                 zeniba_sv_post_event zeniba_sv_occupant zeniba_sv_phase zl_modules \
                 zi_port_bound zi_port_roots zo_open zo_close zo_signal zo_live; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined in $elf"; exit 1; }
          say "ok   $f defined"
        done
        if grep -qE " U (zno|znl|znlg|znh|znb|znet|znr|znsk|znpl|znw)_" syms; then say "FAIL undefined network symbol"; exit 1; fi
        say "ok   no undefined zno_, znl_, znlg_, znh_, znb_, znet_, znr_, znsk_, znpl_ or znw_ symbol"
        # The default netnative image carries none of it.
        arm-none-eabi-nm ${renamed}/zenibaos-netnative.elf > base
        if grep -qE " (zno|znl|znlg|znh|znb|znet|znr|znsk|znpl|znw)_" base; then say "FAIL default image has network symbols"; exit 1; fi
        say "ok   default netnative image has no zno_, znl_, znlg_, znh_, znb_, znet_, znr_, znsk_, znpl_ or znw_ symbol"
        # N52: znet_radio.c is compiled with the board flags, but nothing
        # references it before N45 and it is not kept with --undefined (its
        # port function znr_port_reboot has no definition yet), so the linker
        # drops it. The ELF holds no znr_ symbol: this proves it compiles, not
        # that it is in the image.
        if grep -qE " [TtRrDdBb] znr_" syms; then say "FAIL znr_ symbol linked before N45"; exit 1; fi
        say "ok   znr_ binding compiled and dropped by the linker"
        # N59: the same for znet_wlan.c. Its port function znw_port_now_ms and
        # the scan service it calls have no definition before N45.
        if grep -qE " [TtRrDdBb] znw_" syms; then say "FAIL znw_ symbol linked before N45"; exit 1; fi
        say "ok   znw_ binding compiled and dropped by the linker"
        # N57: the socket objects and their module, with every port symbol
        # they use (zi_port_bound) resolved.
        grep -qE " R znsk_module\$" syms || { say "FAIL znsk_module not in $elf"; exit 1; }
        say "ok   znsk_module defined"
        for f in znsk_bind znsk_owner_stopped znsk_shutdown znsk_reset znsk_stats znsk_error_from_status \
                 znsk_identity znsk_ready; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined in $elf"; exit 1; }
          say "ok   $f defined"
        done
        # N58: the poller module and the poll ioctl, with the socket objects
        # calling it and it calling them.
        grep -qE " R znpl_module\$" syms || { say "FAIL znpl_module not in $elf"; exit 1; }
        say "ok   znpl_module defined"
        for f in znpl_socket_poll znpl_stats znpl_reset; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined in $elf"; exit 1; }
          say "ok   $f defined"
        done
        say "netnative port lock link: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';
  # N43: test/wifi_native/test_wifi_native.py on the netwifi unix port, with
  # the real pages of experiment/setup. The source checks cover what a host
  # test cannot: no module of the binding writes a clock, and the binding
  # holds no key reader.
  # N45: the wired image links the real service. Every symbol below is a
  # definition in the ELF, so the link resolved the production bindings and
  # not a test double; no network symbol is undefined; what other rows own
  # (the radio claim binding N52, the access point and listeners N50 and N57,
  # the bounded step runner) is not in; and the V1 candidate, from which the
  # image derives, has none of it.
  # The shutdown watchdog cover and the cyw43 wait hook are linked, the
  # driver's waits call the hook and not mp_event_handle_nowait, the soft
  # reset arms the cover before the network stops and disarms it after, and
  # the test-only stall is in the stuck-shutdown image alone.
  # noStuckShutdown ELF... and panicRecovery ELF... fail on the first bad image.
  noStuckShutdown = pkgs.writeShellScript "no-stuck-shutdown" ''
    for e in "$@"; do
      if arm-none-eabi-nm "$e" | grep -qE " znc_test_stuck_shutdown\$"; then
        echo "FAIL $e contains the test-only stuck shutdown"; exit 1
      fi
      if arm-none-eabi-strings -n 8 "$e" | grep -q 'TEST stuck shutdown'; then
        echo "FAIL $e carries the test board name"; exit 1
      fi
    done
  '';
  panicRecovery = pkgs.writeShellScript "panic-recovery" ''
    for e in "$@"; do
      arm-none-eabi-nm "$e" | grep -qE " [Tt] zeniba_panic_reboot\$" \
        || { echo "FAIL $e lacks panic recovery"; exit 1; }
      if arm-none-eabi-nm "$e" | grep -qE " (zeniba_panic_test_inject|zeniba_panic_test_module)\$"; then
        echo "FAIL $e contains the test-only panic injector"; exit 1
      fi
    done
  '';
  serviceLink =
    pkgs.runCommand "check-netnative-service-link"
      {
        nativeBuildInputs = [
          pkgs.gcc-arm-embedded
          pkgs.binutils
        ];
      }
      ''
        say() { echo "$@" | tee -a test-log; }
        elf=${image}/zenibaos-netnative.elf
        test -f "$elf"
        arm-none-eabi-nm "$elf" > syms
        arm-none-eabi-nm ${cand}/zenibaos-v1-candidate.elf > v1syms
        # The production rules (Rust, firmware/src/net/ffi).
        for f in znx_station_resume znx_station_step znx_station_link znx_station_fill \
                 znx_xfer_open znx_xfer_poll znx_xfer_interrupt znx_xfer_reset znx_xfer_shutdown \
                 znx_xfer_owner_stopped znx_time_query znx_time_poll znx_scan_request \
                 znx_wifi_attach znx_wifi_save znx_wifi_start znx_wifi_join_network znx_wifi_reconnect; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f (production rules) not defined"; exit 1; }
        done
        say "ok   production rules defined: znx_station_, znx_xfer_, znx_time_, znx_scan_, znx_wifi_"
        # The service and the bindings it calls.
        for f in zns_vm_start zns_vm_end zns_dns_start zns_connect zns_tls_start zns_handshake \
                 zns_alive zns_notify zns_utc_year zwn_init zwn_attach zwn_reset zwn_port_lock \
                 znlg_bind znlg_notify znlg_owner_stopped znlg_shutdown znh_step znh_service_started \
                 znh_service_stopped znb_last znb_publish znb_reset znl_stop_slot zno_port_lock \
                 zn_station_run zn_station_observe zn_resolver_start zn_resolver_epoch zn_time_step \
                 zn_scansvc_step zn_tcp_connect_start zn_tcp_rx_adopt zn_tcp_close_stream \
                 zn_tls_client_start zt_load zpv_attach zpv_detach dns_flush_all; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined"; exit 1; }
        done
        say "ok   service, bindings, leaves and the lwIP DNS flush defined"
        grep -qE " R zeniba_netsvc_module\$" syms || { say "FAIL zeniba_netsvc_module missing"; exit 1; }
        grep -qE " R (zeniba_wifi_module|znet_module)\$" syms || { say "FAIL native modules missing"; exit 1; }
        say "ok   zeniba_netsvc, zeniba_wifi and znet modules linked"
        if grep -qE " U (zn|zno|znl|znlg|znh|znb|znx|zns|zwn|zt|zpv)_" syms; then
          say "FAIL undefined network symbol"; exit 1
        fi
        say "ok   no undefined network symbol"
        # Other rows' scope stays out.
        if grep -qE " [TtRrDdBb] (znr_|zn_ap_|zn_multicast_|zn_tcp_listen_|zn_queue_|zn_step_)" syms; then
          say "FAIL a symbol of another row is linked"; exit 1
        fi
        say "ok   no radio claim (N52), access point, listener, multicast or step runner symbol"
        # The V1 Python service is gone: its module and its scan.
        if arm-none-eabi-strings -n 6 "$elf" | grep -qx '_zeniba_net'; then
          say "FAIL the V1 _zeniba_net module is registered"; exit 1
        fi
        say "ok   V1 _zeniba_net module not registered"
        # One definition of each scan function.
        test "$(grep -cE " [Tt] zn_scan_start\$" syms)" -eq 1
        say "ok   one zn_scan_start"
        # V1 isolation.
        if grep -qE " (znx|zns|zwn|znlg|znh|znb|znl|zno)_" v1syms; then
          say "FAIL the V1 candidate has native network symbols"; exit 1
        fi
        say "ok   the V1 candidate has no native network symbol"

        # The watchdog cover of the network shutdown and the cyw43 wait hook.
        for f in znc_arm znc_step znc_disarm znc_boot znc_report zns_shutdown_hang \
                 zeniba_cyw43_event_hook znc_boot_constructor; do
          grep -qE " [Tt] $f\$" syms || { say "FAIL $f not defined"; exit 1; }
        done
        say "ok   shutdown cover, its boot constructor and the cyw43 wait hook defined"
        if grep -qE " (znc_|zeniba_cyw43_event_hook)" v1syms; then
          say "FAIL the V1 candidate has the cover or the hook"; exit 1
        fi
        say "ok   the V1 candidate has neither"
        arm-none-eabi-objdump -d --no-show-raw-insn "$elf" > dis
        # The driver's waits (cyw43_delay_ms, inlined into the driver) call
        # the hook; no driver function calls mp_event_handle_nowait.
        awk '/^[0-9a-f]+ <cyw43_[a-z_0-9]+>:$/ { fn = $2; next } /^$/ { fn = "" }
             fn != "" && /bl.*<zeniba_cyw43_event_hook>/ { hook[fn] = 1 }
             fn != "" && /bl.*<mp_event_handle_nowait>/ { print "old " fn }
             END { for (f in hook) print "hook " f }' dis | sort > cyw43-waits
        cat cyw43-waits >> test-log
        if grep -q '^old ' cyw43-waits; then say "FAIL a cyw43 driver function runs mp_event_handle_nowait"; exit 1; fi
        grep -qE '^hook <cyw43_' cyw43-waits || { say "FAIL no cyw43 driver function calls the hook"; exit 1; }
        say "ok   the cyw43 driver's waits run zeniba_cyw43_event_hook"
        # The soft reset: arm, then the four stops, then disarm, in order
        # (the compiler may make the disarm a tail call, b.w).
        awk '/^[0-9a-f]+ <zeniba_soft_reset_begin>:$/ { on = 1; next } on && /^$/ { exit }
             on && /\t(bl|b\.w)\t[0-9a-f]+ </ && match($0, /<[a-z_0-9]+>/) { print substr($0, RSTART + 1, RLENGTH - 2) }' dis \
          | grep -xE 'znc_arm|zo_shutdown|znl_reset|zns_vm_end|znb_reset|znc_disarm' > soft-reset-calls || true
        cat soft-reset-calls >> test-log
        test "$(tr '\n' ' ' < soft-reset-calls)" = "znc_arm zo_shutdown znl_reset zns_vm_end znb_reset znc_disarm " \
          || { say "FAIL zeniba_soft_reset_begin does not cover the network stop"; exit 1; }
        say "ok   zeniba_soft_reset_begin: znc_arm, zo_shutdown, znl_reset, zns_vm_end, znb_reset, znc_disarm"
        # The test-only stall.
        ${noStuckShutdown} "$elf"
        say "ok   the native image has no test-only stuck shutdown"
        stuck=${stuckShutdownImage}/zenibaos-netnative-test-stuck-shutdown.elf
        arm-none-eabi-nm "$stuck" | grep -qE " [Tt] znc_test_stuck_shutdown\$" \
          || { say "FAIL the stuck-shutdown image lacks the stall"; exit 1; }
        arm-none-eabi-strings -n 8 "$stuck" | grep -q 'Pimoroni Tufty 2350 (ZenibaOS netnative TEST stuck shutdown)' \
          || { say "FAIL the stuck-shutdown image lacks its board name"; exit 1; }
        say "ok   the stuck-shutdown image has the stall and its test board name"
        # K11: the images reboot on a Rust panic; only the test image can
        # raise one on demand.
        ${panicRecovery} "$elf" "$stuck"
        say "ok   the native and stuck-shutdown images recover from a panic and have no injector"
        for s in zeniba_panic_test_inject zeniba_panic_test_module zeniba_panic_reboot; do
          arm-none-eabi-nm ${panicTestImage}/zenibaos-netnative-test-panic.elf | grep -qE " [TtRrDd] $s\$" \
            || { say "FAIL the panic test image lacks $s"; exit 1; }
        done
        say "ok   the panic test image has the injector"
        say "netnative service link: ok"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # What serviceLink checks on the native image, on the full and the CTF image.
  # A check of its own, so that no CI job has to build all the native images.
  fullServiceLink =
    pkgs.runCommand "check-netnative-full-service-link"
      {
        nativeBuildInputs = [ pkgs.gcc-arm-embedded ];
      }
      ''
        for check in ${noStuckShutdown} ${panicRecovery}; do
          $check ${fullImage}/zenibaos-netnative.elf ${ctfImage}/zenibaos-ctf.elf
        done
        mkdir "$out"
        {
          echo "ok   the full and CTF images have no test-only stuck shutdown"
          echo "ok   the full and CTF images recover from a panic and have no injector"
          echo "netnative full service link: ok"
        } | tee "$out/test-log"
      '';

  # N45: the candidate's host fixtures run against the shell and the volume
  # owner the wired image freezes, that is the real files with the N45
  # patches applied. What they drive is the `zeniba_netsvc` interface the
  # shell now starts. Here it is an adapter over the V1 Python service, so
  # these runs prove the shell side of the wiring: the boot order, the UI
  # hooks (link names, joining notes), the offline recovery when the service
  # fails to start, Stop and Sleep, and the volume attach and detach calls.
  # The native service itself is the Arm link check and the unit and
  # integration tests of its leaves; its behaviour on the radio is hardware
  # evidence.
  workflowTests = candidate.hostTests.overrideAttrs (old: {
    name = "check-netnative-shell-workflow";
    buildPhase =
      assert pkgs.lib.hasInfix ": > test-log\n" old.buildPhase;
      assert pkgs.lib.hasInfix "# CI stores this output" old.buildPhase;
      builtins.replaceStrings
        [ ": > test-log\n" "# CI stores this output" ]
        [
          ''
            patch -s "$src/zeniba_shell.py" < ${./patches/n45-shell-native-service.patch}
            patch -s "$src/zeniba_volumes.py" < ${./patches/n45-volumes-attach.patch}
            patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < ${./patches/k09-shell-tick.patch}
            patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_power.py" < ${./patches/k09-power-message.patch}
            patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < ${./patches/k16-shell-stuck.patch}
            patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < ${./patches/launch-pending-shell.patch}
            patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < ${./patches/format-stops-apps.patch}
            ! grep -q 'import _zeniba_net\|zeniba_net_device\|read_trust' "$src/zeniba_shell.py"
            # The fixtures re-import the shell's modules at each boot from the
            # frozen set, so the adapter is one of them.
            sed -i 's/"zeniba_shell")$/"zeniba_shell", "zeniba_netsvc")/' experiment/launcher/test/shellkit.py
            grep -q '"zeniba_shell", "zeniba_netsvc")' experiment/launcher/test/shellkit.py
            cat > "$src/zeniba_netsvc.py" <<PY
            # Adapter: the V1 Python service behind the interface of the
            # native module zeniba_netsvc. It binds the V1 Settings module
            # itself, as the native service does with zeniba_wifi.
            LINK_NAMES = ("off", "joining", "up", "lost", "failed")


            def _log(line):
                # Printed, not written: the fixtures mount their own root.
                print("netsvc: " + line)


            def start(z):
                _log("start")
                import _zeniba_net
                import zeniba_net as zn
                import zeniba_wifi
                import zeniba_volumes as zv
                from zeniba_net_device import Port

                _zeniba_net.init()
                svc = zn.Service(Port(), z)
                try:
                    with open(zv.PUBLIC_ROOT + "/ca.der", "rb") as f:
                        ca = f.read(4096)
                except OSError:
                    ca = None
                zeniba_wifi.attach(svc, ca)
                return svc


            def attach_volume(fs):
                _log("attach_volume")


            def detach_volume():
                _log("detach_volume")
            PY
            # K16: the runtime's two questions, on the stand-in of this check.
            cat ${./test/shell/k16_fake.py} >> "$fakes/_zeniba.py"
            : > test-log
          ''
          ''
            for want in start attach_volume detach_volume; do
              grep -qx "netsvc: $want" test-log || { echo "FAIL the shell side never called $want"; exit 1; }
            done
            echo "ok   zeniba_netsvc start, attach_volume and detach_volume were called" | tee -a test-log
            MICROPYPATH=".frozen:$PWD/experiment/launcher/test" ${v1Ports.shell}/bin/micropython -X heapsize=96M \
              ${./test/shell/k09_tick.py} "$src" "$fakes" experiment/volumes/test > k09-log 2>&1 \
              || { cat k09-log; exit 1; }
            cat k09-log | tee -a test-log
            grep -qx 'k09_tick: ok' k09-log
            MICROPYPATH=".frozen:$PWD/experiment/launcher/test" ${v1Ports.shell}/bin/micropython -X heapsize=96M \
              ${./test/shell/k16_stuck.py} "$src" "$fakes" experiment/volumes/test > k16-log 2>&1 \
              || { cat k16-log; exit 1; }
            cat k16-log | tee -a test-log
            grep -qx 'k16_stuck: ok' k16-log
            # run.py takes the fixture's name from its file name.
            cp ${./test/shell/format_apps.py} format_apps.py
            cp ${./test/shell/format_apps_mutants.py} format_apps_mutants.py
            python3 -I experiment/launcher/test/run.py --upy ${v1Ports.shellReadonlyErase}/bin/micropython \
              --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
              --fixture ./format_apps.py --mutants ./format_apps_mutants.py \
              --log logs/format_apps --jobs "$NIX_BUILD_CORES" > format-log 2>&1 \
              || { cat format-log; exit 1; }
            cat format-log | tee -a test-log
            grep -qx 'format_apps host tests: ok' format-log
            # The seventh mutant: MicroPython without readonly-erase.patch.
            if MICROPYPATH=".frozen:$PWD/experiment/launcher/test" ${v1Ports.shell}/bin/micropython -X heapsize=96M \
              ./format_apps.py "$src" "$fakes" experiment/volumes/test > erase-log 2>&1; then
              echo "FAIL format_apps passes without readonly-erase.patch" | tee -a test-log; exit 1
            fi
            grep -q '^FAIL .*settings volume: a file that outlived the format changes nothing' erase-log \
              || { cat erase-log; exit 1; }
            echo "ok   mutant without readonly-erase.patch: fails" | tee -a test-log
            # CI stores this output''
        ]
        old.buildPhase;
  });

  wifiNativeTests =
    let
      wifiPorts = import ../unix-ports.nix { inherit pkgs reference rust; };
    in
    pkgs.runCommand "check-netnative-wifi-native-tests"
      {
        env = {
          MICROPYPATH = "";
          ASAN_OPTIONS = "detect_leaks=0:exitcode=1";
          UBSAN_OPTIONS = "halt_on_error=1:print_stacktrace=1";
        };
        src = fs.toSource {
          root = ../..;
          fileset = fs.unions [
            ./test/wifi_native/test_wifi_native.py
            ../setup/zeniba_wifi_page.py
            ../setup/zeniba_time_page.py
            ../setup/zeniba_power_page.py
            ../setup/zeniba_system.py
            ../setup/zeniba_keyboard.py
            ../launcher/zeniba_ui.py
            ../../firmware/runtime/zeniba_wifi_native.c
            ../../firmware/runtime/zeniba_wifi_native.h
            ../../firmware/runtime/znet_radio_lifecycle.h
          ];
        };
      }
      ''
        status=0
        ${wifiPorts.netwifi}/bin/micropython "$src/experiment/netnative/test/wifi_native/test_wifi_native.py" \
          "$src/experiment/setup" "$src/experiment/launcher" > test-log 2>&1 || status=$?
        cat test-log
        [ "$status" -eq 0 ]
        ! grep -q '^FAIL ' test-log
        for c in boot_and_profiles start_status_reconnect trial_joins disable_forget_power scan network_time \
          system_reset pages stale_ids stale_scanner stale_scanner_cancel serialization; do
          grep -qx "case_$c: ok" test-log
        done
        tail -n 1 test-log | grep -q '^wifi_native: ok ('
        # Planted defects, each in a port of its own: the named case must fail.
        ${pkgs.lib.concatStrings (
          pkgs.lib.mapAttrsToList
            (m: c: ''
              status=0
              ${wifiPorts.netwifiMutants.${m}}/bin/micropython "$src/experiment/netnative/test/wifi_native/test_wifi_native.py" \
                "$src/experiment/setup" "$src/experiment/launcher" > mutant-${m}.log 2>&1 || status=$?
              [ "$status" -ne 0 ]
              grep -q "^FAIL ${c}: \|^case_${c}: FAIL ${c}: " mutant-${m}.log
              echo "mutant ${m}: caught by ${c}"
            '')
            {
              refusal = "start_status_reconnect";
              reader = "scan";
              reset = "scan";
              power = "disable_forget_power";
              psave = "system_reset";
              cancel = "system_reset";
              unlocked = "serialization";
              stale = "stale_ids";
              stale_poll = "stale_scanner";
              stale_cancel = "stale_scanner_cancel";
            }
        )}
        src_c=$src/firmware/runtime/zeniba_wifi_native.c
        # No automatic clock write: the binding names no clock setter.
        ! grep -Eiq 'rtc|settimeofday|set_time|clock_settime|mp_hal_set' "$src_c"
        # No key reader: nothing in the binding calls a rule that returns a key.
        ! grep -Eq 'selected_config|key_of|secret' "$src_c"
        mkdir "$out"
        cp test-log "$out/"
      '';

  # N86: the production radio service adapter (firmware/runtime/znet_radio_service.c)
  # over the N84 radio rules, with 33 fake-port scenarios and 15 planted
  # mutants of the adapter. Host only; needs no unix port or image.
  radioServiceTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-service-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_service
        ./test/native/radio_ffi/harness.rs.in
        ../../firmware/net/net_abi.h
        ../../firmware/net/radio_rules.h
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/znet_radio_admission.c
        ../../firmware/runtime/znet_radio_admission.h
        ../../firmware/runtime/zeniba_wifi_native.h
        ../../firmware/runtime/znet_radio_service.c
        ../../firmware/runtime/znet_radio_service.h
        ../../firmware/src/net
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_service/run.sh" "$src" "$TMPDIR/radio-service" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'radio service adapter host tests: ok' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught: ' test-log)" -eq 15
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N87: the production board ports (firmware/runtime/znet_radio_board.c) under
  # the N86 adapter and the N84 rules, with fake driver seams: 17 scenarios and
  # seven planted mutants of the board port. Host only; the port is not linked
  # into any image yet.
  radioBoardTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-board-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_board
        ./test/native/radio_ffi/harness.rs.in
        ./test/native/radio_service/stub
        ../../firmware/net
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/znet_radio_service.c
        ../../firmware/runtime/znet_radio_service.h
        ../../firmware/runtime/znet_radio_board.c
        ../../firmware/runtime/znet_radio_admission.c
        ../../firmware/runtime/znet_radio_admission.h
        ../../firmware/runtime/zeniba_wifi_native.h
        ../../firmware/runtime/znet_radio_board.h
        ../../firmware/src/net
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_board/run.sh" "$src" "$TMPDIR/radio-board" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'radio board port host tests: ok' test-log
      grep -qx 'ok   all 17 scenarios pass against the production board port' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught: ' test-log)" -eq 7
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N88: the runtime binding of the zrb_* seams (firmware/runtime/znet_radio_runtime.c)
  # and the core 0 dispatch of the radio service (znet_radio_dispatch.c). Host
  # only, with pico-sdk, CYW43, DHCP and FFI stubs, and a real core 1 thread
  # against core 0: 15 runtime and 19 dispatch scenarios (N90: close, publish,
  # reopen and abandonment interleaved deterministically by the ZRD_HOOK seam), a
  # compile check of the CYW43_NETUTILS guard, and seventeen planted mutants. Not
  # linked into any image yet.
  radioRuntimeTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-runtime-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_runtime
        ./test/native/radio_board/stub
        ./test/native/radio_service/stub
        ../../firmware/net
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/znet_radio_board.h
        ../../firmware/runtime/znet_radio_dispatch.c
        ../../firmware/runtime/znet_radio_dispatch.h
        ../../firmware/runtime/znet_radio_runtime.c
        ../../firmware/runtime/znet_radio_runtime.h
        ../../firmware/runtime/znet_radio_service.h
      ];
    };
    nativeBuildInputs = [ pkgs.perl ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_runtime/run.sh" "$src" "$TMPDIR/radio-runtime" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'radio runtime host tests: ok' test-log
      grep -qx 'ok   all 15 runtime scenarios pass' test-log
      grep -qx 'ok   CYW43_NETUTILS=1 without ZRB_STOCK_AP_DHCP_OFF is refused at compile time' test-log
      grep -qx 'ok   all 19 dispatch scenarios pass (core 1 threads, core 0 polling)' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught: ' test-log)" -eq 17
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N89: the production radio lifecycle (firmware/runtime/znet_radio_lifecycle.c)
  # over the N88 runtime and dispatch, with fake board, service, Settings and
  # clock: 25 scenarios with a real core 1 thread, the Settings hook compile check
  # with the gate off and on, and 12 planted mutants (N90: 27 scenarios, the two
  # stuck-caller teardown contracts included; N92 follow-up: the pending join copy is
  # wiped by quiesce and VM reset, 3 scenarios and 4 mutants; N93 review: a quiesce or
  # VM reset refused off core 0 keeps the copy, 2 scenarios and 2 mutants; N93
  # follow-up: the wipe on the pre-boot quiesce and the failed VM reset, the port lock
  # released after every scenario, and a dropped pending copy forgets the record,
  # 8 scenarios and 5 mutants; N93 review: the record forget and the copy drop run
  # with the port lock held, 2 mutants; CTF12: the resume, 3 scenarios and
  # 5 mutants; 43 scenarios and 30 mutants in all; a mutant
  # that does not compile now fails the check instead of counting as caught). Gated:
  # no image links it.
  radioLifecycleTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-lifecycle-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_lifecycle
        ./test/native/radio_runtime/stub
        ./test/native/radio_service/stub
        ../../firmware/net
        ../../firmware/runtime/zeniba_wifi_native.h
        ../../firmware/runtime/znet_radio.h
        ../../firmware/runtime/znet_radio_board.h
        ../../firmware/runtime/znet_radio_dispatch.c
        ../../firmware/runtime/znet_radio_dispatch.h
        ../../firmware/runtime/znet_radio_lifecycle.c
        ../../firmware/runtime/znet_radio_lifecycle.h
        ../../firmware/runtime/znet_saved_join.c
        ../../firmware/runtime/znet_saved_join.h
        ../../firmware/runtime/znet_radio_runtime.c
        ../../firmware/runtime/znet_radio_runtime.h
        ../../firmware/runtime/znet_radio_service.h
      ];
    };
    nativeBuildInputs = [ pkgs.perl ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_lifecycle/run.sh" "$src" "$TMPDIR/radio-lifecycle" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'radio lifecycle host tests: ok' test-log
      grep -qx 'ok   all 43 lifecycle scenarios pass' test-log
      grep -qx 'ok   the Settings hooks compile with the gate off and on' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught: ' test-log)" -eq 30
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N91: station admission (firmware/runtime/znet_radio_admission.c). The radio
  # transition and the Settings station calls exclude each other in both
  # directions, under one atomic word. Host only, with a race seam that orders the
  # two sides inside the compare-and-swap window, real threads on both sides, and
  # the Settings station wrappers of zeniba_wifi_native.c compiled from their real
  # source with the gate off and on: 11 scenarios, 12 wrapper scenarios each gate (the
  # cancel settles its copy), the pending join copy (znet_saved_join.c) with 10 scenarios
  # and 12 planted mutants (the unstaged path and the pending query among them), and 41
  # planted mutants in all (CTF12: the four of the service swap). A mutant that does not compile fails the check (N93 review).
  # Gated: no image links it.
  radioAdmissionTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-admission-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_admission
        ../../firmware/runtime/zeniba_wifi_native.c
        ../../firmware/runtime/zeniba_wifi_native.h
        ../../firmware/runtime/znet_radio_admission.c
        ../../firmware/runtime/znet_radio_admission.h
        ../../firmware/runtime/znet_radio_lifecycle.h
        ../../firmware/runtime/znet_saved_join.c
        ../../firmware/runtime/znet_saved_join.h
      ];
    };
    nativeBuildInputs = [ pkgs.perl ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_admission/run.sh" "$src" "$TMPDIR/radio-admission" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'radio admission host tests: ok' test-log
      grep -qx 'ok   all 11 admission scenarios pass' test-log
      grep -qx 'ok   Settings station wrappers, gate 0 (12 scenarios)' test-log
      grep -qx 'ok   saved join state machine (10 scenarios)' test-log
      grep -qx 'ok   Settings station wrappers, gate 1 (12 scenarios)' test-log
      test "$(grep -c '^ok   mutant [0-9]* caught: ' test-log)" -eq 41
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  # N84: the production radio FFI (firmware/src/net/ffi/radio.rs over radio.rs,
  # the C contract firmware/net/radio_rules.h) as one Rust staticlib with a
  # layout and constant harness, and smoke.c run against it. Then five planted
  # mutants must each fail it. Needs no unix port or image.
  radioFfiTests = pkgs.stdenv.mkDerivation {
    name = "check-netnative-radio-ffi-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test/native/radio_ffi
        ../../firmware/net/net_abi.h
        ../../firmware/net/radio_rules.h
        ../../firmware/src/net
      ];
    };
    nativeBuildInputs = [
      rust
      pkgs.perl
    ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      status=0
      bash "$src/experiment/netnative/test/native/radio_ffi/run.sh" "$src" "$TMPDIR/radio-ffi" > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      grep -qx 'ok   smoke test against the production sources' test-log
      test "$(grep -c '^ok   mutant [0-9] caught: ' test-log)" -eq 5
      mkdir "$out"
      cp test-log "$out/"
    '';
  };
in
{
  inherit
    image
    fullImage
    ctfImage
    ctfArenaImage
    stuckShutdownImage
    panicTestImage
    fullCheck
    ctfCheck
    ctfRustTests
    radioFfiTests
    radioServiceTests
    radioBoardTests
    radioRuntimeTests
    radioLifecycleTests
    radioAdmissionTests
    renamed
    serviceLink
    fullServiceLink
    noStuckShutdown
    panicRecovery
    workflowTests
    check
    abiCheck
    crateCheck
    hostTests
    lwipTests
    trustTests
    tlsBioTests
    tlsClientTests
    transferTests
    poolsTests
    dhcpTests
    profileTests
    stackGuardTests
    stuckAppTests
    fsGuardTests
    queueTests
    resolverTests
    stationTests
    apTests
    ipconfigTests
    scanTests
    scanServiceTests
    stepTests
    tcpConnectTests
    tcpTxTests
    udpTests
    portalDnsTests
    tcpRxTests
    tcpCloseTests
    rxPoolTests
    tcpListenTests
    netOpsTests
    netLifeTests
    modznetTests
    serviceRestartTests
    serviceHostTests
    serviceWorkflowTests
    httpTransportTests
    ctfRadioTests
    parityTests
    legacyTests
    handoverTests
    radioTests
    wlanTests
    socketTests
    pollTests
    httpServerTests
    portalTests
    wsTests
    guestResolverTests
    examplesTests
    liveExampleTests
    walkupTests
    walkupPreview
    lifecycleTests
    lifecycleReplays
    httpClientTests
    multicastTests
    mdnsPublishTests
    mdnsBrowseTests
    discoveryTests
    portLockLink
    timeQueryTests
    wifiNativeTests
    ;
}
