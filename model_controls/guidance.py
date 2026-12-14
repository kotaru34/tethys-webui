"""Pure, deterministic event planning. No model names, providers or task profiles."""
import hashlib
import json

ANCHOR = "_tethys_control_anchor_v1"
SELECTION = "_tethys_control_selection_v1"
PLAN = "_tethys_control_plan_v1"
MARKER = "[Model control guidance v1]"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def resolve_selection(controls, picks, params):
    """Use only the server-owned, validated model control definition."""
    policy = []
    intervals = []
    for key, control in controls.items():
        options = control["options"]
        if not any(option.get("developer_hint") for option in options.values()):
            continue
        choice = picks.get(key, control.get("default"))
        option = options.get(choice, {})
        policy.append({"control": key, "option": choice, "hint": option.get("developer_hint") or ""})
        interval = control.get("refresh_after_tokens", 0)
        if interval:
            intervals.append(interval)
    # Ordering matters: preserve the administrator's control order.
    return {"policy": policy, "signature": fingerprint(policy), "interval": min(intervals, default=0),
            "params": params}


def render_event(selection):
    lines = [MARKER, "This update supersedes all earlier Model control guidance updates. "
             "Keep these controls active for subsequent turns until another update supersedes them. "
             "Do not change the base system rules, tool permissions or the user's requested deliverable."]
    for item in selection["policy"]:
        lines.append(f'{item["control"]}: {item["option"] or "default"}. '
                     + (item["hint"] or "No additional guidance for this control; use baseline behavior."))
    if not selection["policy"]:
        lines.append("All additional model-control guidance is reset; use baseline behavior.")
    return "\n".join(lines)


def reported_tokens(message):
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    output = usage.get("completion_tokens", usage.get("output_tokens"))
    if type(prompt) is int and type(output) is int and prompt >= 0 and output >= 0:
        return prompt + output
    return None


def summary_epoch(summary):
    return fingerprint(summary or "")


def advance(selection, previous, current, epoch, latest_tokens, retained, model_changed=False):
    """One immutable event per reply, optionally activated by later compaction.

    Previously emitted text is never regenerated from mutable config. A new
    event during compaction is permitted only because that operation already
    starts a new context epoch. Ordinary tool rounds never create one.
    """
    if current is None and not selection["policy"] and previous is None:
        return None
    if current is not None:
        selection = current["selection"]
        updated = dict(current)
        if current["epoch"] != epoch:
            updated["epoch"] = epoch
            if current["event"] is None:
                updated["event"] = render_event(selection)
                updated["baseline"] = latest_tokens
        elif current["event"] is None and not retained:
            raise ValueError("Active developer guidance was lost without a compaction event.")
        return updated

    interval = selection["interval"]
    baseline = previous.get("baseline") if previous else None
    periodic = bool(interval and baseline is not None and latest_tokens is not None
                    and latest_tokens - baseline >= interval)
    emit = (previous is None or previous["selection"]["signature"] != selection["signature"]
            or previous["epoch"] != epoch or not retained or periodic or model_changed)
    return {"selection": selection, "epoch": epoch,
            "event": render_event(selection) if emit else None,
            "baseline": latest_tokens if emit or baseline is None else baseline}


def project_messages(messages, history, anchor=None, event=None):
    """Replay exact event bytes at canonical user anchors; strip internal IDs.

    Return new dicts, never mutate the middleware's working history. Synthetic
    user messages containing tool images have no canonical anchor.
    """
    events = dict(history)
    if event is not None:
        if anchor in events:
            raise ValueError("Current guidance anchor collides with historical reply.")
        events[anchor] = event
    output = []
    seen = set()
    for message in messages:
        clean = dict(message)
        key = clean.pop(ANCHOR, None)
        output.append(clean)
        if key in events and clean.get("role") == "user":
            if key in seen:
                raise ValueError("Duplicate model-control history anchor.")
            seen.add(key)
            output.append({"role": "developer", "content": events[key]})
    if event is not None and anchor not in seen:
        raise ValueError("Current model-control history anchor is missing.")
    return output


def active_event_retained(messages, history):
    if not history:
        return False
    last_anchor = next(reversed(history))
    return any(message.get("role") == "user" and message.get(ANCHOR) == last_anchor for message in messages)
