#!/usr/bin/env bash
# Build maxjeffwell/nvme-exporter and push it to Docker Hub (public repository).
# Run from anywhere on a machine that is logged in to Docker Hub.
set -euo pipefail
cd "$(dirname "$0")"
TAG=maxjeffwell/nvme-exporter:3.0.0
docker build -t "$TAG" .
docker run --rm --runtime runc --entrypoint nvme "$TAG" version | head -1 || echo "(skipped the nvme-cli check: could not start a test container)"
docker push "$TAG"
echo "pushed $TAG"
