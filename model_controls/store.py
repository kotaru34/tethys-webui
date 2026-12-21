"""Server-owned branch-aware model control journal.

The table contains resolved snapshots, not browser-supplied instructions.
Rows belong to canonical assistant messages and cascade with their deletion.
"""
from copy import deepcopy

from sqlalchemy import Column, ForeignKey, JSON, Table, Text, select, text
from sqlalchemy.schema import CreateTable

from open_webui.internal.db import Base, async_engine, get_async_db
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chats import Chats
from open_webui.utils.misc import deep_update
from open_webui.utils.payload import apply_model_controls

from open_webui.utils.tethys_control_guidance import (
    ANCHOR, SELECTION, PLAN, active_event_retained, advance, project_messages,
    reported_tokens, resolve_selection, summary_epoch,
)

TABLE = Table(
    "tethys_control_guidance", Base.metadata,
    Column("reply_key", Text, ForeignKey(ChatMessage.__table__.c.id, ondelete="CASCADE"), primary_key=True),
    Column("anchor", Text, nullable=False),
    Column("model_id", Text, nullable=False),
    Column("state", JSON, nullable=False),
)


async def init_store():
    # Additive table, no upstream revision rewrite. Serialize concurrent PG
    # startup; IF NOT EXISTS also makes normal restart and SQLite safe.
    async with async_engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT pg_advisory_xact_lock(1847683101)"))
        await conn.execute(CreateTable(TABLE, if_not_exists=True))
        if conn.dialect.name == "sqlite":
            # SQLite may have foreign_keys disabled on upstream connections.
            await conn.execute(text(
                "CREATE TRIGGER IF NOT EXISTS tethys_control_guidance_delete "
                "AFTER DELETE ON chat_message BEGIN "
                "DELETE FROM tethys_control_guidance WHERE reply_key=OLD.id; END"
            ))


async def fetch_states(chat_id, ids):
    result = {}
    if not chat_id or not ids:
        return result
    ids = list(dict.fromkeys(i for i in ids if isinstance(i, str) and i))
    prefix = f"{chat_id}-"
    async with get_async_db() as db:
        for index in range(0, len(ids), 400):
            keys = [prefix + i for i in ids[index:index+400]]
            rows = (await db.execute(select(TABLE).where(TABLE.c.reply_key.in_(keys)))).mappings()
            for row in rows:
                result[row["reply_key"].removeprefix(prefix)] = dict(row)
    return result


async def prepare_control_run(params, controls, picks, metadata, model_id, model):
    from open_webui.utils.chat_id import is_saved_chat_id

    # Temporary/direct unsaved chats keep upstream parameter presets, but
    # never write or receive persistent developer guidance.
    if (not is_saved_chat_id(metadata.get("chat_id")) or not metadata.get("message_id")
            or not metadata.get("user_message_id") or metadata.get("automation_id")
            or model.get("agent") or metadata.get("internal")):
        return apply_model_controls(deepcopy(params), controls, picks)

    # Resume a saved response with its exact original resolved controls even
    # if an administrator removed an option or the user changed global picks.
    if metadata.get("assistant_message_id"):
        saved = (await fetch_states(metadata["chat_id"], [metadata["message_id"]])).get(metadata["message_id"])
        if saved:
            if saved["model_id"] != model_id or saved["anchor"] != metadata["user_message_id"]:
                raise ValueError("Cannot resume model-control guidance on a different model or turn.")
            selection = saved["state"]["selection"]
            expanded = deepcopy(params)
            expanded["custom_params"] = deep_update(
                deepcopy(expanded.get("custom_params") or {}), deepcopy(selection["params"])
            )
            metadata[SELECTION] = {"model": model_id, "selection": selection}
            return expanded

    expanded = apply_model_controls(deepcopy(params), controls, picks)
    approved = apply_model_controls({}, controls, picks).get("custom_params", {})
    selection = resolve_selection(controls, picks, approved)
    if model.get("owned_by") in ("ollama", "router") or model.get("pipe") or model.get("pipeline"):
        if selection["policy"]:
            raise ValueError("Developer guidance requires a compatible direct Chat Completions model.")
        return expanded
    metadata[SELECTION] = {"model": model_id, "selection": selection}
    return expanded

