# Tethys tool retry admin API v1
import hashlib as _retry_hashlib
import json as _retry_json
import os as _retry_os
import tempfile as _retry_tempfile
import fcntl as _retry_fcntl
import asyncio as _retry_asyncio


def _retry_config_revision(config):
    return _retry_hashlib.sha256(
        _retry_json.dumps(config, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()


def _retry_config_read(path, validate):
    try:
        return validate(_retry_json.loads(path.read_text(encoding='utf-8')))
    except FileNotFoundError:
        return validate({})


def _retry_config_snapshot(path, validate):
    config = _retry_config_read(path, validate)
    return {'config': config, 'revision': _retry_config_revision(config)}


def _retry_config_update(path, validate, config, expected):
    config = validate(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Share the CLI's lock and atomic-write protocol.
    fd = _retry_os.open(path.with_suffix('.lock'), _retry_os.O_CREAT | _retry_os.O_RDWR, 0o600)
    with _retry_os.fdopen(fd, 'w') as lock:
        _retry_fcntl.flock(lock, _retry_fcntl.LOCK_EX)
        current = _retry_config_snapshot(path, validate)
        if current['revision'] != expected:
            raise HTTPException(409, 'Retry settings changed elsewhere. Reload before saving.')
        tmp = None
        try:
            with _retry_tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                                    prefix='.tethys-tool-retry-', delete=False) as file:
                tmp = file.name
                _retry_json.dump(config, file, indent=2)
                file.write(chr(10))
                file.flush()
                _retry_os.fsync(file.fileno())
            _retry_os.replace(tmp, path)
        finally:
            if tmp and _retry_os.path.exists(tmp):
                _retry_os.unlink(tmp)
    return {'config': config, 'revision': _retry_config_revision(config)}


@router.get('/tethys/tool-retry')
async def tethys_get_tool_retry_config(user=Depends(get_admin_user)):
    # Extra explicit role check remains effective if the upstream dependency is bypassed.
    if getattr(user, 'role', None) != 'admin':
        raise HTTPException(403, 'Administrator access required')
    from open_webui.routers.openai import tethys_retry_config_path, tethys_validate_retry_config
    try:
        return await _retry_asyncio.to_thread(
            _retry_config_snapshot, tethys_retry_config_path(), tethys_validate_retry_config
        )
    except (OSError, ValueError, TypeError, RecursionError):
        raise HTTPException(503, 'Retry settings could not be read; recover the configuration on the server.')


@router.post('/tethys/tool-retry')
async def tethys_set_tool_retry_config(form_data: dict, user=Depends(get_admin_user)):
    if getattr(user, 'role', None) != 'admin':
        raise HTTPException(403, 'Administrator access required')
    from open_webui.routers.openai import tethys_retry_config_path, tethys_validate_retry_config
    if (set(form_data) != {'config', 'revision'} or not isinstance(form_data['revision'], str)
            or len(form_data['revision']) != 64):
        raise HTTPException(400, 'Invalid retry settings request')
    try:
        config = tethys_validate_retry_config(form_data['config'])
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(400, 'Invalid retry settings')
    try:
        return await _retry_asyncio.to_thread(
            _retry_config_update, tethys_retry_config_path(), tethys_validate_retry_config,
            config, form_data['revision']
        )
    except (OSError, ValueError, TypeError, RecursionError):
        raise HTTPException(503, 'Retry settings could not be saved; recover the configuration on the server.')
