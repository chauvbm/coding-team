from contextlib import redirect_stdout
import hashlib
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import build_runtime_package as builder
from scripts import runtime_resources


RUNTIME_FILES = {'LICENSE', *runtime_resources.RESOURCE_PATHS}


class RuntimePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.root.mkdir()
        for name in RUNTIME_FILES:
            resource = self.root / name
            resource.parent.mkdir(exist_ok=True)
            resource.write_bytes((name + '\r\n').encode('utf-8'))
        for name in ('scripts', 'references', 'agents', 'tests', 'benchmarks', 'evaluations', 'graphify-out', '.git'):
            (self.root / name).mkdir(exist_ok=True)
            (self.root / name / 'marker.txt').write_text(name)
        for name in ('scripts/private.py', 'references/internal.md', 'agents/other.yaml'):
            (self.root / name).write_bytes(b'private')
        cache = self.root / 'scripts/__pycache__'
        cache.mkdir()
        (cache / 'ignore.pyc').write_bytes(b'cache')
        backups = self.root / 'scripts/backups'
        backups.mkdir()
        (backups / 'private.txt').write_text('do not distribute')
        self.out = self.root.parent / 'runtime.zip'

    def test_only_operational_resources_and_matching_manifest(self):
        builder.build_package(self.root, self.out)
        with zipfile.ZipFile(self.out) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {'coding-team/' + n for n in RUNTIME_FILES | {'runtime-package.json'}})
            manifest = json.loads(archive.read('coding-team/runtime-package.json'))
            self.assertIsNone(manifest['source_git_head'])
            self.assertEqual(set(manifest['files']), RUNTIME_FILES)
            for name, metadata in manifest['files'].items():
                data = archive.read('coding-team/' + name)
                self.assertEqual(data, (name + '\n').encode('utf-8'))
                self.assertEqual(metadata, {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})

    def test_extracted_package_can_be_rebuilt_without_git(self):
        for module in (builder, runtime_resources):
            script = Path(module.__file__)
            shutil.copy2(script, self.root / 'scripts' / script.name)
        with mock.patch.object(builder.subprocess, 'run', side_effect=FileNotFoundError('git')):
            builder.build_package(self.root, self.out)
        unpacked = self.root.parent / 'unpacked'
        with zipfile.ZipFile(self.out) as archive:
            archive.extractall(unpacked)
        rebuilt = self.root.parent / 'rebuilt.zip'
        result = subprocess.run(
            [sys.executable, '-B', str(unpacked / 'coding-team/scripts/build_runtime_package.py'),
             '--output', str(rebuilt)],
            cwd=self.root.parent, env={**os.environ, 'PATH': ''}, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with zipfile.ZipFile(self.out) as first, zipfile.ZipFile(rebuilt) as second:
            self.assertEqual({name: first.read(name) for name in first.namelist()},
                             {name: second.read(name) for name in second.namelist()})

    def test_existing_output_and_in_tree_output_are_preserved(self):
        self.out.write_bytes(b'keep')
        with self.assertRaises(FileExistsError): builder.build_package(self.root, self.out)
        self.assertEqual(self.out.read_bytes(), b'keep')
        with self.assertRaises(ValueError): builder.build_package(self.root, self.root / 'recursive.zip')

    def test_link_preflight_happens_before_output_allocation(self):
        target = (self.root / 'references').resolve()
        original = Path.lstat

        def lstat(path):
            if path == target:
                return mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with mock.patch.object(Path, 'lstat', lstat), mock.patch.object(builder.tempfile, 'mkdtemp') as allocate:
            with self.assertRaisesRegex(ValueError, 'linked resource rejected: references'):
                builder.build_package(self.root)
            allocate.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_delivery_cli_reports_missing_local_inventory(self):
        (self.root / 'tests/behavioral_cases.json').write_text(
            '{"instructions":"test", "cases":[]}', encoding='utf-8',
        )
        (self.root / 'scripts/runtime_resources.py').unlink()
        for name in ('build_runtime_package.py', 'export_evaluation_inputs.py'):
            with self.subTest(script=name):
                entry = self.root / 'scripts' / name
                shutil.copy2(Path(builder.__file__).with_name(name), entry)
                result = subprocess.run(
                    [sys.executable, '-B', str(entry), '--output', str(self.out)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('runtime_resources.py', json.loads(result.stdout)['error'])
                self.assertEqual(result.stderr, '')
                self.assertFalse(self.out.exists())

    def test_delivery_cli_checks_inventory_file_and_directory_before_loading(self):
        (self.root / 'tests/behavioral_cases.json').write_text(
            '{"instructions":"test", "cases":[]}', encoding='utf-8',
        )
        directory = (self.root / 'scripts').absolute()
        helper = directory / 'runtime_resources.py'
        original_lstat = Path.lstat
        for name in ('build_runtime_package.py', 'export_evaluation_inputs.py'):
            entry = directory / name
            shutil.copy2(Path(builder.__file__).with_name(name), entry)
            for target, mode, attributes in (
                (helper, stat.S_IFLNK, 0),
                (directory, stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
                (directory.parent, stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
            ):
                with self.subTest(script=name, target=target.name):
                    def lstat(path):
                        if path == target:
                            return mock.Mock(st_mode=mode, st_file_attributes=attributes)
                        return original_lstat(path)

                    stdout = StringIO()
                    with mock.patch.object(Path, 'lstat', lstat), \
                            mock.patch.object(importlib.util, 'spec_from_file_location') as load, \
                            mock.patch.object(sys, 'argv', [str(entry), '--output', str(self.out)]), \
                            redirect_stdout(stdout), self.assertRaises(SystemExit) as result:
                        runpy.run_path(str(entry), run_name='__main__')
                    load.assert_not_called()
                    self.assertEqual(result.exception.code, 2)
                    self.assertIn('linked resource rejected: ', json.loads(stdout.getvalue())['error'])
                    self.assertFalse(self.out.exists())

    def test_publication_failure_leaves_no_partial_file(self):
        with mock.patch.object(builder.os, 'link', side_effect=OSError('no hard links')):
            with self.assertRaises(OSError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.glob('.runtime-*.zip')), [])

    def test_real_broken_link_is_rejected_before_output(self):
        link = self.root / 'scripts/check_model_profiles.py'
        link.unlink()
        try: link.symlink_to(self.root / 'absent')
        except OSError as error: self.skipTest(str(error))
        with self.assertRaises(ValueError): builder.build_package(self.root, self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__': unittest.main()
