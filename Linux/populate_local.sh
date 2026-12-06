#!/bin/bash
# Compatibility entry point; no legacy field lists, no embedded credentials.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 -u "$DIR/migrate-local.py" "$@"
