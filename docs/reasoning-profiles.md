# Turn-local reasoning and experimental task modes

Opt-in NInfer Chat Completions only. Apply this overlay in the normal preview
build, then import `model_controls.example.json` into the saved Yuki model's
model parameters (merge the two model_controls entries; preserve unrelated
settings, system prompt, permissions and tools). Do not use the new config on
an unpatched image. Keep the existing option IDs instant/fast/medium/xhigh to
preserve previous picks. Default Medium; Standard task mode. No DB migration.

| UI | Thinking budget | Total max_tokens | Native effort |
|---|---:|---:|---|
| None | disabled | 40960 | none |
| Low | 800 | 41760 | medium |
| Medium | 2048 | 43008 | medium |
| High | 40960 | 81920 | medium |

Explicit enable_thinking overrides server defaults. The output cap includes
reasoning and the NInfer early-close control tokens, so the remaining answer
capacity is approximate. At 80–120 tok/s Low allows ~6.7–10 seconds, Medium
~17–26 seconds, High ~5.7–8.5 minutes per completion, excluding prefill and
tools. Model/context/server limits and natural EOS can shorten output.
Tool loops can invoke multiple completions; these are per-completion caps,
not a cumulative per-user-turn budget.

Each actual provider call receives the selected fixed enums, which are
consumed before transmission. Only a configured saved model can use them.
The backend inserts one combined developer message immediately after the
latest user message, keeping the tool call/result sequence and assistant
continuation intact. Qwen's template lowers developer to system. The
instructions do not become saved chat history. None+Standard injects
nothing. Task mode does not turn reasoning on or increase its budget.

No native OWUI Functions or changes to permissions. The Community browser
accepts only model-control option names, not raw profile fields. Do not use
these controls for non-NInfer providers. Responses and Azure are excluded.

The backend is stateless with respect to hints: sending a hint only once
does not guarantee that the next request contains it. Repeat per provider
call; do not assume cached KV implies persistent instructions. Keeping
native effort medium avoids changing that leading prompt when switching
among Low/Medium/High. The temporary hint is not retained in the next turn,
so exact prefix reuse can stop at the old hint location (not necessarily
at the start). Tool images may add a new user-like message and move the
insertion point. A future stable replay design could persist approved mode
IDs per turn, with explicit branching/compaction semantics; do not persist
arbitrary high-authority text.

Preview acceptance: run the existing verify and preview build workflows,
the model-control loopback fixture, and then real NInfer tests for all four
budgets, mode transitions, cached tokens, tool follow-ups, regeneration,
long-context and multilingual outputs. Quality is experimental: prompts
cannot restore information lost through quantization. No production
restart or cutover is implied.
