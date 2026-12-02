#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
docker compose up -d
if command -v open >/dev/null 2>&1; then
    open http://localhost:8000/
else
    printf '%s\n' 'Dashboard: http://localhost:8000/'
fi
