# NInfer cache lifecycle integration

The last overlay hooks the actual native Chat Completions provider call (including
tool follow-ups) and the committed chat/message mutations, retaining all other
Tethys overlays. Use a NInfer server with the session invalidation API.

- Local IP-literal, localhost and Docker host-gateway (host.docker.internal) OpenAI-compatible provider URLs are automatically detected
  through the authenticated `GET /v1/context-cache/capabilities` API. For a
  DNS/service-name provider explicitly set
  `TETHYS_NINFER_CACHE_URLS=http://ninfer:8080/v1` (comma-separated exact configured
  base URLs). No capability probes go to arbitrary public providers by default.
- All main calls of an authorized saved chat use one opaque private key, generated
  server-side. Temporary, background/title/tag and third-party requests do not
  receive a managed key; an existing browser-supplied managed key is stripped.
- Single, bulk (including user deletion), internal-child and folder chat deletion
  retire the affected keys after database commit. Explicit message deletion or
  content edit rotates the key. A regenerated or rewritten prompt without an
  explicit destructive event continues to use the stable key: NInfer checks the
  actual token prefix and supersedes its older continuation.
- The durable outbox `DATA_DIR/tethys-ninfer-cache.sqlite3` stores only opaque
  identifiers, configured endpoint URLs, and retry state, not prompts or API
  credentials. The lifecycle worker retries unacknowledged invalidation after a
  backend outage or OWUI restart, using current configured provider credentials.
  A periodic DB reconciliation also retires chats deleted outside normal hooks
  and closes the crash window between the DB commit and the outbox write.
  Keep this database in the existing persistent WebUI data volume. Do not copy
  it into an image. If a provider URL is removed from configuration before an
  invalidation is delivered, it stays queued until that provider returns.

The local NInfer store advertises support; remote or peer stores do not.
Old unlabelled checkpoints from before this integration expire normally. The
first request after explicit edit/delete-of-message may need to prefill the
changed history once; subsequent agent calls reuse the new scope. The overlay
does not bypass upstream access checks or alter normal message storage.
