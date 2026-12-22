"""Compose OWUI cache hooks after all existing overlays, fail closed on changed anchors."""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).parent
BACKEND = Path('backend/open_webui')


def replace(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f'Unexpected NInfer cache anchor ({s.count(old)}): {old[:100]}')
    return s.replace(old, new, 1)


def scoped(s, name, fn):
    nodes = [n for n in ast.walk(ast.parse(s)) if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    if len(nodes) != 1:
        raise ValueError(f'Unexpected function {name}')
    n = nodes[0]
    lines = s.splitlines(keepends=True)
    return ''.join(lines[:n.lineno-1]) + fn(''.join(lines[n.lineno-1:n.end_lineno])) + ''.join(lines[n.end_lineno:])


def hook_openai(s):
    return scoped(s, 'generate_chat_completion', lambda part: replace(
        part, "    is_streaming_request = bool(payload.get('stream', False))",
        """    if not is_responses and not api_config.get('azure') and api_config.get('provider') != 'azure':
        from open_webui.utils.tethys_ninfer_cache import inject
        await inject(payload, metadata, user, url, headers, native_connection=tether_model is None)

    is_streaming_request = bool(payload.get('stream', False))"""))


def hook_main(s):
    return scoped(s, 'lifespan', lambda part: replace(
        part, '    yield\n',
        '''    from open_webui.utils.tethys_ninfer_cache import worker as ninfer_cache_worker
    ninfer_cache_task = asyncio.create_task(ninfer_cache_worker())
    try:
        yield
    finally:
        ninfer_cache_task.cancel()
        await asyncio.gather(ninfer_cache_task, return_exceptions=True)
'''))


def hook_model(s):
    # Collect only DB-authorized IDs, not browser-supplied lists. Keep the write event
    # after commit: a failed transaction must never purge the live chat.
    for name, stmt in (
        ('delete_chat_by_id', 'select(Chat.id).filter_by(id=id)'),
        ('delete_chat_by_id_and_user_id', 'select(Chat.id).filter_by(id=id, user_id=user_id)'),
        ('delete_chats_by_user_id', 'select(Chat.id).filter_by(user_id=user_id)'),
        ('delete_chats_by_user_id_and_folder_id', 'chat_ids_stmt'),
    ):
        def patch(part):
            if name == 'delete_chats_by_user_id_and_folder_id':
                anchor = '                await session.execute(\n                    update(AutomationRun).filter(AutomationRun.chat_id.in_(chat_ids_stmt))'
            elif name == 'delete_chats_by_user_id':
                anchor = '                chat_id_subquery = '
            else:
                anchor = '                await session.execute(update(AutomationRun)'
            part = replace(part, anchor, f'                cache_chat_ids = list((await session.execute({stmt})).scalars())\n' + anchor)
            return replace(part, '                await session.commit()\n', '''                await session.commit()
                from open_webui.utils.tethys_ninfer_cache import retire_chats
                await retire_chats(cache_chat_ids, deleted=True)
''')
        s = scoped(s, name, patch)
    return scoped(s, 'delete_message_from_chat_by_id_and_message_id', lambda part: replace(
        part, '            return updated_chat\n', '''            from open_webui.utils.tethys_ninfer_cache import retire_chats
            await retire_chats([id])
            return updated_chat
'''))


def hook_chats(s):
    return scoped(s, 'update_chat_message_by_id', lambda part: replace(
        part, '    chat = await Chats.upsert_message_to_chat_by_id_and_message_id(id, message_id, updates)\n',
        '''    chat = await Chats.upsert_message_to_chat_by_id_and_message_id(id, message_id, updates)
    if chat and form_data.content is not None and (not message or message.get('content') != form_data.content):
        from open_webui.utils.tethys_ninfer_cache import retire_chats
        await retire_chats([id])
'''))


def apply(root):
    patches = {
        BACKEND/'routers/openai.py': hook_openai, BACKEND/'main.py': hook_main,
        BACKEND/'models/chats.py': hook_model, BACKEND/'routers/chats.py': hook_chats,
    }
    output = {}
    for path, patch in patches.items():
        updated = patch((root/path).read_text())
        ast.parse(updated)
        output[path] = updated
    target = BACKEND/'utils/tethys_ninfer_cache.py'
    if (root/target).exists():
        raise ValueError('NInfer cache overlay already exists')
    output[target] = (ROOT/'cache_lifecycle/lifecycle.py').read_text()
    ast.parse(output[target])
    for path, content in output.items():
        (root/path).write_text(content)


if __name__ == '__main__':
    apply(Path(sys.argv[1]))
