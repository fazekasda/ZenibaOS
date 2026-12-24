# Task CTF19. What goes onto the badge's USB drive to play the CTF
# (docs/ctf-install.md): the two apps with their example settings. Every file
# is named, so a settings file with someone's own data never gets in.
{ pkgs }:
let
  fs = pkgs.lib.fileset;
in
pkgs.stdenvNoCC.mkDerivation {
  name = "ctf-drive";
  src = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ../../apps/citizen/app.json
      ../../apps/citizen/assets/icon.bin
      ../../apps/citizen/cart.py
      ../../apps/citizen/circuit.py
      ../../apps/citizen/cqr.py
      ../../apps/citizen/ctf.py
      ../../apps/citizen/escape.py
      ../../apps/citizen/inbox.py
      ../../apps/citizen/jersey10.bin
      ../../apps/citizen/main.py
      ../../apps/citizen/OFL.txt
      ../../apps/citizen/runner.py
      ../../apps/citizen/settings.py
      ../../apps/ctf/app.json
      ../../apps/ctf/assets/icon.bin
      ../../apps/ctf/cqr.py
      ../../apps/ctf/game.py
      ../../apps/ctf/live.py
      ../../apps/ctf/main.py
      ../../apps/ctf/ranges.py
      ../../apps/ctf/relay.py
      ../../apps/ctf/rounds.py
      ../../apps/ctf/settings.py
      ../../apps/ctf/web.py
      ../../apps/ctf/worker.py
      ../../apps/ctf/zones.py
      ../../apps/ctf/www/badge.html
      ../../apps/ctf/www/badge.js
      ../../apps/ctf/www/index.html
      ../../apps/ctf/www/page.js
      ../../apps/ctf/www/rounds.js
      ../../apps/ctf/www/style.css
      ../../docs/40c3-badge.example.json
      ../../docs/ctf-hotspot.example.json
    ];
  };
  nativeBuildInputs = [ pkgs.python3 ];
  dontConfigure = true;
  dontBuild = true;
  doCheck = true;
  checkPhase = ''
    PYTHONDONTWRITEBYTECODE=1 python3 -c 'import sys; sys.path.insert(0, "apps/ctf"); import settings; s, bad = settings.parse(open("docs/ctf-hotspot.example.json", "rb").read()); sys.exit(None if s and not bad else repr(bad))'
  '';
  installPhase = ''
    mkdir -p "$out"
    cp -R apps "$out/"
    cp docs/ctf-hotspot.example.json "$out/apps/ctf/settings.json"
    cp docs/40c3-badge.example.json "$out/apps/citizen/settings.json"
  '';
}
