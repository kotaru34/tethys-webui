"""Exercise the actual composed middleware snapshot and metadata code without booting OWUI."""
import ast
import json
from pathlib import Path
import sys
from types import SimpleNamespace


def load_functions(path, names, scope):
    tree = ast.parse(path.read_text())
    for name in names:
        nodes = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name]
        assert len(nodes) == 1, (name, len(nodes))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)


def main(root):
    utils = Path(root) / 'backend/open_webui/utils'
    scope = {'Any': object, 'JSONCodec': json}
    load_functions(utils / 'tool_calling.py', ['set_tool_call_metadata'], scope)
    load_functions(utils / 'middleware.py',
                   ['tethys_expose_failed_tools', '_is_tool_result_error', 'full_output'], scope)
    scope.update(metadata={'tools': {'call_tool': {'hidden': True, 'type': 'builtin',
                                                  'tool_id': 'builtin:call_tool'}}},
                 prior_output=[], is_message_continuation=lambda: False)
    error = 'Error: Tool arguments must be a complete JSON object.'
    for role in ('admin', 'user'):
        call = {'type':'function_call', 'id':'a', 'call_id':'a', 'name':'call_tool',
                'arguments':'{"bad":', 'status':'completed'}
        success = {**call, 'id':'b', 'call_id':'b'}
        result = {'type':'function_call_output', 'call_id':'a', 'status':'failed',
                  'output':[{'type':'input_text','text':error}]}
        scope.update(user=SimpleNamespace(role=role), output=[call, success, result])
        for _ in range(2):  # full_output is invoked for both saving and streaming
            snapshot = scope['full_output']()
            assert snapshot[0]['hidden'] is (role != 'admin'), snapshot
            assert snapshot[0]['status'] == ('failed' if role == 'admin' else 'completed')
            assert snapshot[1]['hidden'] is True
            assert snapshot[2]['output'][0]['text'] == error
    classify = scope['_is_tool_result_error']
    terminal = {'ok': True, 'exit_code': 0, 'timed_out': False, 'output': 'example'}
    assert not classify(json.dumps(terminal))
    for changes in ({'ok': False}, {'exit_code': 1}, {'timed_out': True}):
        assert classify(json.dumps({**terminal, **changes}))
    print('PASS composed native failed dispatch snapshot, privacy and terminal status')


if __name__ == '__main__':
    main(sys.argv[1])
