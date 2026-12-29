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
#         group, by the rules in ci/groups.nix. The result has a package
#         ci-<group> for each group, and a CI job of its own builds each.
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

  # `images` are the images whose digests the group records. ci/results.sh hashes
  # those that the runner has. Naming them here builds none.
  # `stored` lists every output CI may store for the group, for ci/results.sh.
  # All of them are links in the group, so restoring the group restores each
  # one, and a later change to one image needs only that image's digest again.
  group =
    name: images: links:
    let
      farm = pkgs.linkFarm "ci-${name}" links;
    in
    farm.overrideAttrs {
      passthru = {
        inherit images;
        stored = links // {
          group = farm;
        };
      };
    };

  # The checks of each group as reports. ci/groups.nix decides.
  assignment = import ./groups.nix;
  reports = lib.mapAttrs (_: names: lib.mapAttrs report (lib.getAttrs names checks)) (
    assignment.assign (lib.attrNames checks)
  );
  problems = assignment.problems {
    checks = lib.attrNames checks;
    groups = lib.mapAttrs (_: lib.attrNames) reports;
  };

  recorded = assignment.recorded (lib.attrNames images);

  # What a group stores besides the reports of its checks.
  extra = lib.mapAttrs (
    _: names:
    let
      own = lib.getAttrs names digests;
    in
    lib.mapAttrs' (name: lib.nameValuePair "digests/${name}") own
    // {
      SHA256SUMS = pkgs.runCommand "ci-image-digests" { } ''
        cat ${toString (lib.attrValues own)} > "$out"
      '';
    }
  ) recorded;
in
lib.listToAttrs (
  map (name: {
    name = "ci-${name}";
    value =
      if problems != [ ] then
        throw "ci/groups.nix: ${lib.concatStringsSep "; " problems}"
      else
        group name (lib.getAttrs (recorded.${name} or [ ]) images) (
          reports.${name} // extra.${name} or { }
        );
  }) assignment.names
)
