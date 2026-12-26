#!/bin/bash
# Use a disposable project so a failure cannot stop unrelated services.
set -euo pipefail
cd "$(dirname "$0")/.."
case "$#" in
  0) ;;
  *) echo "No arguments expected" >&2; exit 2 ;;
esac
if [[ -n "${DOCKER_HOST:-}" || "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" != unix:///* ]]; then
  echo "Select a trusted local Docker context" >&2
  exit 2
fi
project="sjobs-smoke-$$"
function cleanup_sjobs_test {
  docker-compose -p "$project" down --rmi local --volumes
}
trap cleanup_sjobs_test EXIT
docker-compose -p "$project" up --build --abort-on-container-exit --exit-code-from smoke
./build/sjobs.pyz sandbox test --yes
