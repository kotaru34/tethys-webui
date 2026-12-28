"""Install/restore static assets without renaming the active directory (OverlayFS-safe)."""
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f'Not a regular frontend directory: {root}')
    files, dirs = set(), set()
    for parent, directories, filenames in os.walk(root, followlinks=False):
        for name in directories + filenames:
            p = Path(parent) / name
            mode = p.lstat().st_mode
            item = p.relative_to(root)
            if stat.S_ISDIR(mode):
                dirs.add(item)
            elif stat.S_ISREG(mode):
                files.add(item)
            else:
                raise ValueError(f'Unsupported frontend entry: {p}')
    return files, dirs


def check_compatible(old, new):
    files, dirs = old
    new_files, new_dirs = new
    if files & new_dirs or dirs & new_files:
        raise ValueError('Frontend file/directory collision; refusing update')


def atomic_copy(src, dest):
    # The temporary file is on the same filesystem as its final destination.
    fd, tmp = tempfile.mkstemp(prefix='.tethys-asset-', dir=dest.parent)
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def asset_order(path):
    # Publish hashed assets before entry documents; old hashed assets stay
    # available to clients still using the previous version.
    return (path.suffix == '.html' or path.name in ('version.json', 'service-worker.js'),
            path == Path('index.html'), str(path))


def copy_assets(source, active, files, dirs):
    for directory in sorted(dirs, key=lambda p: (len(p.parts), str(p))):
        (active / directory).mkdir(exist_ok=True)
    for path in sorted(files, key=asset_order):
        atomic_copy(source / path, active / path)


def verify_assets(source, active, paths):
    import filecmp
    for path in paths:
        if not filecmp.cmp(source / path, active / path, shallow=False):
            raise RuntimeError(f'Frontend asset verification failed: {path}')


def restore(active, staged, backup):
    active, staged, backup = map(Path, (active, staged, backup))
    old_files, old_dirs = inventory(backup)
    new_files, new_dirs = inventory(staged)
    check_compatible(inventory(active), (old_files, old_dirs))
    # Re-publish original assets including entry documents first, then remove
    # only files introduced by this transaction.
    copy_assets(backup, active, old_files, old_dirs)
    for path in sorted(new_files - old_files):
        (active / path).unlink(missing_ok=True)
    for path in sorted(new_dirs - old_dirs, key=lambda p: (-len(p.parts), str(p))):
        directory = active / path
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    verify_assets(backup, active, old_files)


def install(active, staged, backup):
    active, staged, backup = map(Path, (active, staged, backup))
    old = inventory(active)
    new = inventory(staged)
    check_compatible(old, new)
    if backup.exists() or backup.is_symlink():
        raise ValueError('Frontend rollback path already exists')
    # A complete immutable backup before writing a single active asset.
    shutil.copytree(active, backup)
    verify_assets(active, backup, old[0])
    try:
        copy_assets(staged, active, *new)
        verify_assets(staged, active, new[0])
    except BaseException:
        restore(active, staged, backup)
        raise


if __name__ == '__main__':
    action, active, staged, backup = sys.argv[1:]
    if action == 'install':
        install(active, staged, backup)
    elif action == 'restore':
        restore(active, staged, backup)
    else:
        raise ValueError('Unknown frontend transaction action')
    print('PASS frontend asset transaction:', action, flush=True)
