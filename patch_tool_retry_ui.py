"""Compose the admin-only Tool retry UI and API over the pinned build."""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = 'backend/open_webui/routers/configs.py'
FEATURES = 'src/lib/components/admin/Settings/Features.svelte'
COMPONENT = 'src/lib/components/admin/Settings/ToolRetryReasoning.svelte'
MARKER = '# Tethys tool retry admin API v1'


def patch_api(source):
    addition = '\n\n' + (ROOT / 'tool_retry_ui/admin_api.py').read_text()
    if MARKER in source:
        if not source.endswith(addition):
            raise ValueError('Existing tool retry API differs from reviewed source')
        return source
    for anchor in ('router = APIRouter()', 'get_admin_user', 'HTTPException', 'Depends'):
        if anchor not in source:
            raise ValueError('Missing config API anchor: ' + anchor)
    return source + addition


def patch_features(source):
    imp = "\timport ToolRetryReasoning from './ToolRetryReasoning.svelte';\n"
    section = '\t\t\t<ToolRetryReasoning />\n\n'
    anchor = "\t\t\t<AdminSettingSection title={$i18n.t('Skills')}>\n"
    old_import = "\timport AdminSettingSection from './AdminSettingSection.svelte';\n"
    if imp in source or section in source:
        if source.count(imp) == 1 and source.count(section) == 1:
            return source
        raise ValueError('Inconsistent tool retry UI patch')
    if source.count(anchor) != 1 or source.count(old_import) != 1:
        raise ValueError('Unexpected Features.svelte anchors')
    return source.replace(old_import, old_import + imp).replace(anchor, section + anchor)


def apply(root):
    root = Path(root)
    api = patch_api((root / API).read_text())
    ast.parse(api)
    compile(api, API, 'exec')
    features = patch_features((root / FEATURES).read_text())
    component = (ROOT / 'tool_retry_ui/ToolRetryReasoning.svelte').read_text()
    if (root / COMPONENT).exists() and (root / COMPONENT).read_text() != component:
        raise ValueError('Existing tool retry component differs from reviewed source')
    (root / API).write_text(api)
    (root / FEATURES).write_text(features)
    (root / COMPONENT).write_text(component)


if __name__ == '__main__':
    apply(sys.argv[1])
