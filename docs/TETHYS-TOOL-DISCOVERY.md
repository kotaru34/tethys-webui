# Tethys tool discovery

Tethys is an opt-in Tool Search Engine. Existing BM25, Embeddings, Decisions and Structured Outputs modes remain the defaults/alternatives. Tethys uses the existing permission-filtered tool registry and deferral policy, not a second registry of available tools.

- **List Deferred Tools** (existing switch): include the full deferred-name catalog in the system prompt. If off, get_tool_schemas(names=[]) fetches the catalog once as a tool result. Neither path ranks tools.
- **Include short tool descriptions** and **Tool description length**: include optional, deterministic truncated descriptions (default 100 characters; 0 means names only).
- **Tool schema instructions**: editable static system instruction, blank restores the default. Do not edit the prompt during an active tool loop.
- **Maximum schemas per request**: default 5, range 1–20. Exact names only; no keyword fallback.
- **Consecutive no-progress rounds**: default 3, range 1–10. Only consecutive schema-only rounds with no new definition or catalog are stopped. The existing final-answer continuation is used; ordinary productive tool iterations do not count toward this threshold.

The loader returns complete definitions, uses the existing global tool-output character limit, and reports unknown names explicitly. Deduplication uses the actual prepared Chat Completions messages, pairs results with their tool call IDs, and compares schema fingerprints. Earlier messages and tool results are never rewritten. Compaction, branching, changed definitions, and missing/truncated results naturally permit a reload. Old BM25 results and provider-held state without the actual schema in the payload are not assumed to be available.

Administrator schema calls are visible; Community transport projection remains unchanged. Deferred execution uses the existing call_tool dispatcher and its normal validation, approvals and authorization. Tethys advertises `params` as a normal object, not a JSON-encoded string. For example:

```json
{"calls":[{"tool_name":"terminal","params":{"command":"hostname"}}]}
```

Use `{}` for a tool with no arguments. Multiple independent calls can share the array. Only available tools may be dispatched; the target schema, approvals and ACL are unchanged. Legacy JSON-string arguments and complete Python-style literals are accepted. Tethys also recovers unambiguous representation mistakes: a single call instead of an array, encoded/fenced objects or arrays, trailing commas outside strings, common envelope aliases, schema-confirmed inline arguments, adjacent complementary name/params fragments, and a single explicit outer name paired with a params-only member. It does not infer a command, missing values, tool identity, or approval; ambiguous fragments, duplicate keys and broken string escapes are rejected. Only the original explicitly provided argument values are dispatched through the normal permission and approval path. Other search engines do not use these recovery rules. Unresolved dispatcher failures are visible to admins, while Community presentation is unchanged. Diagnostics distinguish a rejected whole batch (no calls executed), the exact malformed element and missing/unexpected fields, and a rejected individual call (other batch members may execute). Invalid JSON reports its line/column and a specific syntax hint without echoing argument values. Duplicate fields report their location. Schema-confirmed required fields and type/unknown-argument errors report the parameter path, with typo suggestions from the accessible schema and tool registry. Suggestions are never executed automatically. Key order is irrelevant. The fixed format instruction is appended to custom schema prompts to avoid stale format advice. Other search engines retain their original schema.

Switching engines or changing the catalog/prompt intentionally changes the system prefix on subsequent requests. The discovery loop itself does not mutate prior messages or the provider tools array. The existing upstream final-answer continuation changes tool_choice and appends a final instruction when the no-progress guard triggers; actual NInfer cache behavior must be measured.

Acceptance before production: composed UI and API persistence; exact schema loads and repeat deduplication; invalid names and bounded no-progress behavior; catalog on/off; actual Yuki prompts and NInfer cache metrics; Community ACL and ordinary-tool regressions. Do not deploy from a draft branch before the existing CI and live fixture acceptance are complete.
