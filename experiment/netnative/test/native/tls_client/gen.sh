#!/usr/bin/env bash
# N36: generates the synthetic certificate fixtures into <dir> with OpenSSL.
# Nothing here is committed or secret: fresh P-256 keys on every run, names
# under the reserved .test domain and fixed dates around the test clock
# (2026-01-01). Writes DER (certificates and PKCS#8 keys) and one PEM.
#
#   ca.der          trust anchor, CA:TRUE, 2025-01-01 to 2035-01-01
#   other-ca.der    an unrelated CA with the same subject name
#   good.der        leaf for DNS:tls.test signed by ca, 2025-06-01 to 2030
#   expired.der     same, 2025-06-01 to 2025-12-01
#   future.der      same, 2026-06-01 to 2030
#   wrongca.der     same names and dates, signed by other-ca
#   *.key           the leaf and CA keys (PKCS#8 DER)
#   ca.pem          ca.der as PEM
set -euo pipefail
d=$1
mkdir -p "$d"
cd "$d"
o() { openssl "$@" 2> /dev/null; }
key() { o genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$1.pem"
        o pkey -in "$1.pem" -outform DER -out "$1.key"; }
cat > ext.cnf <<'CNF'
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:tls.test
CNF
for c in ca other-ca; do
  key "$c"
  o req -new -x509 -key "$c.pem" -subj "/CN=ZenibaOS Test CA" -sha256 \
    -not_before 20250101000000Z -not_after 20350101000000Z \
    -config ext.cnf -extensions ca -set_serial 1 -out "$c.crt.pem"
  o x509 -in "$c.crt.pem" -outform DER -out "$c.der"
done
leaf() { # name issuer not_before not_after serial
  key "$1"
  o req -new -key "$1.pem" -subj "/CN=tls.test" -out "$1.csr"
  o x509 -req -in "$1.csr" -CA "$2.crt.pem" -CAkey "$2.pem" -sha256 \
    -not_before "$3" -not_after "$4" -set_serial "$5" \
    -extfile ext.cnf -extensions leaf -out "$1.crt.pem"
  o x509 -in "$1.crt.pem" -outform DER -out "$1.der"
}
leaf good ca 20250601000000Z 20300101000000Z 2
leaf expired ca 20250601000000Z 20251201000000Z 3
leaf future ca 20260601000000Z 20300101000000Z 4
leaf wrongca other-ca 20250601000000Z 20300101000000Z 5
cp ca.crt.pem ca.pem
for f in ca other-ca good expired future wrongca; do test -s "$f.der"; done
