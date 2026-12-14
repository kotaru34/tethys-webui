# Shared EmbeddingGemma API (experimental, no deployment)
 
This is a version-pinned wrapper around MemPalace 3.9.0's existing process and
cached EmbeddinggemmaONNX instance, not a second model server. The native
factory/model identity remains unchanged. No reindex, configuration changes,
database access or MCP forwarding is performed by the adapter. The HTTP
interface is deliberately loopback-only and separate from the MCP port.

* POST /v1/embeddings, model embeddinggemma-300m-384, float/base64,
  1–16 strings, 384 dimensions. Dedicated bearer token, bounded body,
  concurrency and GPU sub-batches. Native and API calls are serialized.
* GET /healthz is authenticated liveness, not GPU readiness.
* GET /v1/models is authenticated. All other paths denied.
* No request logging, no persistence, no raw errors returned.

The exact installed source and package version must match launcher --check;
the source pins are Git blob IDs from upstream tag v3.9.0, not assumptions
about the live VM. No changes to the existing Python environment required.
A systemd drop-in may replace only the launcher invocation, preserving
existing environment, user, arguments and all service protections. Do not
install until source matching and a rollback command are reviewed.

Remote transport is intentionally not implemented here. Use a dedicated
authenticated encrypted proxy/tunnel restricted to the WebUI backend,
never the existing public MCP gateway or a direct browser route. A separate
PostgreSQL database and login are required for OWUI; no privilege on the
existing MemPalace database. Do not change the native embedding model ID
to openai-compat: that would change MemPalace's embedder identity.

Live acceptance must demonstrate native retrieval before/after, one cached
ORT session, CUDA provider (and GPU utilization), vector equality within
floating point tolerance, bounded long input and mixed concurrency.
This first code slice is tested with a fake worker, not a live CUDA device.

The exact `host.docker.internal:<listener port>` HTTP Host is also accepted
for a restricted SSH local forward bound to the Docker bridge. The listener
remains loopback-only; authentication and Origin rejection are unchanged.
