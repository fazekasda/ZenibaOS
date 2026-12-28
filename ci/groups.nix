# Which CI job builds which flake check. Plain Nix without nixpkgs, so that
# ci/test_groups.py can evaluate it in a moment.
#
# The longest prefix in `rules` that a check's name starts with decides. The
# empty prefix takes the rest, so a new check always has a group. `problems`
# looks at the finished groups again: ci/default.nix refuses to evaluate if a
# check is in no group or in two.
#
# The host groups are balanced for a change to the shell and for a run that
# reuses nothing. The measured times are in CONTRIBUTING.md, "Continuous
# integration". Compare them before you move a check, and correct them after.
#
# A new group needs its name in the matrix of .github/workflows/check.yml, in the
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
    # The image audits, and every other check that needs a firmware image.
    "tufty2350" = "images";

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

  # The only groups that may build a firmware image. The older images pass
  # their compiled objects on to the next, so one image means building up to
  # ten. ci/test_groups.py checks the other groups.
  firmware = [ "images" ];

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
