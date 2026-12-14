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

## Live Search acceptance — operator confirmed

- Installed SHA256 9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b; reviewed C011 generated SHA256 642d4e65ef8174bab889d74e848e716de460717de37e03391a49f0778806be83. Read-only identifier confirmed full AST equivalence (zero changed/missing/extra nodes) for 3164756 and 99d8211. Retain installed exact-source pin. No source replacement.
- Transport probe 89f95f2: Standard, Private, Tor returned actual page content with matching profiles, 8.066s/12.668s/14.294s. PASS.
- Native real-provider authenticated ordinary-user chat probe 4e6d552: seven stored specs, read_webpage present; initial fixture Search visibility false; temporary fixture-only native read grant required. Positive/negative discovery passed, actual private tool selection rejected. Standard/Private/Tor canonical correlated native fetch, projected saved answer and run completion all passed (18.4s/19.1s/19.4s). Fixture removed and original grants restored. The production group must receive or already hold the intended native tool read grant; current group membership/grants not yet verified by this fixture.
- URL-policy and two-account native attachment resolver probe 47be70f16aa6e5e675166f7abed6081b1234df3a committed, not run. Fixed loopback/documentation address tests require explicit policy rejection; no real private service probes. Synthetic PNG upload through HTTP, actual native ownership resolver, no external image provider upload. Network-level egress/redirect/DNS proof on Search VM remains outstanding; browser/recovery and cutover pending. CP07 remains production.

## Live attachment and URL rejection acceptance

- Six forbidden loopback/documentation address requests across all three profiles returned invalid_request/invalid_url with no content. API rejection observed, exact destination-policy layer and packet-level egress not established.
- Operator confirmed 4557b53: exact reviewed native pin, actual owned PNG resolver and cross-account rejection for two accounts, fixture files and accounts removed. No provider upload performed. Attachment resolver PASS.
- CORS_ALLOW_ORIGIN=* warning observed; review and restrict to the actual approved UI origin before community exposure.
- Existing Search C004 profile review documents operator exclusion of real router tunnel outage; preserve this constraint. Prior structural/exit baseline and synthetic XFRM/nftables fault tests are historical evidence, not fresh packet proof. Actual router outage explicitly deferred; no change to router or Search VM.
- Recovery/cancel script 94203845307aa0b9ce430a77d6d10210d13eb3ce committed, not run; tests saved chat disconnect/reconnect and own active cancellation using real provider. Does not replace actual browser UI acceptance or independent backup restore.

## Live recovery/cancellation — operator confirmed

- Recovery/cancel script 94203845307aa0b9ce430a77d6d10210d13eb3ce: generation active before simulated client disconnect; saved chat recovered after WebSocket disconnect/reconnect; ordinary user cancels own active generation; no active runs remain; fixture removed and original grants restored. ALL LIVE SAVED-CHAT RECOVERY AND CANCELLATION TESTS PASSED. No production writes.
- Browser script 9ce62afa24589e45b2853ded4f6e2915bbd250a9 committed, not run: actual disposable Chromium against staging, UI login, four-position Thinking slider, real provider reply, projected stream and reload. Downloads separate browser image/client if needed; no host packages or OWUI image changes.
- Remaining: real browser acceptance, final config including exact CORS origins, actual intended group native Search grant, review network-level egress evidence and explicitly deferred physical router fault window, fresh coordinated backup/rollback and production cutover. No public admission before final security review.

## Manual mobile browser acceptance — PASS (2026-12-14)

- Operator confirmed all six manual checks on the actual 9304f20 staging instance using mobile Vivaldi: only Yuki available; configured effort slider usable; advanced Chat Controls unavailable; ordinary generation succeeds; live search and projected response without raw tool calls/reasoning; reload retains the answer.
- Screenshot confirms staging port 3300, rendered Yuki response with three source references, compact context status and no visible internal tool output. Screenshot not committed (contains chat identifiers).
- Automated Chromium runtime and fixture signin succeeded, but fixture-specific hardcoded control names and later strict schema comparison produced false-negative/inconclusive assertions. Manual UI acceptance supersedes those assertions; no change to operator-configured model controls. Do not rerun browser scripts solely to force a green result.
- Temporary LAN proxy and scoped UFW rule used for manual test; operator instructed to stop proxy and remove rule. Cleanup not independently confirmed.
- Functional staging acceptance complete. Production CP07 unchanged. CP08 cutover remains pending final security configuration, intended group Search ACL, network egress review (actual router fault injection deferred by operator), fresh coordinated backup and rollback preparation. Never promote staging clone or staging vector schema as live data.

## Production preflight — operator confirmed

- Live counts: 3 users, 19 chats, 586 messages, 177 files, 2 models, 1 tool; 0 memory and knowledge rows, no Chroma DB. Data 489357473 bytes; energy 438272 bytes; 126174101504 bytes free.
- Exact native pin and intended LainLounge model/Search read ACL confirmed; two ordinary group members, no public Search grants. No ACL reassignment needed.
- Production uses bridge, original 3000 port binding and unless-stopped restart; explicit signing key present. Existing CORS wildcard and advanced parameter permissions require tightening. Actual browser origin was not established by preflight.
- Stage PostgreSQL TLS, empty 384-dimensional table, no public vector table. Stage LAN proxy inactive; temporary UFW rule remains.
- Cutover candidate script 0c1e79c8ae5f757edcbccd7e1438f43ff1818556 prepared; not executed. Operator must provide actual approved origin(s), stop concurrent activity, explicitly authorize maintenance, and authenticate locally. Fresh cold data archive, separate restored volume, isolated boot, independent PG schema, original energy mount and signing key, original stopped container retained. Automatic rollback only before production publication attempt; after publication operator must preserve new writes separately. Local backup is not off-host disaster recovery.
- No new public admission. Historical Search router structural and synthetic mechanism evidence does not establish current packet-level egress/redirect/DNS proof. Real router fault injection remains explicitly deferred. Production cutover and acceptance outstanding.

## Production cutover — operator confirmed, 2026-12-14

- Exact cutover script 0c1e79c8ae5f757edcbccd7e1438f43ff1818556 completed PRODUCTION CUTOVER HEALTH PASS. Community image 9304f20 now serves port 3000. No longer describe CP07 image as active.
- Fresh stopped-production archive checksummed, independently restored; counts preserved: 3 users, 19 chats, 586 messages, 177 files, 2 models, 1 tool, 2 access grants, 1 group, 2 memberships, 0 memories/knowledge.
- Independent production PostgreSQL schema initialized, verified TLS and empty vector(384) table; actual remote embedding probe returned 384 dimensions. Stage schema not promoted. Original energy ledger remains mounted; independent energy SQLite backup passed.
- Original container and named data volume retained, new independent named volume active. Backup and runtime manifest kept on host in /var/lib/tethys-community-cutover/20261214113205; rollback container open-webui-precommunity-20261214113205; old volume open-webui; new volume tethys-community-data-20261214113205. Preserve both data sets. No automatic rollback after publication.
- CP08 production cutover health accepted, final production user smoke and security configuration observation pending. Do not rerun full staging acceptance. Verify actual login, prior chats, ordinary generation, effort control and native search; check administrator energy UI and ordinary-user Chat Controls denial. Do not claim CORS positive/negative runtime verification or UFW cleanup until observed.
- No new public admission; packet-level Search egress evidence incomplete and physical router fault injection deferred. Local archive is not off-host disaster recovery. No deletion of old container, old data volume, staging or rollback materials at this point.
