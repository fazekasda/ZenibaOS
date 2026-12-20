# Native networking examples

Reference apps for the native networking experiment. Each folder holds one
`main.py` for a ZenibaOS app folder, the README that explains it, and where
noted a blocking version it ports. The compatibility matrix, the unsupported
calls and the build commands are in
[`docs/network-native-reference.md`](../../../docs/network-native-reference.md).

| Example | Needs | Host check | Image |
| --- | --- | --- | --- |
| [`walkup`](walkup/README.md) | `znet.claim_radio`, `znet.http_listen`, portal | `netnative-walkup-tests`, `netnative-walkup-preview` | None. The radio is in no image. |
| [`live`](live/README.md) | `znet.http_listen`, WebSocket | `netnative-live-example-tests` | Linked in the full image, not run there. |
| [`tcp`](tcp/README.md) | managed `socket` and `select` (N60) | `netnative-examples-tests` | None. The seam is in no image. |
| [`udp`](udp/README.md) | managed `socket` and `select` (N60) | `netnative-examples-tests` | None. The seam is in no image. |

Real and stubbed seams for each host check are listed in
[the native reference](../../../docs/network-native-reference.md#examples).
In short: walk-up and its preview use stub `znet`, `_zeniba` and display; the
live example uses the real HTTP and WebSocket bindings over a scripted TCP
model and a test-only `_zeniba` timer stand-in; TCP and UDP use the real socket, poll and `modznet` bindings over the
N57 service model and the N60 DNS fixture. None of the examples runs on the
netnative candidate image (`tufty2350-netnative`). No device has run them.

## Build and run the host checks

From the repository root:

```sh
nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-examples-tests
nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-live-example-tests
nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-walkup-tests
nix build --no-link --print-out-paths .#checks.x86_64-linux.netnative-walkup-preview
```

Each check fails unless its own assertions hold and every mutant it plants is
caught by the case it names. All four passed for N82. The walk-up preview check
compares the rendered screens with the committed SVG files instead.

## Copying an example to a badge

Copying an example to a badge is untested. The network part of each app needs
a binding that no built image includes (see the table above), so its calls
would fail or be missing on the device. Use the files for reading and for the
host checks until a promoted image carries the bindings.
