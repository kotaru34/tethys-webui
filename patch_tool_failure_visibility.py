"""Preserve failed tool calls in admin native output, including dispatch failures."""
import ast
import sys
from pathlib import Path

MIDDLEWARE = 'backend/open_webui/utils/middleware.py'
MARK = '# Tethys tool failure visibility v1'
OLD_FULL = """            def full_output():
                for item in output:
                    set_tool_call_metadata(item, metadata.get('tools', {}))
"""
NEW_FULL = """            def full_output():
                for item in output:
                    set_tool_call_metadata(item, metadata.get('tools', {}))
                # Tethys tool failure visibility v1: metadata can re-hide call_tool.
                # Apply after it, for both saved snapshots and live completion events.
                tethys_expose_failed_tools(output, user)
"""
OLD_RESUME = """            output = await complete_tool_call(chat_id, message_id, item, result_item)
"""
NEW_RESUME = """            tethys_expose_failed_tools([item, result_item], user)
            output = await complete_tool_call(chat_id, message_id, item, result_item)
"""
OLD_CLASSIFY = """    if not isinstance(parsed, dict):
        return False

    error = parsed.get('error')
"""
NEW_CLASSIFY = """    if not isinstance(parsed, dict):
        return False

    # Terminal's machine-readable result may have no error/message string.
    # Require the terminal envelope rather than treating arbitrary exit_code
    # fields in search results or other application data as failures.
    if (type(parsed.get('ok')) is bool and type(parsed.get('exit_code')) is int
            and type(parsed.get('timed_out')) is bool and isinstance(parsed.get('output'), str)):
        if not parsed['ok'] or parsed['exit_code'] != 0 or parsed['timed_out']:
            return True

    error = parsed.get('error')
"""
HELPER = '''

# Tethys tool failure visibility v1
def tethys_expose_failed_tools(output, user):
    """Show rejected execution/parsing results to admins, not hidden successes.

    Correlate by call ID: native execution may set the result status before
    the corresponding call item has been marked failed. Never alter results,
    call arguments, or provider call identity. Explicit False is required for
    clients merging a completed event into a previously hidden call.
    """
    if getattr(user, 'role', None) != 'admin':
        return
    failed_ids = {
        item.get('call_id') for item in output
        if item.get('type') == 'function_call_output' and item.get('status') == 'failed'
        and item.get('call_id')
    }
    for item in output:
        if item.get('type') != 'function_call':
            continue
        if item.get('status') == 'failed' or (item.get('call_id') or item.get('id')) in failed_ids:
            item['status'] = 'failed'
            item['hidden'] = False
'''


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Unsupported source anchor ({source.count(old)}): {old[:100]!r}')
    return source.replace(old, new, 1)


def patch(source):
    if MARK in source:
        if not all(source.count(block) == 1 for block in (NEW_FULL, NEW_RESUME, NEW_CLASSIFY, HELPER)):
            raise ValueError('Existing failure visibility patch differs from reviewed source')
    else:
        source = replace_once(source, OLD_FULL, NEW_FULL)
        source = replace_once(source, OLD_RESUME, NEW_RESUME)
        source = replace_once(source, OLD_CLASSIFY, NEW_CLASSIFY)
        source += HELPER
    ast.parse(source, filename=MIDDLEWARE)
    compile(source, MIDDLEWARE, 'exec')
    return source


def apply(root):
    path = Path(root) / MIDDLEWARE
    original = path.read_text()
    updated = patch(original)
    if updated != original:
        path.write_text(updated)


if __name__ == '__main__':
    apply(sys.argv[1])
