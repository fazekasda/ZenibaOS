# The pinned MicroPython unix port, as the host tests run it.
#
# Several checks run fixtures on the same build of the port. Each distinct
# configuration (tree, patch, variant, user C modules) is one derivation
# here, so a build compiles it once however many checks use it. Two checks
# may share a port only when all four are the same; a check that needs
# anything else gets its own entry.
#
#   mpyCross        mpy-cross of the pinned tree
#   storage         VFS, FAT and littlefs (S02, S03)
#   storageDisk     storage plus the S05 _zeniba_disk
#   packages        storage with imports through the loader (S04)
#   loader          the loader and IPC modules, no FAT or littlefs (P05, S01)
#   netcfg          storage plus sockets and mbedTLS, with the S06 patch
#   netcfgControl   netcfg without the patch
#   shell           packages plus the S06 patch, the S05 _zeniba_disk and the
#                   Rust supervisor (U01 to U05); the only one that needs rust
#   shellReadonlyErase  shell with the native images' readonly-erase.patch
#   netnative       no sockets, TLS or threads, with the N05b fake clock
#                   and port and AddressSanitizer and UBSan, for the native
#                   networking host tests only (N05)
#   netprofile      FAT with the S06 patch, AddressSanitizer and UBSan, and
#                   the N18 profile storage adapter with its test binding
#   netprofileControl  netprofile without the patch
#   nettrust       FAT, AddressSanitizer and UBSan, and the N34 trust anchor
#                   reader with the profile adapter it shares the volume with
#   netwifi        netprofile plus the N43 native Settings surface and the
#                   Rust profile and trial rules it calls; needs rust
{
  pkgs,
  reference,
  rust ? null,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  tree = reference.sources.micropython;
  closePatch = ./netconfig/c/vfs-fat-close-invalidates.patch;

  # The loader, IPC and operation table test modules and the runtime sources
  # they compile.
  runtimeModules = fs.unions [
    ../firmware/runtime/zeniba_loader.c
    ../firmware/runtime/zeniba_loader.h
    ../firmware/runtime/zeniba_ipc.c
    ../firmware/runtime/zeniba_ipc.h
    ../firmware/runtime/zeniba_ipc_py.c
    ../firmware/runtime/zeniba_ipc_py.h
    ../firmware/runtime/zeniba_ops.c
    ../firmware/runtime/zeniba_ops.h
    ../firmware/runtime/zeniba_op_open.h
    ../firmware/runtime/tests/unix/zeniba
    ../firmware/runtime/tests/unix/zipc
    ../firmware/runtime/tests/unix/zops
  ];
  profileModules = fs.unions [
    ./netnative/test/profile/usermod
    ../firmware/net/profile_vfs.c
    ../firmware/net/profile_vfs.h
  ];
  trustModules = fs.unions [
    ./netnative/test/trust/usermod
    ../firmware/net/profile_vfs.c
    ../firmware/net/profile_vfs.h
    ../firmware/net/trust.c
    ../firmware/net/trust.h
  ];
  diskModule = fs.unions [
    ../firmware/storage/zeniba_layout.h
    ../firmware/storage/zeniba_flash.h
    ../firmware/usbdisk/modzeniba_disk.c
    ../firmware/usbdisk/zeniba_disk.c
    ../firmware/usbdisk/zeniba_disk.h
    ../firmware/usbdisk/tests/unix
  ];

  # No port here freezes anything, so none needs mpy-cross. The binary stays
  # unstripped, as the checks built it.
  mkPort =
    {
      name,
      variant,
      # The name the variant's checks have always built it under.
      variantName ? "zeniba-${name}",
      mp ? tree,
      patch ? null,
      modules ? null,
      userModules ? null,
      nativeBuildInputs ? [ ],
      preMake ? "",
      makeFlags ? "",
    }:
    pkgs.stdenv.mkDerivation {
      name = "zeniba-unix-port-${name}";
      src = fs.toSource {
        root = ../.;
        fileset = if modules == null then variant else fs.union variant modules;
      };
      nativeBuildInputs = [ pkgs.python3 ] ++ nativeBuildInputs;
      dontConfigure = true;
      dontStrip = true;
      buildPhase = ''
        runHook preBuild
        cp -R --no-preserve=mode ${mp} mp
        cp -R ${lib.path.removePrefix ../. variant} mp/ports/unix/variants/${variantName}
        ${lib.optionalString (patch != null) "patch -d mp -p1 --forward --no-backup-if-mismatch < ${patch}"}
        ${preMake}
        make -C mp/ports/unix -j"$NIX_BUILD_CORES" VARIANT=${variantName} \
          ${lib.optionalString (userModules != null) "USER_C_MODULES=\"${userModules}\""} ${makeFlags} \
          >> build-log 2>&1 || { cat build-log; exit 1; }
        runHook postBuild
      '';
      installPhase = ''
        install -Dm755 mp/ports/unix/build-${variantName}/micropython "$out/bin/micropython"
      '';
    };
  # N43: the native Settings and time surface over the profile adapter, the
  # Rust rules of firmware/src/net built as a static library, a scripted
  # service and the scan C API as a script.
  mkNetwifi =
    {
      name ? "netwifi",
      mutate ? "",
    }:
    mkPort {
      inherit name;
      variantName = "zeniba-netwifi";
      variant = ./netnative/test/wifi_native/unix-variant;
      patch = closePatch;
      modules = fs.unions [
        ./netnative/test/wifi_native/usermod
        ./netnative/test/wifi_native/wifi_rules.rs
        ./netnative/test/profile/usermod
        ../firmware/net/profile_vfs.c
        ../firmware/net/profile_vfs.h
        ../firmware/net/scan.h
        ../firmware/net/scan_service.h
        ../firmware/runtime/zeniba_wifi_native.c
        ../firmware/runtime/zeniba_wifi_native.h
        ../firmware/runtime/znet_radio_lifecycle.h
        ../firmware/src/net/abi.rs
        ../firmware/src/net/join.rs
        ../firmware/src/net/profile.rs
        ../firmware/src/net/profile_codec.rs
        ../firmware/src/net/profile_edit.rs
        ../firmware/src/net/profile_store.rs
        ../firmware/src/net/station.rs
        ../firmware/src/net/ffi/sync.rs
        ../firmware/src/net/ffi/wifi.rs
      ];
      nativeBuildInputs = [ rust ];
      preMake = mutate + "\n" + ''
        rw="$TMPDIR/rules"
        mkdir -p "$rw/net"
        cp experiment/netnative/test/wifi_native/wifi_rules.rs "$rw/"
        for f in abi join profile profile_codec profile_edit profile_store station; do
          cp "firmware/src/net/$f.rs" "$rw/net/"
        done
        # The production rules (N45), compiled unchanged under the test root.
        mkdir -p "$rw/net/ffi"
        cp firmware/src/net/ffi/sync.rs firmware/src/net/ffi/wifi.rs "$rw/net/ffi/"
        rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
          -o "$rw/libwifirules.a" "$rw/wifi_rules.rs" > "$rw/rustc.log" 2>&1 || { cat "$rw/rustc.log"; exit 1; }
        mods=$(mktemp -d "$TMPDIR/mods.XXXXXX")
        ln -s "$PWD/experiment/netnative/test/wifi_native/usermod/zwtest" "$mods/zwtest"
        ln -s "$PWD/experiment/netnative/test/profile/usermod/zpvtest" "$mods/zpvtest"
      '';
      userModules = "$mods";
      makeFlags = ''ZW_RULES_LIB="$TMPDIR/rules/libwifirules.a"'';
    };
  # The shell fixtures' port; see `shell` below.
  shellPort = {
    name = "shell";
    variant = ./launcher/test/unix-variant;
    patch = closePatch;
    modules = fs.unions [
      diskModule
      ./launcher/test/unix
      ../firmware/Cargo.toml
      ../firmware/Cargo.lock
      # N04 build isolation: this port builds the supervisor with
      # --features vm only, so the net_native skeleton stays out of it.
      (fs.difference ../firmware/src ../firmware/src/net)
      ../firmware/runtime/zeniba_supervisor.h
      ../firmware/runtime/zeniba_loader.c
      ../firmware/runtime/zeniba_loader.h
      ../firmware/runtime/tests/unix/zeniba
    ];
    nativeBuildInputs = [ rust ];
    # The supervisor, built for the host as runtime-host-abi builds it.
    preMake = ''
      export CARGO_HOME="$TMPDIR/cargo-home"
      cargo build --offline --locked --release --features vm --manifest-path firmware/Cargo.toml \
        --target-dir "$TMPDIR/target" > build-log 2>&1 || { cat build-log; exit 1; }
      mods=$(mktemp -d "$TMPDIR/mods.XXXXXX")
      ln -s "$PWD/firmware/runtime/tests/unix/zeniba" "$mods/zeniba"
      ln -s "$PWD/firmware/usbdisk/tests/unix/zdisk" "$mods/zdisk"
      ln -s "$PWD/experiment/launcher/test/unix/zsv" "$mods/zsv"
    '';
    userModules = "$mods";
    makeFlags = ''ZENIBA_RUNTIME_DIR="$PWD/firmware/runtime" ZENIBA_SV_LIB="$TMPDIR/target/release/libzenibaos.a"'';
  };
in
{
  mpyCross = pkgs.stdenv.mkDerivation {
    name = "zeniba-mpy-cross";
    src = tree;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    dontStrip = true;
    buildPhase = ''
      runHook preBuild
      make -C mpy-cross -j"$NIX_BUILD_CORES" > build-log 2>&1 || { cat build-log; exit 1; }
      runHook postBuild
    '';
    installPhase = ''
      install -Dm755 mpy-cross/build/mpy-cross "$out/bin/mpy-cross"
    '';
  };

  storage = mkPort {
    name = "storage";
    variant = ./storage/test/unix-variant;
  };
  storageDisk = mkPort {
    name = "storage-disk";
    variantName = "zeniba-storage";
    variant = ./storage/test/unix-variant;
    modules = diskModule;
    userModules = "$PWD/firmware/usbdisk/tests/unix";
  };
  packages = mkPort {
    name = "packages";
    variant = ./packages/test/unix-variant;
    modules = runtimeModules;
    userModules = "$PWD/firmware/runtime/tests/unix";
  };
  loader = mkPort {
    name = "loader";
    variantName = "zeniba";
    variant = ../firmware/runtime/tests/unix/variant;
    modules = runtimeModules;
    userModules = "$PWD/firmware/runtime/tests/unix";
  };
  # The tree with its submodules, so the port builds mbedTLS.
  netcfg = mkPort {
    name = "netcfg";
    variant = ./netconfig/test/unix-variant;
    mp = "${reference.buildRoot}/micropython";
    patch = closePatch;
  };
  netcfgControl = mkPort {
    name = "netcfg-control";
    variantName = "zeniba-netcfg";
    variant = ./netconfig/test/unix-variant;
    mp = "${reference.buildRoot}/micropython";
  };
  netnative = mkPort {
    name = "netnative";
    variant = ./netnative/test/native/unix-variant;
    modules = ./netnative/test/native/usermod;
    userModules = "$PWD/experiment/netnative/test/native/usermod";
  };
  # N18: the profile storage adapter on the pinned FAT driver, with and
  # without the S06 close patch.
  netprofile = mkPort {
    name = "netprofile";
    variant = ./netnative/test/profile/unix-variant;
    patch = closePatch;
    modules = profileModules;
    userModules = "$PWD/experiment/netnative/test/profile/usermod";
  };
  netprofileControl = mkPort {
    name = "netprofile-control";
    variantName = "zeniba-netprofile";
    variant = ./netnative/test/profile/unix-variant;
    modules = profileModules;
    userModules = "$PWD/experiment/netnative/test/profile/usermod";
  };
  # N34: the trust anchor reader on the pinned FAT driver.
  nettrust = mkPort {
    name = "nettrust";
    variant = ./netnative/test/trust/unix-variant;
    modules = trustModules;
    userModules = "$PWD/experiment/netnative/test/trust/usermod";
  };
  # N14: the znet base module with the runtime tables it calls.
  netznet = mkPort {
    name = "netznet";
    variant = ./netnative/test/native/modznet/unix-variant;
    modules = fs.unions [
      ./netnative/test/native/modznet/usermod
      ../firmware/net/net_abi.h
      ../firmware/runtime/modznet.c
      ../firmware/runtime/modznet.h
      ../firmware/runtime/zeniba_ipc_py.h
      ../firmware/runtime/zeniba_net_ops.c
      ../firmware/runtime/zeniba_net_ops.h
      ../firmware/runtime/zeniba_ops.c
      ../firmware/runtime/zeniba_ops.h
    ];
    userModules = "$PWD/experiment/netnative/test/native/modznet/usermod";
  };
  netwifi = mkNetwifi { };
  # N43: the same port with one planted defect each, which the fixture must
  # catch: see netwifiMutants in netnative/default.nix.
  netwifiMutants = lib.mapAttrs (
    name: mutate: mkNetwifi { name = "netwifi-${name}"; inherit mutate; }
  ) {
    # A refused reconnect no longer raises.
    refusal = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail 'o.state == ZWN_REFUSED || o.state == ZWN_FAILED' 'o.state == ZWN_FAILED'";
    # A finished scanner keeps its reader.
    reader = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail 'scan_collect(s, table);\n        zn_scansvc_cancel(s->reader, mp_hal_ticks_ms());' 'scan_collect(s, table);'";
    # A reset leaves the scan readers alone.
    reset = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail 'zn_scansvc_reset(mp_hal_ticks_ms());' '(void)0;'";
    # A new service is not given the power saving choice.
    power = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail 'if (service != NULL && power_save) {' 'if (service != NULL && !power_save) {'";
    # A reset clears the power saving choice.
    psave = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '    // power_save stays: it is a wearer choice that Sleep and USB resets keep' '    power_save = false;'";
    # The binding calls the rules without the lock.
    unlocked = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '    R = &locked_rules;' '    R = real_rules;'";
    # A service no longer starts a new count: an old query object reaches the new one.
    stale = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '    zwn_expire_current();\n    service_epoch++;\n    S = service;' '    (void)zwn_expire_current;\n    S = service;' && substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '    service_epoch++;\n    S = NULL;' '    S = NULL;'";
    # A scanner of an old service polls the reader that holds its number now.
    stale_poll = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '    if (s->epoch != service_epoch) {\n        // The scan service was reset' '    if (false) {\n        // The scan service was reset'";
    # A scanner of an old service cancels the reader that holds its number now.
    stale_cancel = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '        if (s->epoch == service_epoch) {\n            zn_scansvc_cancel' '        if (true) {\n            zn_scansvc_cancel'";
    # A cancel with no service raises.
    cancel = "substituteInPlace firmware/runtime/zeniba_wifi_native.c --replace-fail '        // query it still holds must not raise. Nothing is left to cancel.' '        net_error(\"system code only\");'";
  };
  shell = mkPort shellPort;
  shellReadonlyErase = mkPort (
    shellPort
    // {
      name = "shell-readonly-erase";
      variantName = "zeniba-shell";
      preMake = ''
        patch -d mp -p1 -s --fuzz=0 --no-backup-if-mismatch < ${./netnative/patches/readonly-erase.patch}
      '' + shellPort.preMake;
    }
  );
}
