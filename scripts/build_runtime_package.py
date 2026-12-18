"""Build a runtime-only skill ZIP without installing or changing configuration."""
import argparse
import hashlib
from importlib.machinery import SourceFileLoader
import importlib.util
from io import BytesIO, RawIOBase, TextIOWrapper
import json
import os
from pathlib import Path
import re
import stat
import sys
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).absolute().parents[1]
TEXT = {'.py', '.md', '.json', '.yaml', '.yml', '.txt'}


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


def source_revision(root):
    try:
        top = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                             capture_output=True, timeout=5)
        if top.returncode:
            return None
        # Git for Windows emits UTF-8 paths even on a different Windows code page.
        checkout = Path(top.stdout.rstrip(b'\r\n').decode('utf-8'))
        if not checkout.is_absolute() or not checkout.samefile(root):
            return None
        run = subprocess.run(['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD'],
                             capture_output=True, timeout=5)
        if run.returncode:
            return None
        oid = run.stdout.rstrip(b'\r\n')
        if len(oid) not in (40, 64) or not re.fullmatch(rb'[0-9a-fA-F]+', oid):
            return None
        return oid.decode('ascii')
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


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


def resources(source_root, platform=None):
    root, files, _ = _load_resource_selector()(source_root, include_license=True, platform=platform)
    return root, files


def build_package(source_root=ROOT, output=None, platform=None):
    """Package runtime resources for all platforms or one specified platform."""
    root, files, platform = _load_resource_selector()(source_root, include_license=True, platform=platform)
    payloads = {}
    for path in files:
        data = path.read_bytes()
        if path.name == 'LICENSE' or path.suffix in TEXT:
            data = data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')
        payloads[path.relative_to(root).as_posix()] = data
    manifest = {'schema_version': 1, 'source_git_head': source_revision(root),
                'source_kind': 'working_tree', 'text_encoding': 'UTF-8/LF', 'platform': platform,
                'files': {name: {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
                          for name, data in payloads.items()}}
    default_dir = None
    if output is None:
        if Path(tempfile.gettempdir()).resolve().is_relative_to(root):
            raise ValueError('temporary directory is inside the source project; specify an external output')
        default_dir = Path(tempfile.mkdtemp(prefix='coding-team-runtime-'))
        destination = default_dir / 'coding-team.zip'
    else:
        destination = Path(output).absolute()
        if destination.resolve().is_relative_to(root):
            raise ValueError('output must be outside the source project')
    temporary = None
    published = False
    try:
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('output already exists')
        fd, name = tempfile.mkstemp(prefix='.runtime-', suffix='.zip', dir=destination.parent)
        temporary = Path(name)
        with os.fdopen(fd, 'w+b') as stream:
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, data in payloads.items():
                    archive.writestr('coding-team/' + name, data)
                archive.writestr('coding-team/runtime-package.json',
                                 json.dumps(manifest, indent=2).encode('utf-8') + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        # Same-directory hard-link publication is atomic and refuses an existing name.
        os.link(temporary, destination)
        published = True
        return destination
    finally:
        # Cleanup cannot change the publication outcome or mask its error.
        cleanup_path = temporary
        try:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if default_dir is not None and not published:
                cleanup_path = default_dir
                default_dir.rmdir()
        except OSError as error:
            _warn_cleanup(cleanup_path, error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--platform', help='limit platform-specific files (default: source bundle scope, or all platforms)')
    args = parser.parse_args()
    try:
        print(build_package(output=args.output, platform=args.platform))
        return 0
    except (OSError, ValueError, UnicodeError) as error:
        print(json.dumps({'error': str(error)}))
        return 2


if __name__ == '__main__':
    # Keep the CLI path line UTF-8 even when Windows redirects stdout.
    if isinstance(sys.stdout, TextIOWrapper):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
