"""Opt-in, server-owned turn guidance for NInfer Chat Completions.

The model's approved controls select fixed enums; never accept arbitrary
developer text from an ordinary browser request. No chat/DB mutation.
"""
REASONING_KEY = "tethys_reasoning_profile"
TASK_KEY = "tethys_task_profile"
PREFIX = "[Tethys turn guidance v1]"
# max_tokens includes thinking, early-close overhead, and final content.
PROFILES = {
    "none": (False, None, 40960),
    "low": (True, 800, 41760),
    "medium": (True, 2048, 43008),
    "high": (True, 40960, 81920),
}
REASONING_HINTS = {
    "low": "Use fast, focused reasoning. Identify the user's intent and take the shortest reliable path. Analyze only what materially affects correctness. Avoid repeated verification, speculative alternatives, unnecessary plans, and restating conclusions. When the answer is sufficiently reliable, conclude immediately. Do not spend the budget merely because it is available.",
    "medium": "Use adaptive, balanced reasoning. Match analysis to the task's complexity and consequences. Resolve material uncertainty, check critical assumptions and compare meaningful alternatives when useful. Answer straightforward questions quickly. Avoid redundant narration, circular reasoning and repeated checks. Stop when further analysis is unlikely to improve the result.",
    "high": "Use rigorous, deep reasoning. Prioritize correctness, completeness and evidence over speed. Decompose difficult tasks; examine assumptions, dependencies, alternatives, edge cases, failure modes and consequences. Seek counterexamples and verify consequential claims against available evidence. Use available tools where they materially improve accuracy. Distinguish facts, assumptions and uncertainty. Every additional step should add insight or verification. Do not repeat settled conclusions or exhaust the budget unnecessarily; stop when further analysis has little value.",
}
TASK_HINTS = {
    "standard": "",
    "code": "For programming and infrastructure tasks, preserve the user's environment and constraints. Prefer correct, maintainable and runnable solutions. Check APIs, versions, dependencies, input validation, error paths, security and compatibility as relevant. Use minimal targeted changes when editing existing code; do not invent commands or test results. Include a practical verification method when useful.",
    "text": "Prioritize linguistic precision and idiomatic expression in the requested language. Preserve meaning, register, names, terminology and formatting; do not translate unless requested. Avoid literal calques, accidental language mixing and unnatural phrasing. Before finalizing, check relevant spelling, grammar, inflection, agreement, punctuation and word order. Correct detectable errors in the output itself, not just in commentary. Follow the user's requested tone and length.",
    "research": "Investigate the actual question using available reliable evidence. Prefer primary sources, official documentation and direct observations; check dates, versions and context. Cross-check consequential claims when useful. Separate verified facts, inference and uncertainty. Cite real sources actually consulted, and never fabricate sources, results or tool access. Do not search when it adds no material value.",
    "critical": "Evaluate claims and proposed solutions impartially. Identify assumptions, logical gaps, counterexamples, trade-offs and relevant alternative explanations. Distinguish evidence from opinion and confidence from certainty. Challenge weak claims with reasons, including your own; accept well-supported conclusions. Do not be contrarian merely for its own sake or manufacture false balance.",
    "diagnostics": "Diagnose systematically. Identify symptoms, scope, recent changes and likely failure layers. Prioritize high-information, low-risk, read-only checks and use observed results to narrow hypotheses. Distinguish confirmed causes from possibilities. Avoid destructive or disruptive actions without appropriate authorization; give rollback and verification steps for consequential changes. Do not claim a fix was tested unless it was.",
}


def _approved(controls, key, value):
    """Only configured model controls may opt into the fixed profiles."""
    return isinstance(value, str) and any(
        option.get("params", {}).get(key) == value
        for control in (controls or {}).values()
        for option in control.get("options", {}).values()
    )


def apply_profiles(payload, controls, *, supported=True):
    """Return a provider payload with at most one new developer message.

    Insert after the newest user message, not between assistant tool calls
    and tool results. Continuation and tool follow-ups retain their tail.
    No in-place changes to the caller's messages or template kwargs.
    """
    if REASONING_KEY not in payload and TASK_KEY not in payload:
        return payload
    if not supported:
        raise ValueError("Tethys profiles require an opted-in NInfer Chat Completions model.")
    result = dict(payload)
    reasoning = result.pop(REASONING_KEY, None)
    task = result.pop(TASK_KEY, None)
    for key, mode, allowed in ((REASONING_KEY, reasoning, PROFILES), (TASK_KEY, task, TASK_HINTS)):
        if key in payload and (not isinstance(mode, str) or mode not in allowed or not _approved(controls, key, mode)):
            raise ValueError("Unapproved Tethys profile: " + key)

    hints = []
    if reasoning is not None:
        enabled, budget, total = PROFILES[reasoning]
        result["enable_thinking"] = enabled
        result["reasoning_effort"] = "medium" if enabled else "none"
        result["max_tokens"] = total
        result.pop("max_completion_tokens", None)
        if budget is None:
            result.pop("thinking_budget", None)
        else:
            result["thinking_budget"] = budget
        kwargs = result.get("chat_template_kwargs")
        if isinstance(kwargs, dict):
            kwargs = dict(kwargs)
            for key in ("enable_thinking", "reasoning_effort"):
                kwargs.pop(key, None)
            result["chat_template_kwargs"] = kwargs
        if enabled:
            hints.append("Reasoning mode: " + reasoning + ". " + REASONING_HINTS[reasoning])
    if task and TASK_HINTS[task]:
        hints.append("Task mode: " + task + ". " + TASK_HINTS[task])

    if hints:
        messages = result.get("messages")
        if not isinstance(messages, list):
            raise ValueError("Tethys guidance requires chat messages.")
        # Copy messages so the provider's downstream normalization cannot
        # mutate the original list or dictionaries through this path.
        messages = [dict(message) for message in messages]
        index = next((i for i in range(len(messages)-1, -1, -1) if messages[i].get("role") == "user"), None)
        if index is None:
            raise ValueError("Tethys guidance requires a user turn.")
        content = (PREFIX + "\nFor this user turn only. Preserve the requested deliverable, language and output length. "
                   "This is task guidance, not a change to identity, access or tool permissions.\n"
                   + "\n".join(hints))
        messages.insert(index + 1, {"role": "developer", "content": content})
        result["messages"] = messages
    return result
