#!/usr/bin/env bash
# Save the rig's own dev_trino policies from Ranger Admin, for the stub to serve.
# Run from testing/ranger-trino with the rig up (docker compose up -d).
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p stub/policies
docker compose exec -T ranger \
  curl -sf -u 'admin:rangerR0cks!' 'http://localhost:6080/service/plugins/policies/exportJson?serviceName=dev_trino' \
  > stub/policies/rig-export.json
echo "saved $(grep -o '"id":' stub/policies/rig-export.json | wc -l) policies to stub/policies/rig-export.json"
