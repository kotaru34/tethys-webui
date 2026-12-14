"""Build-time opt-in NInfer profile overlay, applied after transport hardening."""
import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).parent
TARGET = Path("backend/open_webui/routers/openai.py")
EXPECTED = "db8d870add81de4f97c47d0349b5be5ceecd8269"
ANCHOR = "    is_responses = api_config.get('api_type') == 'responses'\n"
INSERT = """    # Apply approved per-turn guidance only at the provider boundary, after
    # OWUI's merge_system_messages and after model-default parameter handling.
    from open_webui.utils.tethys_reasoning_profiles import apply_profiles
    try:
        payload = apply_profiles(
            payload,
            model_info.params.model_dump().get('model_controls', {}) if model_info else {},
            supported=not (
                is_responses or tether_model is not None or api_config.get('azure')
                or api_config.get('provider') == 'azure' or model.get('pipeline')
                or 'api.openai.com' in url
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

"""


def transform(raw):
    digest = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    if digest != EXPECTED:
        raise ValueError("unsupported upstream openai router")
    source = raw.decode()
    if source.count(ANCHOR) != 1:
        raise ValueError("unexpected provider boundary")
    source = source.replace(ANCHOR, ANCHOR + "\n" + INSERT, 1)
    compile(source, str(TARGET), "exec")
    return source


def patch(checkout):
    router = checkout / TARGET
    source = transform(router.read_bytes())
    router.write_text(source)
    shutil.copyfile(ROOT / "community/reasoning_profiles.py",
                    checkout / "backend/open_webui/utils/tethys_reasoning_profiles.py")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
