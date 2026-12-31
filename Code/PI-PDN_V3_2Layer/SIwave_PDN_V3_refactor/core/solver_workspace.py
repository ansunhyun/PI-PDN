"""Short native-solver paths with durable copies of results and diagnostics."""
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path


def create_solver_workspace(setup=None):
    default = Path('C:/temp/pdn') if os.name == 'nt' else Path(tempfile.gettempdir()) / 'pdn'
    root = Path((setup or {}).get('solverWorkRoot') or default).resolve()
    # Leave room for HFSS's internally generated project/result subdirectories.
    if len(str(root)) > 80:
        raise ValueError('SOLVER_PATH_TOO_LONG: solverWorkRoot must be at most 80 characters')
    try:
        root.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        if (setup or {}).get('solverWorkRoot'):
            raise
        root = (Path(tempfile.gettempdir()) / 'pdn').resolve()
        if len(str(root)) > 80:
            raise ValueError('SOLVER_PATH_TOO_LONG: user temporary directory exceeds path budget')
        root.mkdir(parents=True, exist_ok=True)
    for _ in range(10):
        run = root / uuid.uuid4().hex[:12]
        try:
            run.mkdir()
            return run
        except FileExistsError:
            continue
        except PermissionError:
            fallback = (Path(tempfile.gettempdir()) / 'pdn').resolve()
            if (setup or {}).get('solverWorkRoot') or root == fallback:
                raise
            if len(str(fallback)) > 80:
                raise ValueError('SOLVER_PATH_TOO_LONG: user temporary directory exceeds path budget')
            root = fallback
            root.mkdir(parents=True, exist_ok=True)
    raise OSError('Unable to allocate unique solver workspace')


def check_solver_paths(*paths):
    for path in paths:
        if len(str(Path(path).resolve())) >= 260:
            raise ValueError('SOLVER_PATH_TOO_LONG: ' + str(path))


def remap_workspace_paths(value, source, destination):
    if isinstance(value, dict):
        return {k: remap_workspace_paths(v, source, destination) for k, v in value.items()}
    if isinstance(value, list):
        return [remap_workspace_paths(v, source, destination) for v in value]
    if isinstance(value, str):
        # Restrict replacement to this run, never other libraries or runs.
        for old, new in ((str(source), str(destination)), (source.as_posix(), destination.as_posix())):
            if value == old or value.startswith(old + '/') or value.startswith(old + '\\'):
                return new + value[len(old):]
    return value


def publish_solver_workspace(source, destination, summary):
    source, destination = Path(source), Path(destination)
    # Preserve the native workspace too: native project files can reference it.
    # No result, including a failed solve's diagnostic files, is removed.
    shutil.copytree(source, destination, dirs_exist_ok=True)
    for file in destination.rglob('*.json'):
        try:
            value = json.loads(file.read_text(encoding='utf-8-sig'))
        except (ValueError, UnicodeError):
            continue
        file.write_text(json.dumps(remap_workspace_paths(value, source, destination),
                                  ensure_ascii=False, indent=2), encoding='utf-8')
    return remap_workspace_paths(summary, source, destination)
