# Community configuration — staged, not deployed

Set `TETHYS_COMMUNITY_MODEL_ID` to the actual existing Yuki model ID (not the display name). Without it, regular chat is denied and the model menu is empty. Set `TETHYS_COMMUNITY_SEARCH_TOOL_IDS` to a JSON list of actual public MCP connector IDs, e.g. `["server:mcp:public-search"]`; the example is not a production ID. Empty list disables external tools. Never include personal memory, Sentinel or infrastructure connectors. Standard, Private and Tor are search modes, not user-data access privileges. Native model and connector ACLs must also permit Community and exclude private resources. Do not enable native model ACL bypass in production.

Native built-in memory still requires global memory, model memory capability, permission, and the per-user memory setting. Admin keeps their own memory setting. The actual embedding backend and isolation acceptance are outstanding.

Native Model Controls schema (v0.14.0) is in `model_controls.example.json`. Merge into existing model params, not replace them. The four reasoning values are candidates until verified against actual NInfer; do not activate unverified options. Regular browser chat retains approved model controls but discards arbitrary sampling overrides and background task requests. Temporary/shared chat, machines, direct APIs and tool approvals remain outside the community feature set.

The model listing projection removes private connector IDs, attached knowledge IDs and system params from the ordinary model list. Other model discovery endpoints, existing knowledge/files/skills, direct tool execution, pending registration, and real MCP access still need explicit acceptance. Keep production closed.

Workspace curation and raw tool specifications are admin-only. Ordinary chat history remains available, but raw stats exports, search snippets, public/shared chat links and import/fork are intentionally unavailable for ordinary accounts at this stage. Verify the browser does not depend on these routes for its normal startup and search navigation before rollout.

Memory normalization respects the native UI memory flag; absent means disabled for that request, rather than overriding personal opt-out. The fixture enables signup with Pending, verifies denial and manual promotion, seeds disposable per-user SQL memory rows, checks list/search/cross-user mutation and separate personal memory settings. This intentionally does not claim vector or embedding performance acceptance.

Extended acceptance uses a loopback MCP server with public and private connectors, deterministic external embeddings with identical vectors across users, and provider-observed reasoning_effort values for each native control option. Fixture timing is not real embedding performance. The production Tethys Search connector and NInfer behavior remain unverified.

See [deployment preflight](DEPLOYMENT-PREFLIGHT.md) for redacted read-only inventory, exact NInfer source mapping, and an opt-in synthetic inference probe. Chromium fixture tests cover login, model slider and real response rendering when the complete CI passes.

Native Tethys Search option: set `TETHYS_COMMUNITY_SEARCH_NATIVE_ID` and `TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256` only after reviewing the actual installed tool source. Exact source hash and native read ACL are required. The server filters tool functions to the seven search operations, allows Standard, Private and Tor, and permits Onion only with Tor. Invalid profiles, unsupported operations and reserved argument injection are denied at invocation (including rebuilt tool callables). Admin remains unchanged. Never assume a hash from an old revision is the current installed tool. The native integration is staged; live fixture and real adapter acceptance are required.

The fixture also imports an exact hash-pinned synthetic Python Tool and requests Standard, Private and Tor through the real native agent loop. Ordinary users can use all three profiles, including Onion with Tor. Invalid profiles and non-Tor Onion calls must fail before execution. Admin behavior remains unchanged. This is not a real search backend test.
