"""Lossless recovery of literal LF/CR/TAB in Tethys JSON strings."""
import ast
import sys
from pathlib import Path

SEARCH = 'backend/open_webui/utils/tool_search.py'
HELPER_PATH = 'backend/open_webui/utils/tethys_tool_search.py'
MARK = '# Tethys lossless literal JSON controls v1'
ANCHOR = 'def _dispatch_repair_structure(text):\n'
HELPER = r'''# Tethys lossless literal JSON controls v1
def _dispatch_escape_literal_controls(text):
    """Encode raw LF/CR/TAB inside complete JSON strings, preserving their value.

    Never guess an escaped character, close a quote, or permit other raw
    controls. The caller must parse the entire result with strict JSON and
    duplicate-key/depth checks before accepting it.
    """
    parts, quoted, escaped, start = [], False, False, 0
    controls = {'\n': r'\n', '\r': r'\r', '\t': r'\t'}
    for i, char in enumerate(text):
        if quoted:
            if escaped:
                if ord(char) < 32:
                    return text
                escaped = False
            elif char == chr(92):
                escaped = True
            elif char == '"':
                quoted = False
            elif char in controls:
                parts.extend((text[start:i], controls[char]))
                start = i + 1
            elif ord(char) < 32:
                return text
        elif char == '"':
            quoted = True
    if quoted or not parts:
        return text
    return ''.join([*parts, text[start:]])


'''
OLD_REPAIR = '                    repaired = _dispatch_repair_structure(text)\n'
NEW_REPAIR = '                    repaired = _dispatch_repair_structure(_dispatch_escape_literal_controls(text))\n'
OLD_PROMPT = '''    'For no arguments use "params":{}. Never encode params as a string. '\n'''
NEW_PROMPT = OLD_PROMPT + '''    'For multiline command strings, encode line breaks with JSON backslash-n; do not change the command itself. '\n'''


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Unsupported source anchor: {old[:100]!r}')
    return source.replace(old, new, 1)


def patch_search(source):
    if MARK in source:
        if source.count(HELPER) != 1 or source.count(NEW_REPAIR) != 1:
            raise ValueError('Existing lossless JSON recovery differs from reviewed source')
    else:
        source = once(source, ANCHOR, HELPER + ANCHOR)
        source = once(source, OLD_REPAIR, NEW_REPAIR)
    compile(source, SEARCH, 'exec')
    return source


def patch_helper(source):
    if NEW_PROMPT not in source:
        source = once(source, OLD_PROMPT, NEW_PROMPT)
    elif source.count(NEW_PROMPT) != 1:
        raise ValueError('Existing multiline prompt differs from reviewed source')
    compile(source, HELPER_PATH, 'exec')
    return source


def apply(root):
    root = Path(root)
    data = [(root / SEARCH, patch_search((root / SEARCH).read_text())),
            (root / HELPER_PATH, patch_helper((root / HELPER_PATH).read_text()))]
    for path, content in data:
        if path.read_text() != content:
            path.write_text(content)


if __name__ == '__main__':
    apply(sys.argv[1])
