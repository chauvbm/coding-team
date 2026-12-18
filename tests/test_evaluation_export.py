import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import export_evaluation_inputs as exporter
from scripts import runtime_resources


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.root.mkdir()
        (self.root / 'LICENSE').write_text('runtime only')
        for name in runtime_resources.RESOURCE_PATHS:
            resource = self.root / name
            resource.parent.mkdir(exist_ok=True)
            resource.write_bytes((name + '\r\n').encode('utf-8'))
        for folder in ('references', 'scripts', 'agents', 'tests', 'evaluations'):
            (self.root / folder).mkdir(exist_ok=True)
            (self.root / folder / 'example.txt').write_text(folder)
        for name in ('scripts/private.py', 'references/internal.md', 'agents/other.yaml'):
            (self.root / name).write_bytes(b'SECRET_ORACLE')
        self.fixture = self.root / 'tests/cases.json'
        self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': [
            {'id': 'a', 'input': 'request', 'checks': {'SECRET_ORACLE': True}}]}))
        self.output = self.root.parent / 'export'

    def test_omits_oracles_and_results_but_preserves_required_resources(self):
        out = exporter.export_inputs(self.root, self.fixture, self.output)
        payload = json.loads((out / 'inputs/01.json').read_text())
        self.assertEqual(payload, {'instructions': 'decide', 'case': {'id': 'a', 'input': 'request'}})
        skill = out / 'skill'
        files = {path.relative_to(skill).as_posix(): path.read_bytes()
                 for path in skill.rglob('*') if path.is_file()}
        self.assertEqual(files, {name: (name + '\r\n').encode('utf-8')
                                 for name in runtime_resources.RESOURCE_PATHS})
        self.assertFalse((skill / 'tests').exists())
        self.assertFalse((skill / 'evaluations').exists())

    def test_exported_snapshot_can_export_again_without_git_or_license(self):
        for module in (exporter, runtime_resources):
            script = Path(module.__file__)
            shutil.copy2(script, self.root / 'scripts' / script.name)
        first = exporter.export_inputs(self.root, self.fixture, self.output)
        second = self.root.parent / 'again'
        result = subprocess.run(
            [sys.executable, '-B', str(first / 'skill/scripts/export_evaluation_inputs.py'),
             '--cases', str(self.fixture), '--output', str(second)],
            cwd=self.root.parent, env={**os.environ, 'PATH': ''}, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ('inputs/01.json', *('skill/' + name for name in runtime_resources.RESOURCE_PATHS)):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())
        self.assertFalse((second / 'skill/LICENSE').exists())

    def test_refuses_overwrite_and_in_tree_destination(self):
        self.output.mkdir()
        marker = self.output / 'keep'
        marker.write_text('preserve')
        with self.assertRaises(FileExistsError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertEqual(marker.read_text(), 'preserve')
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.root / 'recursive')

    def test_invalid_cases_are_rejected_before_output_creation(self):
        self.fixture.write_text(json.dumps({'instructions': 'decide', 'cases': [
            {'id': 'a', 'input': 'one'}, {'id': 'a', 'input': 'two'}]}))
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())

    def test_link_preflight_precedes_explicit_and_temporary_destinations(self):
        original = Path.lstat
        linked = (self.root / 'scripts/runtime_resources.py').resolve()

        def lstat(path):
            if path == linked:
                return mock.Mock(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with mock.patch.object(Path, 'lstat', lstat), \
                mock.patch.object(exporter.tempfile, 'mkdtemp') as create_temp:
            for output in (self.output, None):
                with self.assertRaisesRegex(ValueError, 'linked resource rejected: scripts/runtime_resources.py'):
                    exporter.export_inputs(self.root, self.fixture, output)
            create_temp.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_real_links_are_rejected_without_copy_or_output(self):
        external = self.root.parent / 'private.txt'
        external.write_text('private')
        link = self.root / 'scripts/check_model_profiles.py'
        link.unlink()
        try:
            link.symlink_to(external)
        except OSError as error:
            self.skipTest('Host cannot create symbolic links: ' + str(error))
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(external.read_text(), 'private')
        link.unlink()
        link.symlink_to(self.root / 'absent')
        with self.assertRaises(ValueError):
            exporter.export_inputs(self.root, self.fixture, self.output)
        self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()
