#!/usr/bin/env bash
# Fails when a credentials file is tracked. miniprem is public, so docker/configuration.dat
# (UneeQ credentials) and real terraform variable files must never be committed; only the
# *.tfvars.example templates are tracked.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
bad=$(git ls-files | grep -E '(^|/)configuration\.dat$|\.tfvars$|\.tfvars\.bak$' || true)
if [ -n "$bad" ]; then
  echo "::error::Credential files are tracked; remove them from git and rotate anything they held:"
  echo "$bad"
  exit 1
fi
echo "No tracked credential files."
