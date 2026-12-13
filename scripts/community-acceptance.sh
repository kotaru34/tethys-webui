#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
build="$(cd "$1" && pwd)"
tag="$2"
# Keep the pinned analytics repository clean: run a disposable copy of its
# existing fixture script with our additional checks before its cleanup trap.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cp -a "$build/analytics/." "$tmp/"
python3 - "$tmp/scripts/container-acceptance.sh" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
s=p.read_text()
a='python "$root/tests/container_acceptance.py" "$work/accounts.json"'
if s.count(a)!=1:raise SystemExit("fixture anchor changed")
s=s.replace(a,a+'''
result="$(python "$TETHYS_COMMUNITY_ROOT/tests/saved_chat_acceptance.py")"
read -r chat_id message_id < <(python -c 'import json,sys; r=json.loads(sys.argv[1]); print(r["chat_id"],r["message_id"])' "$result")
docker exec -i "$name" python - "$chat_id" "$message_id" < "$TETHYS_COMMUNITY_ROOT/tests/check_canonical.py"
''')
p.write_text(s)
PY
export TETHYS_COMMUNITY_ROOT="$root"
bash "$tmp/scripts/container-acceptance.sh" "$build" "$tag"
