# The emulator checks once per repeat, for ci/sim-repeat.py. The script hands
# this text to `nix eval .#checks.<system> --apply`, so no flake output knows
# these derivations: `nix flake check` and the CI groups cannot pick them up.
#
# A repeat is the check itself with one more environment variable, SIM_REPEAT.
# That makes it another derivation, so Nix has to run it. Nothing in tools/sim
# reads the variable.
{
  prefix, # which checks
  tags, # one value of SIM_REPEAT per set
}:
checks:
let
  names = builtins.filter (name: builtins.substring 0 (builtins.stringLength prefix) name == prefix) (
    builtins.attrNames checks
  );
  repeat =
    name:
    let
      check = checks.${name};
      # A NixOS test hides its derivation behind a wrapper without overrideAttrs.
      raw = check.config.rawTestDerivation or check;
      drv = d: {
        drv = d.drvPath;
        out = d.outPath;
      };
    in
    assert raw.drvPath == check.drvPath;
    {
      inherit name;
      value = {
        # The limit on the whole check in seconds. Only a NixOS test has one.
        limit = check.config.globalTimeout or null;
        original = drv check;
        # Builds everything the check needs, the images too, but not the check.
        inputs = raw.inputDerivation.drvPath;
        repeats = map (tag: drv (raw.overrideAttrs { SIM_REPEAT = tag; })) tags;
      };
    };
in
builtins.listToAttrs (map repeat names)
