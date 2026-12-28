# Native tool retry reasoning

For authorized users on a verified local NInfer Chat Completions provider,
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
original configured mode. Once the configured consecutive failure threshold
is reached, the recovery request uses the configured forced thinking preset
(or restores the original profile). The threshold counts failed *rounds*, not
individual entries in a parallel batch. A round with at least one failure counts
once. A successful round resets the counter.

Final-answer/iteration-stop conditions, permission and approval denials are
not overridden. Provider capability detection uses the existing NInfer cache
capability endpoint and fails closed on unsupported providers; no auxiliary
task request is modified.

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

The installer supports upgrading the exact original fixed-policy patch, validates
source anchors, saves the original two files, checks container health, and restores
them if installation or restart fails. Installation restarts Open WebUI and may
interrupt active chats. Rebuilding with `scripts/prepare-preview.sh` includes the
same change.

## Configuration (no restart after upgrade)

All commands use the same installer script. Settings are persisted in
`DATA_DIR/tethys-tool-retry.json` inside the container (normally the mounted
`/app/backend/data` directory). They take effect for subsequent tool rounds.
Invalid configuration disables recovery rather than silently granting access.

```sh
# Show current settings.
python3 -B ops/hotfix-tool-retry-reasoning.py --show-config

# Enable for admins and normal users, fast retries after failures 1 and 2,
# force Medium thinking after failure 3 and subsequent failures.
python3 -B ops/hotfix-tool-retry-reasoning.py --configure \
  --scope all --force-after 3 --force-mode medium

# Administrators plus specified normal users. Repeated --user-id replaces the list.
python3 -B ops/hotfix-tool-retry-reasoning.py --configure \
  --scope selected --user-id USER_ID_1 --user-id USER_ID_2

# Custom forced thinking budget (in tokens).
python3 -B ops/hotfix-tool-retry-reasoning.py --configure \
  --force-mode custom --force-budget 12000

# Turn off recovery completely or restore backward-compatible defaults.
python3 -B ops/hotfix-tool-retry-reasoning.py --configure --scope off
python3 -B ops/hotfix-tool-retry-reasoning.py --reset-config
```

`--scope admins` (default), `all`, `selected` (admins plus allowlist),
`off`. Pending accounts are never included. `--force-after` accepts 1–100
(default 3). `--force-mode original` (default) restores the original selected
mode, even if it is None; `low` (800), `medium` (2048), `high` (40960),
`custom` (`--force-budget`, default 2048) actually enable thinking. Forced
presets follow the Tethys model-control budget mapping; the wire request uses
`reasoning_effort=medium`, enabled thinking, and the chosen budget. The budget
is capped by the existing completion limit when specified, to leave room for
tool arguments. No output limit is increased. Each forced mode is active only
for that continuation and is reapplied on consecutive failed rounds until a
successful round resets recovery. Config updates are serialized and atomic.

## Verification

Run the focused tests:

```sh
python3 -m unittest discover -s tests -p test_tool_retry_reasoning.py -v
```

For a live acceptance check, use a harmless read-only tool. Observe the actual
provider payloads for a malformed call and then a corrected call. The failed
round's continuation must use none/false without a thinking budget until the
threshold; the next normal continuation must restore the original parameters.
Successful calls without an earlier failure must not change reasoning.

## Web administration

Open **Settings → Admin → Features → Tool retry reasoning**
(`/?settings=admin:features`). The section has its own Save retry settings,
Reload and Defaults buttons. Select account names rather than typing IDs,
set the consecutive failed-round threshold, choose the forced mode and
optionally set a custom budget. Settings are written to the same file and
apply on the next tool round; no restart is needed for subsequent changes.
Only administrators can read or write this configuration. Concurrent edits
from the CLI or another administrator are detected instead of silently overwritten.

The frontend must be compiled; the old backend-only hotfix cannot add a UI.
The combined CI build exports a frontend-only artifact
`tethys-tool-retry-ui` **after** the full disposable acceptance suite succeeds.
Download the artifact from the exact successful workflow run corresponding
to your checkout, then on the OWUI host:

```sh
python3 -B ops/hotfix-tool-retry-ui.py --artifact-dir /path/to/artifact --check
python3 -B ops/hotfix-tool-retry-ui.py --artifact-dir /path/to/artifact
```

This updates the existing container in place (only the reviewed backend hooks
and static frontend bundle), leaves the database, tools, grants, mounts and
environment unchanged, and restarts the container once. The installer checks
the upstream container label and exact artifact revision/hash, and keeps the
old frontend directory and original Python files for rollback. The current
frontend is a complete bundle from the branch, not a byte patch of arbitrary
custom assets: review any unrelated live frontend-only modifications before
installation. Hard-refresh the browser after the restart. Subsequent
configuration is entirely in the UI. A new production image built from this
branch already contains the UI and backend; live-only changes otherwise
disappear when an old image is recreated.

The live frontend installer supports OverlayFS/lower-layer directories and
mounted asset directories without renaming `/app/build`. It snapshots the
previous bundle, atomically replaces individual files (entry documents last),
verifies new assets, preserves old hashed assets for active browser tabs,
and restores overwritten files/removes added files on rollback. The original
UI artifact from commit `b374c42ccae244a81c752630b674f51e183d6167` is also
accepted by this installer-only fix; no rebuild or redownload is needed.
