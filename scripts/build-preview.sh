#!/usr/bin/env bash
# Isolated development candidate; never starts/replaces a production container.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
work="${1:?new work directory required}"
tag="${2:-tethys-webui:0.14.0-preview}"
[[ -z "$(git -C "$root" status --porcelain --untracked-files=normal)" ]] || { echo "Build requires clean repository" >&2; exit 1; }
revision="$(git -C "$root" rev-parse HEAD)"
analytics="$(cat "$root/analytics.lock")"
bash "$root/scripts/prepare-preview.sh" "$work"
work="$(cd "$work" && pwd)"
dockerfile="$work/upstream/Dockerfile"
builder="${TETHYS_BUILDER:-auto}"
if [[ "$builder" == auto ]]; then
    if [[ "${DOCKER_BUILDKIT:-}" == 0 ]] || ! docker buildx version >/dev/null 2>&1; then builder=legacy; else builder=buildkit; fi
fi
case "$builder" in
    legacy)
        [[ "$(uname -m)" == x86_64 ]]
        dockerfile="$work/upstream/Dockerfile.tethys-legacy"
        python3 "$work/analytics/ops/legacy_dockerfile.py" "$work/upstream/Dockerfile" "$dockerfile"
        export DOCKER_BUILDKIT=0;;
    buildkit) export DOCKER_BUILDKIT=1;;
    *) echo "Invalid TETHYS_BUILDER" >&2; exit 1;;
esac
docker build -f "$dockerfile" \
  --build-arg UID=0 --build-arg GID=0 --build-arg USE_SLIM=true --build-arg USE_CUDA=false --build-arg USE_OLLAMA=false \
  --build-arg "BUILD_HASH=$revision" --build-arg BUILD_CHANNEL=tethys \
  --label "org.opencontainers.image.revision=$revision" \
  --label "org.tethys.analytics.revision=$analytics" \
  --label "org.tethys.openwebui.revision=f8e9e6cef585b4bb83029d717ac4bef47ddb2a28" \
  -t "$tag" "$work/upstream"
docker image inspect "$tag" --format '{{.Id}}'
echo "Development candidate only; community transport acceptance is not complete."
