#!/usr/bin/env bash
# Prepare an Ubuntu 26.04 (or 24.04) host that already runs Juju on MicroK8s for the integration tests:
#   1. build the connector rock (containers/rockcraft.yaml) and import it into MicroK8s as smo-observability:it
#   2. start the synthetic test management system (tests/serve_mock_smo.py) over HTTPS on this host
#   3. write the variables the tests read to $OUT/env  (source it, then: cd charm && tox -e integration)
# Used by .github/workflows/integration.yaml (tox -e integration). Needs: rockcraft (snap), openssl,
# python3-venv, sudo. Set SKIP_IMAGE=1 to reuse an image that is already imported.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
OUT=${OUT:-$HOME/smo-it}          # not /tmp: the rockcraft snap's skopeo has a private /tmp
PORT=${MOCK_SMO_PORT:-9443}
TOKEN=synthetic-test-token                     # accepted only by the mock; not a credential of anything real
mkdir -p "$OUT"

if [ "${SKIP_IMAGE:-0}" != 1 ]; then
  echo "== building the connector rock"
  (cd "$REPO/containers" && sudo rockcraft pack --destructive-mode) || {
    # what the pack saw: the end of its log, the tool versions and the package sources
    sudo sh -c 'tail -80 /root/.local/state/rockcraft/log/rockcraft-*.log'
    snap list rockcraft charmcraft
    grep -h "^\(Types\|URIs\|Suites\|Components\)" /etc/apt/sources.list.d/*.sources 2>/dev/null
    exit 1
  }
  ROCK=$(ls "$REPO"/containers/*.rock | head -1)
  sudo rockcraft.skopeo --insecure-policy copy "oci-archive:$ROCK" "docker-archive:$OUT/image.tar:smo-observability:it"
  sudo microk8s ctr image import "$OUT/image.tar"
fi

echo "== test management system (synthetic data)"
IP=$(hostname -I | awk '{print $1}')
cd "$OUT"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=Synthetic Test CA" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -keyout ca.key -out ca.pem 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=mock-smo" -keyout server.key -out server.csr 2>/dev/null
printf 'subjectAltName=IP:%s\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n' "$IP" > ext.cnf
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile ext.cnf \
  -out server.crt 2>/dev/null
cat server.crt ca.pem > chain.pem
if [ ! -x "$OUT/venv/bin/python" ]; then
  python3 -m venv "$OUT/venv"
  "$OUT/venv/bin/pip" install -q --require-hashes -r "$REPO/requirements.lock"
fi
pkill -f serve_mock_smo.py 2>/dev/null || true
nohup "$OUT/venv/bin/python" "$REPO/tests/serve_mock_smo.py" --url "https://$IP:$PORT" --cert chain.pem \
  --key server.key --token "$TOKEN" > "$OUT/mock.log" 2>&1 &
for _ in $(seq 1 30); do
  if curl -fsS --cacert ca.pem -H "Authorization: Bearer $TOKEN" \
       "https://$IP:$PORT/3GPPManagement/FaultSupervisionMnS/v1800/alarms" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS --cacert ca.pem -H "Authorization: Bearer $TOKEN" \
  "https://$IP:$PORT/3GPPManagement/FaultSupervisionMnS/v1800/alarms" >/dev/null || { cat "$OUT/mock.log"; exit 1; }

cat > "$OUT/env" <<EOF
export CONNECTOR_IMAGE=smo-observability:it
export MOCK_SMO_URL=https://$IP:$PORT
export MOCK_SMO_TOKEN=$TOKEN
export MOCK_SMO_CA=$OUT/ca.pem
EOF
echo "== ready: source $OUT/env"
cat "$OUT/env"
