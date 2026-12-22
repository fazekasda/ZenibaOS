# The phone page of the CTF (docs/ctf-page.md) in a real browser without a
# window, against rounds.py and the test vectors, then with planted defects.
#
# The check uses Chromium, the smallest of the three engines Playwright has.
# `nix build .#checks.x86_64-linux.ctf-page-tests.webkit` and `.firefox` run
# the same tests on the other two. They are 1 GiB or more each, so CI skips them.
{ pkgs }:
let
  fs = pkgs.lib.fileset;
  python = pkgs.python3.withPackages (ps: [
    ps.esprima
    ps.playwright
  ]);
  tests =
    engine:
    pkgs.runCommand "ctf-page-tests"
      (
        {
          src = fs.toSource {
            root = ../..;
            fileset = fs.unions [
              ./page_mutants.py
              ./test_page.py
              ./vectors.json
              ../../apps/ctf/rounds.py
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
          FONTCONFIG_FILE = pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; };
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
        run() {
          echo "== $*" >> "$log"
          "$@" >> "$log" 2>&1 || { cat "$log"; exit 1; }
        }
        run python3 tests/ctf/test_page.py
        run python3 tests/ctf/page_mutants.py
        cat "$log"
      '';
in
tests "chromium"
// {
  webkit = tests "webkit";
  firefox = tests "firefox";
}
