import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ct_storage

MODULE = Path(ct_storage.__file__)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.fixture = tempfile.TemporaryDirectory()
        self.addCleanup(self.fixture.cleanup)
        self.root = Path(self.fixture.name)
        self.state = self.root / 'custom state' / 'policy.json'

    def test_atomic_replace_failure_preserves_original_and_cleans_temp(self):
        ct_storage.atomic_write(self.state, b'original')
        with mock.patch.object(ct_storage.os, 'replace', side_effect=OSError('fixture replace failure')):
            with self.assertRaises(OSError):
                ct_storage.atomic_write(self.state, b'replacement')
        self.assertEqual(self.state.read_bytes(), b'original')
        self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])
        ct_storage.atomic_write(self.state, b'replacement')
        self.assertEqual(self.state.read_bytes(), b'replacement')

    def test_atomic_fsync_failure_preserves_original_and_cleans_temp(self):
        ct_storage.atomic_write(self.state, b'original')
        with mock.patch.object(ct_storage.os, 'fsync', side_effect=OSError('fixture fsync failure')):
            with self.assertRaises(OSError):
                ct_storage.atomic_write(self.state, b'replacement')
        self.assertEqual(self.state.read_bytes(), b'original')
        self.assertEqual(list(self.state.parent.glob('.*.tmp')), [])

    def start_lock_holder(self):
        ready = self.root / 'lock-ready'
        code = (
            'import importlib.util,pathlib,sys,time;'
            's=importlib.util.spec_from_file_location("ct_storage",sys.argv[1]);'
            'm=importlib.util.module_from_spec(s);s.loader.exec_module(m);'
            'lock=m.locked(sys.argv[2]);lock.__enter__();'
            'pathlib.Path(sys.argv[3]).write_text("ready");time.sleep(30)'
        )
        process = subprocess.Popen([sys.executable, '-c', code, str(MODULE), str(self.state), str(ready)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def cleanup():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 10
        while not ready.exists():
            if process.poll() is not None:
                self.fail('lock holder failed: ' + process.communicate()[1])
            if time.monotonic() >= deadline:
                self.fail('lock holder startup timeout')
            time.sleep(.02)
        return process

    def test_os_lock_timeout_and_process_exit_release(self):
        ct_storage.atomic_write(self.state, b'{}')
        process = self.start_lock_holder()
        with self.assertRaises(TimeoutError):
            with ct_storage.locked(self.state, timeout=.08):
                self.fail('another process owns the lock')
        process.kill()
        process.communicate(timeout=10)
        with ct_storage.locked(self.state, timeout=1):
            pass
        self.assertTrue(Path(str(self.state) + '.lock').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows byte-range locks')
    def test_empty_lock_file_is_initialized_only_after_acquisition(self):
        import msvcrt

        lock_file = self.state.with_name(self.state.name + '.lock')
        lock_file.parent.mkdir()
        with lock_file.open('a+b') as owner:
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                with self.assertRaises(TimeoutError):
                    with ct_storage.locked(self.state, timeout=.08):
                        self.fail('another handle owns the first byte')
                self.assertEqual(lock_file.stat().st_size, 0)
            finally:
                owner.seek(0)
                msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)

        with ct_storage.locked(self.state, timeout=1):
            self.assertEqual(lock_file.stat().st_size, 1)
        self.assertEqual(lock_file.read_bytes(), b'0')

    def test_os_lock_released_when_body_raises(self):
        with self.assertRaises(RuntimeError):
            with ct_storage.locked(self.state):
                raise RuntimeError('fixture')
        with ct_storage.locked(self.state, timeout=.1):
            pass

    def test_lock_rejects_a_reparse_entry_before_opening_it(self):
        lock_file = self.state.with_name(self.state.name + '.lock')
        lock_file.parent.mkdir()
        lock_file.touch()
        lstat = Path.lstat

        def inspect(path):
            if path == lock_file:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
            return lstat(path)

        with mock.patch.object(Path, 'lstat', inspect):
            with self.assertRaises(ct_storage.LinkedPathError):
                with ct_storage.locked(self.state):
                    self.fail('work ran with an unsafe lock path')
        self.assertEqual(lock_file.read_bytes(), b'')

    def test_lock_sidecar_preserves_path_components(self):
        path = self.root / 'custom state' / '..' / 'policy.json'
        self.assertEqual(ct_storage.lock_path(path), path.with_name('policy.json.lock'))

    def make_link(self, link, real):
        """Junction on Windows (no privilege needed), symlink elsewhere; skip if neither works."""
        link = Path(link)
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(real)],
                                    capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest('junctions unavailable: ' + result.stderr)
            self.addCleanup(lambda: subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True))
            return
        try:
            os.symlink(real, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')

    def test_reject_links_symlink_ancestor(self):
        real = self.root / 'real'
        real.mkdir()
        self.make_link(self.root / 'link', real)
        with self.assertRaises(ct_storage.LinkedPathError):
            ct_storage.reject_links(self.root / 'link' / 'file.txt', self.root)

    def test_reject_links_junction_ancestor(self):
        if os.name != 'nt':
            self.skipTest('Windows only')
        real = self.root / 'real'
        (real / 'sub').mkdir(parents=True)
        self.make_link(self.root / 'jn', real)
        with self.assertRaises(ct_storage.LinkedPathError):
            ct_storage.reject_links(self.root / 'jn' / 'sub' / 'file.txt', self.root)

    def test_reject_links_linked_path_itself(self):
        real = self.root / 'real'
        real.mkdir()
        self.make_link(self.root / 'link', real)
        with self.assertRaises(ct_storage.LinkedPathError):
            ct_storage.reject_links(self.root / 'link', self.root)

    def test_reject_links_linked_stop_at(self):
        real = self.root / 'real'
        (real / 'sub').mkdir(parents=True)
        self.make_link(self.root / 'link', real)
        with self.assertRaises(ct_storage.LinkedPathError):
            ct_storage.reject_links(self.root / 'link' / 'sub' / 'f.txt', self.root / 'link')

    def test_reject_links_path_not_under_stop_at(self):
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaises(ct_storage.LinkedPathError):
            ct_storage.reject_links(other / 'f.txt', self.root / 'elsewhere')

    def test_reject_links_accepts_plain_and_missing_paths(self):
        plain = self.root / 'a' / 'b'
        plain.mkdir(parents=True)
        (plain / 'f.txt').write_text('x')
        ct_storage.reject_links(plain / 'f.txt', self.root)
        ct_storage.reject_links(self.root / 'a' / 'missing' / 'deep' / 'f.txt', self.root)
        ct_storage.reject_links(self.root, self.root)


if __name__ == '__main__':
    unittest.main()
