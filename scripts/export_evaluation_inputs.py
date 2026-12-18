"""Export a skill snapshot and case inputs without expected checks for a coordinator."""
import argparse
from importlib.machinery import SourceFileLoader
import importlib.util
from io import BytesIO, RawIOBase, TextIOWrapper
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


class _SourceOnlyLoader(SourceFileLoader):
    def get_code(self, fullname):
        return self.source_to_code(self.get_data(self.path), self.path)


def _load_resource_selector():
    directory = Path(__file__).absolute().parent
    helper = directory / 'ct_runtime_resources.py'
    # Check the loader's own dependency before importing the shared preflight.
    for path, expected in ((directory.parent, stat.S_ISDIR), (directory, stat.S_ISDIR),
                           (helper, stat.S_ISREG)):
        info = path.lstat()
        reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if stat.S_ISLNK(info.st_mode) or reparse:
            raise ValueError('linked resource rejected: ' + str(path))
        if not expected(info.st_mode):
            raise ValueError('incorrect runtime resource type: ' + str(path))
    name = '_coding_team_runtime_resources'
    loader = _SourceOnlyLoader(name, str(helper))
    spec = importlib.util.spec_from_file_location(name, helper, loader=loader)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.select_resources


def _populate(out, root, files, platform, instructions, cases):
    skill = out / 'skill'
    for path in files:
        destination = skill / path.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    if platform is not None:
        # Carry only the platform through to follow-up exports of the filtered skill.
        scope = {'schema_version': 1, 'platform': platform}
        (skill / 'evaluation-scope.json').write_text(json.dumps(scope) + '\n', encoding='utf-8')
    inputs = out / 'inputs'
    inputs.mkdir()
    for number, case in enumerate(cases, 1):
        payload = {'instructions': instructions,
                   'case': {'id': case['id'], 'input': case['input']}}
        (inputs / f'{number:02d}.json').write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')


def _warn_cleanup(path, error):
    try:
        stderr = sys.stderr
        if stderr is None:
            return
        message = f'warning: could not remove staging path {path}: {error}'
        if isinstance(stderr, TextIOWrapper):
            buffer = stderr.buffer
            if isinstance(buffer, BytesIO):
                stderr.write(message + '\n')
                stderr.flush()
            else:
                raw = getattr(buffer, 'raw', buffer)
                if isinstance(raw, RawIOBase):
                    # Leave no pending bytes for interpreter shutdown to retry on a broken pipe.
                    raw.write((message + os.linesep).encode('utf-8', 'backslashreplace'))
        else:
            stderr.write(message + '\n')
    except Exception:
        # Diagnostic failures must not change the publication outcome.
        pass


def _discard_output(out, *, empty=False):
    def retry_readonly_file(function, path, exc_info):
        error = exc_info[1]
        if os.name != 'nt' or function is not os.unlink or not isinstance(error, PermissionError):
            raise error
        # copy2 can carry the source's read-only flag into the new output.
        Path(path).chmod(stat.S_IWRITE)
        function(path)

    try:
        if empty:
            out.rmdir()
        else:
            shutil.rmtree(out, onerror=retry_readonly_file)
    except OSError as error:
        _warn_cleanup(out, error)


def export_inputs(skill_root, cases_path, output=None):
    data = json.loads(Path(cases_path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('fixture must be a JSON object')
    if not isinstance(data.get('instructions'), str) or not isinstance(data.get('cases'), list):
        raise ValueError('fixture requires instructions and cases')
    cases = data['cases']
    if not cases:
        raise ValueError('fixture requires at least one case')
    ids = [c.get('id') for c in cases if isinstance(c, dict)]
    if (len(ids) != len(cases) or not all(isinstance(i, str) and i.strip() for i in ids)
            or len(ids) != len(set(ids)) or not all(isinstance(c.get('input'), str) for c in cases)):
        raise ValueError('cases require unique string IDs and string inputs')
    if output is not None and os.name != 'nt':
        raise ValueError('explicit export publication requires Windows')
    root, files, platform = _load_resource_selector()(skill_root)
    if output is None:
        temp_root = Path(tempfile.gettempdir()).resolve()
        if temp_root.is_relative_to(root):
            raise ValueError('temporary directory is inside the source skill; configure an external temporary directory')
        out = Path(tempfile.mkdtemp(prefix='coding-team-eval-', dir=temp_root))
        try:
            _populate(out, root, files, platform, data['instructions'], cases)
        except BaseException:
            _discard_output(out)
            raise
        return out

    requested = Path(output)
    # Resolve ancestors, but don't follow an existing leaf link as an export destination.
    out = requested.resolve() if requested.name == '..' else requested.parent.resolve() / requested.name
    if out.is_relative_to(root):
        raise ValueError('export outside the skill to avoid recursive copies or accidental commits')
    if os.path.lexists(out):
        raise FileExistsError(f'export destination already exists: {out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.coding-team-eval-', dir=out.parent))
    try:
        staging = stage / 'export'
        staging.mkdir()
        _populate(staging, root, files, platform, data['instructions'], cases)
        # The sibling staging tree keeps the rename on one volume. Windows
        # rename refuses existing entries, even if one appeared during staging.
        staging.rename(out)
    except BaseException:
        _discard_output(stage)
        raise
    # Once published, only the empty staging parent belongs to cleanup.
    _discard_output(stage, empty=True)
    return out


def main():
    root = Path(__file__).absolute().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=root / 'tests/orchestration_cases_v2.json')
    parser.add_argument('--output', type=Path, help='new export directory (Windows only)')
    args = parser.parse_args()
    try:
        print(export_inputs(root, args.cases, args.output))
        return 0
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({'error': str(error)}))
        return 2


if __name__ == '__main__':
    # Keep the CLI path line UTF-8 even when Windows redirects stdout.
    if isinstance(sys.stdout, TextIOWrapper):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
