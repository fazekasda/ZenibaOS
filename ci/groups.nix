# Which CI job builds which flake check. Plain Nix without nixpkgs, so that
# ci/test_groups.py can evaluate it in a moment.
#
# The longest prefix in `rules` that a check's name starts with decides. The
# empty prefix takes the rest, so a new check always has a group. `problems`
# looks at the finished groups again: ci/default.nix refuses to evaluate if a
# check is in no group or in two.
#
# The groups have about equal work. Before you move a check, compare the times
# of the jobs in CONTRIBUTING.md, "Continuous integration".
#
# A new group needs its name in the list of .github/workflows/check.yml, in the
# packages of flake.nix and in `stored_name` in ci/results.sh. ci/test_groups.py
# fails until all three have it.
let
  inherit (builtins)
    attrNames
    attrValues
    concatMap
    elem
    filter
    foldl'
    length
    listToAttrs
    map
    stringLength
    substring
    ;

  hasPrefix = prefix: name: substring 0 (stringLength prefix) name == prefix;
  unique = foldl' (seen: x: if elem x seen then seen else seen ++ [ x ]) [ ];
in
rec {
  rules = {
    # Every check that needs a firmware image. No image may leave a runner, so
    # each job builds the images that its checks read. Checks that read the same
    # images belong together. An emulator check runs on the native image if no
    # other rule names it.
    "tufty2350" = "older-images";
    "tufty2350-sim-" = "sim-native";
    "tufty2350-sim-usbip-" = "sim-usbip";
    "tufty2350-sim-smoke-ctf" = "sim-ctf";
    "tufty2350-sim-smoke-v1-candidate" = "v1";
    # The V1 candidate's audit also reads U02, U03 and U04.
    "tufty2350-u02-" = "v1";
    "tufty2350-u03-" = "v1";
    "tufty2350-u04-" = "v1";
    "tufty2350-v1-candidate" = "v1";
    # The native image and its two test images, compared with V1.
    "tufty2350-netnative" = "native";
    # This check reads a test build that starts from V1's compiled objects.
    "tufty2350-netnative-port-lock-link" = "v1";
    # The audits of these two images also read V1 and the native image.
    "tufty2350-ctf" = "full-ctf";
    "tufty2350-netnative-full" = "full-ctf";

    # The settings pages, alone and in the V1 candidate with every extension.
    # Display takes longer than the other pages together.
    "candidate-" = "host-settings";
    "setup-" = "host-settings";
    "setup-display-" = "host-shell";

    # The launcher and its other extensions.
    "launcher-" = "host-shell";
    "procman-" = "host-shell";
    "refapps-" = "host-shell";

    # The CTF app. Its store is firmware and has a long suite of its own.
    "ctf-" = "host-ctf";
    "ctf-store-" = "host-apps";

    # Native networking: TCP, UDP, TLS, and the servers and clients on them.
    "netnative-dhcp-" = "host-transport";
    "netnative-discovery-" = "host-transport";
    "netnative-http-" = "host-transport";
    "netnative-mdns-" = "host-transport";
    "netnative-multicast-" = "host-transport";
    "netnative-pools-" = "host-transport";
    "netnative-portal-" = "host-transport";
    "netnative-rx-pool-" = "host-transport";
    "netnative-tcp-" = "host-transport";
    "netnative-tls-" = "host-transport";
    "netnative-transfer-" = "host-transport";
    "netnative-udp-" = "host-transport";
    "netnative-ws-" = "host-transport";
    # The rest of it: service, radio, bindings, and the shell on top.
    "netnative-" = "host-network";

    # The apps, storage, the runtime and the tools.
    "" = "host-apps";
  };

  names = unique (attrValues rules);

  # The only groups that may build a firmware image. The names of all others
  # begin with "host-". ci/test_groups.py checks both.
  firmware = [
    "older-images"
    "v1"
    "native"
    "full-ctf"
    "sim-native"
    "sim-usbip"
    "sim-ctf"
  ];

  # The images whose digests a group records. An image that several jobs build
  # is in each of them, and `ci/results.sh digests` compares. older-images also
  # records every image that is in no other group.
  images = {
    older-images = [ "tufty2350-u01-launcher" ];
    v1 = [
      "tufty2350-u01-launcher"
      "tufty2350-u02-procman"
      "tufty2350-u03-settings"
      "tufty2350-u04-refapps"
      "tufty2350-v1-candidate"
    ];
    native = [
      "tufty2350-netnative"
      "tufty2350-netnative-test-panic"
      "tufty2350-netnative-test-stuck-shutdown"
      "tufty2350-v1-candidate"
    ];
    full-ctf = [
      "tufty2350-ctf"
      "tufty2350-netnative"
      "tufty2350-netnative-full"
      "tufty2350-v1-candidate"
    ];
    sim-native = [ "tufty2350-netnative" ];
    sim-usbip = [ "tufty2350-netnative" ];
    sim-ctf = [ "tufty2350-ctf" ];
  };

  groupOf =
    check:
    let
      matching = filter (prefix: hasPrefix prefix check) (attrNames rules);
      longest = foldl' (a: b: if stringLength b > stringLength a then b else a) "" matching;
    in
    rules.${longest};

  # The checks of each group, from the names of all checks.
  assign =
    checks:
    listToAttrs (
      map (group: {
        name = group;
        value = filter (check: groupOf check == group) checks;
      }) names
    );

  # What is wrong with finished groups, as a list of messages. `groups` has the
  # names of the checks that each group really holds.
  problems =
    { checks, groups }:
    let
      holders = check: filter (group: elem check groups.${group}) (attrNames groups);
      count =
        check: length (concatMap (group: filter (c: c == check) groups.${group}) (attrNames groups));
    in
    map (check: "${check} is in no group") (filter (check: count check == 0) checks)
    ++ map (check: "${check} is in more than one group: ${toString (holders check)}") (
      filter (check: count check > 1) checks
    )
    ++ concatMap (
      group:
      map (check: "${group} holds ${check}, which is no check") (
        filter (check: !(elem check checks)) groups.${group}
      )
    ) (attrNames groups)
    ++ map (group: "${group} holds no check") (
      filter (group: groups.${group} == [ ]) (attrNames groups)
    )
    ++ map (prefix: "no check starts with ${prefix}, so remove that rule") (
      filter (prefix: !(builtins.any (hasPrefix prefix) checks)) (attrNames rules)
    );
}
