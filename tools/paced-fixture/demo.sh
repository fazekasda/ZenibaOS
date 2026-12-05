#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# End-to-end host demonstration of the paced HTTPS fixture. Generates
# throwaway certificates in a temporary directory, serves on loopback, fetches
# once with a pause after the first chunk, repeats the same request ID and
# shows that the server counted it twice. Run inside `nix develop`.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
port=${PORT:-18443}
pause_ms=${PAUSE_MS:-2000}
work=$(mktemp -d)
server=
trap 'kill "$server" 2>/dev/null || true; wait "$server" 2>/dev/null || true; rm -rf "$work"' EXIT

fixture() { python3 "$here/fixture.py" "$@"; }

fixture certs --state-dir "$work/state" --ip 127.0.0.1 >"$work/certs.json"
python3 "$here/fixture.py" serve --state-dir "$work/state" --bind 127.0.0.1 --port "$port" --log "$work/server.log" >/dev/null &
server=$!

for _ in $(seq 50); do
  grep -q '"listening"' "$work/server.log" 2>/dev/null && break
  sleep 0.1
done

fetch() {
  fixture fetch --state-dir "$work/state" --hostname zeniba-fixture.test --connect 127.0.0.1 \
    --port "$port" --id "$1" --first-pause-ms "$2"
}

echo "== first request demo-001 (pause ${pause_ms} ms after first chunk)"
fetch demo-001 "$pause_ms" >"$work/first.json"
echo "exit 0"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); r.pop("expected_sha256"); print(json.dumps(r, indent=2))' "$work/first.json"

echo "== repeated request demo-001"
set +e
fetch demo-001 0 >"$work/second.json"
rc=$?
set -e
echo "exit $rc (3 means the server reported a repeat)"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print({k: r[k] for k in ("request_id","server_count","repeat","digest_ok")})' "$work/second.json"

kill -TERM "$server"
wait "$server" || true
echo "== server event log"
cat "$work/server.log"

[ "$rc" -eq 3 ]
