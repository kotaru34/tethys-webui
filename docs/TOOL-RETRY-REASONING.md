# Native tool retry reasoning

For administrator requests on a verified local NInfer Chat Completions provider,
a failed native tool round temporarily disables thinking for the next model
request. The existing failure result remains in context; nothing is automatically
executed again, and the model supplies corrected arguments through the normal
tool dispatcher. No chat preferences, role permissions, tool approval settings,
output limits, checkpoint messages or model-control journal rows are modified.

The temporary provider request uses `reasoning_effort=none` and
`enable_thinking=false` (including the nested alias if present), and removes
`thinking_budget`: NInfer 0210032 rejects a literal budget of zero. It preserves
the normal completion limit. The override ends when the provider request
returns, even on an exception. Subsequent successful tool rounds use the
original configured mode. At most two consecutive failed rounds get the
override; subsequent failures retain normal reasoning until a successful round.
Final-answer/iteration-stop conditions, permission and approval denials are
not overridden. Provider capability detection uses the existing NInfer cache
capability endpoint and fails closed on unsupported providers; no auxiliary
task or community member request is modified.

This applies to the streaming native tool loop, not legacy function calling,
resuming an explicitly paused approval, or directly calling the provider API.
It does not implement an unlimited agent mode or force another tool invocation.
The model can still stop if a retry would be inappropriate.

## Live installation

From the checkout containing this change on the Open WebUI host:

```sh
python3 -B ops/hotfix-tool-retry-reasoning.py --check
python3 -B ops/hotfix-tool-retry-reasoning.py
```

The installer validates exact source anchors, saves the original two files,
checks container health, and restores them if installation or restart fails.
Installation restarts Open WebUI and may interrupt active chats. Rebuilding
with `scripts/prepare-preview.sh` includes the same change.

## Verification

Run the focused tests:

```sh
python3 -m unittest discover -s tests -p test_tool_retry_reasoning.py -v
```

For a live acceptance check, use an admin chat with a nonzero Thinking mode
and a harmless read-only tool. Observe the actual provider payloads for a
malformed call and then a corrected call. The failed round's continuation
must use none/false without a thinking budget; the next normal continuation
must have its original reasoning parameters. Successful calls without an
earlier failure must not change reasoning.
