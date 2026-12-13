# Desired community configuration

Use native v0.14.0 RBAC wherever possible; this repository should not fork unrelated auth features. Registration -> pending -> manual approval and explicit Community membership. Only Yuki for regular users, default public search, no private memory/Sentinel/shell/direct connections or private search. Personal native memory is a candidate, not confirmed; verify per-user separation, embeddings latency and admin opt-out. Four model controls Instant/Fast/Medium/XHigh, validate actual NInfer request parameters instead of assuming model support. Preserve existing analytics overlay and historical data. No live configuration changes or credentials belong here.

Rollout order: baseline inventory, security/permission and model control acceptance on isolated fixtures, native settings, private network verification and only then live update.

See [Community configuration](COMMUNITY-CONFIG.md) for the staged model/tool allowlist and native slider schema. Production IDs and real provider validation remain outstanding.