async def prepare_history(metadata, messages):
    selected = metadata.get(SELECTION)
    if not selected:
        return
    chat_id = metadata["chat_id"]
    reply = metadata["message_id"]
    anchor = metadata["user_message_id"]
    assistant_ids = [message.get("id") for message in messages if message.get("role") == "assistant"]
    rows = await fetch_states(chat_id, [*assistant_ids, reply])
    current_row = rows.get(reply)
    if current_row and (current_row["model_id"] != selected["model"] or current_row["anchor"] != anchor):
        raise ValueError("Model-control reply identity changed.")
    history = {}
    previous = None
    last_model = None
    latest_tokens = None
    last_user = None
    for message in messages:
        if message.get("role") == "user":
            last_user = message.get("id")
        elif message.get("role") == "assistant":
            last_model = message.get("model")
            tokens = reported_tokens(message)
            if tokens is not None:
                latest_tokens = tokens
            row = rows.get(message.get("id"))
            if row and row["model_id"] == selected["model"] and row["anchor"] == last_user:
                previous = row["state"]
                if previous.get("event") is not None:
                    history[last_user] = previous["event"]
    if current_row is None and previous is None and not selected["selection"]["policy"]:
        return
    for message in messages:
        if message.get("role") == "user" and isinstance(message.get("id"), str):
            message[ANCHOR] = message["id"]
    if not any(m.get(ANCHOR) == anchor and m.get("role") == "user" for m in messages):
        raise ValueError("Canonical user message for developer guidance is missing.")
    metadata[PLAN] = {
        "chat": chat_id, "reply": reply, "anchor": anchor, "model": selected["model"],
        "selection": selected["selection"], "previous": previous, "history": history,
        "current": current_row["state"] if current_row else None,
        "latest_tokens": latest_tokens, "model_changed": bool(last_model and last_model != selected["model"]),
    }


async def persist(plan, state):
    key = f'{plan["chat"]}-{plan["reply"]}'
    # Use the same lock as upstream canonical chat writes, not a local
    # process cache or untrusted chat.meta. Avoid overlapping response races.
    async with Chats._chat_transaction(plan["chat"]) as (db, chat):
        if chat is None:
            raise ValueError("Model-control chat was deleted.")
        reply = await db.get(ChatMessage, key)
        if reply is None or reply.role != "assistant" or reply.parent_id != plan["anchor"]:
            raise ValueError("Model-control reply no longer belongs to the expected branch.")
        row = (await db.execute(select(TABLE).where(TABLE.c.reply_key == key))).mappings().first()
        if row is not None:
            if row["state"] != plan["current"] or row["model_id"] != plan["model"] or row["anchor"] != plan["anchor"]:
                raise ValueError("Concurrent model-control state change; resume the saved response.")
            if row["state"]["event"] is not None and row["state"]["event"] != state["event"]:
                raise ValueError("Refusing to rewrite an emitted developer event.")
            await db.execute(TABLE.update().where(TABLE.c.reply_key == key).values(state=state))
        else:
            if plan["current"] is not None:
                raise ValueError("Model-control journal row disappeared.")
            await db.execute(TABLE.insert().values(reply_key=key, anchor=plan["anchor"],
                                                   model_id=plan["model"], state=state))
    plan["current"] = state


async def provider_payload(payload, metadata, model_id, *, supported=True):
    """The last provider boundary is the only place hints become messages."""
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return payload
    metadata = metadata or {}
    plan = metadata.get(PLAN)
    # Strip internal markers even from auxiliary/unsupported provider requests.
    if not plan or model_id != plan["model"]:
        return {**payload, "messages": project_messages(messages, {})}
    if not supported:
        if metadata.get("task"):
            return {**payload, "messages": project_messages(messages, {})}
        raise ValueError("Configured developer guidance requires compatible Chat Completions.")
    if metadata.get("task"):
        # Auxiliary tasks must not advance the journal. For same-model
        # compaction's prefix-preserving path, replay only already emitted events.
        current = plan.get("current") or {}
        current_event = current.get("event")
        if not any(m.get(ANCHOR) == plan["anchor"] for m in messages):
            current_event = None
        return {**payload, "messages": project_messages(messages, plan["history"], plan["anchor"], current_event)}

    epoch = summary_epoch(metadata.get("context_summary"))
    current = plan["current"]
    state = advance(plan["selection"], plan["previous"], current, epoch,
                    plan["latest_tokens"], active_event_retained(messages, plan["history"]),
                    plan["model_changed"])
    if state is None:
        return {**payload, "messages": project_messages(messages, {})}
    if not any(m.get(ANCHOR) == plan["anchor"] and m.get("role") == "user" for m in messages):
        raise ValueError("Canonical developer guidance anchor lost during request preparation.")
    projected = project_messages(messages, plan["history"], plan["anchor"], state["event"])
    if state != current:
        await persist(plan, state)
    return {**payload, "messages": projected}
