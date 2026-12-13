# Server projection development slice

The Python primitives in community/server_projection.py are covered by marker-based tests, but are **not wired into OWUI**. Do not deploy them as a completed security boundary. They project known saved chat response shapes and full completion snapshots, preserving structured output slots, with link-only citations and generic errors. Unknown/delta events are rejected by the snapshot helper. Attachments, direct streaming, recovery, status, other routes and cross-user access are outstanding.

Observed v0.14.0 integration points:
- backend/open_webui/socket/main.py get_event_emitter: user and shared chat room emits precede persistence. Redact outbound copies per trusted recipient; persistence retains original.
- backend/open_webui/routers/chats.py get_chat_by_id: shared_chat_response plus apply_response_streams. Project after stream recovery. All other return paths including NDJSON export must be covered.
- backend/open_webui/models/chats.py update_chat_by_id: merges client history; completed assistant output can be overwritten by a projected browser copy. Apply canonical write guard inside the same database transaction and cover other mutation endpoints. This file is also patched by Persistent Analytics: do not overwrite that overlay.
- backend/open_webui/utils/middleware.py response:completion emits structured deltas. A stateful reducer or full sanitized snapshots are required; stateless substitution on partial tags can leak.
- backend/open_webui/utils/auth.py get_current_user places the authenticated user into request.state.user. Never take role from client JSON.
- backend/open_webui/main.py direct chat completion endpoints also require an explicit policy.

Next integration tests must exercise the actual HTTP and Socket.IO transports with synthetic markers, including reload, abort, continuation, direct API, shared chats, exports, and role changes. Confirm full canonical context survives client history updates. The current projection intentionally does not promise arbitrary payload sanitization or SSRF protection.

## Saved-chat HTTP slice
The combined preview now projects ChatResponse and ChatAccessResponse JSON after FastAPI authorization/serialization, plus own NDJSON export. A second-stage patch composes with the pinned analytics models/chats.py and protects existing assistant rows inside its transaction; direct assistant text edits are rejected for regular users. The isolated fixture tests the real HTTP responses and verifies canonical markers from inside the disposable container. This does not yet cover WebSocket, direct completions, search snippets, chat stats exports, or other routes; production remains blocked.
