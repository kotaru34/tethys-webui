# Community rollout — live staging checkpoint, 2026-12-14

Production checkpoint remains CP07. No cutover authorized by this record.

- Accepted candidate source: 9304f20f014b02bcf65931a44368effe68104811.
- Stage archive SHA256, exact config, platform, rootfs diff IDs and source revision verified. Docker's local ID differs from package ID; archive config digest reported separately.
- Operator confirmed healthy v0.14.0 staging on loopback, independent SQLite application and energy snapshots, exact cloned model and configured native tool hash, isolated PostgreSQL schema and verified TLS. Initial installer post-health vector-table check failed because upstream Slim initializes its vector client lazily; fixed in 90ea39d.
- Operator confirmed native pgvector initialization, actual remote 384d embeddings, native insert/search/delete, no public document_chunk. ALL STAGE VECTOR TESTS PASSED.
- HTTP acceptance script b717c19534e6f081cd99377c60dc56b6a22e88e5: operator confirmed Pending, self-promotion denial, admin approval, native model ACL before grant, actual HTTP memory add and vector query for two separate accounts. Add latency 0.219s/0.064s; query 0.079s/0.090s. Distinct 384d collections, SQL and vector isolation, cross-user update/delete denied. Fixture accounts and vectors removed; permissions restored. ALL STAGE HTTP MEMORY TESTS PASSED.
- Search transport acceptance script bbfb0a3bb0c75798f87c3fa115d8f661e5e12b1d: committed, not executed yet. Rebuild reviewed C011 candidate from exact Search repository revision, compare installed source and configured pin before executing three public fetch probes. No raw results or credentials printed.
- Remaining: real Search source/transport, real native community invocation and attachment ACL, backend SSRF/egress, browser and cancellation/recovery acceptance, fresh cutover backup and rollback, production migration. Direct adapter probe is not a role/egress test. Live production image and main unchanged by this staging work.
- Online independent copies are staging snapshots, not a coordinated point-in-time cutover backup. Do not promote the staging clone or staging vector schema as production data.
