# The whole citizen app under the V1 shell, see test_smoke.py.
{ pkgs, port }:
import ./shell.nix {
  inherit pkgs port;
  name = "citizen-smoke-tests";
  fixture = "test_smoke";
  app = [
    ../../apps/citizen/app.json
    ../../apps/citizen/cart.py
    ../../apps/citizen/circuit.py
    ../../apps/citizen/cqr.py
    ../../apps/citizen/escape.py
    ../../apps/citizen/jersey10.bin
    ../../apps/citizen/main.py
    ../../apps/citizen/runner.py
    ../../apps/citizen/settings.py
  ];
}
