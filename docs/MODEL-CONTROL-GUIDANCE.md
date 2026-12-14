# Combined Model Controls and Tool Discovery

This is a development candidate composed on the exact pinned OWUI v0.14.0
and analytics/Community overlays plus the Tethys exact-name tool discovery
branch. It replaces the rejected ephemeral hint implementation, not a merge
of the old PR #1.

## Admin setup

Use the existing model editor -> Model Controls. Each option has its normal
Custom Params, optional Developer guidance, optional composer text and icon.
Each control can appear in the composer as Text, Icon, Text and icon, or Off.
The original menu/slider and user settings are shared, not duplicated. When
multiple models are selected, the original gear menu remains the unambiguous
place to edit per-model choices. Icons are bundled SVG components, not raw
HTML, URLs or uploads. The option label is the default visible text.

The existing Admin -> Interface -> Visibility registry has "Model selector
when at most one model is available". Turn it off to hide only the composer
selector when there are zero models or the only selectable model is already
selected. A stale/empty selection remains recoverable; multiple models are
not hidden. This is a presentation option, not an access-control change.

Merge the example model_controls entries into the saved Yuki model parameters
after upgrading; preserve other model controls, system prompt, permissions,
provider, tools and settings. The example is configuration, not hardcoded
behavior. Legacy option keys instant/fast/medium/xhigh are retained.

| Option | Thinking budget | Total output cap | Native effort |
|---|---:|---:|---|
| None | disabled | 40960 | none |
| Low | 800 | 41760 | medium |
| Medium | 2048 | 43008 | medium |
| High | 40960 | 81920 | medium |

The output cap includes reasoning and early-close control tokens, so the
remaining answer capacity is approximate. Both max_tokens and
max_completion_tokens are set to the same value in the sample to avoid
upstream non-OpenAI router alias conflicts. Do not separately override these
presets in chat/API parameters. Budgets are per provider generation, not
cumulative across tool rounds. The stock Qwen3.8 template in NInfer 0.25
has no leading reasoning-effort text for medium/none; both use fixed system
prefix semantics. Model settings and provider tool catalogs must otherwise
remain stable. The task controls can be renamed, removed, added or edited
without rebuilding OWUI.

## Immutable guidance events

The server resolves only approved model controls. The journal stores the exact
resolved guidance text and selection per canonical assistant reply, scoped
by the current chat/branch/model. It writes one event on initial activation,
effective option/prompt change, or context compaction; the new event explicitly
supersedes older guidance. Earlier events remain byte-for-byte unchanged.
A return to Standard/None or removal of guided controls explicitly resets
their earlier instructions. The instructions are not an authorization
mechanism and Qwen's compliance is still probabilistic.

Optional refresh_after_tokens (0 = off) is configured per guided control;
the lowest positive interval wins. It compares latest reported context
token counts from completed replies, not the cumulative count of all
inference calls. It is an approximate growth trigger evaluated at the next
user turn. Missing provider usage means the optional trigger cannot fire.
No timer or mid-tool-round periodic injection. A compaction epoch is detected
by the actual context summary; if the current event is still present it is
already reasserted in the new context. Otherwise a new event is anchored at
the canonical user turn.

The actual provider boundary reconstructs the events immediately after their
original user anchors. Internal anchors are never sent to the provider.
Synthetic user messages (tool images, etc.) do not move guidance. The journal
is not part of user-visible chat content. Each request still contains the
reconstructed historical messages because Chat Completions is stateless;
the unchanged prefix is eligible for checkpoint reuse. There is no new event
on ordinary same-mode continuation, and no removal of a historical event
except a real context compaction. Auxiliary summary tasks replay existing
events when their same-model history is supplied, without advancing the journal.

This adds a server-owned SQL table at startup, with FK/SQLite deletion cleanup.
No existing rows are rewritten, no existing DB columns are changed. Old
images ignore the additive table. In-place reply variants and regeneration
use canonical ancestry; an explicit guided regeneration may independently
change history by design. Resumed saved replies retain their original
resolved controls. Temporary/unsaved, automation and agent chats retain
normal inference parameters but do not use this durable hint journal.
Cross-chat clone/import/export does not currently transfer the journal;
the destination establishes its own guidance on the next turn. Do not
configure guidance on Ollama/router/pipe or incompatible provider models.
Only compatible direct Chat Completions are supported; NInfer is the target.

## Acceptance and release gates

Unit tests cover fixed event replay, mode/config transitions, tool images,
compaction, token interval, reset and branch isolation. The disposable
provider tests verify the actual outgoing JSON, full unchanged prefixes,
all profile caps, multiple turns and schema discovery rounds. Chromium
tests exercise the composer controls. Existing Community security checks
remain mandatory.

Do not deploy merely because syntax/unit tests pass. Required before
production: full container acceptance; real NInfer 0.25 request logs and
rendered-token prefix checks across unchanged turns, mode changes, tool
loops, model/config updates, compaction, restart, regeneration, branch
switch and actual 512k context pressure. Check cached/computed-prefill
counters, not only reported token totals. Measure multilingual behavior
and latency; no quality improvement is claimed without evidence.
