# Community rollout security gate

This preview is deliberately **not production-ready**. Presentation does not provide authorization or confidentiality. Do not expose the instance based on these patches alone.

The frontend uses the authenticated role and renders only final assistant text, selected generated image content and human-readable progress. Admin rendering is unchanged. Normal citation and file UI remains. The editor, tool approval UI, embeds, raw errors, context summaries and usage hover are suppressed for regular users. This is a local rendering projection; network responses and developer tools can still contain raw data.

## Server acceptance backlog (release blockers)

- Enforce actual user role and model ACL at the server, including direct OpenAI-compatible endpoints and custom model/base aliases. No signup autoapproval; pending denied. Only an explicitly authorized regular user may access the public search tools.
- Keep canonical structured output and interleaved thinking in the server's own storage and inference loop. Never overwrite canonical output with a projected client copy when the frontend writes chat metadata, history, feedback or edits.
- Inspect and project authenticated saved-chat GET/POST responses, all archive/folder/list/clone/fork/share routes and NDJSON exports. Server-owned read/write boundary, not a string substitution over HTTP.
- Inspect Socket.IO user rooms, shared chat rooms, temporary chats, response:completion deltas, recovery streams, events and notification payloads. Redact per recipient, not according to client-supplied role. Preserve event IDs/indices and sanitized progress, not raw tool arguments or reasoning.
- Inspect direct SSE / nonstreaming completions, OpenAI Responses, errors, source events, browser calls, tool approvals, and feedback APIs. Block unimplemented paths for ordinary accounts rather than claim privacy.
- Retain public citation URLs and useful final answers. Do not let raw private citations or provider errors become a leakage path.
- Explicitly disable community sharing/import/direct connections/privileged tools until tested. Prevent SSRF and network bypass of NInfer, memory gateway, Sentinel and SSH.
- Test separate admin, approved and pending accounts; inject unique marker strings in every hidden field; assert markers absent from raw browser HTTP, WebSocket, exports and recovery; verify normal multi-turn tool calls still work. Test with the real provider and model controls.

Do not deploy the combined image on the live server until the security gate and native permission tests pass. No secrets or production data in fixtures.
