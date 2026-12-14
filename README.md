# Tethys WebUI

Community presentation and access-hardening overlays for Open WebUI v0.14.0, exact upstream commit `f8e9e6cef585b4bb83029d717ac4bef47ddb2a28`.

**Development preview only.** Initial role-aware frontend patch, plus a verified composition path with Tethys Persistent Analytics. Not a server-side confidentiality boundary; do not deploy for community access until the [security gate](docs/SECURITY.md) passes. See [community requirements](docs/COMMUNITY.md).

```sh
node --test tests/presentation.test.mjs
python patch_community.py /path/to/clean/owui /path/to/new-overlay
```

Overlay never changes the source tree. No production secrets, database, network addresses or account data belong here. Preserve upstream license, branding and notices.

Server projection primitives and transaction-local write-guard tests are developed separately; not connected to the transport yet. See [transport integration notes](docs/TRANSPORT.md).

## Combined development image

`analytics.lock` pins the analytics source revision, including tariff/billing and About metadata. `bash scripts/build-preview.sh /path/to/new-work-dir tethys-webui:preview` builds both overlays, refuses overlapping files rather than silently replacing patches, and labels the actual WebUI and analytics revisions. This remains a development candidate, not an accepted community release. CI builds only disposable fixtures and never deploys.

Optional NInfer turn-local reasoning/task modes: [configuration and validation](docs/reasoning-profiles.md).
