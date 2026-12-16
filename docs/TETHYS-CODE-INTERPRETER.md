# Tethys Code Interpreter

Development candidate composed on the exact production baseline:
- Tethys Community: 70ef953511a465f9cb2f13cd5c7caa8bc1c5c98e
- Analytics: 196a62b207e61c56aee3f14bfac379e1aa1446b1
- Open WebUI: f8e9e6cef585b4bb83029d717ac4bef47ddb2a28

## Deployment boundary

Do not start this broker on the OWUI/production Docker daemon. Use a dedicated Linux VM with Docker and cgroup v2, no application data or infrastructure credentials, and a trusted TLS endpoint. The broker controls its own daemon; Docker containers are defense in depth, not a VM-grade boundary against kernel exploits. Rootless Docker is preferable when cgroup delegation and pause are supported. Run one broker per dedicated daemon; it removes abandoned containers bearing its reserved label at startup.

The sandbox image is built from code_interpreter/Dockerfile. Set TETHYS_SANDBOX_IMAGE to the local immutable sha256 image ID, not a mutable tag. Broker requires Python 3.11+ and aiohttp 3.14.5.

Broker environment:
- TETHYS_CODE_INTERPRETER_TOKEN: random 32-byte-or-longer secret (e.g. 64 hex characters)
- TETHYS_SANDBOX_IMAGE: sha256:...
- TETHYS_SANDBOX_BIND: dedicated VM private address (default 127.0.0.1)
- TETHYS_SANDBOX_PORT: 8765
- TETHYS_SANDBOX_TLS_CERT / TETHYS_SANDBOX_TLS_KEY: certificate and private key, readable by broker service only
- TETHYS_SANDBOX_MAX_SESSIONS: 8
- TETHYS_SANDBOX_MAX_ACTIVE: 2
- TETHYS_SANDBOX_MAX_PER_OWNER: 3
- TETHYS_SANDBOX_MAX_ACTIVE_PER_OWNER: 1
- TETHYS_SANDBOX_IDLE_SECONDS: 1800

OWUI environment (do not overwrite existing unrelated settings):
- TETHYS_CODE_INTERPRETER_ENABLED=1
- TETHYS_CODE_INTERPRETER_URL=https://sandbox.private.example:8765
- TETHYS_CODE_INTERPRETER_TOKEN: same secret, never put in model configuration or prompt
- TETHYS_CODE_INTERPRETER_TIMEOUT=120
- TETHYS_COMMUNITY_CODE_INTERPRETER_ENABLED=1 only if community access is wanted

The server override deliberately takes precedence over the stored upstream engine selection.
Keep native Code Interpreter enabled globally and for the selected model/account; the feature
must be selected in the chat. The community flag also requires OWUI's existing native
permissions and allowlisted model. If the broker is unreachable it fails closed; no browser
fallback. Disabling the server flag restores upstream behavior. No new database migration.

## Runtime contract

One Python process per approved user's saved chat. State and /workspace survive calls until
idle expiry, timeout, failure requiring reset, broker restart or container removal. Idle
containers are paused. No network, no host mounts, no Docker socket, no GPU; read-only root,
non-root UID, default Docker seccomp, dropped capabilities, no-new-privileges. Per-session
limits: 1 CPU, 768 MiB RAM/no extra swap, 64 processes, 256 MiB workspace, 128 MiB /tmp,
32 MiB /dev/shm. Global and per-user capacity gates prevent unlimited container creation.
Output is capped, and Docker logging is disabled. User code is not trusted even within its
own session. A timeout destroys the session; ambiguous transport failures are not retried.

Native execute_code accepts optional file_ids and export_files. Only authorized current
chat attachments are imported. Input files are named input-<id>-<sanitized-filename>.
Exports are simple filenames in /workspace, not arbitrary paths; no symlinks or special
files. Each direction is limited to 2 MiB total and 8 files per call. Exported files are
stored through OWUI's existing file upload/storage and owner ACL, with download links.
PNG/JPG, CSV, text, JSON, PDF and common Office formats are supported as downloads.
Legacy XML mode supports code only. Temporary/unsaved chats are denied.

Scientific packages are preinstalled; runtime package installation from the Internet is
not enabled. Extend and rebuild the sandbox image for more packages. Python stdout/stderr
and last expression are captured; native subprocess output sent directly to file
descriptors is not captured unless explicitly collected by the Python code.
The default upstream Python import blocklist is not a security boundary and is not
silently ignored: a configured nonempty blocklist causes server execution to fail closed.

## Acceptance

The dedicated workflow tests the real Docker sandbox, transport and exact overlay
composition. The combined build workflow also executes the existing Community/Analytics/
memory/search/model-control/browser regression suite and a native interpreter smoke test.
Production rollout requires green checks at the exact candidate revision plus staging
with real NInfer. Broker TLS, application ACL and disconnect/reconnect behavior must be
validated in staging. No production service, volumes or database are changed by CI.
