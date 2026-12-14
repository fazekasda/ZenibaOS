# N01: legacy V1 HTTPS replay tests

Deterministic replay of the frozen V1 network contract: the real worker
(`apps/minutely/worker.py`) runs against the real P07 network service
(`experiment/network-service/zeniba_net.py`) on the existing host rig
(`experiment/network-service/test/host_rig.py`), with the P06 paced HTTPS
fixture (`tools/paced-fixture/fixture.py`) serving synthetic bodies from
throwaway certificates. No badge, no Wi-Fi, no shared registry changes.

## Run

From a locked development shell, repository root:

```
nix develop -c python3 experiment/netnative/test/legacy/run.py
```

Options: `--json` prints one JSON document; `--trace-dir DIR` writes one
JSON file per scenario trace. Exit status is 0 when every check passes.

## Scenarios

| Scenario   | Transfer                                   | Expected result                          |
|------------|--------------------------------------------|------------------------------------------|
| `good`     | paced transfer, Content-Length framing     | `ok`, full body, digest verified         |
| `chunked`  | paced transfer, chunked framing            | `ok`, full body, digest verified         |
| `refused`  | URL points at a closed loopback port       | `connect`, zero server requests          |
| `cancelled`| owner closes the transfer mid-pause        | `cancelled`, silent: no event, no result |

The refused case exercises refusal explicitly (terminal code delivered,
server never reached). The cancelled case exercises silent cancellation
explicitly: `ERR_CANCELLED` is silent by contract, so the trace proves it
through counters (service `ended` delta, zero END posts, no published
result) and the fixture's `aborted` record, not through an event. Owner
stop (`ERR_STOPPED`) and replacement belong to N02.

## Trace format

One JSON object per scenario with `case`, `request_id`, `params`,
`events` (ordered), `result`, `counters` and `checks`:

- Client events are harness sequence numbers: `start`, `ev_net`, `open`
  (transfer id), `end` (terminal code name), `body` (collapsed READABLE
  deliveries: final byte count and the worker's rolling digest), `result`
  (published status), and `close` in the cancelled scenario.
- Server events keep the fixture log's order and carry `side: "server"`:
  `request`, `first_chunk`, `pause`, then `complete` or `aborted`.
- Traces exclude random values and timing: request IDs are fixed, every
  run starts a fresh fixture (counters from zero), and per-delivery
  snapshots, poll counts, fixture durations and peer addresses are left
  out. Two consecutive runs produce byte-identical traces.

The worker's own result path is observed, not assumed: `zeniba_ipc`,
`_zeniba` and `zeniba_net` are stand-ins installed only for the scenario's
lifetime, the worker module is exec'd fresh from `apps/minutely/worker.py`
per scenario (fresh `S`, `LATEST`, `STARTS`), and results are read from
the worker's published `LATEST`. The `url.txt` override (V1-URL) is fed
through the fake `_zeniba.read`, so the worker's URL loading path runs.

## Integration

Standalone by design. N05 (`experiment/netnative/test/native`, the
isolated unix-port entry and host runner) registers these fixtures into
the host check by importing `replay.run_scenario()`, `replay.build_rig()`
and the `check_*` functions from `run.py`. The check functions take
`(trace, expected)` where `expected` carries the body size, SHA-256 and
rolling digest, so a fixture recipe change fails loudly.

## Evidence boundary

Host-side only: real TLS stack (CPython `ssl` against the fixture test
CA), simulated association, DNS and clock. Badge behaviour, link audits
and flash evidence are separate and need a hardware request.