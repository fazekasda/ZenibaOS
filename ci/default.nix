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
# checks: the flake's `checks` for one system. Each one lands in exactly one
#         group: the image audits are named tufty2350*, the rest are host tests.
# images: the flake's tufty2350* packages, for the digest list.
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
  sums = pkgs.runCommand "ci-image-digests" { } ''
    cat ${toString (lib.attrValues digests)} > "$out"
  '';

  # `stored` lists every output CI may store for the group, for ci/results.sh.
  # All of them are links in the group, so restoring the group restores each
  # one, and a later change to one image needs only that image's digest again.
  group =
    name: links:
    let
      farm = pkgs.linkFarm "ci-${name}" links;
    in
    farm.overrideAttrs {
      passthru.stored = links // {
        group = farm;
      };
    };

  isImageAudit = name: _: lib.hasPrefix "tufty2350" name;
in
{
  ci-images = group "images" (
    lib.mapAttrs report (lib.filterAttrs isImageAudit checks)
    // lib.mapAttrs' (name: lib.nameValuePair "digests/${name}") digests
    // {
      SHA256SUMS = sums;
    }
  );
  ci-host-tests = group "host-tests" (
    lib.mapAttrs report (lib.filterAttrs (name: check: !isImageAudit name check) checks)
  );
}
