#!/usr/bin/env bash
# Local CA + a server cert for localhost, into demo/simworld/.certs/ (git-ignored). The harness trusts the CA through SSL_CERT_FILE,
# so no verification is switched off anywhere. Private keys never leave this directory.
set -euo pipefail
dir="${1:-$(cd "$(dirname "$0")" && pwd)/.certs}"
mkdir -p "$dir" && chmod 700 "$dir" && cd "$dir"
cat > ca.cnf <<'C'
[req]
distinguished_name=dn
prompt=no
[dn]
CN=simworld local test CA
[ext]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
C
cat > server.cnf <<'C'
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:localhost,IP:127.0.0.1
C
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -days 7 -config ca.cnf -extensions ext 2>/dev/null
openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj "/CN=localhost" 2>/dev/null
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out server.pem -days 7 -extfile server.cnf 2>/dev/null
chmod 600 *.key
echo "CA (trust this with SSL_CERT_FILE): $dir/ca.pem"
echo "server cert/key: $dir/server.pem  $dir/server.key"
