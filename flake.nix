{
  description = "Rust firmware development for Pimoroni Badgeware";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    rust-overlay.url = "github:oxalica/rust-overlay";
    rust-overlay.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      self,
      nixpkgs,
      rust-overlay,
      ...
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      perSystem = nixpkgs.lib.genAttrs systems;
      project = perSystem (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            overlays = [ rust-overlay.overlays.default ];
          };
          rust = pkgs.rust-bin.stable."1.94.0".minimal.override {
            extensions = [ "rustfmt" ];
            targets = [
              # LED bring-up image, hard-float ABI.
              "thumbv8m.main-none-eabihf"
              # Threaded MicroPython experiment, soft-float ABI like the vendor
              # build. See docs/threaded-vm.md.
              "thumbv8m.main-none-eabi"
            ];
          };
          tools = with pkgs; [
            rust
            cmake
            ninja
            gcc-arm-embedded
            picotool
            python3
          ];
          # Host-side test tools. Kept out of the firmware derivation so they
          # do not change its inputs.
          hostTools = with pkgs; [ openssl ];
          sdk = pkgs.pico-sdk.override { withSubmodules = true; };
          sdkPath = "${sdk}/lib/pico-sdk";
          firmware = pkgs.stdenvNoCC.mkDerivation {
            pname = "zenibaos-tufty2350";
            version = "0.1.0-dev";
            src = ./firmware;
            nativeBuildInputs = tools;
            PICO_SDK_PATH = sdkPath;
            dontStrip = true;
            dontPatchELF = true;
            postInstall = ''
              install -Dm444 ${./LICENSE} "$out/share/licenses/zenibaos/LICENSE"
              install -Dm444 "$PICO_SDK_PATH/LICENSE.TXT" "$out/share/licenses/pico-sdk/LICENSE"
            '';
            # Let the Pico SDK select all target tools, including the archiver.
            configurePhase = ''
              runHook preConfigure
              cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$out"
              cd build
              runHook postConfigure
            '';
          };
          reference = import ./reference/tufty2350 { inherit pkgs; };
          experiment = import ./experiment/tufty2350 { inherit pkgs rust reference; };
          # Task P05. The same runtime with the per-instance loader experiment frozen.
          experimentP05 = import ./experiment/tufty2350 {
            inherit pkgs rust reference;
            variant = "p05";
          };
          # Task P02. A separate bench image.
          boardServices = import ./experiment/board-services { inherit pkgs reference; };
          # Task P07. The P04 image plus the network service.
          networkService = import ./experiment/network-service { inherit pkgs experiment; };
          # Task P08. The P07 image plus the P02 board services: the integrated
          # lifecycle candidate.
          lifecycle = import ./experiment/lifecycle { inherit pkgs networkService; };
          # Task S02. The P08 image plus the V1 flash layout and the flash
          # service that routes every erase and program.
          storage = import ./experiment/storage { inherit pkgs lifecycle reference; };
          # Task S03. The S02 image plus the public volume, the boot
          # selections and the firmware-resident storage recovery.
          volumes = import ./experiment/volumes { inherit pkgs storage reference; };
          # Task S04. The S03 image plus package discovery and bounded assets.
          packages = import ./experiment/packages { inherit pkgs volumes reference; };
          # Task S05. The S03 image plus exclusive USB disk mode.
          usbdisk = import ./experiment/usbdisk {
            inherit
              pkgs
              volumes
              storage
              reference
              ;
          };
          # Task S06. The S03 image plus the saved network configuration:
          # the Wi-Fi file's schema, boot reader, save API and reconnect.
          netconfig = import ./experiment/netconfig { inherit pkgs volumes reference; };
          # Task U01. The S05 image with S04's discovery, S06's settings
          # and the firmware launcher, boot order and recovery screens.
          launcher = import ./experiment/launcher {
            inherit
              pkgs
              rust
              usbdisk
              reference
              ;
          };
          # Task U02. The U01 image plus the process manager and the Home hook.
          procman = import ./experiment/procman {
            inherit
              pkgs
              rust
              launcher
              reference
              ;
          };
          # Task U03. The U01 image plus the boot selectors, the clock
          # setting and the file browser.
          setup = import ./experiment/setup {
            inherit
              pkgs
              rust
              launcher
              reference
              ;
          };
          # Task U04. The U01 image plus the guest network facade, screen off
          # and software sleep. The reference apps live under apps/.
          refapps = import ./experiment/refapps {
            inherit
              pkgs
              rust
              launcher
              reference
              ;
          };
          # Task U05. The V1 candidate: the U01 image with all five
          # extensions, and the integrated install-to-recovery fixture.
          candidate = import ./experiment/candidate {
            inherit
              pkgs
              launcher
              procman
              setup
              refapps
              reference
              ;
          };
          # Tasks CTF05 and CTF06. The CTF's settings, score and message store,
          # which tufty2350-ctf freezes, and its host tests.
          ctf = import ./experiment/ctf {
            inherit
              pkgs
              launcher
              reference
              ;
          };
          # Task N03. The V1 candidate renamed for the native networking
          # experiment: the image, its audit, the image ABI check, the crate
          # check (N04c) and the host tests (N05). No netnative code is
          # frozen yet.
          netnative = import ./experiment/netnative {
            inherit
              pkgs
              rust
              candidate
              reference
              netconfig
              ctf
              ;
          };
          # Task E05. Boots the images in the emulator.
          simSmoke = import ./tools/sim/smoke.nix {
            inherit pkgs candidate ctf;
            inherit (launcher) port;
            images = {
              v1-candidate = candidate.image;
              netnative = netnative.image;
              ctf = netnative.ctfImage;
            };
          };
        in
        {
          inherit
            simSmoke
            pkgs
            rust
            firmware
            reference
            experiment
            experimentP05
            boardServices
            networkService
            lifecycle
            storage
            volumes
            packages
            usbdisk
            netconfig
            launcher
            procman
            setup
            refapps
            candidate
            ctf
            netnative
            ;
          shell = pkgs.mkShellNoCC {
            packages = tools ++ hostTools;
            PICO_SDK_PATH = sdkPath;
          };
          # The hardware validation bench (tools/hwbench): host tools only.
          benchShell = pkgs.mkShellNoCC {
            packages = with pkgs; [
              python3
              mpremote
              picotool
              openssl
              dosfstools
              mtools
              ffmpeg
              v4l-utils
              glib
              iw
              tcpdump
            ];
          };
        }
      );
    in
    {
      packages = perSystem (system: {
        # The default build is the V1 candidate, the same image as
        # tufty2350-v1-candidate. The LED bring-up image stays reachable as
        # tufty2350 and as the alias tufty2350-led.
        default = project.${system}.candidate.image;
        tufty2350 = project.${system}.firmware;
        tufty2350-led = project.${system}.firmware;
        tufty2350-reference = project.${system}.reference;
        tufty2350-p04-experiment = project.${system}.experiment;
        tufty2350-p05-experiment = project.${system}.experimentP05;
        tufty2350-boardtest = project.${system}.boardServices.firmware;
        tufty2350-p07-experiment = project.${system}.networkService.image;
        tufty2350-p08-lifecycle = project.${system}.lifecycle.image;
        tufty2350-s02-storage = project.${system}.storage.image;
        tufty2350-s03-volumes = project.${system}.volumes.image;
        tufty2350-s04-packages = project.${system}.packages.image;
        tufty2350-s05-usbdisk = project.${system}.usbdisk.image;
        tufty2350-s06-netconfig = project.${system}.netconfig.image;
        tufty2350-u01-launcher = project.${system}.launcher.image;
        tufty2350-u02-procman = project.${system}.procman.image;
        tufty2350-u03-settings = project.${system}.setup.image;
        tufty2350-u04-refapps = project.${system}.refapps.image;
        tufty2350-v1-candidate = project.${system}.candidate.image;
        # Task N03. The V1 candidate under the netnative name; the default
        # package and the V1 image are unchanged.
        tufty2350-netnative = project.${system}.netnative.image;
        # Task N81. The native image with every feature enabled together; the
        # N45 image above and the V1 candidate are unchanged.
        tufty2350-netnative-full = project.${system}.netnative.fullImage;
        # Tasks CTF11, CTF12 and CTF19. The CTF image: the native image with
        # the HTTP server, the access point and the CTF's store and mailbox.
        # Experimental and never the default.
        tufty2350-ctf = project.${system}.netnative.ctfImage;
        # TEST ONLY. The native image with a network shutdown that never
        # returns, for the bench run of the watchdog cover. Nothing depends
        # on it; never a release image.
        tufty2350-netnative-test-stuck-shutdown = project.${system}.netnative.stuckShutdownImage;
        tufty2350-netnative-test-panic = project.${system}.netnative.panicTestImage;
        # Task CTF19. The files of the CTF for the badge's USB drive.
        ctf-drive = import ./experiment/ctf/drive.nix { inherit (project.${system}) pkgs; };
        # Every UI01 screen as a PNG, from the draw calls. Not a check.
        ui-preview = project.${system}.candidate.preview;
        # The SET02 keyboard's frames as PNG files. Not a check.
        keyboard-preview = project.${system}.setup.preview;
        # Task E01. The emulator. No firmware derivation depends on it.
        sim = (import ./tools/sim { inherit (project.${system}) pkgs; }).package;
        # TEST ONLY. The CTF image with the parser's arena back, for the
        # emulator's smoke check to fail on. No check or CI group builds it.
        ctf-test-parse-arena = project.${system}.netnative.ctfArenaImage;
        # Task E05. The smoke check's runs outside the build.
        sim-smoke = project.${system}.simSmoke.app;
        # Task E13b. Recovery and the wearer's workflow outside the build.
        sim-workflow = project.${system}.simSmoke.workflowApp;
        sim-powercut = project.${system}.simSmoke.powercutApp;
        # Task E06. An emulated badge to work with; `nix run .#sim` starts it.
        sim-run = import ./tools/sim/run.nix {
          inherit (project.${system}) pkgs;
          flake = self.outPath;
        };
        # Every check, in the groups CI builds and stores. See ci/groups.nix.
        inherit
          (import ./ci {
            inherit (project.${system}) pkgs;
            checks = self.checks.${system};
            images = nixpkgs.lib.filterAttrs (
              name: _: nixpkgs.lib.hasPrefix "tufty2350" name
            ) self.packages.${system};
          })
          ci-early-images
          ci-storage-images
          ci-v1
          ci-native
          ci-full-ctf
          ci-sim-native
          ci-sim-usbip
          ci-sim-ctf
          ci-host-settings
          ci-host-apps
          ci-host-ctf
          ci-host-shell
          ci-host-network
          ci-host-transport
          ;
      });
      # `nix run` looks here first: `.#sim` runs a badge, and builds the emulator.
      apps = perSystem (system: {
        sim = {
          type = "app";
          program = nixpkgs.lib.getExe self.packages.${system}.sim-run;
          meta.description = "An emulated Tufty 2350 (tools/sim)";
        };
      });
      devShells = perSystem (system: {
        default = project.${system}.shell;
        bench = project.${system}.benchShell;
      });
      formatter = perSystem (system: project.${system}.pkgs.nixfmt);
      checks = perSystem (
        system:
        let
          inherit (project.${system})
            pkgs
            rust
            firmware
            reference
            experiment
            experimentP05
            boardServices
            networkService
            lifecycle
            storage
            volumes
            packages
            usbdisk
            netconfig
            launcher
            procman
            setup
            refapps
            candidate
            ctf
            netnative
            ;
          unixPorts = import ./experiment/unix-ports.nix { inherit pkgs reference; };
          citizenQr = import ./tests/citizen/test_qr.nix { inherit pkgs rust reference; };
        in
        project.${system}.simSmoke.checks
        # Tasks E07 and E19. The emulator's USB serial port with mpremote and
        # hwbench. These three checks run the release image only.
        // (import ./tools/sim/usbcheck.nix {
          inherit pkgs;
          images.netnative = project.${system}.netnative.image;
        }).checks
        # Tasks E11 and E19. A virtual machine attaches the emulated badge over
        # USB/IP.
        // (import ./tools/sim/usbipcheck.nix {
          inherit pkgs;
          images.netnative = project.${system}.netnative.image;
          screens = project.${system}.simSmoke.nativeScreens;
          shellScreens = project.${system}.simSmoke.nativeShellScreens;
        }).checks
        # Tasks E08 and E19. The emulator's window, with real key events under
        # Xvfb.
        // (import ./tools/sim/windowcheck.nix {
          inherit pkgs;
          images.netnative = project.${system}.netnative.image;
          screens = project.${system}.simSmoke.nativeScreens;
        }).checks
        // {
          board-services-tests = boardServices.hostTests;
          network-service-tests = networkService.hostTests;
          tufty2350-p07-experiment = networkService.check;
          lifecycle-tests = lifecycle.hostTests;
          tufty2350-p08-lifecycle = lifecycle.check;
          storage-tests = storage.hostTests;
          storage-boot-tests = storage.bootTests;
          tufty2350-s02-storage = storage.check;
          volumes-boot-tests = volumes.bootTests;
          tufty2350-s03-volumes = volumes.check;
          packages-host-tests = packages.hostTests;
          tufty2350-s04-packages = packages.check;
          usbdisk-host-tests = usbdisk.hostTests;
          usbdisk-boot-tests = usbdisk.bootTests;
          tufty2350-s05-usbdisk = usbdisk.check;
          netconfig-tests = netconfig.hostTests;
          tufty2350-s06-netconfig = netconfig.check;
          launcher-host-tests = launcher.hostTests;
          # Task GH01. The launcher icons: format, converter, art and loader.
          launcher-icon-tests = launcher.iconTests;
          tufty2350-u01-launcher = launcher.check;
          procman-host-tests = procman.hostTests;
          tufty2350-u02-procman = procman.check;
          setup-host-tests = setup.hostTests;
          setup-display-tests = setup.displayTests;
          tufty2350-u03-settings = setup.check;
          refapps-host-tests = refapps.hostTests;
          tufty2350-u04-refapps = refapps.check;
          # Task C02. The Model Citizens app's reader, screens and event
          # order, on CPython and on the launcher fixtures' MicroPython port.
          citizen-app-tests = import ./tests/citizen { inherit pkgs launcher; };
          # Task C07. The app's artwork and game rules on both Pythons, its QR
          # codes on two MicroPython builds and under the shell, and the whole
          # app with its real modules under the shell, with planted defects.
          citizen-game-tests = import ./tests/citizen/games.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          citizen-qr-vm-tests = citizenQr.vm;
          citizen-qr-shell-tests = citizenQr.shell;
          citizen-smoke-tests = import ./tests/citizen/smoke.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF09. The citizen app's CTF view with the CTF's real worker,
          # with planted defects.
          citizen-ctf-tests = import ./tests/citizen/ctf.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF10. The envelope on the name card and the wearer's inbox,
          # with the real mailbox and with planted defects.
          citizen-inbox-tests = import ./tests/citizen/inbox.nix {
            inherit pkgs ctf;
            inherit (launcher) port;
          };
          # Task CTF01. The CTF's phone rounds on both Pythons, with planted
          # defects.
          ctf-rounds-tests = import ./tests/ctf/rounds.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF17. The rules of the CTF's live rounds on both Pythons,
          # with reference solvers and planted defects.
          ctf-live-rules-tests = import ./tests/ctf/live-rules.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF02. The CTF's settings schema on both Pythons, with
          # planted defects.
          ctf-settings-tests = import ./tests/ctf/settings.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF04. The CTF's sessions, awards and ranking on both
          # Pythons, against a model and with planted defects.
          ctf-game-tests = import ./tests/ctf/game.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          # Task CTF03. The CTF's phone page in a real browser, with planted
          # defects.
          ctf-page-tests = import ./tests/ctf/page.nix { inherit pkgs; };
          # Task CTF07. The CTF's worker under the shell with its real modules,
          # and without memory, with planted defects.
          ctf-worker-tests = import ./tests/ctf/worker.nix {
            inherit pkgs;
            inherit (launcher) port;
            inherit (ctf) noBuffer;
          };
          # Task CTF08. CTF Controls by button presses, with the real worker and
          # with a fake one for the hotspot, with planted defects.
          ctf-controls-tests = import ./tests/ctf/controls.nix {
            inherit pkgs;
            inherit (launcher) port;
          };
          candidate-host-tests = candidate.hostTests;
          tufty2350-v1-candidate = candidate.check;
          # Tasks CTF05 and CTF06. The CTF's settings, score and message
          # store.
          ctf-store-tests = ctf.hostTests;
          # Task CTF19. One game over the parts as tufty2350-ctf has them.
          ctf-image-tests = import ./tests/ctf/image.nix {
            inherit pkgs ctf;
            inherit (launcher) port;
          };
          # The files for the badge's drive: its build parses the example
          # hotspot settings.
          ctf-drive = self.packages.${system}.ctf-drive;
          # Task N03. The renamed netnative image audit and the image ABI
          # check. Both read the finished images, so both are named
          # tufty2350*: CI runs such checks where it builds the images.
          tufty2350-netnative = netnative.check;
          # Task N81. The full-feature image audit: its unit tests, the full checks
          # and two real-artifact mutants (N45 in its place, 1 KiB more WS SRAM).
          tufty2350-netnative-full = netnative.fullCheck;
          # Task CTF11. The HTTP subset image: identity, linked and absent
          # symbols, pinned flash and SRAM figures, the reserve verdict and
          # three mutants.
          tufty2350-ctf = netnative.ctfCheck;
          # Task CTF20. The Rust tests of that image's size build.
          netnative-ctf-rust-tests = netnative.ctfRustTests;
          tufty2350-netnative-abi = netnative.abiCheck;
          # Task N04c. The net_native crate and the C/Rust ABI layout.
          netnative-crate = netnative.crateCheck;
          # Task N05. The native networking fixtures on their own unix port.
          netnative-host-tests = netnative.hostTests;
          # Task N07. The pinned raw lwIP core with fake netif, clock and
          # allocator.
          netnative-lwip-tests = netnative.lwipTests;
          # Task N18. The profile storage adapter on the patched FAT driver,
          # with an unpatched control.
          netnative-profile-tests = netnative.profileTests;
          # Task K03. The guard below core 0's stack on QEMU's Cortex-M33.
          netnative-stack-guard-tests = netnative.stackGuardTests;
          # Task N34. The trust anchor reader on the pinned FAT driver.
          netnative-trust-tests = netnative.trustTests;
          # Task N35. The nonblocking Mbed TLS transport over the pinned
          # Mbed TLS and the raw TCP stream rows.
          netnative-tls-bio-tests = netnative.tlsBioTests;
          # Task N36. The verified TLS client over N35 with synthetic
          # certificate fixtures.
          netnative-tls-client-tests = netnative.tlsClientTests;
          # Task N40. The Rust transfer over the verified TLS client and the
          # raw TCP stream rows, host only.
          netnative-transfer-tests = netnative.transferTests;
          # Task N55. lwIP pool figures under synthetic raw TCP peers and two
          # N40 transfers, host only.
          netnative-pools-tests = netnative.poolsTests;
          # Task N50. The AP-only DHCP server patch on the pinned netutils
          # server and lwIP core; no image applies it.
          netnative-dhcp-tests = netnative.dhcpTests;
          # Task N11. The guest to core 0 command queue.
          netnative-queue-tests = netnative.queueTests;
          # Task N84. The production radio FFI: layout, constants, the single init
          # and the ABI smoke test, with five planted mutants.
          netnative-radio-ffi-tests = netnative.radioFfiTests;
          # Task N86. The production radio service adapter over the N84 rules, with
          # fake board ports: 27 scenarios and ten planted mutants, host only.
          netnative-radio-service-tests = netnative.radioServiceTests;
          # Task N87. The production radio board ports under the N86 adapter and the
          # N84 rules, with fake driver seams: 17 scenarios and seven planted mutants,
          # host only. The port is not linked into any image yet.
          netnative-radio-board-tests = netnative.radioBoardTests;
          # Task N88. The runtime binding of the zrb_* seams and the core 0 dispatch
          # of the radio service: 28 scenarios, with a real core 1 thread, a compile check
          # of the CYW43_NETUTILS guard, and ten planted mutants, host only. The image
          # does not link them yet.
          netnative-radio-runtime-tests = netnative.radioRuntimeTests;
          # Task N89. The production radio lifecycle over the N88 runtime and dispatch:
          # 25 scenarios with real core 1 threads (posts racing the close, asynchronous
          # quiet, partial boot), the Settings hook compile check with
          # the gate off and on, and nine planted mutants, host only. Gated: not linked
          # into any image.
          netnative-radio-lifecycle-tests = netnative.radioLifecycleTests;
          # Task N91. Station admission between a radio transition and the Settings
          # station calls, in both directions, under one atomic word: 11 scenarios
          # with a race seam and real threads, the Settings wrappers of
          # zeniba_wifi_native.c compiled from source with the gate off and on, and
          # twelve planted mutants, host only. Gated: not linked into any image.
          netnative-radio-admission-tests = netnative.radioAdmissionTests;
          # Task N23. The resolver over the pinned lwIP DNS client with the
          # flush patch, a fake netif and a scripted DNS server.
          netnative-resolver-tests = netnative.resolverTests;
          # Task N25. The SET05 scan table with the BSSID projection, against
          # the SET05 tests, a differential and the pinned cyw43.h.
          netnative-scan-tests = netnative.scanTests;
          # Task N26. The scan binding with the scan.rs rules, against the V1 Scanner.
          netnative-scan-service-tests = netnative.scanServiceTests;
          # Task N22. The station adapter over the pinned CYW43 headers and
          # lwIP DHCP client, with a fake driver, lock and DHCP server.
          netnative-station-tests = netnative.stationTests;
          # Task N49. The access point adapter over the pinned CYW43 headers.
          netnative-ap-tests = netnative.apTests;
          # Task N48. Station IPv4 addressing, DHCP or static, with the
          # station adapter and the resolver over the pinned lwIP.
          netnative-ipconfig-tests = netnative.ipconfigTests;
          # Task N15. The core 0 driver step over the command queue.
          netnative-step-tests = netnative.stepTests;
          # Task N30. The raw TCP client connect over the pinned lwIP core.
          netnative-tcp-connect-tests = netnative.tcpConnectTests;
          # Task N31. Raw TCP stream receive over the pinned lwIP core.
          netnative-tcp-rx-tests = netnative.tcpRxTests;
          # Task N32. The raw TCP stream send over the pinned lwIP core.
          netnative-tcp-tx-tests = netnative.tcpTxTests;
          # Task N33. Raw TCP stream close over the pinned lwIP core.
          netnative-tcp-close-tests = netnative.tcpCloseTests;
          # Task K06. The receive pool of the native image over the pinned lwIP core.
          netnative-rx-pool-tests = netnative.rxPoolTests;
          # Task N54. The raw TCP listener over the pinned lwIP core.
          netnative-tcp-listen-tests = netnative.tcpListenTests;
          # Task N27. Raw UDP endpoints over the pinned lwIP core.
          netnative-udp-tests = netnative.udpTests;
          # Task N77. The optional AP-only portal DNS responder over the N27
          # UDP endpoints and the pinned lwIP core; no image includes it.
          netnative-portal-dns-tests = netnative.portalDnsTests;
          # Task N29. The system time query over the resolver, UDP and SNTP rows.
          netnative-time-query-tests = netnative.timeQueryTests;
          # Task N12. Readiness watches on operation handles.
          netnative-net-ops-tests = netnative.netOpsTests;
          # Task N13. Stop and soft reset of network resources.
          netnative-net-life-tests = netnative.netLifeTests;
          # Task N53. Multicast groups and the UDP multicast opt-in over the
          # pinned lwIP core with IGMP and mDNS.
          netnative-multicast-tests = netnative.multicastTests;
          # Task N74. mDNS host name and service publication on the port's
          # responder over the pinned lwIP core.
          netnative-mdns-publish-tests = netnative.mdnsPublishTests;
          # Task N75. Bounded mDNS / DNS-SD browsing and resolution over the
          # pinned lwIP search with the N75 host patch.
          netnative-mdns-browse-tests = netnative.mdnsBrowseTests;
          # Task N76. The mDNS / DNS-SD discovery binding of znet: advertise,
          # browse and withdraw on a unix port over the pinned lwIP responder
          # with both staged mDNS patches; no image enables it.
          netnative-discovery-tests = netnative.discoveryTests;
          # Task N14a. The port lock in a patched runtime, linked into an
          # isolated netnative firmware build; no image changes.
          tufty2350-netnative-port-lock-link = netnative.portLockLink;
          # Task N45. The wired image links the real service, no test double.
          tufty2350-netnative-service-link = netnative.serviceLink;
          tufty2350-netnative-full-service-link = netnative.fullServiceLink;
          # Task N45. The candidate fixtures against the patched shell and volume owner.
          netnative-shell-workflow = netnative.workflowTests;
          # Task K16. A held HOME interrupts a stuck app: timing, the reboot
          # record and a real VM abort.
          netnative-stuck-app-tests = netnative.stuckAppTests;
          # The lock around FatFs and littlefs, with two threads on the unix port.
          netnative-fs-guard-tests = netnative.fsGuardTests;
          # Task N14b. The znet base module and its event batch on an
          # isolated unix port.
          netnative-modznet-tests = netnative.modznetTests;
          # Task N45. The native service keeps its epoch and sequence across a
          # stop and start in the same VM.
          netnative-service-restart-tests = netnative.serviceRestartTests;
          # Task N45. The production service on the host with the real station
          # rules, resolver, lwIP and Mbed TLS; only board I/O is substituted.
          netnative-service-host-tests = netnative.serviceHostTests;
          # Task N45. The patched shell drives the production service through
          # Minutely's verified TLS download while the foreground changes;
          # mutants disabling polling or handover in step() must fail.
          netnative-service-workflow = netnative.serviceWorkflowTests;
          # Task CTF11. The CTF image's network service, HTTP server and lwIP
          # transport with real TCP clients on the unix port, and mutants.
          netnative-http-transport-tests = netnative.httpTransportTests;
          netnative-ctf-radio-tests = netnative.ctfRadioTests;
          # Task N46. The native path compared with the V1 legacy and system
          # traces, Settings mutants, time beside a transfer, two transfers
          # and TLS fail-closed cases; undocumented differences fail.
          netnative-parity = netnative.parityTests;
          # Task N41. The legacy network facade over the real N40 transfer,
          # on an isolated unix port with the V1 modules as the oracle.
          netnative-legacy-tests = netnative.legacyTests;
          # N43: the native Settings and time surface under the real pages.
          netnative-wifi-native-tests = netnative.wifiNativeTests;
          # Task N44. The worker handover of the facade, with the V1 hand_over()
          # as the oracle, on an isolated unix port.
          netnative-handover-tests = netnative.handoverTests;
          # Task N52. The radio control binding over the real N47 claims, N51
          # mode machine and N26 scan rules, on an isolated unix port.
          netnative-radio-tests = netnative.radioTests;
          # Task N59. The WLAN aliases of znet over the radio binding, the real
          # claims and mode machine and the real scan service, on an isolated
          # unix port.
          netnative-wlan-tests = netnative.wlanTests;
          # Task N57. The nonblocking stream and datagram socket objects, with a
          # model of the service behind them, on an isolated unix port.
          netnative-socket-tests = netnative.socketTests;
          # Task N58. The poll ioctl and the poller over those sockets and the same
          # model, on its own isolated unix port.
          netnative-poll-tests = netnative.pollTests;
          # Task N68. The znet HTTP server binding over the real N67 session
          # scheduler, with a scripted TCP transport, on a unix port.
          netnative-http-server-tests = netnative.httpServerTests;
          # Task N78. The optional captive-style portal binding and HTTP
          # probe handling over the N68 server; no image includes it.
          netnative-portal-tests = netnative.portalTests;
          # Task N72. The inbound WebSocket server binding and HTTP upgrade hook
          # over the real N69 to N71 rules, with scripted TCP peers.
          netnative-ws-tests = netnative.wsTests;
          # Task N60. The guest resolver seam of zeniba_loader.c, staged from a
          # netnative-owned patch, with its managed module imports and N23
          # address lookup, on an isolated unix port.
          netnative-guest-resolver-tests = netnative.guestResolverTests;
          # Task N61. The TCP echo and UDP multicast echo example apps through
          # the staged N60 seam and the N57/N58 socket service model, on an
          # isolated unix port.
          netnative-examples-tests = netnative.examplesTests;
          # Task N73. The live WebSocket example app over the real HTTP server and
          # WebSocket bindings with scripted wire peers.
          netnative-live-example-tests = netnative.liveExampleTests;
          # Task N79. The walk-up example app on a plain unix port, and the
          # walk-up status screens rendered from it with their committed previews.
          netnative-walkup-tests = netnative.walkupTests;
          netnative-walkup-preview = netnative.walkupPreview;
          # Task N80. The native owner lifecycle (Home hold, owners, workers, forced
          # switch, failed cleanup, USB and wake, stale callbacks) on the radio
          # binding, and the N01 and N02 replays run on their own.
          netnative-lifecycle-tests = netnative.lifecycleTests;
          netnative-lifecycle-replays = netnative.lifecycleReplays;
          netnative-http-client-tests = netnative.httpClientTests;
          # Task E01. The tests of the emulator patches.
          sim-tests = (import ./tools/sim { inherit pkgs; }).tests;
          # The firmware size budget of the U03 and candidate audits at its
          # boundaries (docs/size-budget.md).
          size-budget-tests =
            pkgs.runCommand "check-size-budget-tests" { nativeBuildInputs = [ pkgs.python3 ]; }
              ''
                mkdir "$out"
                python3 -I ${./experiment/candidate/test/size_budget.py} \
                  --audit u03=${./experiment/setup/audit.py} \
                  --audit candidate=${./experiment/candidate/audit.py} > "$out/test-log.txt"
                cat "$out/test-log.txt"
              '';
          tufty2350-boardtest = boardServices.check;
          panic-recovery-tests = pkgs.runCommandCC "check-panic-recovery" { } ''
            cc -std=c11 -Wall -Wextra -Werror \
              -I ${./experiment/netnative/panic} \
              -I ${./experiment/netnative/test/native/shutdown_cover/fakehw} \
              ${./experiment/netnative/panic/host_panic.c} \
              -o host-panic
            ./host-panic
            touch "$out"
          '';
          # Host unit tests for the device-independent supervisor. A separate
          # native build, so the firmware package and its inputs are unchanged.
          supervisor-tests = pkgs.stdenv.mkDerivation {
            name = "check-supervisor-tests";
            src = ./firmware;
            nativeBuildInputs = [ rust ];
            dontConfigure = true;
            buildPhase = ''
              runHook preBuild
              export CARGO_HOME="$TMPDIR/cargo-home"
              if ! cargo test --offline --locked --target-dir "$TMPDIR/target" > test-log 2>&1; then
                cat test-log
                exit 1
              fi
              cat test-log
              grep -Eq '^test result: ok\. [1-9][0-9]* passed; 0 failed' test-log
              runHook postBuild
            '';
            installPhase = ''
              mkdir "$out"
              cp test-log "$out/"
            '';
          };
          # The C header and the host build of the Rust supervisor, driven
          # from C the way the runtime adapter drives it, plus the adapter's
          # MicroPython-independent parts: the core 0 relay with a simulated
          # worker and clock, the collector's safepoint decisions, the heap
          # sampling rule on a fake clock, the operation table and the S01 IPC
          # table.
          runtime-host-abi = pkgs.stdenv.mkDerivation {
            name = "check-runtime-host-abi";
            src = ./firmware;
            nativeBuildInputs = [ rust ];
            dontConfigure = true;
            buildPhase = ''
              runHook preBuild
              export CARGO_HOME="$TMPDIR/cargo-home"
              cargo build --offline --locked --release --features vm --target-dir "$TMPDIR/target"
              lib="$TMPDIR/target/release/libzenibaos.a"
              cflags="-std=c11 -Wall -Wextra -Werror -Iruntime"
              $CC $cflags runtime/tests/host_supervisor.c "$lib" -Wl,--gc-sections -o host_supervisor
              $CC $cflags runtime/tests/host_relay.c runtime/zeniba_relay.c "$lib" -Wl,--gc-sections -o host_relay
              $CC $cflags runtime/tests/host_safepoint.c -o host_safepoint
              $CC $cflags runtime/tests/host_heapsample.c -o host_heapsample
              $CC $cflags runtime/tests/host_ops.c runtime/zeniba_ops.c "$lib" -Wl,--gc-sections -o host_ops
              $CC $cflags runtime/tests/host_ipc.c runtime/zeniba_ipc.c runtime/zeniba_ops.c "$lib" -Wl,--gc-sections -o host_ipc
              for t in host_supervisor host_relay host_safepoint host_heapsample host_ops host_ipc; do
                ./$t | tee -a test-log
              done
              test "$(grep -c ': ok$' test-log)" -eq 6
              runHook postBuild
            '';
            installPhase = ''
              mkdir "$out"
              cp test-log "$out/"
            '';
          };
          # Task P05. The per-instance loader in the unix port built from the
          # pinned MicroPython source, with every import routed through it
          # as on the badge. tests/unix/test_loader.py drives it. The same
          # build runs the S01 IPC module (tests/unix/test_ipc.py).
          runtime-host-loader = pkgs.stdenv.mkDerivation {
            name = "check-runtime-host-loader";
            src = ./firmware/runtime;
            nativeBuildInputs = [ pkgs.python3 ];
            dontConfigure = true;
            buildPhase = ''
              runHook preBuild
              upy=${unixPorts.loader}/bin/micropython
              printf 'VALUE = 1234\ndef f(x):\n    return x * 2\n' > compiled.py
              ${unixPorts.mpyCross}/bin/mpy-cross compiled.py -o compiled.mpy
              # Package roots are limited to 64 bytes.
              scratch=$(mktemp -d "$TMPDIR/zl.XXXXXX")
              status=0
              $upy tests/unix/test_loader.py "$scratch" compiled.mpy > test-log 2>&1 || status=$?
              cat test-log
              [ "$status" -eq 0 ]
              grep -qx 'host_loader: ok' test-log
              # after() and listen() roll an operation back when converting
              # its handle raises, with small and badge-sized large handles.
              $upy tests/unix/test_op_open.py > op-log 2>&1 || status=$?
              cat op-log
              cat op-log >> test-log
              [ "$status" -eq 0 ]
              grep -qx 'host_op_open: ok' op-log
              # S01: the zeniba_ipc module and its codec, unchanged from the
              # badge, with the dispatchers played by tests/unix/zipc.
              $upy tests/unix/test_ipc.py > ipc-log 2>&1 || status=$?
              cat ipc-log
              cat ipc-log >> test-log
              [ "$status" -eq 0 ]
              grep -qx 'host_ipc_py: ok' ipc-log
              # The P05 experiment's package fixture never touches what it
              # did not create. P08 reuses it with its own prefix and packages.
              mkdir experiment
              cp ${./experiment/tufty2350/zeniba_p05.py} experiment/zeniba_p05.py
              cp ${./experiment/lifecycle/zeniba_p08_apps.py} experiment/zeniba_p08_apps.py
              fixture=$(mktemp -d "$TMPDIR/fx.XXXXXX")
              $upy tests/unix/test_p05_fixture.py "$fixture" "$PWD/experiment" > fixture-log 2>&1 || status=$?
              cat fixture-log
              cat fixture-log >> test-log
              [ "$status" -eq 0 ]
              grep -qx 'host_p05_fixture: ok' fixture-log
              grep -qx 'host_p05_fixture: p08 packages checked' fixture-log
              runHook postBuild
            '';
            installPhase = ''
              mkdir "$out"
              cp test-log "$out/"
            '';
          };
          tufty2350-p05-experiment =
            pkgs.runCommand "check-tufty2350-p05-experiment"
              {
                nativeBuildInputs = [
                  pkgs.picotool
                  pkgs.gcc-arm-embedded
                  pkgs.python3
                ];
              }
              ''
                python3 -I ${./experiment/tufty2350/audit.py} \
                  --variant p05 \
                  --experiment ${experimentP05} \
                  --reference ${reference} \
                  --out "$out"
              '';
          tufty2350-p04-experiment =
            pkgs.runCommand "check-tufty2350-p04-experiment"
              {
                nativeBuildInputs = [
                  pkgs.picotool
                  pkgs.gcc-arm-embedded
                  pkgs.python3
                ];
              }
              ''
                python3 -I ${./experiment/tufty2350/audit.py} \
                  --experiment ${experiment} \
                  --reference ${reference} \
                  --out "$out"
              '';
          tufty2350 = pkgs.runCommand "check-tufty2350" { nativeBuildInputs = [ pkgs.picotool ]; } ''
            picotool info -a ${firmware}/zenibaos.elf > elf-info
            picotool info -a ${firmware}/zenibaos.uf2 > uf2-info
            for info in elf-info uf2-info; do
              grep -Eq '^ name: +ZenibaOS$' "$info"
              grep -Eq '^ target chip: +RP2350$' "$info"
              grep -Eq '^ pico_board: +zeniba_tufty2350$' "$info"
            done
            mkdir "$out"
            cp *-info "$out/"
          '';
          # Unit tests of the hardware validation bench, against a fake badge on
          # a pseudo-terminal. No hardware and no network.
          hwbench =
            pkgs.runCommand "check-hwbench"
              {
                nativeBuildInputs = [ pkgs.python3 ];
                PYTHONDONTWRITEBYTECODE = 1;
              }
              ''
                status=0
                # The CTF run's tests use the game's own rounds and screens.
                mkdir tools apps
                cp -r ${./tools/hwbench} tools/hwbench
                cp -r ${./apps/ctf} apps/ctf
                chmod -R u+w tools apps
                python3 -m unittest discover -s tools/hwbench -v > test-log 2>&1 || status=$?
                cat test-log
                [ "$status" -eq 0 ]
                mkdir "$out"
                cp test-log "$out/"
              '';
          # The emulator's flash file builder (tools/sim/mkflash.py).
          sim-mkflash-tests = import ./tools/sim/mkflash.nix { inherit pkgs; };
          # Host verification for the P06 paced HTTPS fixture. Runs on loopback
          # with throwaway certificates generated inside the build sandbox.
          paced-fixture =
            pkgs.runCommand "check-paced-fixture"
              {
                nativeBuildInputs = with pkgs; [
                  python3
                  openssl
                ];
                PYTHONDONTWRITEBYTECODE = 1;
              }
              ''
                status=0
                python3 -m unittest discover -s ${./tools/paced-fixture} -v > test-log 2>&1 || status=$?
                cat test-log
                [ "$status" -eq 0 ]
                mkdir "$out"
                cp test-log "$out/"
              '';
          tufty2350-reference =
            pkgs.runCommand "check-tufty2350-reference"
              {
                nativeBuildInputs = [
                  pkgs.picotool
                  pkgs.gcc-arm-embedded
                  pkgs.python3
                ];
              }
              ''
                python3 -I ${./reference/tufty2350/audit.py} \
                  --reference ${reference} \
                  --release ${reference.sources.release-uf2} \
                  --led ${firmware} \
                  --vendor-header ${reference.buildRoot}/tufty2350/board/pimoroni_tufty2350.h \
                  --vendor-cmake ${reference.buildRoot}/tufty2350/board/mpconfigboard.cmake \
                  --led-header ${./firmware/boards/zeniba_tufty2350.h} \
                  --out "$out"
              '';
        }
      );
    };
}
