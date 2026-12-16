#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
build="$(cd "$1" && pwd)"
tag="$2"
# Keep the pinned analytics repository clean: run a disposable copy of its
# existing fixture script with our additional checks before its cleanup trap.
tmp="$(mktemp -d)"
pids=()
pg_name="tethys-vector-ci-${RANDOM}-${BASHPID}"
pg_port=18084
cleanup(){ docker rm -fv "$pg_name" >/dev/null 2>&1 || true; for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done; rm -rf "$tmp"; }
trap cleanup EXIT
# Enabled only on a disposable CI runner, never by a normal production build.
if [[ "${TETHYS_CODE_CI_ENABLE:-0}" == 1 ]]; then
  docker build -t tethys-code-combined-ci "$root/code_interpreter"
  export TETHYS_SANDBOX_IMAGE="$(docker image inspect tethys-code-combined-ci --format '{{.Id}}')"
  export TETHYS_CODE_INTERPRETER_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(32))')"
  export TETHYS_SANDBOX_PORT=18765
  python "$root/code_interpreter/broker.py" > "$tmp/code-broker.log" 2>&1 & pids+=("$!")
  for i in $(seq 1 50); do
    if [[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:18765/v1/execute)" == 401 ]]; then break; fi
    sleep .2
  done
  [[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:18765/v1/execute)" == 401 ]]
fi
[[ "$pg_name" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || { echo "Invalid fixture container name" >&2; exit 1; }
# Slim requires a real external vector DB; the main fixture keeps SQLite.
# Disposable loopback-only service, no host data volumes or production settings.
docker run -d --name "$pg_name" --publish "127.0.0.1:$pg_port:5432" \
  -e POSTGRES_USER=fixture -e POSTGRES_PASSWORD=fixture-only -e POSTGRES_DB=fixture \
  pgvector/pgvector:0.8.1-pg16 >/dev/null
for i in $(seq 1 60); do
  if docker exec "$pg_name" pg_isready -h 127.0.0.1 -U fixture -d fixture >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$pg_name" pg_isready -h 127.0.0.1 -U fixture -d fixture
python "$root/tests/mcp_fixture.py" > "$tmp/mcp-public.log" 2>&1 & pids+=("$!")
python "$root/tests/mcp_fixture.py" private > "$tmp/mcp-private.log" 2>&1 & pids+=("$!")
for port in 18082 18083; do
  for i in $(seq 1 50); do
    if curl -s -o /dev/null "http://127.0.0.1:$port/mcp"; then break; fi
    sleep .2
  done
  curl -s -o /dev/null "http://127.0.0.1:$port/mcp"
done
cp -a "$build/analytics/." "$tmp/"
cp "$root/tests/browser_transport.py" "$tmp/tests/browser_transport.py"
cp "$root/tests/tool_roundtrip_provider.py" "$tmp/tests/tool_roundtrip_provider.py"
cp "$root/tests/code_interpreter_provider.py" "$tmp/tests/code_interpreter_provider.py"
cp "$root/tests/tethys_schema_provider.py" "$tmp/tests/tethys_schema_provider.py"
python3 - "$tmp/tests/mock_provider.py" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
s=p.read_text()
a='            chunk(choices=[{"index":0,"delta":{"content":"fixture answer"},"finish_reason":None}])'
if s.count(a)!=1:raise SystemExit("provider fixture anchor changed")
s=s.replace(a,'''            from tool_roundtrip_provider import handle_tool_fixture
            if handle_tool_fixture(payload,chunk):
                if (payload.get("stream_options") or {}).get("include_usage"):
                    chunk(choices=[],usage=USAGE,timings=TIMINGS)
                self.wfile.write(b"data: [DONE]\\n\\n");self.wfile.flush()
                return
'''+a)
a='        if self.path!="/v1/chat/completions":'
if s.count(a)!=1:raise SystemExit("embedding fixture anchor changed")
s=s.replace(a,'''        if self.path=="/v1/embeddings":
            payload=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            values=payload["input"]
            if isinstance(values,str):values=[values]
            # Deliberately identical embeddings: isolation must come from the collection,
            # not semantic dissimilarity of the test data.
            self.output({"object":"list","model":payload.get("model","fixture-embedding"),
                         "data":[{"object":"embedding","index":i,"embedding":[1.0,0.0,0.0,0.0]} for i in range(len(values))],
                         "usage":{"prompt_tokens":1,"total_tokens":1}})
            return
'''+a)
p.write_text(s)
PY
python3 - "$tmp/tests/container_acceptance.py" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
s=p.read_text()
a='    complete(admin,False);complete(user,False);complete(user,True)'
if s.count(a)!=1:raise SystemExit("analytics fixture anchor changed")
s=s.replace(a,'''    from browser_transport import complete_browser
    direct={"model":MODEL,"messages":[{"role":"user","content":"synthetic fixture only"}],"stream":False}
    for path in ("/openai/chat/completions","/openai/responses","/ollama/api/chat","/api/v1/chat/completions","/api/message","/api/v1/messages"):
        call(path,user,direct,expected=401)
    for stream in (False,True):
        call("/api/chat/completions",user,{**direct,"stream":stream},expected=403)
    call("/api/chat/completions",user,{**direct,"session_id":"not-a-session","parent_id":None,"id":"fixture"},expected=403)
    complete(admin,False)
    complete_browser(BASE,call,user,MODEL)
    complete_browser(BASE,call,user,MODEL)''')
p.write_text(s)
PY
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
result="$(python "$TETHYS_COMMUNITY_ROOT/tests/tool_roundtrip_acceptance.py")"
read -r chat_id message_id < <(python -c 'import json,sys; r=json.loads(sys.argv[1]); print(r["chat_id"],r["message_id"])' "$result")
docker exec -i "$name" python - "$chat_id" "$message_id" < "$TETHYS_COMMUNITY_ROOT/tests/check_tool_canonical.py"
second="$(python "$TETHYS_COMMUNITY_ROOT/tests/registration_memory_acceptance.py" setup)"
memory_ids="$(docker exec -i "$name" python - "$(cat "$work/accounts.json")" "$second" < "$TETHYS_COMMUNITY_ROOT/tests/seed_memory_scope.py" | tail -n 1)"
python "$TETHYS_COMMUNITY_ROOT/tests/registration_memory_acceptance.py" check "$memory_ids"
failures=0
stage() {
  local label="$1"; shift
  if "$@"; then echo "STAGE PASS: $label"; else echo "STAGE FAIL: $label"; failures=$((failures+1)); fi
}
for check in mcp vector controls; do
  stage "$check" python "$TETHYS_COMMUNITY_ROOT/tests/mcp_vector_controls_acceptance.py" "$(cat "$work/accounts.json")" "$second" "$check"
done
stage native-search python "$TETHYS_COMMUNITY_ROOT/tests/native_search_acceptance.py" "$(cat "$work/accounts.json")" "$second"
stage tethys-schema python "$TETHYS_COMMUNITY_ROOT/tests/tethys_schema_acceptance.py"
stage chromium python "$TETHYS_COMMUNITY_ROOT/tests/browser_ui_acceptance.py"
if [[ "${TETHYS_CODE_CI_ENABLE:-0}" == 1 ]]; then
  stage code-interpreter python "$TETHYS_COMMUNITY_ROOT/tests/code_interpreter_smoke.py"
fi
stage global-filter python "$TETHYS_COMMUNITY_ROOT/tests/global_filter_acceptance.py"
stage inherited-resources python "$TETHYS_COMMUNITY_ROOT/tests/inherited_resources_acceptance.py" "$(cat "$work/accounts.json")" "$second"
docker exec -i "$name" python - < "$TETHYS_COMMUNITY_ROOT/ops/inventory.py" > "$work/redacted-inventory.json"
python - "$work/redacted-inventory.json" <<'INVENTORY'
import json,sys
report=json.load(open(sys.argv[1]))
assert any(m["id"]=="tethys-ci-model" for m in report["models"])
print("PASS read-only redacted deployment inventory")
INVENTORY
test "$failures" -eq 0
''')
p.write_text(s)
PY
export TETHYS_COMMUNITY_ROOT="$root"
python3 - "$tmp/scripts/container-acceptance.sh" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
s=p.read_text()
a="-e ENABLE_OPENAI_API=true"
if s.count(a)!=1:raise SystemExit("fixture environment anchor changed")
b="BYPASS_MODEL_ACCESS_CONTROL=true"
if s.count(b)!=1:raise SystemExit("fixture model ACL anchor changed")
s=s.replace(b,"BYPASS_MODEL_ACCESS_CONTROL=false")
b='with open(sys.argv[1],"w") as f:json.dump({"admin":a["id"],"user":u["id"]},f)'
if s.count(b)!=1:raise SystemExit("fixture bootstrap accounts anchor changed")
s=s.replace(b,'''model=post("/api/v1/models/create",{"id":"tethys-ci-model","name":"Fixture Yuki","base_model_id":None,
    "meta":{"capabilities":{"builtin_tools":True,"memory":True}},"params":{"function_calling":"native"},
    "access_grants":[{"principal_type":"user","principal_id":u["id"],"permission":"read"}]},a["token"])
assert model["id"]=="tethys-ci-model",model
'''+b)
import hashlib,os
digest=hashlib.sha256((Path(os.environ["TETHYS_COMMUNITY_ROOT"])/"tests/native_search_fixture.py").read_bytes()).hexdigest()
s=s.replace(a,"-e VECTOR_DB=pgvector -e PGVECTOR_DB_URL=postgresql://fixture:fixture-only@127.0.0.1:18084/fixture -e PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH=4 -e PGVECTOR_CREATE_EXTENSION=true -e TETHYS_COMMUNITY_SEARCH_NATIVE_ID=public_search_fixture -e TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256="+digest+" -e TETHYS_COMMUNITY_MODEL_ID=tethys-ci-model -e 'TETHYS_COMMUNITY_SEARCH_TOOL_IDS=[\"server:mcp:public-fixture\"]' "+a)
if os.environ.get("TETHYS_CODE_CI_ENABLE")=="1":
    s=s.replace(a,"-e ENABLE_CODE_INTERPRETER=true -e TETHYS_CODE_INTERPRETER_ENABLED=1 -e TETHYS_COMMUNITY_CODE_INTERPRETER_ENABLED=1 -e TETHYS_CODE_INTERPRETER_URL=http://127.0.0.1:18765 -e TETHYS_CODE_INTERPRETER_TOKEN "+a)
p.write_text(s)
PY
bash "$tmp/scripts/container-acceptance.sh" "$build" "$tag"
