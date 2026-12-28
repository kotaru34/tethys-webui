"""Use native chat params for generic model controls; compose after existing overlays."""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAIN = "backend/open_webui/main.py"
CHAT = "src/lib/components/chat/Chat.svelte"
INPUT = "src/lib/components/chat/MessageInput.svelte"
PLACEHOLDER = "src/lib/components/chat/Placeholder.svelte"
CONTROLS = "src/lib/components/chat/MessageInput/ModelControls.svelte"
ADMIN = "src/lib/components/admin/Settings/Models/ModelControls.svelte"
HELPER = "src/lib/utils/chatModelControls.ts"
MARKER = "# Tethys chat-local model controls v1"


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Unsupported source anchor ({source.count(old)}): {old[:120]!r}")
    return source.replace(old, new, 1)


OLD_CREATE = """                                'models': [assistant_message['model_id'] for assistant_message in message_ids],
"""
NEW_CREATE = OLD_CREATE + """                                # Tethys chat-local model controls v1
                                # Persist the first request's explicit picks at creation, not after the UI receives a reply.
                                'params': {'model_controls': copy.deepcopy(model_controls)} if model_controls else {},
"""


def patch_main(source):
    if MARKER in source:
        if source.count(NEW_CREATE) != 1:
            raise ValueError("Existing chat control persistence patch differs")
    else:
        source = once(source, OLD_CREATE, NEW_CREATE)
    ast.parse(source, filename=MAIN)
    compile(source, MAIN, "exec")
    return source


def patch_controls(source):
    source = once(source, "\timport { updateUserSettings } from '$lib/apis/users';\n", "")
    source = once(source, "\timport { getChatContext } from '$lib/components/chat/context';\n",
                  "\timport { getChatContext } from '$lib/components/chat/context';\n"
                  "\timport { approvedModelControlPicks, changeModelControlPick } from '$lib/utils/chatModelControls';\n")
    source = once(source, "\texport let onParamChange: (key: string, value: unknown) => void = () => {};\n",
                  "\texport let onParamChange: (key: string, value: unknown) => void = () => {};\n"
                  "\texport let onModelControlChange: ((modelId: string, key: string, value: string) => Promise<void>) | null = null;\n")
    source = once(source, "\t$: modelControls = $settings?.params?.model_controls ?? {};\n",
                  "\t$: modelControls = approvedModelControlPicks(params?.model_controls, $models ?? []);\n")
    start = source.index("\tconst select = async (modelId: string, controlId: string, value: string) => {\n")
    end = source.index("\n\t};\n</script>", start) + len("\n\t};")
    old = source[start:end]
    if "updateUserSettings" not in old or "settings.set" not in old:
        raise ValueError("Unexpected original model-control selection handler")
    new = """\tconst select = async (modelId: string, controlId: string, value: string) => {
		if (saving || (modelControls[modelId]?.[controlId] ?? '') === value) return;
		saving = true;
		try {
			if (onModelControlChange) {
				await onModelControlChange(modelId, controlId, value);
			} else {
				// Non-Chat composers can still keep local params without writing user-global settings.
				params = {
					...params,
					model_controls: changeModelControlPick(params?.model_controls, modelId, controlId, value)
				};
				onParamChange('model_controls', params.model_controls);
			}
		} catch (error) {
			toast.error(String(error));
		} finally {
			saving = false;
		}
	};"""
    return source[:start] + new + source[end:]


def patch_input(source):
    anchor = "\texport let onParamChange: (key: string, value: unknown) => void = () => {};\n"
    source = once(source, anchor, anchor +
                  "\texport let onModelControlChange: ((modelId: string, key: string, value: string) => Promise<void>) | null = null;\n")
    anchor = "\t\t\t\t\t\t\t\t\t\t{onParamChange}\n"
    return once(source, anchor, anchor + "\t\t\t\t\t\t\t\t\t\t{onModelControlChange}\n")


HANDLER = """\t// Model controls belong to the chat. The approved model defaults are used for absent picks.
	const saveModelControl = async (modelId: string, key: string, value: string) => {
		const id = $chatId;
		const pending = modelControlWrites.get(id);
		if (pending?.pending) {
			await pending.done.catch(() => {});
			if ($chatId !== id) return;
		}
		const previous = params?.model_controls ?? {};
		const next = changeModelControlPick(previous, modelId, key, value);
		params = { ...params, model_controls: next };
		if (isShared || !id || $temporaryChat || isTemporaryChatId(id)) return;
		const write = {
			value: next, pending: true,
			done: updateChatParams(localStorage.token, id, { model_controls: next })
		};
		modelControlWrites.set(id, write);
		try {
			await write.done;
		} catch (error) {
			write.value = previous;
			cachedChats.delete(id);
			if ($chatId === id && modelControlWrites.get(id) === write) {
				params = { ...params, model_controls: previous };
			}
			throw error;
		} finally {
			write.pending = false;
		}
	};

"""


