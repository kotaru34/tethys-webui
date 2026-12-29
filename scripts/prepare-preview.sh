#!/usr/bin/env bash
# Prepare an exact, collision-checked source tree. No production state.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
work="${1:?new work directory required}"
upstream=f8e9e6cef585b4bb83029d717ac4bef47ddb2a28
analytics="$(cat "$root/analytics.lock")"
[[ "$analytics" =~ ^[0-9a-f]{40}$ ]]
[[ ! -e "$work" ]] || { echo "Work directory already exists" >&2; exit 1; }
mkdir -p "$work"
work="$(cd "$work" && pwd)"
git clone --depth=1 --branch v0.14.0 https://github.com/open-webui/open-webui.git "$work/upstream"
[[ "$(git -C "$work/upstream" rev-parse HEAD)" == "$upstream" ]]
git clone --no-checkout https://github.com/kotaru34/tethys-persistent-analytics.git "$work/analytics"
git -C "$work/analytics" checkout --detach "$analytics"
[[ "$(git -C "$work/analytics" rev-parse HEAD)" == "$analytics" ]]
python3 "$work/analytics/patch_v2.py" "$work/upstream" "$work/analytics-overlay"
python3 "$root/patch_community.py" "$work/upstream" "$work/community-overlay"
python3 - "$work" <<'PY'
from pathlib import Path
import shutil,sys
work=Path(sys.argv[1])
a,b=work/"analytics-overlay",work/"community-overlay"
def paths(root):
    return {p.relative_to(root) for p in root.rglob("*") if p.is_file()}
overlap=paths(a)&paths(b)
if overlap:
    raise SystemExit("Overlays conflict; explicit composition required: "+", ".join(map(str,sorted(overlap))))
for overlay in (a,b):
    shutil.copytree(overlay,work/"upstream",dirs_exist_ok=True)
PY
python3 "$root/patch_transport.py" "$work/upstream"
python3 "$root/patch_tool_discovery.py" "$work/upstream"
python3 "$root/patch_tool_json_controls.py" "$work/upstream"
python3 "$root/patch_model_controls.py" "$work/upstream"
python3 "$root/patch_cache_lifecycle.py" "$work/upstream"
python3 "$root/patch_tool_retry_reasoning.py" "$work/upstream"
python3 "$root/patch_tool_failure_visibility.py" "$work/upstream"
python3 "$root/tests/check_tool_failure_visibility.py" "$work/upstream"
python3 "$root/patch_tool_retry_ui.py" "$work/upstream"
python3 "$root/patch_chat_model_controls.py" "$work/upstream"
python3 "$root/patch_provider_transport.py" "$work/upstream" --build
python3 "$root/tests/check_tethys_dispatcher.py" "$work/upstream"
python3 -m compileall -q "$work/analytics-overlay" "$work/upstream/backend/open_webui/utils/tethys_community_projection.py" "$work/upstream/backend/open_webui/utils/tethys_community_route.py"
git -C "$work/upstream" diff --exit-code -- LICENSE

