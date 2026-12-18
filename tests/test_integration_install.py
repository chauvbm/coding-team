import codecs
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import ct_install  # noqa: E402
import ct_platform  # noqa: E402
import ct_rules  # noqa: E402
from ct_roles import load_roles, render_all  # noqa: E402


def snapshot(root, exclude=()):
    """Every directory and file under root (files with sha256), skipping excluded trees."""
    root = Path(os.path.abspath(root))
    skip = {Path(os.path.abspath(item)) for item in exclude}
    result = {}
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = [n for n in dirnames if here / n not in skip]
        for name in dirnames:
            result[(here / name).relative_to(root).as_posix()] = 'dir'
        for name in filenames:
            path = here / name
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


class IntegrationInstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / 'home'
        self.project = self.tmp / 'project'
        self.home.mkdir()
        self.project.mkdir()
        self.env = {}

    def fresh_home(self, name):
        self.home = self.tmp / f'home-{name}'
        self.home.mkdir()

    def cfg(self, name):
        return ct_platform.load_platform(name)

    def paths(self, name, scope='user'):
        return ct_platform.target_paths(self.cfg(name), scope, self.env, self.home, self.project)

    def install(self, name, scope='user', **kwargs):
        plan = ct_install.build_plan(ROOT, self.cfg(name), scope=scope, env=self.env, home=self.home,
                                     project_dir=self.project, **kwargs)
        return ct_install.apply_plan(plan, dry_run=False, replace_unmanaged=False, overwrite_modified=False)

    def uninstall(self, name, scope='user'):
        return ct_install.uninstall(self.cfg(name), scope=scope, env=self.env, home=self.home,
                                    project_dir=self.project, dry_run=False, remove_modified=False)

    def plan(self, scope='user', **kwargs):
        return ct_install.build_plan(ROOT, self.cfg('codex'), scope=scope, env=self.env,
                                     home=self.home, project_dir=self.project, **kwargs)

    def recover(self):
        return ct_install.recover(self.cfg('codex'), scope='user', env=self.env, home=self.home)

    def test_full_cycle_each_platform(self):
        for name in ct_platform.PLATFORMS:
            with self.subTest(platform=name):
                self.fresh_home(name)
                cfg = self.cfg(name)
                paths = self.paths(name)
                state_dir = paths['state_file'].parent
                before = snapshot(self.tmp, exclude=[state_dir])
                # ancestors of the state directory necessarily remain once the lock exists
                keep = {p.relative_to(self.tmp).as_posix() for p in state_dir.parents
                        if self.tmp in p.parents}
                self.install(name)

                expected = render_all(load_roles(ROOT / 'agents/roles'), cfg)
                self.assertTrue(expected)
                for rel, data in expected:
                    self.assertEqual((paths['agents_dir'] / rel).read_bytes(), data, rel)
                self.assertFalse(paths['state_file'].exists())
                self.assertFalse(paths['global_rules_file'].exists())

                self.uninstall(name)
                after = snapshot(self.tmp, exclude=[state_dir])
                for key in keep:
                    after.pop(key, None)
                    before.pop(key, None)
                self.assertEqual(after, before)

    def test_user_install_removes_legacy_block_on_each_platform(self):
        block = b'<!-- coding-team-policy:start -->\r\nlegacy\r\n<!-- coding-team-policy:end -->'
        prefix = '# Hướng dẫn\r\n'.encode()
        suffix = b'\r\n<!-- graphify-global-policy:start -->\r\n'
        for platform in ct_platform.PLATFORMS:
            with self.subTest(platform=platform):
                self.fresh_home(platform)
                rules = self.paths(platform)['global_rules_file']
                rules.parent.mkdir(parents=True)
                rules.write_bytes(prefix + block + suffix)
                self.assertTrue(self.install(platform)['rules_removed'])
                self.assertEqual(rules.read_bytes(), prefix + suffix)
                self.uninstall(platform)
                self.assertEqual(rules.read_bytes(), prefix + suffix)

    def test_user_upgrade_removes_wide_legacy_block_and_preserves_other_rules(self):
        for platform in ct_platform.PLATFORMS:
            with self.subTest(platform=platform):
                self.fresh_home(platform)
                rules = self.paths(platform)['global_rules_file']
                rules.parent.mkdir(parents=True)
                before = codecs.BOM_UTF16_LE + '# H\u01b0\u1edbng d\u1eabn\r\n'.encode('utf-16-le')
                block = f'{ct_rules.START}\r\nlegacy\r\n{ct_rules.END}'.encode('utf-16-le')
                after = '\r\n<!-- personal rules -->\r\n'.encode('utf-16-le')
                rules.write_bytes(before + block + after)
                upgraded = self.install(platform)
                self.assertTrue(upgraded['rules_removed'])
                self.assertEqual(rules.read_bytes(), before + after)
                self.assertFalse(self.install(platform)['rules_removed'])
                self.assertEqual(rules.read_bytes(), before + after)

    def test_project_and_user_installs_coexist(self):
        for name in ct_platform.PLATFORMS:
            with self.subTest(platform=name):
                self.fresh_home(name)
                user = self.paths(name, 'user')
                proj = self.paths(name, 'project')
                self.install(name, 'user')
                self.install(name, 'project')
                um = user['skill_dir'] / ct_install.MANIFEST_NAME
                pm = proj['skill_dir'] / ct_install.MANIFEST_NAME
                self.assertTrue(um.is_file())
                self.assertTrue(pm.is_file())
                self.assertNotEqual(um, pm)
                user_snap = snapshot(user['skill_dir'])
                user_agents = snapshot(user['agents_dir'])
                self.uninstall(name, 'project')
                self.assertFalse(pm.exists())
                self.assertTrue(um.is_file())
                self.assertEqual(snapshot(user['skill_dir']), user_snap)
                self.assertEqual(snapshot(user['agents_dir']), user_agents)
                self.uninstall(name, 'user')

    def test_codex_manifests_share_native_state_without_legacy_registry(self):
        self.install('codex', 'project')
        self.assertFalse(self.paths('codex')['state_file'].exists())
        self.install('codex')
        paths = self.paths('codex')
        for scope in ('user', 'project'):
            manifest = self.paths('codex', scope)['skill_dir'] / ct_install.MANIFEST_NAME
            data = json.loads(manifest.read_bytes())
            self.assertNotIn('bridge_abi', data)
            self.assertNotIn('component', data)
            self.assertEqual(data['state_path'], paths['state_file'].resolve().as_posix())
            self.assertEqual(data['install_lock'], paths['lock_file'].resolve().as_posix())
        self.assertFalse((paths['state_file'].parent / 'external-installations.json').exists())

    def test_cli_upgrade_removes_only_unmodified_managed_helpers(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                self.fresh_home(str(corrupt))
                old = b'legacy managed runtime bytes\n'
                legacy_plan = self.plan()
                legacy_plan.files = [('skill_dir', 'SKILL.md', b'legacy instructions\n'),
                                     ('skill_dir', 'scripts/ct_external.py', old),
                                     ('skill_dir', 'scripts/ct_winjob.py', old)]
                ct_install.apply_plan(legacy_plan, dry_run=False)
                paths = self.paths('codex')
                skill = paths['skill_dir']
                manifest_path = skill / ct_install.MANIFEST_NAME
                manifest = json.loads(manifest_path.read_bytes())
                clean = skill / 'scripts/ct_external.py'
                edited = skill / 'scripts/ct_winjob.py'
                edited.write_bytes(b'user modified legacy helper\n')
                for key in ('bridge_abi', 'component'):
                    manifest.pop(key, None)
                manifest['external_abi'] = 1
                manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
                unmanaged = skill / 'personal-helper.py'
                unmanaged.write_bytes(b'personal bytes')
                legacy_paths = [paths['state_file'].parent / 'external-installations.json',
                                paths['state_file'].parent / 'external/v1/state.sqlite3']
                if corrupt:
                    for path in legacy_paths:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(b'not readable legacy state')
                before = snapshot(self.tmp)
                ct_install.apply_plan(self.plan(), dry_run=True)
                self.assertEqual(snapshot(self.tmp), before)
                result = self.install('codex')
                self.assertIn(clean.as_posix(), result['removed_stale'])
                self.assertIn(edited.as_posix(), result['kept_modified_stale'])
                self.assertFalse(clean.exists())
                self.assertEqual(edited.read_bytes(), b'user modified legacy helper\n')
                self.assertEqual(unmanaged.read_bytes(), b'personal bytes')
                for path in legacy_paths:
                    self.assertEqual(path.read_bytes() if path.exists() else None,
                                     b'not readable legacy state' if corrupt else None)

    def test_installer_does_not_read_legacy_policy_or_worker_database(self):
        paths = self.paths('codex')
        policy = paths['state_file']
        worker_db = policy.parent / 'cli-workers.sqlite3'
        policy.parent.mkdir(parents=True)
        policy.write_bytes(b'{malformed legacy policy')
        worker_db.write_bytes(b'existing worker data')
        real_read = Path.read_bytes

        def protect(path):
            if path in (policy, worker_db):
                self.fail(f'installer opened {path}')
            return real_read(path)

        with mock.patch.object(Path, 'read_bytes', protect):
            ct_install.preview(self.plan())
            self.install('codex')
            self.install('codex')
            self.uninstall('codex')
        self.assertEqual(policy.read_bytes(), b'{malformed legacy policy')
        self.assertEqual(worker_db.read_bytes(), b'existing worker data')

    def test_codex_installation_cannot_mutate_under_a_different_state_binding(self):
        original = self.paths('codex')
        self.install('codex')
        manifest = original['skill_dir'] / ct_install.MANIFEST_NAME
        before = manifest.read_bytes()
        self.env = {'CODEX_HOME': str(self.tmp / 'other-codex-config')}
        operations = {'install': lambda: self.install('codex'),
                      'uninstall': lambda: self.uninstall('codex'), 'recover': self.recover}
        for name, operation in operations.items():
            with self.subTest(operation=name):
                with self.assertRaisesRegex(ValueError, 'different Codex policy state'):
                    operation()
                self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(self.paths('codex')['state_file'].exists())
        self.assertFalse(original['state_file'].exists())

    def test_native_lock_is_held_through_staging_publication_and_recovery(self):
        paths = self.paths('codex')
        original_write = ct_install.atomic_write
        calls = []

        class Interrupted(BaseException):
            pass

        def check_lock(path, data):
            with self.assertRaises(TimeoutError), ct_install.locked(paths['state_file'], timeout=0):
                self.fail('native writer raced the installer')
            calls.append(Path(path))
            original_write(path, data)
            if Path(path) == paths['skill_dir'] / 'SKILL.md' and interrupt:
                raise Interrupted

        interrupt = True
        with mock.patch.object(ct_install, 'atomic_write', side_effect=check_lock):
            with self.assertRaises(Interrupted):
                self.install('codex')
            interrupt = False
            self.recover()
        self.assertTrue(calls)
        self.assertFalse(paths['state_file'].exists())

    def test_claude_code_install_holds_the_cli_worker_state_lock(self):
        paths = self.paths('claude-code')
        original_write = ct_install.atomic_write
        calls = []

        def check_lock(path, data):
            with self.assertRaises(TimeoutError), ct_install.locked(paths['state_file'], timeout=0):
                self.fail('CLI worker state writer raced the installer')
            calls.append(Path(path))
            original_write(path, data)

        with mock.patch.object(ct_install, 'atomic_write', side_effect=check_lock):
            self.install('claude-code')
        self.assertTrue(calls)
        self.assertFalse(paths['state_file'].exists())

    def test_upgrade_journal_restores_managed_files(self):
        self.install('codex')
        paths = self.paths('codex')
        skill = paths['skill_dir']
        legacy = skill / 'scripts/ct_external.py'
        old = b'legacy managed bytes\n'
        legacy.write_bytes(old)
        manifest = skill / ct_install.MANIFEST_NAME
        data = json.loads(manifest.read_bytes())
        data['files']['skill_dir']['scripts/ct_external.py'] = hashlib.sha256(old).hexdigest()
        manifest.write_text(json.dumps(data), encoding='utf-8')
        old_manifest = manifest.read_bytes()
        old_policy = b'legacy policy bytes'
        paths['state_file'].write_bytes(old_policy)
        rules = paths['global_rules_file']
        rules.write_bytes(b'user prefix\n' + ct_rules.START.encode() + b'\nlegacy\n'
                          + ct_rules.END.encode() + b'\nuser suffix\n')
        old_rules = rules.read_bytes()
        write = ct_install.atomic_write

        class Interrupted(BaseException):
            pass

        def interrupt(path, payload):
            if Path(path) == manifest:
                raise Interrupted
            write(path, payload)

        with mock.patch.object(ct_install, 'atomic_write', side_effect=interrupt):
            with self.assertRaises(Interrupted):
                self.install('codex')
        self.assertFalse(legacy.exists())
        self.assertEqual(rules.read_bytes(), b'user prefix\n\nuser suffix\n')
        report = self.recover()
        self.assertIn(legacy.as_posix(), report['restored'])
        self.assertIn(rules.as_posix(), report['restored'])
        self.assertEqual(legacy.read_bytes(), old)
        self.assertEqual(manifest.read_bytes(), old_manifest)
        self.assertEqual(paths['state_file'].read_bytes(), old_policy)
        self.assertEqual(rules.read_bytes(), old_rules)

    def test_recover_honors_old_journal_with_opaque_state_target(self):
        paths = self.paths('codex')
        state = paths['state_file']
        original, published = b'old policy bytes', b'new policy bytes'
        backup = paths['backup_root'] / 'legacy/state/state.json'
        backup.parent.mkdir(parents=True)
        backup.write_bytes(original)
        state.write_bytes(published)
        journal = {'schema_version': 1, 'operation': 'install', 'platform': 'codex', 'scope': 'user',
                   'state_path': state.resolve().as_posix(),
                   'install_lock': paths['lock_file'].resolve().as_posix(), 'created_dirs': [],
                   'targets': [{'path': state.as_posix(), 'existed': True, 'backup': backup.as_posix(),
                                'backup_sha256': hashlib.sha256(original).hexdigest(),
                                'new_sha256': hashlib.sha256(published).hexdigest()}]}
        paths['journal_file'].write_text(json.dumps(journal), encoding='utf-8')
        self.assertIn(state.as_posix(), self.recover()['restored'])
        self.assertEqual(state.read_bytes(), original)

    def test_legacy_uninstall_honors_manifest_rule_ownership(self):
        for created in (True, False):
            with self.subTest(created=created):
                self.fresh_home(str(created))
                paths = self.paths('codex')
                self.install('codex')
                rules = paths['global_rules_file']
                manifest_path = paths['skill_dir'] / ct_install.MANIFEST_NAME
                manifest = json.loads(manifest_path.read_bytes())
                manifest.update(rules_file=rules.as_posix(), rules_file_created=created)
                manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
                prefix = b'' if created else b'original\n\n'
                rules.write_bytes(prefix + ct_rules.START.encode() + b'\nlegacy\n' + ct_rules.END.encode() + b'\n')
                self.assertTrue(self.uninstall('codex')['rules_removed'])
                if created:
                    self.assertFalse(rules.exists())
                else:
                    self.assertEqual(rules.read_bytes(), b'original\n')

    def test_failed_publication_rolls_back_rules_and_manifest(self):
        self.install('codex')
        paths = self.paths('codex')
        rules = paths['global_rules_file']
        original = ct_rules.START.encode() + b'\nlegacy\n' + ct_rules.END.encode() + b'\r\nmine'
        rules.write_bytes(original)
        manifest = paths['skill_dir'] / ct_install.MANIFEST_NAME
        before = manifest.read_bytes()
        write = ct_install.atomic_write

        def fail_manifest(path, data):
            if path == manifest:
                self.assertEqual(rules.read_bytes(), b'\r\nmine')
                raise OSError('fixture manifest publication failure')
            write(path, data)

        with mock.patch.object(ct_install, 'atomic_write', side_effect=fail_manifest):
            with self.assertRaisesRegex(ct_install.InstallRolledBack, 'fixture manifest'):
                self.install('codex')
        self.assertEqual(rules.read_bytes(), original)
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(paths['journal_file'].exists())


if __name__ == '__main__':
    unittest.main()
