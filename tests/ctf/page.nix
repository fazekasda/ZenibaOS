# The phone page of the CTF (docs/ctf-page.md) in a real browser without a
# window, against rounds.py and the test vectors, then with planted defects.
# test_badge_page.py plays the badge's own copy against the worker's route code.
#
# The check uses Chromium, the smallest of the three engines Playwright has.
# `nix build .#checks.x86_64-linux.ctf-page-tests.webkit` and `.firefox` run
# the same tests on the other two. They are 1 GiB or more each, so CI skips them.
{ pkgs }:
let
  fs = pkgs.lib.fileset;
  python = pkgs.python3.withPackages (ps: [
    ps.dnspython
    ps.esprima
    ps.playwright
  ]);
  # Only these fonts, so that widths do not depend on the machine. Without the
  # aliases "monospace" would be a proportional font.
  fonts = pkgs.writeText "fonts.conf" ''
    <?xml version="1.0"?>
    <!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
    <fontconfig>
      <dir>${pkgs.dejavu_fonts}/share/fonts</dir>
      <cachedir prefix="xdg">fontconfig</cachedir>
      <alias binding="same"><family>monospace</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>
      <alias binding="same"><family>sans-serif</family><prefer><family>DejaVu Sans</family></prefer></alias>
      <alias binding="same"><family>system-ui</family><prefer><family>DejaVu Sans</family></prefer></alias>
    </fontconfig>
  '';
  tests =
    engine:
    pkgs.runCommand "ctf-page-tests"
      (
        {
          src = fs.toSource {
            root = ../..;
            fileset = fs.unions [
              ./badge_site.py
              ./fake_znet.py
              ./page_mutants.py
              ./test_badge_page.py
              ./badge_mutants.py
              ./test_live_clients.py
              ./test_page.py
              ./vectors.json
              ../../apps/ctf/game.py
              ../../apps/ctf/live.py
              ../../apps/ctf/ranges.py
              ../../apps/ctf/relay.py
              ../../apps/ctf/rounds.py
              ../../apps/ctf/settings.py
              ../../apps/ctf/web.py
              ../../apps/ctf/worker.py
              ../../apps/ctf/zones.py
              ../../apps/ctf/www
            ];
          };
          nativeBuildInputs = [ python ];
          PYTHONDONTWRITEBYTECODE = 1;
          PLAYWRIGHT_BROWSERS_PATH = pkgs.playwright-driver.selectBrowsers {
            withChromium = false;
            withChromiumHeadlessShell = engine == "chromium";
            withFirefox = engine == "firefox";
            withWebkit = engine == "webkit";
            withFfmpeg = false;
          };
          PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";
          FONTCONFIG_FILE = fonts;
          CTF_PAGE_ENGINE = engine;
        }
        // pkgs.lib.optionalAttrs (engine == "webkit") {
          # WebKit draws through EGL. The sandbox has no driver, so it gets
          # Mesa's software one.
          __EGL_VENDOR_LIBRARY_DIRS = "${pkgs.mesa}/share/glvnd/egl_vendor.d";
          LIBGL_DRIVERS_PATH = "${pkgs.mesa}/lib/dri";
          GBM_BACKENDS_PATH = "${pkgs.mesa}/lib/gbm";
          LIBGL_ALWAYS_SOFTWARE = 1;
        }
      )
      ''
        mkdir "$out"
        log=$out/test-log
        export HOME=$TMPDIR
        cd "$src"
        # The browser driver of each worker writes to stderr at any time. That
        # stays out of the log, so that two builds of the check are the same.
        run() {
          echo "== $*" >> "$log"
          "$@" >> "$log" || { cat "$log"; exit 1; }
        }
        run python3 tests/ctf/test_page.py
        run python3 tests/ctf/page_mutants.py
        run python3 tests/ctf/test_badge_page.py
        run python3 tests/ctf/badge_mutants.py
        run python3 tests/ctf/test_live_clients.py
        cat "$log"
      '';
in
tests "chromium"
// {
  webkit = tests "webkit";
  firefox = tests "firefox";
}
