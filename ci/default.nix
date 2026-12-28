# What CI builds, and the only things it may store.
#
# PicoVector has no licence, so the firmware images that contain it must never
# reach a workflow artifact or the Actions cache. See "Redistribution terms" in
# docs/reference-build.md. An image audit's output names the image it read,
# which makes the image part of the output's closure. This layer wraps every
# check in a report that keeps the text and drops the reference, so a report
# can be stored on its own. ci/results.sh verifies that before anything leaves
# the runner.
#
# checks: the flake's `checks` for one system. Each one lands in exactly one of
#         the groups below.
# images: the flake's tufty2350* packages, for the digest lists.
{
  pkgs,
  checks,
  images,
}:
let
  inherit (pkgs) lib;

  # A check's text output. Only the file names listed here are kept. Anything
  # else, such as a test binary, is named in omitted.txt instead.
  report =
    name: check:
    pkgs.runCommand "ci-report-${name}"
      {
        # The text still shows the image's store path, but Nix does not record
        # it as a runtime dependency.
        __structuredAttrs = true;
        unsafeDiscardReferences.out = true;
      }
      ''
        mkdir "$out"
        if [ -d ${check} ]; then
          cd ${check}
          find . -type f | sort | while read -r file; do
            case "''${file##*/}" in
              *.txt | *.log | *.jsonl | *.info | *-info | test-log | session-log)
                install -Dm444 "$file" "$out/$file" ;;
              *)
                echo "$file" >> "$out/omitted.txt" ;;
            esac
          done
        else
          echo "the output is a plain file" > "$out/omitted.txt"
        fi
      '';

  # SHA-256 of an image's UF2 files, as text, so the digests are still known
  # when the image itself was not rebuilt.
  digest =
    name: image:
    pkgs.runCommand "ci-digest-${name}" { } ''
      cd ${image}
      sha256sum *.uf2 | sed 's|  |  ${name}/|' > "$out"
    '';

  digests = lib.mapAttrs digest images;

  # `stored` lists every output CI may store for the group, for ci/results.sh.
  # All of them are links in the group, so restoring the group restores each
  # one, and a later change to one image needs only that image's digest again.
  # `groups` has the name of every group.
  group =
    name: links:
    let
      farm = pkgs.linkFarm "ci-${name}" links;
    in
    farm.overrideAttrs {
      passthru = {
        groups = map (g: g.name) groups;
        stored = links // {
          group = farm;
        };
      };
    };

  # The groups. CI builds each one in a job of its own, and no image passes
  # between jobs. A job therefore builds every image that its checks read, and
  # checks that read the same images belong together. ci/results.sh has the same
  # list of names, and `ci/results.sh check-groups` compares the two.
  #
  # A check belongs to the first group whose `has` is true for its name, so it
  # is in exactly one, and a new one finds a group by itself.
  #
  # images: whose digests the group records. An image that several jobs build
  #         is listed in each of them, and `ci/results.sh digests` compares.
  has = prefix: lib.hasPrefix "tufty2350${prefix}";
  current = [
    {
      # A virtual machine with the emulated badge. The longest check.
      name = "sim-usbip";
      has = has "-sim-usbip-";
      images = [ "tufty2350-netnative" ];
    }
    {
      name = "sim-ctf";
      has = check: has "-sim-" check && lib.hasSuffix "-ctf" check;
      images = [ "tufty2350-ctf" ];
    }
    {
      # The V1 candidate's audit reads the images U01 to U04. The port lock check
      # reads a test build that starts from V1's objects.
      name = "v1";
      has =
        check:
        has "-u0" check && check != "tufty2350-u01-launcher"
        || lib.elem check [
          "tufty2350-v1-candidate"
          "tufty2350-sim-smoke-v1-candidate"
          "tufty2350-netnative-port-lock-link"
        ];
      images = [
        "tufty2350-u01-launcher"
        "tufty2350-u02-procman"
        "tufty2350-u03-settings"
        "tufty2350-u04-refapps"
        "tufty2350-v1-candidate"
      ];
    }
    {
      # Every other emulator check runs on the native image.
      name = "sim-native";
      has = has "-sim-";
      images = [ "tufty2350-netnative" ];
    }
    {
      # These audits also read the V1 candidate and the native image.
      name = "full-ctf";
      has = check: has "-netnative-full" check || check == "tufty2350-ctf";
      images = [
        "tufty2350-ctf"
        "tufty2350-netnative"
        "tufty2350-netnative-full"
        "tufty2350-v1-candidate"
      ];
    }
    {
      # The native image and its two test images. They are compared with V1.
      name = "native";
      has = has "-netnative";
      images = [
        "tufty2350-netnative"
        "tufty2350-netnative-test-panic"
        "tufty2350-netnative-test-stuck-shutdown"
        "tufty2350-v1-candidate"
      ];
    }
  ];
  groups = current ++ [
    {
      # The images that V1 grew from. Each compiles only what differs from the
      # one before. U01's audit compares it with S05. Also every image that no
      # other group names.
      name = "older-images";
      has = has "";
      images = [
        "tufty2350-u01-launcher"
      ]
      ++ lib.subtractLists (lib.concatMap (g: g.images) current) (lib.attrNames images);
    }
    {
      name = "host-tests";
      has = _: true;
      images = [ ];
    }
  ];
  groupOf = check: (lib.findFirst (g: g.has check) null groups).name;
in
lib.listToAttrs (
  map (
    g:
    let
      own = lib.getAttrs g.images digests;
    in
    lib.nameValuePair "ci-${g.name}" (
      group g.name (
        lib.mapAttrs report (lib.filterAttrs (name: _: groupOf name == g.name) checks)
        // lib.mapAttrs' (name: lib.nameValuePair "digests/${name}") own
        // lib.optionalAttrs (g.images != [ ]) {
          SHA256SUMS = pkgs.runCommand "ci-image-digests" { } ''
            cat ${toString (lib.attrValues own)} > "$out"
          '';
        }
      )
    )
  ) groups
)
