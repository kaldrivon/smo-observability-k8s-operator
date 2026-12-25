#!/usr/bin/env bash
# Pack the connector rock in a clean ubuntu@26.04 LXD instance (rockcraft's managed mode).
#   containers/pack-rock.sh            -> containers/smo-observability_<version>_amd64.rock
# Used by the CI workflows: on the Ubuntu 26.04 runners rockcraft's --destructive-mode cannot read the host's
# package lists, so stage-packages are not found. Managed mode builds in its own 26.04 instance instead.
# rockcraft.yaml takes the source from the repository root (source: ..), which managed mode cannot reach from
# containers/, so the build runs from a temporary copy at the repository root.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
[ ! -e rockcraft.yaml ] || { echo "rockcraft.yaml already at the repository root; remove it first"; exit 1; }
trap 'rm -f "$REPO/rockcraft.yaml"' EXIT
sed 's|^    source: \.\.$|    source: .|' containers/rockcraft.yaml > rockcraft.yaml
grep -q '^    source: \.$' rockcraft.yaml || { echo "could not point the rock's source at the repository root"; exit 1; }
sudo rockcraft pack --verbosity brief      # as root: no need to join the lxd group first
sudo chown "$(id -u):$(id -g)" ./smo-observability_*.rock
mv ./smo-observability_*.rock containers/
ls -l containers/*.rock
