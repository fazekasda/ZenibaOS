# N01: deterministic V1 HTTPS replay tests

Standalone host tests that replay the frozen V1 network contract: the real
V1 worker (`apps/minutely/worker.py`), the real P07 network service
(`experiment/network-service/zeniba_net.py`), the real V1 facade
(`experiment/refapps/zeniba_netapi.py`, the U04 shell hand-over module) and
the P06 paced HTTPS fixture (`tools/paced-fixture/fixture.py`) serving
synthetic bodies on loopback. No badge, no Wi-Fi, no shared registry
changes.

## Run

```sh
nix develop -c python3 experiment/netnative/test/legacy/run.py
```

Options:

- `--json` prints exactly one JSON document on stdout (body proof, summary,
  per-scenario traces, global checks and failures).
- `--trace-dir DIR` additionally writes one JSON file per scenario trace.
- Exit status is 0 when every check passes, 1 otherwise.

## Scenarios

| case | what it proves |
| --- | --- |
| `good` | one full 64 KiB transfer: READABLE then END with the same transfer ID, worker digest matches the reconstructed body, server `complete` with the fixture SHA-256, one request, no repeat |
| `chunked` | the same over HTTP chunked framing (`chunk=100`), proving the service decodes chunked bodies to identical bytes |
| `refused` | connect to a bound, never-listening loopback port reserved for the whole run: exactly one END with `connect`, zero server events, no READABLE |
| `cancelled` | the worker's own in-flight Transfer closed in the worker's instance context after its first READABLE: silent cancel (no END event, `end_posts` stays 0), no result published, server logs a partial `aborted` |

Contract values asserted from the `open` event the real facade recorded:
1024-byte ring (`zeniba_netapi.BUFFER`), 60 s deadline
(`zeniba_netapi.DEADLINE_MS`), 15 s idle (`zeniba_netapi.IDLE_MS`), and one
transfer ID shared by `open`, the first READABLE and END.

Cancellation details:

- The harness closes the Transfer the facade handed the worker, through
  `FakeSupervisor._call(WORKER_SLOT, generation, transfer.close)` - the
  worker's owner context, the way the owner runtime would close. It never
  reaches into the service's private transfer table or closes from system
  context.
- The worker itself never closes a transfer early, so this replays the
  service's silent-cancel contract (`ERR_CANCELLED`, no event, no result),
  which the plan assigns here. The owner-stop path (`ERR_STOPPED`,
  replacement workers) belongs to N02.
- The server must have sent at least the first chunk and less than the full
  body. Socket buffering can allow another write before the reset, so the
  trace records the range check as `partial`. Every callback after close
  fails the test, including repeated READABLE events.

The fixture must log the expected terminal event for each worker request
ID (`complete` for good and chunked, `aborted` for cancelled). Refusal must
produce no request. Handshake failures precede HTTP and carry no request
ID. A local probe can produce one, so the runner reports only the count on
stderr. The worker's result and fixture events determine success.

## Trace format

Each scenario trace is one JSON object:

```json
{
 "case": "good",
 "request_id": "n01-good",
 "params": {"size": 65536, "seed": "zenibaos", "chunk": 1024,
            "first_pause_ms": 200, "interval_ms": 5, "framing": "length"},
 "events": [
  {"seq": 1, "kind": "start"},
  {"seq": 2, "kind": "ev_net"},
  {"seq": 3, "kind": "open", "tid": 1, "buffer": 1024,
   "deadline_ms": 60000, "idle_ms": 15000},
  {"seq": 4, "kind": "readable", "tid": 1},
  {"seq": 5, "kind": "end", "code": "ok", "tid": 1},
  {"seq": 6, "kind": "body", "bytes": 65536, "digest": "f98e28a6"},
  {"seq": 7, "kind": "result", "status": 0, "latest_seq": 1},
  {"side": "server", "kind": "request", "count": 1, "params": {"...": "..."}},
  {"side": "server", "kind": "first_chunk", "bytes": 1024},
  {"side": "server", "kind": "pause", "ms": 200},
  {"side": "server", "kind": "complete", "bytes": 65536, "sha256": "..."}
 ],
 "result": {"latest_seq": 1, "status": 0, "code": "ok",
            "body_bytes": 65536, "body_digest": "f98e28a6",
            "server_terminal": "complete", "server_sha256": "..."},
 "counters": {"worker": {}, "service": {}, "server": {}, "dispatch": {}},
 "checks": []
}
```

Client events carry a harness-assigned `seq`; server entries follow with
`side: "server"`. The two sides are each kept in their own order because
the exact interleaving of client and server events cannot be reconstructed
once measured timestamps are stripped; assertions check each side as a
sequence.

Excluded from traces because they are timing- or environment-dependent:
`duration_ms` and `t_ms` timestamps, session IDs, port digits, peer
addresses, `readable_posts` (every post between the first READABLE and END
is timing-dependent, so only the first is recorded, with its transfer ID),
`buffer_peak`, `poll_max_us` and the URL itself. Transfer IDs are
deterministic: scenarios run in a fixed order against a fresh service whose
ID counter starts at 1.

Determinism: consecutive runs produce byte-identical per-scenario trace
files and byte-identical `--json` documents. Request IDs are fixed (`n01-good`,
`n01-chunked`, `n01-refused`, `n01-cancelled`) and safe because each run
starts a fresh fixture with a new state directory, so server counts start
at zero.

## Evidence boundary

Host only: real sockets, real CPython TLS, real worker code, real service
code, synthetic bodies. No badge has run this; badge-native evidence
belongs to later plan rows and needs an explicit flash request.

## Integration

N05 (`experiment/netnative/test/native`) registers these fixtures into the
host check by importing `replay.run_scenario`, `replay.build_rig` and the
`check_<case>(trace, expected)` functions from this directory. This suite
stays standalone until then.
