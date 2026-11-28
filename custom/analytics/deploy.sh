#!/usr/bin/env bash
# Deploy the committed gf-analytics code to the release directory used by the k8s Deployment.
#
#   custom/analytics/deploy.sh [git-ref]      (default: HEAD)
#
# - Only committed code is deployed (git archive), never the working tree.
# - Dependencies are installed strictly from requirements.lock (no resolution at deploy time).
# - Releases are kept side by side; "current" is a relative symlink, so rollback is:
#     ln -sfn releases/<old-sha> $APP_ROOT/current && microk8s kubectl -n finance rollout restart deploy/gf-analytics
set -euo pipefail

REF="${1:-HEAD}"
APP_ROOT="${APP_ROOT:-/mnt/media/config/finance/analytics-app}"
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SHA="$(git -C "$REPO" rev-parse --short=12 "$REF")"
REL="$APP_ROOT/releases/$SHA"

if [ -d "$REL" ]; then
  echo "release $SHA already exists; re-linking"
else
  mkdir -p "$REL.partial"
  git -C "$REPO" archive "$SHA" custom/analytics | tar -x -C "$REL.partial" --strip-components=2
  pip3 install --quiet --target "$REL.partial/.deps" --no-deps -r "$REL.partial/requirements.lock"
  echo "$SHA" > "$REL.partial/RELEASE"
  mv "$REL.partial" "$REL"
fi
ln -sfn "releases/$SHA" "$APP_ROOT/current"
echo "current -> releases/$SHA"

if microk8s kubectl -n finance get deploy/gf-analytics >/dev/null 2>&1; then
  microk8s kubectl -n finance rollout restart deploy/gf-analytics
  microk8s kubectl -n finance rollout status deploy/gf-analytics --timeout=120s
fi

# keep the 5 newest releases
ls -1dt "$APP_ROOT"/releases/*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