def patch_chat(source):
    anchor = "\timport { resolveToolApprovalMode } from '$lib/utils/toolPermissions';\n"
    source = once(source, anchor, anchor +
                  "\timport { approvedModelControlPicks, changeModelControlPick, type ModelControlPicks } from '$lib/utils/chatModelControls';\n")
    source = once(source, "\tlet params = {};\n",
                  "\tlet params: Record<string, any> = {};\n"
                  "\tconst modelControlWrites = new Map<string, { value: ModelControlPicks; pending: boolean; done: Promise<any> }>();\n")
    source = once(source, "\t\t\t\t\tmodel_controls: $settings?.params?.model_controls ?? {},\n",
                  "\t\t\t\t\tmodel_controls: approvedModelControlPicks(params?.model_controls, $models ?? []),\n")
    # Capture local writes across a possibly stale GET or cache entry.
    anchor = "\t\tconst id = $chatId;\n\t\t// Queued messages are sent once the chat loads, so they wait for the server's copy.\n"
    source = once(source, anchor, "\t\tconst id = $chatId;\n"
                  "\t\tconst writeAtLoad = modelControlWrites.get(id);\n"
                  "\t\tconst pendingAtLoad = writeAtLoad?.pending ?? false;\n"
                  "\t\tconst preserveActiveControls = !!fresh && !switching && chat?.id === id;\n"
                  "\t\t// Queued messages are sent once the chat loads, so they wait for the server's copy.\n")
    anchor = "\t\t\t\tparams = structuredClone(chatContent?.params ?? {});\n"
    source = once(source, anchor,
                  "\t\t\t\tconst activeControlPicks = params?.model_controls ?? {};\n" + anchor +
                  "\t\t\t\tconst latestControlWrite = modelControlWrites.get(id);\n"
                  "\t\t\t\tif (latestControlWrite && (latestControlWrite.pending || pendingAtLoad || latestControlWrite !== writeAtLoad)) {\n"
                  "\t\t\t\t\tparams.model_controls = latestControlWrite.value;\n"
                  "\t\t\t\t} else if (preserveActiveControls) {\n"
                  "\t\t\t\t\tparams.model_controls = activeControlPicks;\n"
                  "\t\t\t\t}\n")
    anchor = "\tconst saveParam = async (key: string, value: unknown) => {\n"
    source = once(source, anchor, HANDLER + anchor)
    anchor = "onParamChange={saveParam}\n"
    if source.count(anchor) != 3:
        raise ValueError("Expected three native chat composers")
    # Preserve the exact indentation of each existing Svelte prop.
    import re
    source = re.sub(r"(?m)^([ \t]*)onParamChange=\{saveParam\}\n",
                    r"\1onParamChange={saveParam}\n\1onModelControlChange={saveModelControl}\n", source)
    return source


def patch_placeholder(source):
    anchor = "\texport let onParamChange: (key: string, value: unknown) => void = () => {};\n"
    source = once(source, anchor, anchor +
                  "\texport let onModelControlChange: ((modelId: string, key: string, value: string) => Promise<void>) | null = null;\n")
    return once(source, "\t\t{onParamChange}\n", "\t\t{onParamChange}\n\t\t{onModelControlChange}\n")


def patch_admin(source):
    # The existing default selector is already per-model and populated from the options.
    anchor = "{$i18n.t('Default option')}</span\n"
    return once(source, anchor, "{$i18n.t('Default for new chats')}</span\n")


def apply(root):
    root = Path(root)
    transforms = {MAIN: patch_main, CHAT: patch_chat, INPUT: patch_input,
                  CONTROLS: patch_controls, ADMIN: patch_admin, PLACEHOLDER: patch_placeholder}
    output = {root / name: transform((root / name).read_text()) for name, transform in transforms.items()}
    helper = root / HELPER
    if helper.exists():
        raise ValueError("Refusing to overwrite existing chat control helper")
    output[helper] = (ROOT / "model_controls/chat_state.ts").read_text()
    for path, content in output.items():
        path.write_text(content)


if __name__ == "__main__":
    apply(sys.argv[1])
