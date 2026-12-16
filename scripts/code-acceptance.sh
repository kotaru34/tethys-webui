#!/usr/bin/env bash
# Full disposable acceptance; never run against the production Docker daemon.
set -euo pipefail
[[ "${TETHYS_DISPOSABLE_DOCKER:-0}" == 1 ]] || {
  echo "Refusing: use a dedicated disposable Docker VM and set TETHYS_DISPOSABLE_DOCKER=1" >&2
  exit 1
}
root="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
python3 -m venv "$work/venv"
source "$work/venv/bin/activate"
python -m pip install 'aiohttp==3.14.5' 'python-socketio[client]>=5.12,<6' 'mcp==1.26.0' 'playwright==1.51.0'
docker build -t tethys-code-local-acceptance "$root/code_interpreter"
export TETHYS_SANDBOX_IMAGE="$(docker image inspect tethys-code-local-acceptance --format '{{.Id}}')"
export TETHYS_CODE_INTERPRETER_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export TETHYS_DOCKER_ACCEPTANCE=1
python -m unittest discover -s "$root/code_interpreter" -p 'test_*.py' -v
export TETHYS_CODE_CI_ENABLE=1
python -m playwright install --with-deps chromium
bash "$root/scripts/build-preview.sh" "$work/combined" tethys-webui:code-local-acceptance
bash "$root/scripts/community-acceptance.sh" "$work/combined" tethys-webui:code-local-acceptance
echo "PASS disposable combined code interpreter acceptance; real NInfer staging is still required"
