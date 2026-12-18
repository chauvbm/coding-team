"""Ledger regression tests; all persistent writes are temporary fixtures."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HELPER = Path(__file__).resolve().parents[1] / 'scripts' / 'task_ledger.py'
SPEC = importlib.util.spec_from_file_location('task_ledger', HELPER)
ledger = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ledger)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = tempfile.TemporaryDirectory()
        self.addCleanup(self.fixture.cleanup)
        self.root = Path(self.fixture.name).resolve()
        self.path = self.root / 'ledger.json'

    def test_running_installed_copy_leaves_no_bytecode(self):
        scripts = self.root / 'skill' / 'scripts'
        scripts.mkdir(parents=True)
        for name in ('task_ledger.py', 'ct_storage.py'):
            (scripts / name).write_bytes((HELPER.parent / name).read_bytes())
        env = {key: value for key, value in os.environ.items() if key != 'PYTHONDONTWRITEBYTECODE'}
        result = subprocess.run([sys.executable, str(scripts / 'task_ledger.py'), '--help'], env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((scripts / '__pycache__').exists())

    def test_read_json_accepts_a_utf8_bom(self):
        record = {'task_id': 'task', 'prompt': 'Ki\u1ec3m tra'}
        self.path.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8-sig')
        self.assertEqual(ledger.read_json(self.path), record)

    def initial(self, gated=False):
        return {'schema_version': 1, 'task_id': 'task', 'project_root': str(self.root),
                'operating_state': 'ACTIVE',
                'baseline': {'level': 'L2', 'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1',
                             'gated': gated, 'scopes': ['all'], 'acceptance': ['meaningful behavior'],
                             'writers': ['writer'], 'required_reviews': [
                                 {'role': role, 'reviewer': role.lower(), 'scope': 'all'}
                                 for role in ('Architect', 'Developer', 'QA')] if gated else []},
                'counters': {**{k: {'reserved': 0, 'used': 0} for k in ledger.COUNTERS},
                             'defects': {}, 'recoveries': {}},
                'issues': [], 'reviews': [], 'transfers': [], 'work_items': [], 'continuation': None,
                'review_deadlines': {}}

    def start(self, gated=False):
        ledger.initialize(self.path, self.initial(gated))
        return ledger.read_json(self.path)

    def fixture_readiness(self, state):
        # Older structural tests author raw reviews in memory instead of using a
        # recording transaction. Model that transaction's binding explicitly.
        candidate = copy.deepcopy(state)
        unbound = [r for r in candidate['reviews'] if 'freshness' not in r]
        ledger.bind_new_reviews({**candidate, 'reviews': unbound}, ledger_path=self.path)
        previous = ledger.read_json(self.path) if self.path.exists() else None
        if any(len(candidate[k]) > len((previous or {}).get(k, ())) for k in ('reviews', 'transfers')):
            candidate['revision'] += 1
            ledger.event(candidate, 'update', 'fixture', previous, ledger_path=self.path)
        return ledger.readiness(candidate, self.path)

    def review(self, state, role='FinalQA', person='qa', **extra):
        review = {'id': 'review-' + str(len(state['reviews'])), 'reviewer': person,
                  'role': role, 'scope': 'all', 'spec': state['baseline']['spec'],
                  'plan': state['baseline']['plan'], 'snapshot': state['baseline']['snapshot'],
                  'verdict': 'APPROVED', 'evidence': 'observed targeted check',
                  'directly_verified': True, 'issues': [], 'verified_at': '2026-10-31T10:00:00+00:00'}
        review.update(extra)
        state['reviews'].append(review)
        return review

    def material(self, state):
        state['issues'].append({'id': 'bug', 'scope': 'all', 'severity': 'MAJOR', 'status': 'OPEN',
                                'closure_criteria': 'reproduce then verify repair', 'aliases': [],
                                'originators': [{'reviewer': 'original', 'statement': 'original dissent'}]})

    def save_legacy_roleless_writer(self, state):
        legacy = copy.deepcopy(state)
        legacy.update(revision=0, audit=[])
        ledger.event(legacy, 'init', 'legacy roleless originator')
        ledger.bind_new_reviews(legacy, ledger_path=self.path)
        ledger.save(self.path, legacy)
        return ledger.readiness(legacy, self.path)

    def transfer(self, state):
        state['review_deadlines']['QA/all'] = {'reviewer': 'original', 'role': 'QA',
                                               'scope': 'all', 'at': '2026-10-31T10:01:00+00:00'}
        for key in ('recovery_total',):
            state['counters'][key] = {'reserved': 1, 'used': 1}
        state['counters']['recoveries']['QA/all'] = {'reserved': 1, 'used': 1}
        state['transfers'].append({'id': 'replacement', 'role': 'QA', 'scope': 'all',
                                   'from': 'original', 'to': 'successor', 'reason': 'original unavailable at deadline',
                                   'unavailable': True, 'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1',
                                   'recovery_key': 'QA/all', 'attempt': 1})

    def test_missing_final_qa_and_false_pass(self):
        state = self.start()
        state['operating_state'] = 'PASS'
        state['gate'] = 'PASS'  # caller claims never supply readiness
        result = self.fixture_readiness(state)
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertIn('missing independent final QA: all', result['blockers'])

    def test_quota_pause_blocks_even_otherwise_ready_delivery(self):
        state = self.start()
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        state['operating_state'] = 'PAUSED'
        self.assertEqual(self.fixture_readiness(state)['gate'], 'HOLD')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_ready_auto_and_gated_current_independent_approvals(self):
        for gated in (False, True):
            with self.subTest(gated=gated):
                state = self.initial(gated)
                state.update(revision=0, audit=[])
                ledger.event(state, 'init', 'fixture')
                for role in (('Architect', 'Developer', 'QA') if gated else ()):
                    self.review(state, role, role.lower())
                self.review(state)
                self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_gated_core_roles_cannot_share_one_declared_identity(self):
        state = self.initial(True)
        for request in state['baseline']['required_reviews']:
            request['reviewer'] = 'same-person'
        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(state, role, 'same-person')
        with self.assertRaisesRegex(ValueError, 'distinct identities'):
            ledger.initialize(self.path, state)
        self.assertFalse(self.path.exists())

    def test_unfinished_required_work_blocks_delivery_only(self):
        state = self.start()
        self.review(state)
        for status in ('PENDING', 'ACTIVE', 'DONE', 'CANCELLED'):
            state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': ['a.py'], 'status': status}]
            result = self.fixture_readiness(state)
            self.assertEqual(result['gate'], 'PASS')
            self.assertEqual(result['delivery'], 'PASS' if status == 'DONE' else 'HOLD')
        state['work_items'][0]['required'] = False
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_required_work_cannot_be_deleted_or_cancelled_to_evade_completion(self):
        state = self.start()
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': ['a.py'], 'status': 'ACTIVE'}]
        ledger.update(self.path, state, 0, 'assign')
        state = ledger.read_json(self.path)
        for change in ('delete', 'optional', 'cancel', 'changed_acceptance'):
            candidate = copy.deepcopy(state)
            work = candidate['work_items'][0]
            if change == 'delete': candidate['work_items'] = []
            elif change == 'optional': work['required'] = False
            else:
                work['status'] = 'CANCELLED'
                if change == 'changed_acceptance':
                    work['cancellation'] = {'reason': 'scope removed', 'authority': 'user request U1',
                        'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1', 'acceptance_unchanged': False}
            before = self.path.read_bytes()
            with self.subTest(change=change), self.assertRaises(ValueError):
                ledger.update(self.path, candidate, 1, 'invalid cancellation')
            self.assertEqual(self.path.read_bytes(), before)
        state['work_items'][0].update(status='CANCELLED', cancellation={
            'reason': 'duplicate investigation not needed', 'authority': 'user request U1',
            'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1', 'acceptance_unchanged': True})
        ledger.update(self.path, state, 1, 'record cancellation claim')
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['audit'][-1]['work_states'], saved['work_items'])

    def test_new_and_changed_cancellations_need_a_real_acceptance_revision(self):
        state = self.initial(gated=True)
        state['baseline']['acceptance'].append('another criterion')
        work = {'id': 'job', 'owner': 'writer', 'files': [], 'status': 'ACTIVE'}
        state['work_items'] = [work]
        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(state, role, role.lower())
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        before = self.path.read_bytes()

        def cancelled(candidate, item):
            baseline = candidate['baseline']
            return {**item, 'status': 'CANCELLED', 'cancellation': {
                'reason': 'scope removed', 'authority': 'user request U1',
                'acceptance_unchanged': False,
                **{key: baseline[key] for key in ('spec', 'plan', 'snapshot')}}}

        for new_item in (False, True):
            for change in ('same tuple', 'relabel only', 'reformatted criteria'):
                candidate = copy.deepcopy(state)
                if change != 'same tuple':
                    candidate['baseline']['plan'] = 'p2'
                if change == 'reformatted criteria':
                    candidate['baseline']['acceptance'] = [
                        ' another criterion ', 'meaningful  behavior', 'another criterion']
                if new_item:
                    candidate['work_items'].append(cancelled(candidate, {**work, 'id': 'new'}))
                else:
                    candidate['work_items'][0] = cancelled(candidate, work)
                with self.subTest(new_item=new_item, change=change):
                    with self.assertRaisesRegex(ValueError, 'fresh baseline and revised acceptance'):
                        ledger.update(self.path, candidate, 0, 'invalid cancellation')
                    self.assertEqual(self.path.read_bytes(), before)

        candidate = copy.deepcopy(state)
        candidate['baseline'].update(plan='p2', acceptance=['revised observable behavior'])
        candidate['work_items'] = [cancelled(candidate, work), cancelled(candidate, {**work, 'id': 'new'})]
        result = ledger.update(self.path, candidate, 0, 'acceptance changed under user authority')
        self.assertEqual((result['gate'], result['delivery']), ('HOLD', 'HOLD'))
        candidate = ledger.read_json(self.path)
        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(candidate, role, role.lower())
        result = ledger.update(self.path, candidate, 1, 'approve revised acceptance')
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))
        self.assertEqual(ledger.read_json(self.path)['reviews'][:4], state['reviews'])

    def start_acceptance_changing_cancellation(self):
        state = self.initial(gated=True)
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': [], 'status': 'ACTIVE'}]
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        state['baseline'].update(plan='revised-plan', acceptance=['retain export', 'retain help'])
        state['work_items'][0].update(status='CANCELLED', cancellation={
            'reason': 'remove optional report from acceptance', 'authority': 'scope approval U1',
            'acceptance_unchanged': False, 'spec': 's1', 'plan': 'revised-plan', 'snapshot': 'tree1'})
        ledger.update(self.path, state, 0, 'record revised acceptance decision')
        return ledger.read_json(self.path)

    def test_cancellation_reattestation_during_and_after_snapshot_rollover(self):
        original = self.start_acceptance_changing_cancellation()
        for later, snapshot in ((False, 'tree2'), (True, 'tree3')):
            with self.subTest(later=later):
                state = ledger.read_json(self.path)
                for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
                    self.review(state, role, role.lower())
                result = ledger.update(self.path, state, state['revision'], 'verify recorded acceptance')
                self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))

                state = ledger.read_json(self.path)
                state['baseline'].update(snapshot=snapshot,
                                         acceptance=[' retain  help ', 'retain export', 'retain export'])
                if later:
                    result = ledger.update(self.path, state, state['revision'], 'roll snapshot first')
                    self.assertIn('unfinished required work: job; reaffirm cancellation for the current baseline',
                                  result['blockers'])
                    state = ledger.read_json(self.path)
                reviews = copy.deepcopy(state['reviews'])
                audit = copy.deepcopy(state['audit'])
                state['work_items'][0]['cancellation']['snapshot'] = snapshot
                result = ledger.update(self.path, state, state['revision'], 're-attest unchanged cancellation')
                self.assertEqual((result['gate'], result['delivery']), ('HOLD', 'HOLD'))
                self.assertFalse(any(message.startswith('unfinished required work: job')
                                     for message in result['blockers']))
                saved = ledger.read_json(self.path)
                self.assertEqual(saved['audit'][:-1], audit)
                self.assertEqual(saved['audit'][:len(original['audit'])], original['audit'])
                self.assertEqual(saved['reviews'], reviews)
                self.assertEqual(saved['audit'][-1]['work_states'], saved['work_items'])

        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(saved, role, role.lower())
        result = ledger.update(self.path, saved, saved['revision'], 'verify current version only')
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))

    def test_cancellation_reattestation_rejects_changed_or_unproven_decision(self):
        original = self.start_acceptance_changing_cancellation()
        for change in ('criteria', 'reason', 'authority', 'flag', 'missing proof', 'invalid original criteria'):
            state = copy.deepcopy(original)
            if change == 'missing proof':
                del state['audit'][-1]['work_states']
            elif change == 'invalid original criteria':
                state['audit'][0]['baseline']['acceptance'] = state['baseline']['acceptance']
            # Legacy or hand-authored audit evidence cannot prove the decision.
            self.path.write_text(json.dumps(state), encoding='utf-8')
            before = self.path.read_bytes()
            state['baseline']['snapshot'] = 'tree2'
            cancellation = state['work_items'][0]['cancellation']
            cancellation['snapshot'] = 'tree2'
            if change == 'criteria':
                state['baseline']['acceptance'] = ['different meaningful behavior']
            elif change in ('reason', 'authority'):
                cancellation[change] = 'rewritten'
            elif change == 'flag':
                cancellation['acceptance_unchanged'] = True
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'cancellation'):
                ledger.update(self.path, state, state['revision'], 'invalid re-attestation')
            self.assertEqual(self.path.read_bytes(), before)

    def test_new_cancellation_evidence_is_required_without_rejecting_legacy_reads(self):
        state = self.initial()
        work = {'id': 'job', 'owner': 'writer', 'files': [], 'status': 'CANCELLED'}
        state['work_items'] = [work]
        with self.assertRaisesRegex(ValueError, 'current cancellation evidence'):
            ledger.initialize(self.path, state)
        work['cancellation'] = {'reason': 'duplicate', 'authority': 'user request U1',
                               'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1',
                               'acceptance_unchanged': False}
        with self.assertRaisesRegex(ValueError, 'revised acceptance criteria'):
            ledger.initialize(self.path, state)
        work['cancellation']['acceptance_unchanged'] = True
        self.review(state)
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')

        legacy = ledger.read_json(self.path)
        del legacy['work_items'][0]['cancellation']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        result = ledger.update(self.path, legacy, 0, 'preserve unchanged legacy cancellation')
        self.assertTrue(result['valid'])
        self.assertIn('unfinished required work: job', result['blockers'])
        candidate = ledger.read_json(self.path)
        candidate['work_items'].append({**work, 'id': 'new'})
        self.review(candidate)
        result = ledger.update(self.path, candidate, 1, 'add unchanged-acceptance cancellation')
        self.assertEqual(result['blockers'], ['unfinished required work: job'])
        candidate = ledger.read_json(self.path)
        candidate['work_items'].append({**work, 'id': 'missing', 'required': False})
        del candidate['work_items'][-1]['cancellation']
        with self.assertRaisesRegex(ValueError, 'current cancellation evidence'):
            ledger.update(self.path, candidate, 2, 'add optional cancellation without evidence')

    def test_cancellation_requires_reaffirmation_after_snapshot_change(self):
        state = self.start()
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': [], 'status': 'CANCELLED',
                               'cancellation': {'reason': 'duplication', 'authority': 'user request',
                                                'spec': 's1', 'plan': 'p1', 'snapshot': 'tree1',
                                                'acceptance_unchanged': True}}]
        self.review(state)
        self.assertEqual(ledger.update(self.path, state, 0, 'record cancellation')['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state)
        report = ledger.update(self.path, state, 1, 'verify new snapshot')
        self.assertEqual(report['delivery'], 'HOLD')
        self.assertIn('unfinished required work: job; reaffirm cancellation for the current baseline',
                      report['blockers'])
        state = ledger.read_json(self.path)
        state['work_items'][0]['cancellation']['snapshot'] = 'tree2'
        self.assertEqual(ledger.update(self.path, state, 2, 'reaffirm cancellation')['delivery'], 'PASS')

    def test_final_qa_rejection_cannot_be_hidden_by_another_reviewer(self):
        state = self.start()
        self.review(state, person='qa-a', verdict='REJECTED')
        self.review(state, person='qa-b')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, person='qa-a', snapshot='old')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, person='qa-a', directly_verified=False)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, person='qa-a')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_final_qa_transfer_requires_current_independent_direct_successor(self):
        state = self.start()
        self.review(state, person='original', verdict='REJECTED')
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = 'FinalQA'
        state['transfers'][0]['role'] = 'FinalQA'
        self.review(state, person='successor')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        state['reviews'][-1]['verified_at'] = '2026-10-31T10:02:00+00:00'
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        state['reviews'][-1]['verified_at'] = '2026-10-31T10:00:00+00:00'
        state['baseline']['writers'].append('successor')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_final_dissent_survives_rollovers_until_bound_current_confirmation(self):
        for role, verification in (('FinalQA', 'independent_final_qa'), ('SelfCheck', 'self_check')):
            with self.subTest(role=role):
                self.path = self.root / (role + '.json')
                state = self.initial()
                state['baseline']['verification'] = verification
                self.review(state, role, 'originator', verdict='REJECTED')
                self.review(state, role, 'irrelevant-import', verdict='REJECTED', snapshot='tree2')
                self.review(state, role, 'settled', verdict='REJECTED')
                self.review(state, role, 'settled')
                ledger.initialize(self.path, state)

                for revision, snapshot in enumerate(('tree2', 'tree3')):
                    state = ledger.read_json(self.path)
                    state['baseline']['snapshot'] = snapshot
                    self.review(state, role, 'generic-reviewer')
                    self.review(state, role, 'late-stale-import', verdict='REJECTED', snapshot='tree1')
                    result = ledger.update(self.path, state, revision, 'update snapshot with generic review')
                    self.assertEqual(result['blockers'], ['unresolved final verification rejection: originator/all'])

                state = ledger.read_json(self.path)
                indirect = self.review(state, role, 'originator', directly_verified=False)
                result = ledger.mutate(self.path, 'record-review', 2, 'report indirect result', indirect)
                self.assertIn('unresolved final verification rejection: originator/all', result['blockers'])
                state = ledger.read_json(self.path)
                direct = self.review(state, role, 'originator')
                result = ledger.mutate(self.path, 'record-review', 3, 'originator verifies latest snapshot', direct)
                self.assertEqual(result['delivery'], 'PASS')

                state = ledger.read_json(self.path)
                state['baseline']['snapshot'] = 'tree4'
                self.review(state, role, 'generic-reviewer')
                result = ledger.update(self.path, state, 4, 'roll forward after actual resolution')
                self.assertEqual(result['delivery'], 'PASS')

    def test_outgoing_confirmation_with_changed_content_carries_rejection(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'reviewed content')
        state = self.initial()
        state['delivery_files'] = ['result.txt']
        rejection = self.review(state, person='originator', verdict='REJECTED')
        self.review(state, person='originator')
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')

        deliverable.write_bytes(b'changed after the confirmation')
        state = ledger.read_json(self.path)
        blocker = 'unresolved final verification rejection: originator/all'
        self.assertIn(blocker, ledger.readiness(state, self.path)['blockers'])
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='generic-reviewer')
        self.assertEqual(ledger.update(self.path, state, 0, 'roll after declared content changes')['blockers'],
                         [blocker])

        state = ledger.read_json(self.path)
        self.assertEqual(state['audit'][-1]['final_dissent_carried'], [rejection['id']])
        fresh = self.review(state, person='originator')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'originator checks current bytes', fresh)['delivery'],
                         'PASS')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        self.review(state, person='generic-reviewer')
        self.assertEqual(ledger.update(self.path, state, 2, 'roll after a fresh confirmation')['delivery'], 'PASS')
        self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])

    def test_legacy_responsibility_repair_carries_outgoing_stale_dissent(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'reviewed content')
        state = self.initial(gated=True)
        state['delivery_files'] = ['result.txt']
        for role in ('Architect', 'Developer', 'QA'):
            self.review(state, role, role.lower())
        rejection = self.review(state, person='originator', verdict='REJECTED')
        self.review(state, person='originator')
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')

        old = ledger.read_json(self.path)
        for request in old['baseline']['required_reviews']:
            request['reviewer'] = 'legacy-duplicate'
        self.path.write_text(json.dumps(old), encoding='utf-8')
        deliverable.write_bytes(b'changed after the confirmation')
        ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'fix legacy duplicate assignments',
                                       self.root / 'original.json')
        current = ledger.read_json(self.path)
        self.assertEqual(current['audit'][-1]['final_dissent_carried'], [rejection['id']])
        for role in ('Architect', 'Developer', 'QA'):
            self.review(current, role, role.lower())
        self.review(current, person='generic-reviewer')
        self.assertEqual(ledger.update(self.path, current, 1, 'review corrected assignments')['blockers'],
                         ['unresolved final verification rejection: originator/all'])

    def test_carried_final_rejection_requires_reassessment_after_current_scoped_transfer(self):
        state = self.initial()
        self.review(state, 'FinalQA', 'original', verdict='REJECTED')
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, 'FinalQA', 'successor')
        self.assertIn('unresolved final verification rejection: original/all',
                      ledger.update(self.path, state, 0, 'roll forward')['blockers'])

        state = ledger.read_json(self.path)
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = 'FinalQA'
        state['transfers'][0].update(role='FinalQA', snapshot='tree2')
        self.review(state, 'FinalQA', 'generic-reviewer')
        result = ledger.update(self.path, state, 1, 'appoint scoped replacement')
        self.assertIn('unresolved final verification rejection: original/all', result['blockers'])
        state = ledger.read_json(self.path)
        successor = self.review(state, 'FinalQA', 'successor')
        result = ledger.mutate(self.path, 'record-review', 2, 'reassess original rejection', successor)
        self.assertEqual(result['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        self.review(state, 'FinalQA', 'generic-reviewer')
        self.assertEqual(ledger.update(self.path, state, 3, 'roll forward after successor confirmed')['delivery'],
                         'PASS')

    def test_outstanding_final_handoff_retains_authority_across_snapshots(self):
        for role in ('FinalQA', 'SelfCheck'):
            with self.subTest(role=role):
                self.path = self.root / (role + '.json')
                state = self.initial()
                state['baseline']['scopes'].append('other')
                if role == 'SelfCheck':
                    state['baseline']['verification'] = 'self_check'
                state['delivery_files'] = ['result.txt']
                deliverable = self.root / 'result.txt'
                deliverable.write_bytes(b'first content')
                rejection = self.review(state, role, 'original', verdict='REJECTED')
                self.review(state, role, 'successor')
                ledger.initialize(self.path, state)
                state = ledger.read_json(self.path)
                self.transfer(state)
                state['review_deadlines']['QA/all']['role'] = role
                state['transfers'][0]['role'] = role
                state['counters']['recoveries']['QA/all']['used'] = 0
                state['counters']['recovery_total']['used'] = 0
                ledger.update(self.path, state, 0, 'record bounded handoff')
                ledger.mutate(self.path, 'consume-budget', 1, 'authorize the attempt on the outgoing snapshot',
                              counter_name='recoveries', key='QA/all', phase='use')
                blocker = 'unresolved final verification rejection: original/all'
                for snapshot in ('tree2', 'tree3'):
                    state = ledger.read_json(self.path)
                    state['baseline']['snapshot'] = snapshot
                    self.review(state, role, 'generic-reviewer')
                    self.review(state, role, 'generic-reviewer', scope='other')
                    result = ledger.update(self.path, state, state['revision'], 'roll pending duty')
                    self.assertIn(blocker, result['blockers'])
                    saved = ledger.read_json(self.path)
                    self.assertEqual(saved['audit'][-1]['final_dissent_carried'], [rejection['id']])
                after_roll = ledger.read_json(self.path)
                for bad in ({'snapshot': 'tree2'}, {'role': 'QA'}, {'scope': 'other'},
                            {'directly_verified': False}, {'verified_at': '2026-10-31T10:01:01+00:00'},
                            {'reviewer': 'original'}):
                    state = ledger.read_json(self.path)
                    review = self.review(state, bad.get('role', role), bad.get('reviewer', 'successor'),
                                         **{k: v for k, v in bad.items() if k not in ('role', 'reviewer')})
                    result = ledger.mutate(self.path, 'record-review', state['revision'], 'wrong evidence', review)
                    self.assertIn(blocker, result['blockers'])
                state = ledger.read_json(self.path)
                review = self.review(state, role, 'successor')
                self.assertEqual(ledger.mutate(self.path, 'record-review', state['revision'], 'reassessment', review)
                                 ['delivery'], 'PASS')
                saved = ledger.read_json(self.path)
                self.assertEqual([saved[k] for k in ('transfers', 'review_deadlines', 'counters')],
                                 [after_roll[k] for k in ('transfers', 'review_deadlines', 'counters')])
                edited = copy.deepcopy(saved)
                edited['baseline']['writers'].append('successor')
                self.assertIn(blocker, ledger.readiness(edited, self.path)['blockers'])
                deliverable.write_bytes(b'changed after successor review')
                self.assertIn(blocker, ledger.readiness(saved, self.path)['blockers'])
                self.review(saved, role, 'generic-reviewer', scope='other')
                self.review(saved, role, 'successor')
                self.assertEqual(ledger.update(self.path, saved, saved['revision'], 'new bytes')['delivery'], 'PASS')
                state = ledger.read_json(self.path)
                state['baseline']['snapshot'] = 'tree4'
                self.review(state, role, 'generic-reviewer')
                self.review(state, role, 'generic-reviewer', scope='other')
                self.assertEqual(ledger.update(self.path, state, state['revision'], 'roll resolved duty')
                                 ['delivery'], 'PASS')
                self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])
                state = ledger.read_json(self.path)
                self.review(state, role, 'original', verdict='REJECTED')
                self.review(state, role, 'successor')
                self.assertIn(blocker, ledger.update(self.path, state, state['revision'], 'different new rejection')
                              ['blockers'])

    def test_carried_final_transfer_does_not_authorize_plan_or_material_review(self):
        state = self.initial()
        state['baseline']['required_reviews'] = [{'role': 'FinalQA', 'reviewer': 'original', 'scope': 'all'}]
        self.material(state)
        state['issues'][0]['originators'][0]['role'] = 'FinalQA'
        self.review(state, 'FinalQA', 'original', verdict='REJECTED', issues=['bug'])
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
        ledger.initialize(self.path, state)

        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        replacement = self.review(state, 'FinalQA', 'successor', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=replacement['id'])
        result = ledger.update(self.path, state, 0, 'reassess carried final dissent only')
        self.assertNotIn('unresolved final verification rejection: original/all', result['blockers'])
        self.assertIn('missing current applicable approval: FinalQA/all', result['gate_blockers'])
        self.assertIn('unresolved material issue: bug', result['gate_blockers'])

    def test_legacy_handoff_replay_checks_a_linear_number_of_audit_contexts(self):
        initial = self.initial()
        self.transfer(initial)
        initial['review_deadlines']['QA/all']['role'] = initial['transfers'][0]['role'] = 'FinalQA'
        rejection = self.review(initial, person='original', verdict='REJECTED')
        self.review(initial, person='independent')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        first = state['audit'][0]
        count = 80
        for position in range(1, count):
            state['baseline'] = dict(first['baseline'], snapshot=f'legacy-{position}')
            review = self.review(state, person='independent', freshness=state['reviews'][1]['freshness'])
            state['audit'].append(dict(first, id=f'r{position}', revision=position, action='update',
                                       baseline=state['baseline'], reviews_appended=[review['id']],
                                       transfers_appended=[], final_dissent_carried=[rejection['id']]))
        state['revision'] = count - 1
        self.path.write_text(json.dumps(state), encoding='utf-8')

        with mock.patch.object(ledger, 'audited_review_context', wraps=ledger.audited_review_context) as context:
            result = ledger.readiness(state, self.path)
        self.assertEqual((result['delivery'], result['blockers']),
                         ('HOLD', ['unresolved final verification rejection: original/all']))
        self.assertLessEqual(context.call_count, 8 * count)

        successor = self.review(state, person='successor')
        result = ledger.mutate(self.path, 'record-review', count - 1, 'successor reassesses current duty', successor)
        self.assertEqual((result['delivery'], result['blockers']), ('PASS', []))
        self.assertEqual(ledger.read_json(self.path)['audit'][:-1], state['audit'])

    def test_original_reviewer_can_resolve_carried_dissent_after_successor_becomes_writer(self):
        state = self.initial()
        rejection = self.review(state, 'FinalQA', 'original', verdict='REJECTED')
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
        ledger.initialize(self.path, state)

        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'carry unresolved review and handoff')

        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        state['baseline']['writers'].append('successor')
        self.review(state, person='successor')
        blocker = 'unresolved final verification rejection: original/all'
        result = ledger.update(self.path, state, 1, 'successor wrote the new snapshot')
        self.assertIn(blocker, result['blockers'])

        state = ledger.read_json(self.path)
        self.assertEqual(state['audit'][-1]['final_dissent_carried'], [rejection['id']])
        original = self.review(state, person='original')
        result = ledger.mutate(self.path, 'record-review', 2, 'original independently reassesses', original)
        self.assertEqual(result['delivery'], 'PASS', result['blockers'])
        self.assertEqual(ledger.read_json(self.path)['transfers'], state['transfers'])

    def test_ambiguous_outgoing_handoffs_do_not_become_unique_after_rollover(self):
        state = self.initial()
        self.review(state, 'FinalQA', 'original', verdict='REJECTED')
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
        ledger.initialize(self.path, state)

        state = ledger.read_json(self.path)
        state['transfers'].append(dict(state['transfers'][0], id='other-transfer', to='other-successor',
                                       recovery_key='other-key'))
        state['review_deadlines']['other-key'] = copy.deepcopy(state['review_deadlines']['QA/all'])
        state['counters']['recoveries']['other-key'] = {'reserved': 1, 'used': 1}
        state['counters']['recovery_total'] = {'reserved': 2, 'used': 2}
        ledger.update(self.path, state, 0, 'append competing handoff on outgoing snapshot')

        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        state['baseline']['writers'].append('other-successor')
        self.review(state, person='successor')
        result = ledger.update(self.path, state, 1, 'other successor wrote the incoming snapshot')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertIn('unresolved final verification rejection: original/all', result['blockers'])

    def test_invalid_ambiguous_or_unproved_handoff_does_not_carry(self):
        for flaw in ('unused', 'used only after rollover', 'two successors', 'mixed provenance', 'legacy', 'wrong version'):
            with self.subTest(flaw=flaw):
                self.path = self.root / (flaw + '.json')
                state = self.initial()
                self.review(state, 'FinalQA', 'original', verdict='REJECTED')
                self.transfer(state)
                state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
                if flaw in ('unused', 'used only after rollover'):
                    state['counters']['recoveries']['QA/all']['used'] = state['counters']['recovery_total']['used'] = 0
                elif flaw in ('two successors', 'mixed provenance'):
                    state['transfers'].append(dict(state['transfers'][0], id='other-transfer', to='other-successor',
                                                   recovery_key='other-key'))
                    state['review_deadlines']['other-key'] = copy.deepcopy(state['review_deadlines']['QA/all'])
                    state['counters']['recoveries']['other-key'] = {'reserved': 1, 'used': 1}
                    state['counters']['recovery_total'] = {'reserved': 2, 'used': 2}
                elif flaw == 'wrong version':
                    state['transfers'][0]['snapshot'] = 'tree2'
                ledger.initialize(self.path, state)
                state = ledger.read_json(self.path)
                if flaw in ('legacy', 'mixed provenance'):
                    state['audit'][0]['transfers_appended'] = (
                        ['replacement'] if flaw == 'mixed provenance' else [])
                    self.path.write_text(json.dumps(state), encoding='utf-8')
                state['baseline']['snapshot'] = 'tree2'
                if flaw == 'used only after rollover':
                    state['counters']['recoveries']['QA/all']['used'] = state['counters']['recovery_total']['used'] = 1
                self.review(state, 'FinalQA', 'successor')
                self.assertIn('unresolved final verification rejection: original/all',
                              ledger.update(self.path, state, 0, 'roll history')['blockers'])

    def test_legacy_future_reviews_cannot_become_applicable_on_first_managed_rollover(self):
        state = self.initial(gated=True)
        old_approval = self.review(state, 'QA', 'qa', snapshot='tree2')
        old_rejection = self.review(state, 'FinalQA', 'unrelated', verdict='REJECTED', snapshot='tree2')
        ledger.initialize(self.path, state)
        legacy = ledger.read_json(self.path)
        del legacy['audit'][0]['reviews_appended'], legacy['audit'][0]['transfers_appended']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')

        legacy['baseline']['snapshot'] = 'tree2'
        self.review(legacy, 'Architect', 'architect')
        self.review(legacy, 'Developer', 'developer')
        self.review(legacy, 'FinalQA', 'independent')
        result = ledger.update(self.path, legacy, 0, 'first managed rollover')
        self.assertEqual(result['gate_blockers'], ['missing current applicable approval: QA/all'])
        self.assertNotIn('unresolved final verification rejection: unrelated/all', result['blockers'])

        saved = ledger.read_json(self.path)
        self.assertEqual(saved['reviews'][:2], [old_approval, old_rejection])
        current_approval = self.review(saved, 'QA', 'qa')
        result = ledger.mutate(self.path, 'record-review', 1, 'verify the current plan', current_approval)
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))

    def test_legacy_future_rejection_cannot_create_dissent_across_multiple_rollovers(self):
        state = self.initial()
        self.review(state, person='legacy-import', verdict='REJECTED', snapshot='tree3')
        self.review(state, person='independent')
        ledger.initialize(self.path, state)
        legacy = ledger.read_json(self.path)
        del legacy['audit'][0]['reviews_appended'], legacy['audit'][0]['transfers_appended']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')

        self.assertEqual(ledger.readiness(legacy, self.path)['delivery'], 'PASS')
        for snapshot in ('tree2', 'tree3'):
            candidate = ledger.read_json(self.path)
            candidate['baseline']['snapshot'] = snapshot
            self.review(candidate, person='independent')
            result = ledger.update(self.path, candidate, candidate['revision'], 'roll over with fresh review')
            self.assertEqual(result['delivery'], 'PASS')

    def test_legacy_final_dissent_is_readable_and_not_erased_by_rollover(self):
        state = self.initial()
        self.review(state, person='unresolved', verdict='REJECTED')
        self.review(state, person='settled', verdict='REJECTED')
        self.review(state, person='settled')
        ledger.initialize(self.path, state)
        legacy = ledger.read_json(self.path)
        for key in ('reviews_appended', 'transfers_appended', 'baseline'):
            del legacy['audit'][0][key]
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        legacy['baseline']['snapshot'] = 'tree2'
        self.review(legacy, person='other')
        self.assertEqual(ledger.update(self.path, legacy, 0, 'first update of old ledger')['blockers'],
                         ['unresolved final verification rejection: unresolved/all'])

    def test_legacy_already_rolled_with_missing_baseline_keeps_unknown_dissent(self):
        state = self.initial()
        self.review(state, person='originator', verdict='REJECTED')
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='generic-reviewer')
        ledger.update(self.path, state, 0, 'historic rollover')
        saved = ledger.read_json(self.path)
        for omitted in ('baseline', 'writers'):
            with self.subTest(omitted=omitted):
                legacy = copy.deepcopy(saved)
                entry = legacy['audit'][0]
                if omitted == 'baseline':
                    del entry['baseline']
                else:
                    del entry['baseline']['writers']
                for entry in legacy['audit']:
                    for key in ('reviews_appended', 'transfers_appended', 'final_dissent_carried', 'final_dissent_version'):
                        entry.pop(key, None)
                self.path.write_text(json.dumps(legacy), encoding='utf-8')

                self.assertEqual(ledger.readiness(legacy, self.path)['blockers'],
                                 ['unresolved final verification rejection: originator/all'])
                fresh = self.review(legacy, person='originator')
                result = ledger.mutate(self.path, 'record-review', 1, 'originator checks the new baseline', fresh)
                self.assertEqual(result['delivery'], 'PASS')

    def test_legacy_partial_context_rollover_preserves_dissent_and_reserves_complete_tuples(self):
        initial = self.initial()
        rejection = self.review(initial, person='originator', verdict='REJECTED')
        self.review(initial, person='originator')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='other')
        ledger.update(self.path, state, 0, 'previous rollover')
        saved = ledger.read_json(self.path)
        for bad in ('spec', 'plan', 'snapshot', 'tuple type', 'baseline type', 'writers',
                    'writer type', 'verification', 'gated self-check', 'counters', 'review_deadlines'):
            with self.subTest(bad=bad):
                legacy = copy.deepcopy(saved)
                for entry in legacy['audit']:
                    for key in ('reviews_appended', 'transfers_appended', 'final_dissent_carried', 'final_dissent_version'):
                        entry.pop(key, None)
                first = legacy['audit'][0]
                if bad in ('spec', 'plan', 'snapshot', 'writers'):
                    del first['baseline'][bad]
                elif bad == 'tuple type':
                    first['baseline']['plan'] = ['p1']
                elif bad == 'baseline type':
                    first['baseline'] = ['s1', 'p1', 'tree1']
                elif bad == 'writer type':
                    first['baseline']['writers'] = 'not a writer list'
                elif bad == 'verification':
                    first['baseline']['verification'] = 'unknown'
                elif bad == 'gated self-check':
                    first['baseline'].update(verification='self_check', gated=True)
                elif bad == 'counters':
                    first['counters']['recoveries'] = []
                else:
                    first['review_deadlines'] = {'FinalQA/all': None}
                self.path.write_text(json.dumps(legacy), encoding='utf-8')
                original = self.path.read_bytes()
                blocked = ['unresolved final verification rejection: originator/all']
                self.assertEqual(ledger.readiness(legacy, self.path)['blockers'], blocked)

                candidate = copy.deepcopy(legacy)
                if bad not in ('spec', 'plan', 'snapshot', 'tuple type', 'baseline type'):
                    candidate['baseline']['snapshot'] = 'tree1'
                    with self.assertRaisesRegex(ValueError, 'historical version/snapshot cannot be reused'):
                        ledger.update(self.path, candidate, 1, 'cannot restore old version')
                    self.assertEqual(self.path.read_bytes(), original)

                candidate['baseline']['snapshot'] = 'tree3'
                self.review(candidate, person='other')
                self.assertEqual(ledger.update(self.path, candidate, 1, 'fresh rollover')['blockers'], blocked)
                rolled = ledger.read_json(self.path)
                self.assertEqual(rolled['audit'][:2], legacy['audit'])
                self.assertEqual(rolled['audit'][-1]['final_dissent_carried'], [rejection['id']])
                self.assertEqual(rolled['reviews'][:3], legacy['reviews'])
                approval = self.review(rolled, person='originator')
                self.assertEqual(ledger.mutate(self.path, 'record-review', 2, 'direct reassessment',
                                               approval)['delivery'], 'PASS')

    def test_legacy_append_provenance_carries_only_applicable_dissent_with_bad_context(self):
        blocker = 'unresolved final verification rejection: originator/all'
        for role in ('FinalQA', 'SelfCheck'):
            initial = self.initial()
            if role == 'SelfCheck':
                initial['baseline']['verification'] = 'self_check'
            rejection = self.review(initial, role, 'originator', verdict='REJECTED')
            self.review(initial, role, 'originator')  # A binding alone does not prove historical authority.
            stale = self.review(initial, role, 'stale', verdict='REJECTED', snapshot='tree3')
            path = self.root / (role + '.json')
            self.assertEqual(ledger.initialize(path, initial)['delivery'], 'PASS')
            state = ledger.read_json(path)
            state['baseline']['snapshot'] = 'tree2'
            self.review(state, role, 'other')
            self.assertEqual(ledger.update(path, state, 0, 'historic rollover')['delivery'], 'PASS')
            saved = ledger.read_json(path)
            for flaw in ('verification', 'counter type', 'missing total', 'incoherent used',
                         'missing deadlines'):
                with self.subTest(role=role, flaw=flaw):
                    legacy = copy.deepcopy(saved)
                    del legacy['audit'][1]['final_dissent_carried'], legacy['audit'][1]['final_dissent_version']
                    old_event = legacy['audit'][0]
                    self.assertIn(rejection['id'], old_event['reviews_appended'])
                    self.assertIn(stale['id'], old_event['reviews_appended'])
                    if flaw == 'verification':
                        old_event['baseline']['verification'] = []
                    elif flaw == 'counter type':
                        old_event['counters']['recoveries'] = []
                    elif flaw == 'missing deadlines':
                        del old_event['review_deadlines']
                    else:
                        old_event['counters']['recoveries']['old'] = {'reserved': 1, 'used': 1}
                        if flaw == 'missing total':
                            del old_event['counters']['recovery_total']
                        else:
                            old_event['counters']['recovery_total']['reserved'] = 1
                    path.write_text(json.dumps(legacy), encoding='utf-8')
                    result = ledger.readiness(ledger.read_json(path), path)
                    self.assertEqual((result['valid'], result['delivery'], result['blockers']),
                                     (True, 'HOLD', [blocker]))

                    candidate = copy.deepcopy(legacy)
                    candidate['baseline']['snapshot'] = 'tree3'
                    self.review(candidate, role, 'other')
                    self.assertEqual(ledger.update(path, candidate, 1, 'roll with uncertain dissent')
                                     ['blockers'], [blocker])
                    rolled = ledger.read_json(path)
                    self.assertEqual(rolled['audit'][:2], legacy['audit'])
                    self.assertEqual(rolled['audit'][-1]['final_dissent_carried'], [rejection['id']])
                    approval = self.review(rolled, role, 'originator')
                    self.assertEqual(ledger.mutate(path, 'record-review', 2, 'direct reassessment', approval)
                                     ['delivery'], 'PASS')

    def test_legacy_wrong_role_dissent_with_unusable_recovery_is_not_a_final_duty(self):
        for role in ('FinalQA', 'SelfCheck'):
            other_role = 'SelfCheck' if role == 'FinalQA' else 'FinalQA'
            initial = self.initial()
            if role == 'SelfCheck':
                initial['baseline']['verification'] = 'self_check'
            actual = self.review(initial, role, 'originator', verdict='REJECTED')
            unrelated = self.review(initial, other_role, 'unrelated', verdict='REJECTED')
            self.review(initial, role, 'originator')
            path = self.root / (role + '.json')
            self.assertEqual(ledger.initialize(path, initial)['delivery'], 'PASS')
            state = ledger.read_json(path)
            # Keep the same spec and snapshot to require an exact tuple match.
            state['baseline'].update(plan='p2', verification='independent_final_qa')
            self.review(state, 'FinalQA', 'independent')
            self.assertEqual(ledger.update(path, state, 0, 'historic rollover')['delivery'], 'PASS')
            saved = ledger.read_json(path)
            for context in ('missing deadlines', 'invalid counters'):
                for checkpoint in (False, True):
                    with self.subTest(role=role, context=context, checkpoint=checkpoint):
                        legacy = copy.deepcopy(saved)
                        if context == 'missing deadlines':
                            del legacy['audit'][0]['review_deadlines']
                        else:
                            legacy['audit'][0]['counters']['recoveries'] = []
                        del legacy['audit'][1]['final_dissent_version']
                        if checkpoint:
                            legacy['audit'][1]['final_dissent_carried'] = [actual['id'], unrelated['id']]
                        else:
                            del legacy['audit'][1]['final_dissent_carried']
                        path.write_text(json.dumps(legacy), encoding='utf-8')
                        old_bytes = path.read_bytes()
                        blocked = ['unresolved final verification rejection: originator/all']
                        checked = subprocess.run([sys.executable, '-B', str(HELPER), 'check',
                                                  '--ledger', str(path)], capture_output=True, text=True, timeout=15)
                        self.assertEqual(json.loads(checked.stdout)['blockers'], blocked)
                        self.assertEqual(path.read_bytes(), old_bytes)

                        candidate = copy.deepcopy(legacy)
                        candidate['baseline']['plan'] = 'p3'
                        final = self.review(candidate, 'FinalQA', 'independent')
                        self.assertEqual(ledger.update(path, candidate, 1, 'roll with observed policy')
                                         ['blockers'], blocked)
                        rolled = ledger.read_json(path)
                        self.assertEqual(rolled['reviews'][:-1], legacy['reviews'])
                        self.assertEqual(rolled['audit'][:2], legacy['audit'])
                        self.assertEqual(rolled['audit'][-1]['reviews_appended'], [final['id']])
                        self.assertEqual(rolled['audit'][-1]['final_dissent_carried'], [actual['id']])
                        approval = self.review(rolled, role, 'originator')
                        self.assertEqual(ledger.mutate(path, 'record-review', 2, 'confirm the genuine duty',
                                                       approval)['delivery'], 'PASS')

    def test_old_wrong_role_checkpoint_cannot_hide_an_earlier_same_duty(self):
        for settled in (False, True):
            with self.subTest(settled=settled):
                state = self.initial()
                state['baseline']['verification'] = 'self_check'
                genuine = self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
                if settled:
                    self.review(state, 'SelfCheck', 'writer')
                path = self.root / ('checkpoint-' + str(settled) + '.json')
                ledger.initialize(path, state)
                state = ledger.read_json(path)
                state['baseline'].update(verification='independent_final_qa', snapshot='tree2')
                bogus = self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
                self.review(state, 'FinalQA', 'independent')
                ledger.update(path, state, 0, 'upgrade verification')
                state = ledger.read_json(path)
                state['baseline']['snapshot'] = 'tree3'
                self.review(state, 'FinalQA', 'independent')
                ledger.update(path, state, 1, 'historic rollover')

                legacy = ledger.read_json(path)
                for entry in legacy['audit'][1:]:
                    del entry['final_dissent_version']
                del legacy['audit'][1]['final_dissent_carried'], legacy['audit'][1]['review_deadlines']
                legacy['audit'][2]['final_dissent_carried'] = [bogus['id']]
                path.write_text(json.dumps(legacy), encoding='utf-8')
                blocked = [] if settled else ['unresolved final verification rejection: writer/all']
                self.assertEqual(ledger.readiness(legacy, path)['blockers'], blocked)
                candidate = copy.deepcopy(legacy)
                candidate['baseline']['snapshot'] = 'tree4'
                self.review(candidate, 'FinalQA', 'independent')
                self.assertEqual(ledger.update(path, candidate, 2, 'advance the genuine duty only')
                                 ['blockers'], blocked)
                current = ledger.read_json(path)
                self.assertEqual(current['audit'][:3], legacy['audit'])
                self.assertEqual(current['audit'][-1]['final_dissent_carried'],
                                 [] if settled else [genuine['id']])

    def assert_legacy_duty_lifecycle(self, path, legacy, rejected):
        path.write_text(json.dumps(legacy), encoding='utf-8')
        blocker = 'unresolved final verification rejection: ' + rejected['reviewer'] + '/all'
        self.assertEqual(ledger.readiness(ledger.read_json(path), path)['blockers'], [blocker])
        candidate = copy.deepcopy(legacy)
        candidate['baseline']['snapshot'] = 'recovered'
        self.review(candidate, person='independent')
        self.assertEqual(ledger.update(path, candidate, candidate['revision'], 'carry recovered dissent')
                         ['blockers'], [blocker])
        rolled = ledger.read_json(path)
        self.assertTrue(ledger.same_json(rolled['audit'][:-1], legacy['audit']))
        self.assertTrue(ledger.same_json(rolled['reviews'][:-1], legacy['reviews']))
        self.assertEqual(rolled['audit'][-1]['final_dissent_carried'], [rejected['id']])
        fresh = self.review(rolled, rejected['role'], rejected['reviewer'])
        self.assertEqual(ledger.mutate(path, 'record-review', rolled['revision'], 'direct reassessment', fresh)
                         ['delivery'], 'PASS')
        for snapshot in ('settled-1', 'settled-2'):
            state = ledger.read_json(path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            self.assertEqual(ledger.update(path, state, state['revision'], 'retain settlement')['delivery'], 'PASS')
            self.assertEqual(ledger.read_json(path)['audit'][-1]['final_dissent_carried'], [])

    def test_partial_baseline_without_policy_cannot_erase_original_self_check(self):
        initial = self.initial()
        initial['baseline']['verification'] = 'self_check'
        rejected = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, initial)
        for snapshot in ('upgraded', 'advanced'):
            state = ledger.read_json(self.path)
            state['baseline'].update(snapshot=snapshot, verification='independent_final_qa')
            self.review(state, person='independent')
            ledger.update(self.path, state, state['revision'], 'roll historical duty')
        saved = ledger.read_json(self.path)
        for checkpoints in ((), (['review-0'],), ([],), (['review-0'], [])):
            with self.subTest(checkpoints=checkpoints):
                legacy = copy.deepcopy(saved)
                first = legacy['audit'][0]
                first['baseline'] = {key: first['baseline'][key] for key in ('spec', 'plan', 'snapshot')}
                del first['reviews_appended'], first['transfers_appended']
                for index, entry in enumerate(legacy['audit'][1:]):
                    entry.pop('final_dissent_version', None)
                    if index < len(checkpoints):
                        entry['final_dissent_carried'] = checkpoints[index]
                    else:
                        entry.pop('final_dissent_carried')
                self.assert_legacy_duty_lifecycle(self.path, legacy, rejected)

    def test_historical_known_policy_filters_wrong_roles_without_other_context(self):
        initial = self.initial()
        self.review(initial, 'SelfCheck', 'unrelated', verdict='REJECTED')
        self.review(initial, person='independent')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'advanced'
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'old rollover')
        saved = ledger.read_json(self.path)
        for flaw in ('legacy default', 'missing writers', 'malformed recovery'):
            with self.subTest(flaw=flaw):
                legacy = copy.deepcopy(saved)
                first, second = legacy['audit']
                second.pop('final_dissent_version', None)
                second['final_dissent_carried'] = ['review-0']
                if flaw == 'missing writers':
                    first['baseline']['verification'] = 'independent_final_qa'
                    first['baseline'].pop('writers')
                    del first['reviews_appended'], first['transfers_appended']
                if flaw == 'malformed recovery':
                    first['baseline']['verification'] = 'independent_final_qa'
                    first['counters']['recoveries'] = []
                self.assertEqual(ledger.readiness(legacy, self.path)['delivery'], 'PASS')

    def test_displaced_dissent_requires_observed_outgoing_file_settlement(self):
        deliverable = self.root / 'out.txt'
        for boundary, drift, advanced in ((False, 'changed', False), (False, 'restored', True),
                                          (False, None, False), (True, None, True)):
            with self.subTest(boundary=boundary, drift=drift, advanced=advanced):
                path = self.root / f'displaced-{boundary}-{drift}-{advanced}.json'
                deliverable.write_bytes(b'approved')
                initial = self.initial()
                initial['delivery_files'] = [deliverable.name]
                initial['baseline']['verification'] = 'self_check'
                genuine = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
                self.review(initial, 'SelfCheck', 'writer')
                self.assertEqual(ledger.initialize(path, initial)['delivery'], 'PASS')
                if drift:
                    deliverable.write_bytes(b'changed before rollover')
                state = ledger.read_json(path)
                state['baseline'].update(verification='independent_final_qa', snapshot='tree2')
                bogus = self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
                self.review(state, person='independent')
                ledger.update(path, state, 0, 'upgrade verification')
                for snapshot in ('tree3', 'tree4') if advanced else ('tree3',):
                    state = ledger.read_json(path)
                    state['baseline']['snapshot'] = snapshot
                    self.review(state, person='independent')
                    ledger.update(path, state, state['revision'], 'old rollover')
                legacy = ledger.read_json(path)
                for entry in legacy['audit']:
                    entry.pop('final_dissent_version', None)
                if not boundary:
                    del legacy['audit'][1]['final_dissent_carried']
                del legacy['audit'][1]['review_deadlines']
                legacy['audit'][2]['final_dissent_carried'] = [bogus['id']]
                if advanced:
                    legacy['audit'][3]['final_dissent_carried'] = []
                # Even files which now match the original approval do not prove
                # what the helper could observe on the old outgoing tuple.
                if drift == 'restored':
                    deliverable.write_bytes(b'approved')
                    path.write_text(json.dumps(legacy), encoding='utf-8')
                    state = ledger.read_json(path)
                    fresh = self.review(state, person='independent')
                    ledger.mutate(path, 'record-review', state['revision'], 'bind live independent QA', fresh)
                    legacy = ledger.read_json(path)
                if boundary:
                    path.write_text(json.dumps(legacy), encoding='utf-8')
                    self.assertEqual(ledger.readiness(legacy, path)['delivery'], 'PASS')
                else:
                    self.assert_legacy_duty_lifecycle(path, legacy, genuine)

    def test_empty_checkpoint_cannot_settle_inherited_unknown_duty_after_file_drift(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'approved')
        initial = self.initial()
        initial['delivery_files'] = [deliverable.name]
        initial['baseline']['verification'] = 'self_check'
        rejection = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline'].update(verification='independent_final_qa', snapshot='tree2')
        self.review(state, person='independent')
        self.assertEqual(ledger.update(self.path, state, 0, 'carry into upgraded baseline')['delivery'], 'HOLD')

        state = ledger.read_json(self.path)
        approval = self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'observe original content', approval)
                         ['delivery'], 'PASS')
        deliverable.write_bytes(b'drift before second rollover')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        self.review(state, person='independent')
        self.assertEqual(ledger.update(self.path, state, 2, 'observe drift at rollover')['delivery'], 'HOLD')
        legacy = ledger.read_json(self.path)
        self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [rejection['id']])
        self.assertEqual(legacy['audit'][3]['final_dissent_carried'], [rejection['id']])
        self.assertIn('freshness', next(r for r in legacy['reviews'] if r['id'] == approval['id']))
        origin = legacy['audit'][0]
        origin['baseline'] = {key: origin['baseline'][key] for key in ('spec', 'plan', 'snapshot')}
        del origin['reviews_appended'], origin['transfers_appended']
        del legacy['audit'][1]['final_dissent_version'], legacy['audit'][3]['final_dissent_version']
        legacy['audit'][3]['final_dissent_carried'] = []  # Old helper filtered the inherited rejection.
        self.assert_legacy_duty_lifecycle(self.path, legacy, rejection)

    def test_filtered_legacy_carry_does_not_prove_settlement_of_the_same_duty(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'approved')
        initial = self.initial()
        initial['delivery_files'] = [deliverable.name]
        initial['baseline']['verification'] = 'self_check'
        rejection = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, initial)

        state = ledger.read_json(self.path)
        state['baseline'].update(verification='independent_final_qa', snapshot='tree2')
        wrong_role = self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
        self.review(state, person='independent')
        self.assertEqual(ledger.update(self.path, state, 0, 'carry into upgraded baseline')['delivery'], 'HOLD')
        state = ledger.read_json(self.path)
        approval = self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'observe original content', approval)
                         ['delivery'], 'PASS')
        deliverable.write_bytes(b'drift after approval')

        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        self.review(state, person='independent')
        self.assertEqual(ledger.update(self.path, state, 2, 'observe drift at rollover')['delivery'], 'HOLD')
        legacy = ledger.read_json(self.path)
        self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [rejection['id']])
        self.assertEqual(legacy['audit'][3]['final_dissent_carried'], [rejection['id']])
        del legacy['audit'][1]['final_dissent_version'], legacy['audit'][3]['final_dissent_version']
        legacy['audit'][3]['final_dissent_carried'] = [wrong_role['id']]
        self.path.write_text(json.dumps(legacy), encoding='utf-8')

        check = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(self.path)],
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        self.assertEqual(json.loads(check.stdout)['blockers'], ['unresolved final verification rejection: writer/all'])
        self.assert_legacy_duty_lifecycle(self.path, legacy, rejection)

    def test_exact_outgoing_checkpoint_can_settle_legacy_untracked_initial_review(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'approved')
        initial = self.initial()
        initial['delivery_files'] = [deliverable.name]
        self.review(initial, person='originator', verdict='REJECTED')
        self.review(initial, person='originator')
        self.assertEqual(ledger.initialize(self.path, initial)['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='independent')
        self.assertEqual(ledger.update(self.path, state, 0, 'observe unchanged outgoing files')['delivery'], 'PASS')
        legacy = ledger.read_json(self.path)
        self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [])
        del legacy['audit'][0]['reviews_appended'], legacy['audit'][0]['transfers_appended']
        del legacy['audit'][1]['final_dissent_version']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        self.assertEqual(ledger.readiness(legacy, self.path)['delivery'], 'PASS')
        # A review-time binding alone cannot settle this real-file duty.
        del legacy['audit'][1]['final_dissent_carried']
        self.assertEqual(ledger.readiness(legacy, self.path)['blockers'],
                         ['unresolved final verification rejection: originator/all'])

    def test_legacy_checkpoint_preserves_rejection_missing_its_append_record(self):
        state = self.start()
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'introduce a managed tuple')

        state = ledger.read_json(self.path)
        rejection = self.review(state, person='originator', verdict='REJECTED')
        ledger.mutate(self.path, 'record-review', 1, 'record the actual rejection', rejection)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree3'
        self.review(state, person='independent')
        ledger.update(self.path, state, 2, 'carry the actual rejection')
        legacy = ledger.read_json(self.path)
        self.assertEqual(legacy['audit'][3]['final_dissent_carried'], [rejection['id']])
        self.assertEqual(legacy['audit'][2].pop('reviews_appended'), [rejection['id']])
        # Do not silently normalize legacy JSON number representations.
        legacy['audit'][1]['revision'] = 1.0
        legacy['audit'][3]['revision'] = 3.0
        del legacy['audit'][1]['final_dissent_version'], legacy['audit'][3]['final_dissent_version']
        self.assert_legacy_duty_lifecycle(self.path, legacy, rejection)

    def test_audited_successor_can_resolve_legacy_carry_without_rejection_append_record(self):
        delivered = self.root / 'out.txt'
        delivered.write_bytes(b'reviewed content')
        initial = self.initial()
        initial['delivery_files'] = [delivered.name]
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'introduce the rejection tuple')
        state = ledger.read_json(self.path)
        rejection = self.review(state, person='original', verdict='REJECTED')
        ledger.mutate(self.path, 'record-review', 1, 'record the actual rejection', rejection)
        state = ledger.read_json(self.path)
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = 'FinalQA'
        state['transfers'][0].update(role='FinalQA', snapshot='tree2')
        ledger.update(self.path, state, 2, 'record the separate scoped appointment')
        for snapshot in ('tree3', 'tree4'):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            ledger.update(self.path, state, state['revision'], 'carry the pending rejection')

        saved = ledger.read_json(self.path)
        self.assertEqual(saved['audit'][2].pop('reviews_appended'), [rejection['id']])
        self.assertEqual([e['final_dissent_carried'] for e in saved['audit'][-2:]], [[rejection['id']]] * 2)
        blocker = 'unresolved final verification rejection: original/all'
        for flaw in ('missing appointment', 'unused attempt', 'late review', 'conflicting policy', 'unknown tuple', None):
            with self.subTest(flaw=flaw):
                legacy = copy.deepcopy(saved)
                if flaw in ('missing appointment', 'unused attempt', 'late review', None):
                    for event in legacy['audit']:
                        event.pop('final_dissent_version', None)
                if flaw == 'missing appointment':
                    del legacy['audit'][3]['transfers_appended']
                elif flaw == 'unused attempt':
                    legacy['audit'][3]['counters']['recoveries']['QA/all']['used'] = 0
                    legacy['audit'][3]['counters']['recovery_total']['used'] = 0
                elif flaw == 'conflicting policy':
                    legacy['audit'][1]['baseline']['verification'] = 'self_check'
                elif flaw == 'unknown tuple':
                    del legacy['audit'][0]['baseline']['snapshot']
                    historical = next(r for r in legacy['reviews'] if r['id'] == rejection['id'])
                    historical['snapshot'] = 'unrecorded-version'
                self.path.write_text(json.dumps(legacy), encoding='utf-8')
                self.assertEqual(ledger.readiness(legacy, self.path)['blockers'], [blocker])
                options = {'verified_at': '2026-10-31T10:02:00+00:00'} if flaw == 'late review' else {}
                successor = self.review(legacy, person='successor', **options)
                command = self.narrow_cli('record-review', 5, successor)
                self.assertEqual(command.returncode, 0, command.stdout + command.stderr)
                result = json.loads(command.stdout)
                self.assertEqual((result['delivery'], result['blockers']),
                                 ('HOLD', [blocker]) if flaw else ('PASS', []))

        for snapshot in ('tree5', 'tree6'):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            self.assertEqual(ledger.update(self.path, state, state['revision'], 'retain observed settlement')
                             ['delivery'], 'PASS')
            self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])

    def test_versioned_carry_stays_open_when_a_later_tuple_matches_legacy_dissent(self):
        delivered = self.root / 'out.txt'
        delivered.write_bytes(b'reviewed content')
        initial = self.initial()
        initial['delivery_files'] = [delivered.name]
        initial['baseline']['verification'] = 'self_check'
        rejection = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline'].update(snapshot='tree2', verification='independent_final_qa')
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'upgrade the verification policy')

        legacy = ledger.read_json(self.path)
        del legacy['audit'][0]['baseline']['snapshot']
        del legacy['audit'][0]['reviews_appended'], legacy['audit'][0]['transfers_appended']
        del legacy['audit'][1]['final_dissent_version']
        self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [rejection['id']])
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        blocker = 'unresolved final verification rejection: writer/all'
        self.assertEqual(ledger.readiness(legacy, self.path)['blockers'], [blocker])

        for snapshot in ('tree3', 'tree1', 'tree4'):
            with self.subTest(snapshot=snapshot):
                state = ledger.read_json(self.path)
                state['baseline']['snapshot'] = snapshot
                self.review(state, person='independent')
                result = ledger.update(self.path, state, state['revision'], 'roll unsettled dissent')
                self.assertEqual((result['delivery'], result['blockers']), ('HOLD', [blocker]))
                saved = ledger.read_json(self.path)
                self.assertEqual(saved['audit'][-1]['final_dissent_version'], ledger.FINAL_DISSENT_VERSION)
                self.assertEqual(saved['audit'][-1]['final_dissent_carried'], [rejection['id']])
                self.assertEqual(saved['audit'][:len(legacy['audit'])], legacy['audit'])
                self.assertEqual(saved['reviews'][0], legacy['reviews'][0])

        state = ledger.read_json(self.path)
        fresh = self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(ledger.mutate(self.path, 'record-review', state['revision'], 'direct reassessment', fresh)
                         ['delivery'], 'PASS')
        for snapshot in ('tree5', 'tree6'):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            self.assertEqual(ledger.update(self.path, state, state['revision'], 'retain observed settlement')
                             ['delivery'], 'PASS')
            self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])

    def test_first_rollover_to_an_unrecorded_matching_tuple_keeps_legacy_dissent(self):
        deliverable = self.root / 'out.txt'
        deliverable.write_bytes(b'initial content')
        initial = self.initial()
        initial['delivery_files'] = [deliverable.name]
        initial['baseline']['verification'] = 'self_check'
        rejected = self.review(initial, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        state['baseline'].update(snapshot='tree2', verification='independent_final_qa')
        self.review(state, person='independent')
        ledger.update(self.path, state, 0, 'upgrade verification')

        legacy = ledger.read_json(self.path)
        del legacy['audit'][0]['baseline']['snapshot']
        del legacy['audit'][0]['reviews_appended'], legacy['audit'][0]['transfers_appended']
        del legacy['audit'][1]['final_dissent_version'], legacy['audit'][1]['final_dissent_carried']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        blocker = 'unresolved final verification rejection: writer/all'
        self.assertEqual(ledger.readiness(legacy, self.path)['blockers'], [blocker])

        for snapshot in ('tree1', 'tree3'):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            command = self.narrow_cli('update', state['revision'], state)
            self.assertEqual(command.returncode, 0, command.stdout + command.stderr)
            result = json.loads(command.stdout)
            self.assertEqual((result['delivery'], result['blockers']), ('HOLD', [blocker]))
            saved = ledger.read_json(self.path)
            self.assertEqual(saved['audit'][:len(legacy['audit'])], legacy['audit'])
            self.assertEqual(saved['audit'][-1]['final_dissent_carried'], [rejected['id']])

        current = ledger.read_json(self.path)
        fresh = self.review(current, 'SelfCheck', 'writer')
        command = self.narrow_cli('record-review', current['revision'], fresh)
        self.assertEqual(command.returncode, 0, command.stdout + command.stderr)
        self.assertEqual(json.loads(command.stdout)['delivery'], 'PASS')

    def test_old_checkpoint_cannot_carry_explicit_wrong_tuple_or_late_rejection(self):
        for when in ('future import', 'too late'):
            with self.subTest(when=when):
                path = self.root / (when + '.json')
                initial = self.initial()
                if when == 'future import':
                    rejected = self.review(initial, person='imported', snapshot='tree2', verdict='REJECTED')
                ledger.initialize(path, initial)
                state = ledger.read_json(path)
                state['baseline']['snapshot'] = 'tree2'
                if when == 'too late':
                    rejected = self.review(state, person='imported', snapshot='tree3', verdict='REJECTED')
                self.review(state, person='independent')
                ledger.update(path, state, 0, 'introduce the current tuple')
                state = ledger.read_json(path)
                state['baseline']['snapshot'] = 'tree3'
                self.review(state, person='independent')
                ledger.update(path, state, 1, 'roll beyond the imported review')
                legacy = ledger.read_json(path)
                first, second, third = legacy['audit']
                del second['final_dissent_version'], third['final_dissent_version']
                if when == 'too late':
                    # The real recording matches the rejection tuple, but a
                    # checkpoint cannot claim its recording before that event.
                    second['reviews_appended'].remove(rejected['id'])
                    third['reviews_appended'].insert(0, rejected['id'])
                    second['reviews_appended'] = []
                third['final_dissent_carried'] = [rejected['id']]
                if when == 'too late':
                    # Limit the control to the outgoing checkpoint claim:
                    # a real current rejection is rightly a duty in tree3.
                    self.assertNotIn(rejected['id'],
                                     ledger.audited_final_history(legacy, ledger.review_authority(
                                         legacy, ledger.defaults()), {rejected['id']: (0, rejected)})[1][2])
                else:
                    self.assertEqual(ledger.readiness(legacy, path)['delivery'], 'PASS')
                    legacy['baseline']['snapshot'] = 'tree4'
                    self.review(legacy, person='independent')
                    path.write_text(json.dumps({**legacy, 'baseline': third['baseline'],
                                                'reviews': legacy['reviews'][:-1]}), encoding='utf-8')
                    self.assertEqual(ledger.update(path, legacy, 2, 'do not carry explicit import')['delivery'],
                                     'PASS')
                    self.assertEqual(ledger.read_json(path)['audit'][-1]['final_dissent_carried'], [])

    def test_later_legacy_checkpoint_does_not_revive_proven_settlement(self):
        deliverable = self.root / 'result.txt'
        deliverable.write_bytes(b'verified at the original rollover')
        state = self.initial()
        state['delivery_files'] = [deliverable.name]
        rejection = self.review(state, person='originator', verdict='REJECTED')
        self.review(state, person='originator')
        ledger.initialize(self.path, state)
        for snapshot in ('tree2', 'tree3'):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            self.assertEqual(ledger.update(self.path, state, state['revision'], 'roll settled duty')
                             ['delivery'], 'PASS')
        saved = ledger.read_json(self.path)
        for versioned_boundary in (False, True):
            with self.subTest(versioned_boundary=versioned_boundary):
                legacy = copy.deepcopy(saved)
                self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [])
                if not versioned_boundary:
                    del legacy['audit'][1]['final_dissent_version']
                del legacy['audit'][2]['final_dissent_version']
                legacy['audit'][2]['final_dissent_carried'] = [rejection['id']]
                self.path.write_text(json.dumps(legacy), encoding='utf-8')
                self.assertEqual(ledger.readiness(legacy, self.path)['delivery'], 'PASS')
                legacy['baseline']['snapshot'] = 'tree4'
                self.review(legacy, person='independent')
                self.assertEqual(ledger.update(self.path, legacy, 2, 'do not revive the proven settlement')
                                 ['delivery'], 'PASS')
                self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])

    def test_audit_numeric_aliases_keep_original_types_and_use_sequence_positions(self):
        state = self.initial()
        rejection = self.review(state, person='original', verdict='REJECTED')
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
        ledger.update(self.path, state, 0, 'record bounded transfer')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, person='independent')
        ledger.update(self.path, state, 1, 'carry the actual transfer')
        legacy = ledger.read_json(self.path)
        for alias in (1.0, True):
            with self.subTest(alias=alias):
                state = copy.deepcopy(legacy)
                state['audit'][0]['revision'] = False
                state['audit'][1]['revision'] = alias
                state['audit'][2]['revision'] = 2.0
                self.path.write_text(json.dumps(state), encoding='utf-8')
                self.assertEqual(ledger.readiness(state, self.path)['blockers'],
                                 ['unresolved final verification rejection: original/all'])
                fresh = self.review(state, person='successor')
                self.assertEqual(ledger.mutate(self.path, 'record-review', 2, 'bounded successor', fresh)
                                 ['delivery'], 'PASS')
                saved = ledger.read_json(self.path)
                self.assertTrue(ledger.same_json(saved['audit'][:3], state['audit']))
                saved['baseline']['snapshot'] = 'tree3'
                self.review(saved, person='independent')
                self.assertEqual(ledger.update(self.path, saved, 3, 'roll a resolved duty')['delivery'], 'PASS')
                self.assertEqual(ledger.read_json(self.path)['audit'][-1]['final_dissent_carried'], [])
                self.assertEqual(state['audit'][2]['final_dissent_carried'], [rejection['id']])
        legacy['audit'][1]['revision'] = 1.5
        with self.assertRaisesRegex(ValueError, 'audit revision sequence invalid'):
            ledger.readiness(legacy, self.path)

    def test_legacy_wrong_role_cannot_be_proved_from_unknown_or_conflicting_policies(self):
        initial = self.initial()
        wrong = self.review(initial, 'SelfCheck', 'originator', verdict='REJECTED')
        self.review(initial, 'FinalQA', 'independent')
        ledger.initialize(self.path, initial)
        state = ledger.read_json(self.path)
        ledger.update(self.path, state, 0, 'historic same-tuple event')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, 'FinalQA', 'independent')
        ledger.update(self.path, state, 1, 'historic rollover')
        saved = ledger.read_json(self.path)
        for policy in ('unknown', 'conflicting', 'invalid SelfCheck', 'missing tuple'):
            for checkpoint in (False, True):
                with self.subTest(policy=policy, checkpoint=checkpoint):
                    state = copy.deepcopy(saved)
                    first, same_tuple, latest = state['audit']
                    if policy == 'unknown':
                        first['baseline']['verification'] = same_tuple['baseline']['verification'] = None
                    elif policy == 'conflicting':
                        first['baseline']['verification'] = 'self_check'
                    elif policy == 'invalid SelfCheck':
                        first['baseline'].update(verification='self_check', gated=True)
                        same_tuple['baseline'].update(verification='self_check', gated=True)
                    else:
                        for entry in (first, same_tuple):
                            del entry['baseline']['plan']
                            entry.pop('reviews_appended')
                    del latest['final_dissent_version']
                    if checkpoint:
                        latest['final_dissent_carried'] = [wrong['id']]
                    else:
                        del latest['final_dissent_carried']
                    self.path.write_text(json.dumps(state), encoding='utf-8')
                    blocked = ['unresolved final verification rejection: originator/all']
                    self.assertEqual(ledger.readiness(state, self.path)['blockers'], blocked)
                    state['baseline']['snapshot'] = 'tree3'
                    self.review(state, 'FinalQA', 'independent')
                    self.assertEqual(ledger.update(self.path, state, 2, 'do not infer missing policy')
                                     ['blockers'], blocked)
                    updated = ledger.read_json(self.path)
                    self.assertEqual(updated['audit'][-1]['final_dissent_carried'], [wrong['id']])

    def test_later_usable_legacy_context_does_not_validate_an_older_approval(self):
        initial = self.initial()
        self.review(initial, 'FinalQA', 'original', verdict='REJECTED')
        self.review(initial, 'FinalQA', 'original')
        self.assertEqual(ledger.initialize(self.path, initial)['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        ledger.update(self.path, state, 0, 'same tuple with complete audit context')
        state = ledger.read_json(self.path)
        state['baseline']['snapshot'] = 'tree2'
        self.review(state, 'FinalQA', 'independent')
        ledger.update(self.path, state, 1, 'historic rollover')
        legacy = ledger.read_json(self.path)
        del legacy['audit'][2]['final_dissent_carried'], legacy['audit'][2]['final_dissent_version']
        del legacy['audit'][0]['review_deadlines']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        self.assertEqual(ledger.readiness(legacy, self.path)['blockers'],
                         ['unresolved final verification rejection: original/all'])
        fresh = self.review(legacy, 'FinalQA', 'original')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 2, 'direct reassessment', fresh)
                         ['delivery'], 'PASS')

    def test_unusable_legacy_review_context_does_not_imply_an_unknown_tuple(self):
        self.start()
        for revision, snapshot in enumerate(('tree2', 'tree3')):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, person='independent')
            ledger.update(self.path, state, revision, 'historic rollover with fresh QA')
        archived = ledger.read_json(self.path)
        for entry in archived['audit']:
            entry.pop('final_dissent_carried', None)
            entry.pop('final_dissent_version', None)
        del archived['audit'][1]['review_deadlines']
        imported = self.review(archived, person='imported', verdict='REJECTED', snapshot='never-audited')

        for missing_tuple in (False, True):
            with self.subTest(missing_tuple=missing_tuple):
                state = copy.deepcopy(archived)
                if missing_tuple:
                    del state['audit'][0]['baseline']['snapshot']
                self.path.write_text(json.dumps(state), encoding='utf-8')
                expected_blockers = (['unresolved final verification rejection: imported/all']
                                     if missing_tuple else [])
                expected_delivery = 'HOLD' if missing_tuple else 'PASS'
                result = ledger.readiness(ledger.read_json(self.path), self.path)
                self.assertEqual((result['valid'], result['delivery'], result['blockers']),
                                 (True, expected_delivery, expected_blockers))

                state['baseline']['snapshot'] = 'tree4'
                self.review(state, person='independent')
                result = ledger.update(self.path, state, 2, 'first managed rollover')
                self.assertEqual((result['delivery'], result['blockers']),
                                 (expected_delivery, expected_blockers))
                saved = ledger.read_json(self.path)
                self.assertEqual(saved['audit'][-1]['final_dissent_carried'],
                                 [imported['id']] if missing_tuple else [])
                self.assertIn(imported, saved['reviews'])

    def test_malformed_checkpoint_context_is_readable_but_cannot_carry_a_handoff(self):
        state = self.initial()
        rejected = self.review(state, 'FinalQA', 'original', verdict='REJECTED')
        self.transfer(state)
        state['review_deadlines']['QA/all']['role'] = state['transfers'][0]['role'] = 'FinalQA'
        ledger.initialize(self.path, state)
        for revision, snapshot in enumerate(('tree2', 'tree3')):
            state = ledger.read_json(self.path)
            state['baseline']['snapshot'] = snapshot
            self.review(state, 'FinalQA', 'independent')
            ledger.update(self.path, state, revision, 'roll an unsettled handoff')
        saved = ledger.read_json(self.path)
        blocker = 'unresolved final verification rejection: original/all'
        for revision, flaw in ((0, 'verification'), (0, 'missing total'), (1, 'verification'),
                               (1, 'incoherent reserved'), (1, 'missing deadlines')):
            with self.subTest(revision=revision, flaw=flaw):
                legacy = copy.deepcopy(saved)
                event = legacy['audit'][revision]
                if flaw == 'verification':
                    event['baseline']['verification'] = 'unknown'
                elif flaw == 'missing total':
                    del event['counters']['recovery_total']
                elif flaw == 'missing deadlines':
                    del event['review_deadlines']
                else:
                    event['counters']['recovery_total'] = {'reserved': 0, 'used': 0}
                self.assertEqual(legacy['audit'][1]['final_dissent_carried'], [rejected['id']])
                self.path.write_text(json.dumps(legacy), encoding='utf-8')
                checked = ledger.readiness(ledger.read_json(self.path), self.path)
                self.assertEqual((checked['valid'], checked['delivery'], checked['blockers']),
                                 (True, 'HOLD', [blocker]))

                successor = self.review(legacy, 'FinalQA', 'successor')
                self.assertEqual(ledger.mutate(self.path, 'record-review', 2, 'not a proven successor', successor)
                                 ['blockers'], [blocker])
                current = ledger.read_json(self.path)
                original = self.review(current, 'FinalQA', 'original')
                self.assertEqual(ledger.mutate(self.path, 'record-review', 3, 'direct reassessment', original)
                                 ['delivery'], 'PASS')

    def test_self_check_rejection_must_clear_even_after_upgrade_to_final_qa(self):
        state = self.initial()
        state['baseline']['verification'] = 'self_check'
        self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        state['baseline'].update(verification='independent_final_qa', snapshot='tree2')
        self.review(state, 'FinalQA', 'independent')
        self.assertEqual(ledger.update(self.path, state, 0, 'upgrade verification')['blockers'],
                         ['unresolved final verification rejection: writer/all'])
        state = ledger.read_json(self.path)
        confirmation = self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'verify original failure', confirmation)['delivery'],
                         'PASS')

    def legacy_duplicate(self):
        state = self.start(True)
        for request in state['baseline']['required_reviews']:
            request['reviewer'] = 'same'
        # Emulate a ledger accepted before distinct identities were enforced.
        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(state, role, 'same')
        self.path.write_text(json.dumps(state), encoding='utf-8')
        return state

    def repair_payload(self):
        return {'spec': 's2', 'plan': 'p2', 'snapshot': 'tree2', 'required_reviews': [
            {'role': role, 'reviewer': role.lower(), 'scope': 'all'}
            for role in ('Architect', 'Developer', 'QA')]}

    def test_legacy_duplicate_check_and_explicit_migration_preserve_evidence(self):
        old = self.legacy_duplicate()
        self.assertEqual(self.fixture_readiness(old)['gate'], 'HOLD')
        backup = self.root / 'backup.json'
        before = self.path.read_bytes()
        result = ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'correct old assignment', backup)
        saved = ledger.read_json(self.path)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual(saved['reviews'], old['reviews'])
        self.assertEqual(saved['audit'][:1], old['audit'])
        self.assertEqual(saved['counters'], old['counters'])
        self.assertEqual(saved['audit'][-1]['previous_required_reviews'], old['baseline']['required_reviews'])
        self.assertEqual(result['gate'], 'HOLD')  # old approvals never carried forward
        for role in ('Architect', 'Developer', 'QA', 'FinalQA'):
            self.review(saved, role, role.lower())
        ledger.update(self.path, saved, 1, 'new explicit current reviews')
        self.assertEqual(self.fixture_readiness(ledger.read_json(self.path))['delivery'], 'PASS')

    def test_migration_rejects_stale_missing_roles_reused_versions_and_backup_overwrite(self):
        self.legacy_duplicate()
        before = self.path.read_bytes()
        backup = self.root / 'backup.json'
        for change in ('stale', 'missing_role', 'same_version', 'extra_field', 'backup_exists'):
            payload = self.repair_payload()
            revision = 1 if change == 'stale' else 0
            if change == 'missing_role': payload['required_reviews'].pop()
            if change == 'same_version': payload.update(spec='s1', plan='p1', snapshot='tree1')
            if change == 'extra_field': payload['verification'] = 'self_check'
            if change == 'backup_exists': backup.write_text('preserve')
            with self.subTest(change=change), self.assertRaises((ValueError, FileExistsError)):
                ledger.repair_responsibilities(self.path, payload, revision, 'invalid migration', backup)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(backup.read_text(), 'preserve')

    def test_migration_backup_requests_exclusive_private_binary_creation(self):
        self.legacy_duplicate()
        before = b'\r\n' + self.path.read_bytes() + b'\n'
        self.path.write_bytes(before)
        backup = self.root / 'backup.json'

        with mock.patch.object(os, 'open', wraps=os.open) as fd_open:
            ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'repair', backup)

        calls = [call.args for call in fd_open.call_args_list
                 if isinstance(call.args[0], (str, bytes, os.PathLike))
                 and Path(os.fsdecode(call.args[0])) == backup]
        self.assertEqual(len(calls), 1)
        _, flags, mode = calls[0]
        required = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        self.assertEqual(flags & required, required)
        self.assertFalse(flags & os.O_TRUNC)
        self.assertEqual(mode, 0o600)
        self.assertEqual(backup.read_bytes(), before)

    @unittest.skipUnless(os.name == 'posix', 'requires POSIX permission bits')
    def test_migration_backup_is_private_under_permissive_umask(self):
        self.legacy_duplicate()
        backup = self.root / 'backup.json'
        previous = os.umask(0)
        try:
            ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'repair', backup)
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_migration_atomic_failure_keeps_original_and_exact_backup(self):
        self.legacy_duplicate()
        before = self.path.read_bytes()
        backup = self.root / 'backup.json'
        with mock.patch('os.replace', side_effect=OSError('fail')):
            with self.assertRaises(OSError):
                ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'repair', backup)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(backup.read_bytes(), before)
        ledger.repair_responsibilities(self.path, self.repair_payload(), 0, 'retry', self.root / 'retry.json')

    def test_reviewer_transfer_cannot_merge_independent_core_roles(self):
        state = self.start(True)
        for role in ('Architect', 'Developer', 'QA'):
            self.review(state, role, role.lower())
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        self.transfer(state)
        state['review_deadlines']['QA/all']['reviewer'] = 'qa'
        state['transfers'][0].update({'from': 'qa', 'to': 'architect'})
        self.review(state, 'QA', 'architect')
        result = self.fixture_readiness(state)
        self.assertEqual(result['gate'], 'HOLD')
        self.assertIn('effective gated core representatives are not independent: all', result['blockers'])
        # A genuinely separate successor can reassess, without requiring a fourth plan role.
        state['transfers'][0]['to'] = 'successor'
        self.review(state, 'QA', 'successor')
        self.review(state, 'FinalQA', 'successor')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_self_check_policy_supports_solo_but_reports_its_kind(self):
        state = self.initial()
        state['baseline']['verification'] = 'self_check'
        result = ledger.initialize(self.path, state)
        self.assertEqual(result['gate'], 'PASS')
        self.assertEqual(result['delivery'], 'HOLD')
        state = ledger.read_json(self.path)
        review = self.review(state, 'SelfCheck', 'writer')
        result = ledger.update(self.path, state, 0, 'direct SOLO verification')
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['verification'], 'self_check')
        self.assertFalse(result['authority_claims_verified'])
        saved = ledger.read_json(self.path)
        self.assertEqual([{k: v for k, v in row.items() if k != 'freshness'}
                          for row in saved['reviews']], [review])
        self.assertEqual(saved['reviews'][0]['freshness'], {'files': [], 'work': []})
        self.assertEqual(len(saved['audit']), 2)

    def test_self_check_needs_current_direct_latest_evidence_per_scope(self):
        state = self.initial()
        state['baseline'].update(verification='self_check', scopes=['all', 'other'])
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        other = self.review(state, 'SelfCheck', 'writer', scope='other', directly_verified=False)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        other['directly_verified'] = True
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        self.review(state, 'SelfCheck', 'writer', verdict='REJECTED')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, 'SelfCheck', 'writer', snapshot='old-tree')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        state['baseline']['snapshot'] = 'tree2'
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_self_check_does_not_close_a_material_issue_or_masquerade_as_qa(self):
        state = self.initial()
        state['baseline']['verification'] = 'self_check'
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        self.material(state)
        closure = self.review(state, 'SelfCheck', 'writer', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.assertIn('unresolved material issue: bug', self.fixture_readiness(state)['blockers'])
        closure = self.review(state, 'QA', 'original', issues=['bug'])
        state['issues'][0]['closed_by'] = closure['id']
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_self_check_rejects_required_gate_or_review_responsibilities(self):
        for gated in (False, True):
            state = self.initial(gated)
            state['baseline']['verification'] = 'self_check'
            if not gated:
                state['baseline']['required_reviews'] = [{'role': 'QA', 'reviewer': 'qa', 'scope': 'all'}]
            with self.subTest(gated=gated), self.assertRaisesRegex(ValueError, 'self_check requires ungated'):
                ledger.initialize(self.path, state)
            self.assertFalse(self.path.exists())

    def test_legacy_verification_and_explicit_independence_cannot_be_downgraded(self):
        state = self.start()
        self.review(state, 'SelfCheck', 'writer')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.assertEqual(self.fixture_readiness(state)['verification'], 'independent_final_qa')
        before = self.path.read_bytes()
        state['baseline'].update(verification='self_check', plan='p2')
        with self.assertRaisesRegex(ValueError, 'cannot be downgraded'):
            ledger.update(self.path, state, 0, 'evade legacy independent QA')
        self.assertEqual(self.path.read_bytes(), before)

    def test_self_check_can_upgrade_and_cannot_return_to_self_review(self):
        state = self.initial()
        state['baseline']['verification'] = 'self_check'
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        self.review(state, 'SelfCheck', 'writer')
        state['baseline']['verification'] = 'independent_final_qa'
        with self.assertRaisesRegex(ValueError, 'fresh version'):
            ledger.update(self.path, state, 0, 'silent policy change')
        state['baseline']['plan'] = 'p2'
        result = ledger.update(self.path, state, 0, 'upgrade independent review')
        self.assertEqual(result['delivery'], 'HOLD')
        state = ledger.read_json(self.path)
        self.review(state)
        result = ledger.update(self.path, state, 1, 'independent current check')
        self.assertEqual(result['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        state['baseline'].update(verification='self_check', plan='p3')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'cannot be downgraded'):
            ledger.update(self.path, state, 2, 'discard independent requirement')
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_verification_policy_rejects_cli_write_without_mutation(self):
        state = self.start()
        before = self.path.read_bytes()
        for policy in ('none', False, None, {}, []):
            candidate = copy.deepcopy(state)
            candidate['baseline'].update(verification=policy, plan='p2')
            path = self.root / 'candidate.json'
            path.write_text(json.dumps(candidate), encoding='utf-8')
            result = subprocess.run([sys.executable, str(HELPER), 'update', '--ledger', str(self.path),
                '--input', str(path), '--expected-revision', '0', '--reason', 'invalid policy'],
                capture_output=True, text=True, timeout=15)
            with self.subTest(policy=policy):
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(self.path.read_bytes(), before)

    def test_implementation_developer_can_accept_design_but_cannot_be_qa(self):
        state = self.start(True)
        state['baseline']['writers'].extend(['developer', 'architect'])
        for role in ('Architect', 'Developer', 'QA'):
            self.review(state, role, role.lower())
        self.assertEqual(self.fixture_readiness(state)['gate'], 'PASS')
        self.review(state, 'FinalQA', 'developer')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, 'FinalQA', 'independent')
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        self.review(state, 'QA', 'qa')
        state['baseline']['writers'].append('qa')
        self.assertEqual(self.fixture_readiness(state)['gate'], 'HOLD')

    def test_writer_originator_confirmation_requires_independent_qa_closure(self):
        state = self.start()
        self.material(state)
        state['issues'][0]['originators'] = [{'reviewer': 'writer', 'role': 'Developer', 'statement': 'original defect'}]
        confirmation = self.review(state, 'Developer', 'writer', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=confirmation['id'])
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        closure = self.review(state, 'QA', 'independent', issues=['bug'])
        state['issues'][0]['closed_by'] = closure['id']
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_new_writer_originators_require_roles_on_all_recording_routes(self):
        new = self.initial()
        self.material(new)
        issue = new['issues'][0]
        origin = {'reviewer': 'writer', 'statement': 'original defect'}
        invalid = (origin, {**origin, 'role': 'QA'}, {**origin, 'role': 'FinalQA'})
        for entry in invalid:
            with self.subTest(entry=entry):
                issue['originators'] = [entry]
                with self.assertRaisesRegex(ValueError, 'writer originator.*role'):
                    ledger.initialize(self.path, new)
                self.assertFalse(self.path.exists())

        self.start()
        before = self.path.read_bytes()
        for entry in invalid:
            with self.subTest(entry=entry):
                issue['originators'] = [entry]
                state = ledger.read_json(self.path)
                state['issues'].append(issue)
                with self.assertRaisesRegex(ValueError, 'writer originator.*role'):
                    ledger.update(self.path, state, 0, 'new issue')
                with self.assertRaisesRegex(ValueError, 'writer originator.*role'):
                    ledger.mutate(self.path, 'add-issue', 0, 'new issue', issue)
                self.assertEqual(self.path.read_bytes(), before)

        state = ledger.read_json(self.path)
        self.material(state)
        ledger.mutate(self.path, 'add-issue', 0, 'record nonwriter origin', state['issues'][0])
        before = self.path.read_bytes()
        for entry in invalid:
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, 'writer originator.*role'):
                ledger.mutate(self.path, 'update-issue', 1, 'append writer origin',
                              {'id': 'bug', 'append_originators': [entry]})
            self.assertEqual(self.path.read_bytes(), before)
        ledger.mutate(self.path, 'update-issue', 1, 'record writer origin',
                      {'id': 'bug', 'append_originators': [{**origin, 'role': 'Developer'}]})

    def test_legacy_writer_role_clarification_is_audited_and_preserves_attribution(self):
        state = self.initial()
        self.material(state)
        original = {'reviewer': 'writer', 'statement': 'original defect'}
        state['issues'][0]['originators'] = [original]
        self.review(state, 'Developer', 'writer', issues=['bug'])
        closure = self.review(state, 'QA', 'independent', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(self.save_legacy_roleless_writer(state)['delivery'], 'PASS')

        before = self.path.read_bytes()
        candidate = ledger.read_json(self.path)
        candidate['issues'][0]['originators'][0]['role'] = 'Developer'
        with self.assertRaisesRegex(ValueError, 'attribution cannot be rewritten'):
            ledger.update(self.path, candidate, 0, 'direct attribution edit')
        clarification = {'index': 0, 'reviewer': 'writer', 'role': 'Developer'}
        for changes, error in (({'reviewer': 'someone else'}, 'reviewer'),
                               ({'index': True}, 'originator index'),
                               ({'role': 'FinalQA'}, 'writer originator'),
                               ({'role': 'Architect'}, 'already resolves')):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, error):
                ledger.mutate(self.path, 'update-issue', 0, 'invalid legacy clarification',
                              {'id': 'bug', 'append_aliases': ['must not save'],
                               'clarify_originator_role': {**clarification, **changes}})
            self.assertEqual(self.path.read_bytes(), before)

        payload = {'id': 'bug', 'append_aliases': ['retained evidence'],
                   'clarify_originator_role': clarification}
        result = self.narrow_cli('update-issue', 0, payload)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['delivery'], 'PASS')
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['issues'][0]['originators'], [original])
        self.assertEqual(saved['issues'][0]['aliases'], ['retained evidence'])
        self.assertEqual(saved['reviews'], json.loads(before)['reviews'])
        self.assertEqual(saved['audit'][:-1], json.loads(before)['audit'])
        self.assertEqual(saved['audit'][-1]['originator_role_clarification'], {'issue': 'bug', **clarification})
        self.assertEqual(saved['audit'][-1]['originator_role_repair'],
                         {'id': 'bug', 'originator_index': 0, 'role': 'Developer',
                          'evidence': saved['audit'][-1]['reason']})
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'already.*role'):
            ledger.mutate(self.path, 'update-issue', 1, 'duplicate clarification', payload)
        self.assertEqual(self.path.read_bytes(), before)

        # Older multi-platform versions filled the original role and wrote only the legacy audit field.
        del saved['audit'][-1]['originator_role_repair']
        saved['issues'][0]['originators'][0]['role'] = 'Developer'
        ledger.save(self.path, saved)
        self.assertEqual(ledger.readiness(ledger.read_json(self.path), self.path)['delivery'], 'PASS')

    def test_legacy_writer_clarification_needs_direct_confirmation(self):
        state = self.initial()
        self.material(state)
        state['issues'][0]['originators'][0]['reviewer'] = 'writer'
        closure = self.review(state, 'QA', 'independent', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(self.save_legacy_roleless_writer(state)['delivery'], 'HOLD')
        result = ledger.mutate(self.path, 'update-issue', 0, 'confirm original assignment',
                               {'id': 'bug', 'clarify_originator_role':
                                {'index': 0, 'reviewer': 'writer', 'role': 'Developer'}})
        self.assertEqual(result['delivery'], 'HOLD')
        state = ledger.read_json(self.path)
        confirmation = self.review(state, 'Developer', 'writer', issues=['bug'])
        result = ledger.mutate(self.path, 'record-review', 1, 'record direct confirmation', confirmation)
        self.assertEqual(result['delivery'], 'PASS')

    def test_roleless_writer_needs_unique_issue_specific_role_and_independent_closure(self):
        state = self.initial()
        self.material(state)
        state['issues'][0]['originators'][0]['reviewer'] = 'writer'
        self.review(state, 'Developer', 'writer')  # Not issue-specific.
        closure = self.review(state, 'QA', 'independent', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(self.save_legacy_roleless_writer(state)['gate'], 'HOLD')

        state = ledger.read_json(self.path)
        confirmation = self.review(state, 'Developer', 'writer', issues=['bug'])
        self.assertEqual(ledger.mutate(self.path, 'record-review', 0, 'specific confirmation', confirmation)
                         ['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        ambiguous = self.review(state, 'Architect', 'writer', issues=['bug'])
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'second possible role', ambiguous)
                         ['gate'], 'HOLD')
        state = ledger.read_json(self.path)
        dissent = self.review(state, 'Architect', 'writer', issues=['bug'], verdict='REJECTED')
        ledger.mutate(self.path, 'record-review', 2, 'record role-specific dissent', dissent)
        repair = {'id': 'bug', 'originator_index': 0, 'role': 'Developer', 'evidence': 'original assignment'}
        result = self.narrow_cli('repair-originator-role', 3, repair)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['gate'], 'HOLD')
        state = ledger.read_json(self.path)
        self.assertNotIn('role', state['issues'][0]['originators'][0])
        self.assertEqual(state['audit'][-1]['originator_role_repair'], repair)
        self.assertEqual(state['reviews'][-1]['verdict'], 'REJECTED')
        confirms = self.review(state, 'Architect', 'writer', issues=['bug'])
        self.assertEqual(ledger.mutate(self.path, 'record-review', 4, 'clear separate dissent', confirms)
                         ['delivery'], 'PASS')

    def test_roleless_writer_ignores_ineligible_qa_roles_but_retains_issue_rejections(self):
        for role in ('QA', 'FinalQA'):
            for verdict in ('APPROVED', 'REJECTED'):
                with self.subTest(role=role, verdict=verdict):
                    self.path = self.root / (role + verdict + '.json')
                    state = self.initial()
                    self.material(state)
                    state['issues'][0]['originators'][0]['reviewer'] = 'writer'
                    self.review(state, 'Developer', 'writer', issues=['bug'])
                    self.review(state, role, 'writer', issues=['bug'], verdict=verdict)
                    closure = self.review(state, 'QA', 'independent', issues=['bug'])
                    state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
                    self.review(state)
                    expected = [] if verdict == 'APPROVED' else ['unresolved material issue: bug']
                    result = self.save_legacy_roleless_writer(state)
                    self.assertEqual(result['gate_blockers'], expected)
                    if verdict == 'APPROVED':
                        self.assertEqual(result['delivery'], 'PASS')
                    original = self.path.read_bytes()
                    repair = {'id': 'bug', 'originator_index': 0, 'role': 'Developer',
                              'evidence': 'original assignment'}
                    with self.assertRaisesRegex(ValueError, 'role already resolves'):
                        ledger.repair_originator_role(self.path, repair, 0, 'unnecessary role repair')
                    self.assertEqual(self.path.read_bytes(), original)

    def test_roleless_originator_ignores_qa_evidence_before_successor_authorization(self):
        for verdict in ('APPROVED', 'REJECTED'):
            with self.subTest(verdict=verdict):
                self.path = self.root / (verdict + '.json')
                state = self.initial()
                self.material(state)
                self.review(state, 'Developer', 'original', issues=['bug'])
                closure = self.review(state, 'QA', 'independent', issues=['bug'])
                state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
                self.review(state, 'QA', 'successor', issues=['bug'])
                self.review(state)
                self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')

                state = ledger.read_json(self.path)
                self.transfer(state)
                state['counters']['recoveries']['QA/all']['used'] = 0
                state['counters']['recovery_total']['used'] = 0
                self.review(state, 'QA', 'successor', issues=['bug'])
                ledger.update(self.path, state, 0, 'record appointment before used recovery')
                result = ledger.mutate(self.path, 'consume-budget', 1, 'record the used attempt',
                                       counter_name='recoveries', key='QA/all', phase='use')
                self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'), result['blockers'])
                repair = {'id': 'bug', 'originator_index': 0, 'role': 'Developer', 'evidence': 'original assignment'}
                with self.assertRaisesRegex(ValueError, 'role already resolves'):
                    ledger.repair_originator_role(self.path, repair, 2, 'role is already established')

                state = ledger.read_json(self.path)
                late = self.review(state, 'QA', 'successor', issues=['bug'],
                                   verified_at='2026-10-31T10:01:01+00:00')
                result = ledger.mutate(self.path, 'record-review', 2, 'late successor approval', late)
                self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'), result['blockers'])

                state = ledger.read_json(self.path)
                applicable = self.review(state, 'QA', 'successor', issues=['bug'], verdict=verdict)
                result = ledger.mutate(self.path, 'record-review', 3, 'authorized review', applicable)
                self.assertIn('unresolved material issue: bug', result['gate_blockers'])
                result = ledger.repair_originator_role(self.path, repair, 4, 'resolve genuine ambiguity')
                self.assertEqual(result['gate'], 'PASS' if verdict == 'APPROVED' else 'HOLD')

    def test_originator_role_write_validation_and_legacy_repair(self):
        for bad_role in ('', '  ', None, True, 7, [], {}):
            with self.subTest(role=bad_role):
                state = self.initial()
                self.material(state)
                state['issues'][0]['originators'][0]['role'] = bad_role
                with self.assertRaisesRegex(ValueError, 'originator role'):
                    ledger.initialize(self.path, state)
                self.assertFalse(self.path.exists())
        state = self.start()
        self.material(state)
        issue = state['issues'][0]
        issue['originators'][0]['role'] = []
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'originator role'):
            ledger.update(self.path, state, 0, 'invalid new role')
        for action, payload in (('add-issue', issue),
                                ('update-issue', {'id': 'bug', 'append_originators': issue['originators']})):
            if action == 'update-issue':
                clean = copy.deepcopy(state)
                del clean['issues'][0]['originators'][0]['role']
                ledger.update(self.path, clean, 0, 'record plain originator')
                before = self.path.read_bytes()
            rev = ledger.read_json(self.path)['revision']
            with self.assertRaisesRegex(ValueError, 'originator role'):
                ledger.mutate(self.path, action, rev, 'invalid role', payload)
            self.assertEqual(self.path.read_bytes(), before)

        legacy = ledger.read_json(self.path)
        legacy['issues'][0]['originators'][0]['role'] = {'bad': 'legacy value'}
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        result = ledger.readiness(legacy, self.path)
        self.assertTrue(result['valid'])
        self.assertEqual(result['gate'], 'HOLD')
        self.assertTrue(any('malformed originator role' in b for b in result['gate_blockers']))
        ledger.mutate(self.path, 'update-issue', 1, 'unrelated update',
                      {'id': 'bug', 'append_aliases': ['retained history']})
        repair = {'id': 'bug', 'originator_index': 0, 'role': 'QA', 'evidence': 'archived assignment'}
        before = self.path.read_bytes()
        for bad in (dict(repair, role=[]), dict(repair, originator_index=True), dict(repair, originator_index=1)):
            self.assertEqual(self.narrow_cli('repair-originator-role', 2, bad).returncode, 2)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.narrow_cli('repair-originator-role', 2, repair).returncode, 0)
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['issues'][0]['originators'], legacy['issues'][0]['originators'])
        self.assertEqual(saved['audit'][-1]['originator_role_repair'], repair)
        self.assertEqual(self.narrow_cli('repair-originator-role', 3, dict(repair, role='Developer')).returncode, 2)
        self.review(saved, 'QA', 'original', issues=['bug'])
        closure = self.review(saved, 'QA', 'independent', issues=['bug'])
        saved['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(saved)
        self.assertEqual(ledger.update(self.path, saved, 3, 'verify repair and closure')['delivery'], 'PASS')

    def test_stale_pair_snapshot_and_self_qa_hold(self):
        state = self.start()
        review = self.review(state)
        for key, value in (('spec', 'old'), ('plan', 'old'), ('snapshot', 'old'), ('reviewer', 'writer'), ('directly_verified', False)):
            candidate = copy.deepcopy(state)
            candidate['reviews'][0][key] = value
            with self.subTest(key=key):
                self.assertEqual(self.fixture_readiness(candidate)['delivery'], 'HOLD')

    def test_summary_approval_does_not_erase_material_issue(self):
        state = self.start()
        self.material(state)
        self.review(state)
        self.assertIn('unresolved material issue: bug', self.fixture_readiness(state)['blockers'])
        state['issues'][0]['status'] = 'RESOLVED'
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_valid_transfer_requires_direct_current_evidence_preserves_dissent(self):
        state = self.start()
        self.material(state)
        self.review(state, 'QA', 'original', verdict='REJECTED', issues=['bug'])
        ledger.update(self.path, state, 0, 'original finding')
        state = ledger.read_json(self.path)
        self.transfer(state)
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        closure = self.review(state, 'QA', 'successor', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.assertEqual(ledger.update(self.path, state, 1, 'successor verified reproduction')['delivery'], 'PASS')
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['issues'][0]['originators'][0]['statement'], 'original dissent')
        self.assertEqual(saved['reviews'][0]['verdict'], 'REJECTED')
        self.assertEqual(saved['audit'][1]['issue_states'][0]['status'], 'OPEN')
        for mutate in ('blind', 'stale', 'writer', 'exhausted', 'wrong_scope'):
            bad = copy.deepcopy(saved)
            if mutate == 'blind':
                bad['reviews'][-1]['directly_verified'] = False
            elif mutate == 'stale':
                bad['transfers'][0]['plan'] = 'old'
            elif mutate == 'writer':
                bad['baseline']['writers'].append('successor')
            elif mutate == 'wrong_scope':
                bad['transfers'][0]['role'] = 'Architect'
            else:
                limit = ledger.defaults()['recovery_per_role_or_operation']
                bad['counters']['recoveries']['QA/all'] = {'reserved': limit + 1, 'used': 1}
                bad['counters']['recovery_total']['reserved'] = limit + 1
            with self.subTest(mutate=mutate):
                self.assertEqual(self.fixture_readiness(bad)['delivery'], 'HOLD')

    def test_transfer_retains_original_deadline_and_rejects_late_verification(self):
        state = self.start()
        self.material(state)
        self.transfer(state)
        ledger.update(self.path, state, 0, 'original deadline retained')
        state = ledger.read_json(self.path)
        self.review(state)
        closure = self.review(state, 'QA', 'successor', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        closure['verified_at'] = '2026-10-31T10:01:01+00:00'
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        state['review_deadlines']['QA/all']['at'] = '2026-10-31T10:02:00+00:00'
        with self.assertRaisesRegex(ValueError, 'deadline cannot be renewed'):
            ledger.update(self.path, state, 1, 'renewed successor deadline')
        state['review_deadlines'] = {}
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_pre_handoff_review_cannot_discharge_plan_or_material_responsibility(self):
        state = self.initial(gated=True)
        state['baseline']['required_reviews'][-1]['reviewer'] = 'original'
        self.material(state)
        self.review(state, 'Architect', 'architect')
        self.review(state, 'Developer', 'developer')
        self.review(state, 'QA', 'original', verdict='REJECTED', issues=['bug'])
        pre_handoff = self.review(state, 'QA', 'successor', issues=['bug'])
        self.review(state)
        ledger.initialize(self.path, state)

        candidate = ledger.read_json(self.path)
        self.transfer(candidate)
        closer = self.review(candidate, 'QA', 'closer', issues=['bug'])
        candidate['issues'][0].update(status='RESOLVED', closed_by=closer['id'])
        result = ledger.update(self.path, candidate, 0, 'appoint exact QA successor')
        self.assertIn('missing current applicable approval: QA/all', result['gate_blockers'])
        self.assertIn('unresolved material issue: bug', result['gate_blockers'])

        candidate = ledger.read_json(self.path)
        self.assertEqual(candidate['audit'][0]['reviews_appended'][3], pre_handoff['id'])
        self.assertEqual(candidate['audit'][1]['transfers_appended'], ['replacement'])
        for role, fields, expected in (('Developer', {}, 'HOLD'),
                                       ('QA', {'verified_at': '2026-10-31T10:02:00+00:00'}, 'HOLD'),
                                       ('QA', {}, 'PASS')):
            review = self.review(candidate, role, 'successor', issues=['bug'], **fields)
            rev = candidate['revision']
            result = ledger.mutate(self.path, 'record-review', rev, 'record successor evidence', review)
            self.assertEqual((result['gate'], result['delivery']), (expected, expected))
            candidate = ledger.read_json(self.path)

    def test_later_transfer_authorization_cannot_qualify_earlier_successor_review(self):
        for missing in ('deadline', 'used recovery'):
            with self.subTest(missing=missing):
                self.path = self.root / (missing + '.json')
                state = self.initial(gated=True)
                state['baseline']['required_reviews'][-1]['reviewer'] = 'original'
                self.material(state)
                self.transfer(state)
                if missing == 'deadline':
                    deadline = state['review_deadlines'].pop('QA/all')
                else:
                    state['counters']['recoveries']['QA/all']['used'] = 0
                    state['counters']['recovery_total']['used'] = 0
                self.review(state, 'Architect', 'architect')
                self.review(state, 'Developer', 'developer')
                self.review(state, 'QA', 'original', verdict='REJECTED', issues=['bug'])
                self.review(state, 'QA', 'successor', issues=['bug'])
                closer = self.review(state, 'QA', 'closer', issues=['bug'])
                state['issues'][0].update(status='RESOLVED', closed_by=closer['id'])
                self.review(state)
                self.assertEqual(ledger.initialize(self.path, state)['gate'], 'HOLD')

                state = ledger.read_json(self.path)
                if missing == 'deadline':
                    state['review_deadlines']['QA/all'] = deadline
                else:
                    state['counters']['recoveries']['QA/all']['used'] = 1
                    state['counters']['recovery_total']['used'] = 1
                result = ledger.update(self.path, state, 0, 'record previously missing authorization')
                self.assertIn('missing current applicable approval: QA/all', result['gate_blockers'])
                self.assertIn('unresolved material issue: bug', result['gate_blockers'])

                state = ledger.read_json(self.path)
                review = self.review(state, 'QA', 'successor', issues=['bug'])
                self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'review under valid handoff', review)['delivery'],
                                 'PASS')

    def test_legacy_transfer_requires_provably_fresh_successor_review(self):
        candidate = self.initial()
        self.material(candidate)
        self.transfer(candidate)
        closure = self.review(candidate, 'QA', 'successor', issues=['bug'])
        candidate['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(candidate)
        self.assertEqual(ledger.initialize(self.path, candidate)['delivery'], 'PASS')
        legacy = ledger.read_json(self.path)
        for entry in legacy['audit']:
            del entry['reviews_appended'], entry['transfers_appended']
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        result = ledger.readiness(legacy, self.path)
        self.assertTrue(result['valid'])
        self.assertIn('unresolved material issue: bug', result['gate_blockers'])
        fresh = self.review(legacy, 'QA', 'successor', issues=['bug'])
        legacy['issues'][0]['closed_by'] = fresh['id']
        self.assertEqual(ledger.update(self.path, legacy, 0, 'reassess audited legacy handoff')['delivery'], 'PASS')

    def test_reopened_issue_requires_new_closer_and_all_confirmations(self):
        state = self.initial()
        self.material(state)
        origin = self.review(state, 'QA', 'original', issues=['bug'])
        closure = self.review(state, 'QA', 'closer', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')

        state = ledger.read_json(self.path)
        state['issues'][0]['status'] = 'CONTESTED'
        same_revision = self.review(state, 'QA', 'original', issues=['bug'])
        self.assertEqual(ledger.update(self.path, state, 0, 'reopened with new reproduction')['gate'], 'HOLD')
        result = ledger.mutate(self.path, 'update-issue', 1, 'try previous closure',
                               {'id': 'bug', 'status': 'RESOLVED', 'closed_by': closure['id']})
        self.assertIn('unresolved material issue: bug', result['gate_blockers'])

        state = ledger.read_json(self.path)
        new_closure = self.review(state, 'QA', 'closer', issues=['bug'])
        state['issues'][0]['closed_by'] = new_closure['id']
        result = ledger.update(self.path, state, 2, 'record fresh closer only')
        self.assertIn('unresolved material issue: bug', result['gate_blockers'])
        state = ledger.read_json(self.path)
        new_confirmation = self.review(state, 'QA', 'original', issues=['bug'])
        result = ledger.mutate(self.path, 'record-review', 3, 'originator confirms current repair', new_confirmation)
        self.assertEqual(result['delivery'], 'PASS')
        state = ledger.read_json(self.path)
        self.assertEqual([entry['issue_states'][0]['status'] for entry in state['audit'][:3]],
                         ['RESOLVED', 'CONTESTED', 'RESOLVED'])
        self.assertEqual(state['audit'][0]['reviews_appended'][:2], [origin['id'], closure['id']])
        self.assertEqual(state['audit'][1]['reviews_appended'], [same_revision['id']])

    def test_historical_closure_cannot_hide_latest_closer_or_other_dissent(self):
        state = self.start()
        self.material(state)
        self.review(state, 'QA', 'original', issues=['bug'])
        closure = self.review(state, 'QA', 'closer', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        self.review(state, 'QA', 'closer', verdict='REJECTED', issues=['bug'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, 'QA', 'closer', issues=['bug'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')
        self.review(state, 'Developer', 'new-dissenter', verdict='REJECTED', issues=['bug'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        # Another role's summary approval does not settle the disputed issue.
        self.review(state, 'QA', 'new-dissenter', issues=['bug'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        self.review(state, 'Developer', 'new-dissenter', issues=['bug'])
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'PASS')

    def test_chained_successors_cannot_renew_original_deadline_via_new_key(self):
        state = self.start()
        self.material(state)
        self.transfer(state)
        self.review(state)
        second = copy.deepcopy(state['transfers'][0])
        second.update(id='second-replacement', **{'from': 'successor', 'to': 'successor2'},
                      recovery_key='QA/new-key')
        state['transfers'].append(second)
        state['review_deadlines']['QA/new-key'] = {'reviewer': 'successor', 'role': 'QA',
                                                  'scope': 'all', 'at': '2026-10-31T10:05:00+00:00'}
        state['counters']['recoveries']['QA/new-key'] = {'reserved': 1, 'used': 1}
        state['counters']['recovery_total'] = {'reserved': 2, 'used': 2}
        closure = self.review(state, 'QA', 'successor2', issues=['bug'], verified_at='2026-10-31T10:04:00+00:00')
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        with self.assertRaisesRegex(ValueError, 'chained reviewer replacement'):
            self.fixture_readiness(state)

    def test_history_attribution_counters_and_responsibilities_cannot_reset(self):
        state = self.start(True)
        self.material(state)
        self.review(state)
        state['counters']['repairs'] = {'reserved': 1, 'used': 1}
        ledger.update(self.path, state, 0, 'first batch')
        saved = ledger.read_json(self.path)
        for kind in ('issue', 'origin', 'review', 'audit', 'counter', 'writers', 'gate', 'responsibility', 'level'):
            candidate = copy.deepcopy(saved)
            if kind == 'issue': candidate['issues'] = []
            if kind == 'origin': candidate['issues'][0]['originators'][0]['statement'] = 'rewritten'
            if kind == 'review': candidate['reviews'] = []
            if kind == 'audit': candidate['audit'][0]['reason'] = 'rewrite'
            if kind == 'counter': candidate['counters']['repairs'] = {'reserved': 0, 'used': 0}
            if kind == 'writers': candidate['baseline']['writers'] = []
            if kind == 'gate': candidate['baseline']['gated'] = False
            if kind == 'responsibility': candidate['baseline']['required_reviews'] = []
            if kind == 'level': candidate['baseline']['level'] = 'L3'
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                ledger.update(self.path, candidate, 1, 'attempted reset')
        self.assertEqual(ledger.read_json(self.path), saved)

    def test_checkpoint_claim_does_not_extend_recovery_or_grant_approval(self):
        state = self.start()
        state['counters']['repairs']['reserved'] = ledger.defaults()['repair_batches'] + 1
        self.review(state)
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')
        state['continuation'] = {'source': 'human message reference', 'scope': 'task', 'repair_extension': True}
        result = self.fixture_readiness(state)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertFalse(result['authority_claims_verified'])
        state['counters']['recovery_total']['reserved'] = ledger.defaults()['recovery_total'] + 1
        self.assertEqual(self.fixture_readiness(state)['delivery'], 'HOLD')

    def test_ownership_and_path_escapes(self):
        state = self.start()
        def item(path, ident='work'):
            return {'id': ident, 'owner': 'writer', 'status': 'ACTIVE', 'files': [path]}
        for path in ('../outside.py', 'sub/../../outside.py', r'sub\..\outside.py',
                     str(self.root / 'absolute.py'), r'C:\outside.py', r'\outside.py',
                     r'\\server\share\outside.py', 'C:relative.py', '*.py', '.'):
            candidate = copy.deepcopy(state)
            candidate['work_items'] = [item(path)]
            with self.subTest(path=path), self.assertRaises(ValueError):
                ledger.validate(candidate)
        state['work_items'] = [item('source.py'), item('./SOURCE.py', 'second')]
        with self.assertRaises(ValueError):
            ledger.validate(state)
        state['work_items'][1]['status'] = 'DONE'
        ledger.validate(state)

    def posix_separator_model(self, backslash):
        # Windows already treats backslashes as separators. On that host only,
        # model POSIX's raw spelling as a distinct, literal relative name.
        def native_path(value, *parts):
            if sys.platform == 'win32' and value == backslash:
                value = value.replace('\\', '_')
            return Path(value, *parts)
        return mock.patch.object(ledger, 'Path', side_effect=native_path)

    def test_portable_separators_cannot_create_two_active_owners(self):
        state = self.initial()
        state['baseline']['writers'].append('other-writer')
        backslash = r'src\result.py'
        state['work_items'] = [
            {'id': 'first', 'owner': 'writer', 'status': 'ACTIVE', 'files': ['src/result.py']},
            {'id': 'second', 'owner': 'other-writer', 'status': 'ACTIVE', 'files': [backslash]},
        ]
        with self.posix_separator_model(backslash):
            with self.assertRaisesRegex(ValueError, 'duplicate active file ownership'):
                ledger.initialize(self.path, state)
        self.assertFalse(self.path.exists())

    def test_symlink_escape(self):
        with tempfile.TemporaryDirectory() as external:
            try:
                (self.root / 'link').symlink_to(external, target_is_directory=True)
            except OSError:
                self.skipTest('host cannot create symlinks')
            state = self.start()
            for filename in ('link/out.py', r'link\out.py'):
                state['work_items'] = [{'id': 'work', 'owner': 'writer', 'status': 'ACTIVE',
                                        'files': [filename]}]
                with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, 'escapes project root'):
                    ledger.validate(state)

    def test_stale_concurrent_revision_preserves_winner(self):
        candidate = self.start()
        ledger.update(self.path, candidate, 0, 'winner')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'stale expected revision'):
            ledger.update(self.path, candidate, 0, 'stale writer')
        self.assertEqual(self.path.read_bytes(), before)

    def test_concurrent_cli_writers_have_one_cas_winner(self):
        state = self.start()
        candidate = self.root / 'candidate.json'
        candidate.write_text(json.dumps(state), encoding='utf-8')
        command = [sys.executable, str(HELPER), 'update', '--ledger', str(self.path),
                   '--input', str(candidate), '--expected-revision', '0', '--reason', 'concurrent update']
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        try:
            results = [process.communicate(timeout=15) for process in processes]
            self.assertEqual(sorted(p.returncode for p in processes), [0, 2], results)
            self.assertEqual(ledger.read_json(self.path)['revision'], 1)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

    def test_changed_acceptance_and_reverted_versions_cannot_reuse_approvals(self):
        state = self.start()
        self.review(state)
        ledger.update(self.path, state, 0, 'original QA')
        state = ledger.read_json(self.path)
        state['baseline']['acceptance'].append('new behavior')
        with self.assertRaisesRegex(ValueError, 'fresh version'):
            ledger.update(self.path, state, 1, 'silent material change')
        state['baseline']['plan'] = 'p2'
        self.assertEqual(ledger.update(self.path, state, 1, 'new version')['delivery'], 'HOLD')
        state = ledger.read_json(self.path)
        state['baseline']['plan'] = 'p1'
        with self.assertRaisesRegex(ValueError, 'cannot be reused'):
            ledger.update(self.path, state, 2, 'reuse historical signoff')

    def test_corrupt_store_and_init_never_reset(self):
        for payload in (b'{broken', b'{}', b'[]', b'{"schema_version":1,"schema_version":1}'):
            self.path.write_bytes(payload)
            with self.assertRaises((ValueError, TypeError)):
                ledger.initialize(self.path, self.initial())
            with self.assertRaises((ValueError, TypeError)):
                ledger.update(self.path, {}, 0, 'reset')
            self.assertEqual(self.path.read_bytes(), payload)

    def test_atomic_failure_preserves_previous_state(self):
        state = self.start()
        before = self.path.read_bytes()
        # The imported helper retains its own os module namespace.
        with mock.patch('os.replace', side_effect=OSError('replace failed')):
            with self.assertRaises(OSError):
                ledger.update(self.path, state, 0, 'failure')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob('.*.tmp')), [])
        ledger.update(self.path, state, 0, 'lock released')

    def test_cli_distinguishes_hold_malformed_and_ready(self):
        state = self.start()
        command = [sys.executable, str(HELPER), 'check', '--ledger', str(self.path)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(json.loads(result.stdout)['valid'])
        self.review(state)
        ledger.update(self.path, state, 0, 'verified')
        self.assertEqual(subprocess.run(command, capture_output=True, timeout=15).returncode, 0)
        self.path.write_text('{broken', encoding='utf-8')
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(json.loads(result.stdout)['valid'])

    def test_cli_ascii_json_with_cp1252(self):
        state = self.initial()
        work_id = 'work-\u6771'
        state['work_items'] = [{'id': work_id, 'owner': 'writer', 'files': [], 'status': 'PENDING'}]
        source = self.root / 'initial.json'
        source.write_text(json.dumps(state), encoding='utf-8')
        env = {**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'}
        base = [sys.executable, str(HELPER)]
        target = ['--ledger', str(self.path)]
        init = subprocess.run(base + ['init', *target, '--input', str(source), '--reason', 'initial'],
                              env=env, capture_output=True, timeout=15)
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
        result = json.loads(init.stdout.decode('ascii'))
        saved = ledger.read_json(self.path)
        self.assertEqual(result['revision'], 0)
        self.assertEqual(saved['revision'], 0)
        self.assertEqual(saved['work_items'][0]['id'], work_id)
        self.assertIn('unfinished required work: ' + work_id, result['blockers'])
        self.assertEqual(result, ledger.readiness(saved, self.path))
        for stage, expected in (('delivery', 1), ('gate', 0)):
            with self.subTest(stage=stage):
                check = subprocess.run(base + ['check', *target, '--stage', stage],
                                       env=env, capture_output=True, timeout=15)
                self.assertEqual(check.returncode, expected, check.stdout + check.stderr)
                self.assertEqual(json.loads(check.stdout.decode('ascii')), result)

    def test_cli_plan_gate_succeeds_before_final_delivery(self):
        state = self.start(True)
        for role in ('Architect', 'Developer', 'QA'):
            self.review(state, role, role.lower())
        ledger.update(self.path, state, 0, 'current plan approvals')
        command = [sys.executable, str(HELPER), 'check', '--ledger', str(self.path)]
        gate = subprocess.run(command + ['--stage', 'gate'], capture_output=True, text=True, timeout=15)
        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)
        result = json.loads(gate.stdout)
        self.assertEqual(result['gate'], 'PASS')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertEqual(result['gate_blockers'], [])
        delivery = subprocess.run(command + ['--stage', 'delivery'], capture_output=True, text=True, timeout=15)
        self.assertEqual(delivery.returncode, 1, delivery.stdout + delivery.stderr)

    def narrow_cli(self, action, revision, payload=None, *extra):
        command = [sys.executable, str(HELPER), action, '--ledger', str(self.path),
                   '--expected-revision', str(revision), '--reason', 'targeted ledger operation']
        if payload is not None:
            source = self.root / 'operation.json'
            source.write_text(json.dumps(payload), encoding='utf-8')
            command += ['--input', str(source)]
        return subprocess.run(command + list(extra), capture_output=True, text=True, timeout=15)

    def test_record_review_preserves_history_and_stale_approval_holds(self):
        state = self.start()
        original_audit = copy.deepcopy(state['audit'])
        rejection = self.review(state, verdict='REJECTED')
        first = self.narrow_cli('record-review', 0, rejection)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        stale = {**rejection, 'id': 'stale', 'verdict': 'APPROVED', 'snapshot': 'old-tree'}
        second = self.narrow_cli('record-review', 1, stale)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)['delivery'], 'HOLD')
        saved = ledger.read_json(self.path)
        self.assertEqual([{k: v for k, v in row.items() if k != 'freshness'}
                          for row in saved['reviews']], [rejection, stale])
        self.assertIn('freshness', saved['reviews'][0])
        self.assertNotIn('freshness', saved['reviews'][1])
        self.assertEqual(saved['audit'][:1], original_audit)
        self.assertEqual(saved['audit'][-1]['action'], 'record-review')
        current = {**rejection, 'id': 'current', 'verdict': 'APPROVED'}
        third = self.narrow_cli('record-review', 2, current)
        self.assertEqual(json.loads(third.stdout)['delivery'], 'PASS')

    def test_issue_operations_cannot_supply_independent_closure(self):
        state = self.start()
        self.material(state)
        issue = state['issues'][0]
        result = self.narrow_cli('add-issue', 0, issue)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        writer = self.review(state, person='writer', issues=['bug'])
        self.assertEqual(self.narrow_cli('record-review', 1, writer).returncode, 0)
        result = self.narrow_cli('update-issue', 2,
                                 {'id': 'bug', 'status': 'RESOLVED', 'closed_by': writer['id']})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['delivery'], 'HOLD')
        qa = self.review(state, issues=['bug'])
        self.assertEqual(self.narrow_cli('record-review', 3, qa).returncode, 0)
        result = self.narrow_cli('update-issue', 4, {'id': 'bug', 'closed_by': qa['id']})
        self.assertEqual(json.loads(result.stdout)['delivery'], 'HOLD')  # original dissent remains
        origin = self.review(state, person='original', issues=['bug'])
        result = self.narrow_cli('record-review', 5, origin)
        self.assertEqual(json.loads(result.stdout)['delivery'], 'PASS')
        self.assertEqual(ledger.read_json(self.path)['issues'][0]['originators'], issue['originators'])

    def test_issue_attribution_appends_and_cannot_be_rewritten(self):
        state = self.start()
        self.material(state)
        self.assertEqual(self.narrow_cli('add-issue', 0, state['issues'][0]).returncode, 0)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'legacy writer'):
            ledger.mutate(self.path, 'update-issue', 1, 'change nonwriter legacy attribution',
                          {'id': 'bug', 'clarify_originator_role':
                           {'index': 0, 'reviewer': 'original', 'role': 'Architect'}})
        self.assertEqual(self.path.read_bytes(), before)
        extra = {'reviewer': 'other', 'statement': 'same reproduced failure'}
        result = self.narrow_cli('update-issue', 1,
                                 {'id': 'bug', 'append_aliases': ['duplicate'], 'append_originators': [extra]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['issues'][0]['originators'], state['issues'][0]['originators'] + [extra])
        before = self.path.read_bytes()
        result = self.narrow_cli('update-issue', 2, {'id': 'bug', 'originators': [extra]})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_narrow_invalid_payloads_preserve_file(self):
        state = self.start()
        review = self.review(state)
        for payload in (None, [], {}, {**review, 'audit': []}, {**review, 'issues': ['missing']},
                        {**review, 'directly_verified': 1}):
            before = self.path.read_bytes()
            # None must still be delivered as JSON null, not omitted CLI input.
            source = self.root / 'invalid.json'
            source.write_text(json.dumps(payload), encoding='utf-8')
            command = [sys.executable, str(HELPER), 'record-review', '--ledger', str(self.path),
                       '--input', str(source), '--expected-revision', '0', '--reason', 'invalid']
            with self.subTest(payload=payload):
                result = subprocess.run(command, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(self.path.read_bytes(), before)

    def test_budget_operations_reserve_use_and_recovery_totals(self):
        self.start()
        reserve = self.narrow_cli('consume-budget', 0, None, '--counter', 'recoveries',
                                  '--key', 'QA/all', '--phase', 'reserve')
        self.assertEqual(reserve.returncode, 0, reserve.stdout + reserve.stderr)
        used = self.narrow_cli('consume-budget', 1, None, '--counter', 'recoveries',
                               '--key', 'QA/all', '--phase', 'use')
        self.assertEqual(used.returncode, 0, used.stdout + used.stderr)
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['counters']['recoveries']['QA/all'], {'reserved': 1, 'used': 1})
        self.assertEqual(saved['counters']['recovery_total'], {'reserved': 1, 'used': 1})
        extra = self.narrow_cli('consume-budget', 2, None, '--counter', 'recoveries', '--key', 'QA/all')
        self.assertEqual(extra.returncode, 0)
        self.assertEqual(json.loads(extra.stdout)['gate'], 'HOLD')  # recorded excess never waived

    def test_gate_blocks_once_the_level_specific_revision_allowance_is_exceeded(self):
        cycles = ledger.defaults()['revision_cycles']
        for level, limit in (('L1', cycles['L1']), ('L2', 2 * cycles['L2']), ('L3', 2 * cycles['L3'])):
            with self.subTest(level=level):
                state = self.initial()
                state['baseline']['level'] = level
                path = self.root / f'{level}.json'
                ledger.initialize(path, state)
                at_limit = ledger.mutate(path, 'consume-budget', 0, 'at limit', counter_name='revisions',
                                         amount=limit)
                above_limit = ledger.mutate(path, 'consume-budget', 1, 'above limit', counter_name='revisions')
                self.assertEqual(at_limit['gate'], 'PASS', at_limit)
                self.assertEqual(above_limit['gate'], 'HOLD', above_limit)
                self.assertIn('revision allowance exceeded without continuation claim', above_limit['gate_blockers'])

    def test_invalid_budget_operations_never_reset_or_write(self):
        self.start()
        for options in ({'amount': 0}, {'amount': -1}, {'amount': True}, {'counter_name': 'unknown'},
                        {'counter_name': 'defects'}, {'key': 'not-allowed'}, {'phase': 'reset'},
                        {'phase': 'use'}):
            before = self.path.read_bytes()
            kwargs = {'counter_name': 'repairs', **options}
            with self.subTest(options=options), self.assertRaises(ValueError):
                ledger.mutate(self.path, 'consume-budget', 0, 'invalid', **kwargs)
            self.assertEqual(self.path.read_bytes(), before)

    def test_concurrent_narrow_mutations_have_one_cas_winner(self):
        self.start()
        command = [sys.executable, str(HELPER), 'consume-budget', '--ledger', str(self.path),
                   '--expected-revision', '0', '--reason', 'concurrent reservation',
                   '--counter', 'repairs', '--phase', 'reserve']
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for _ in range(2)]
        try:
            outputs = [p.communicate(timeout=15) for p in processes]
            self.assertEqual(sorted(p.returncode for p in processes), [0, 2], outputs)
            saved = ledger.read_json(self.path)
            self.assertEqual(saved['revision'], 1)
            self.assertEqual(saved['counters']['repairs'], {'reserved': 1, 'used': 0})
            self.assertEqual(len(saved['audit']), 2)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)


    def declared_review(self, *, status='ACTIVE', self_check=False, no_work=False):
        """Record actual helper-bound evidence for a dirty/untracked local file."""
        delivered = self.root / 'result.py'
        delivered.write_text('original bytes\n', encoding='utf-8')
        state = self.initial()
        state['baseline']['writers'].append('other-writer')
        if self_check:
            state['baseline']['verification'] = 'self_check'
        if no_work:
            state['delivery_files'] = ['result.py']
        else:
            state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': ['result.py'], 'status': status}]
        ledger.initialize(self.path, state)
        state = ledger.read_json(self.path)
        review = self.review(state, role='SelfCheck' if self_check else 'FinalQA',
                             person='writer' if self_check else 'qa')
        ledger.mutate(self.path, 'record-review', 0, 'verify actual current bytes', review)
        return ledger.read_json(self.path), delivered

    @unittest.skipUnless(sys.platform != 'win32', 'requires POSIX executable permissions')
    def test_executable_permission_change_invalidates_review_without_byte_change(self):
        state, delivered = self.declared_review(status='DONE')
        delivered.chmod(0o755)
        review = self.review(state, id='verify-executable')
        ledger.mutate(self.path, 'record-review', 1, 'verify executable file', review)
        state = ledger.read_json(self.path)
        binding = copy.deepcopy(state['reviews'][-1]['freshness']['files'][0])
        self.assertEqual(binding['type'], 'regular')
        self.assertEqual(binding['executable_bits'], 0o111)
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'PASS')
        delivered.chmod(0o644)
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')
        observed = ledger.freshness(state, self.path)['files'][0]
        self.assertEqual(observed['sha256'], binding['sha256'])
        self.assertEqual(observed['executable_bits'], 0)

    def test_readiness_reports_empty_declared_and_unavailable_file_coverage(self):
        state = self.start()
        self.review(state)
        ledger.update(self.path, state, 0, 'verify non-file task')
        state = ledger.read_json(self.path)
        result = ledger.readiness(state, self.path)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['status'], 'EMPTY')
        self.assertEqual(result['file_coverage']['declared_file_count'], 0)
        self.assertIn('does not verify project files', result['file_coverage']['notice'])
        state['delivery_files'] = ['result.py', './result.py']
        result = ledger.readiness(state, self.path)
        self.assertEqual(result['file_coverage']['status'], 'OBSERVED')
        self.assertEqual(result['file_coverage']['declared_file_count'], 1)
        self.assertEqual(result['delivery'], 'HOLD')
        (self.root / 'result.py').mkdir()
        result = ledger.readiness(state, self.path)
        self.assertEqual(result['file_coverage']['status'], 'UNAVAILABLE')
        self.assertEqual(result['delivery'], 'HOLD')

    def test_portable_separators_share_freshness_and_declared_coverage(self):
        backslash = r'src\result.py'
        delivered = self.root / 'src' / 'result.py'
        delivered.parent.mkdir()
        delivered.write_bytes(b'original bytes\n')
        literal = backslash.replace('\\', '_') if sys.platform == 'win32' else backslash
        (self.root / literal).mkdir()  # A raw POSIX spelling is not the declared file.

        state = self.initial()
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'status': 'DONE',
                                'files': ['src/result.py']}]
        self.review(state)
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')
        saved = ledger.read_json(self.path)
        original_review = copy.deepcopy(saved['reviews'][0])
        saved['work_items'][0]['files'].append(backslash)
        saved['delivery_files'] = [backslash, './src//result.py']
        with self.posix_separator_model(backslash):
            result = ledger.update(self.path, saved, 0, 'change path spellings only')
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['declared_file_count'], 1)
        self.assertEqual(result['file_coverage']['status'], 'OBSERVED')
        self.assertEqual(ledger.read_json(self.path)['reviews'][0], original_review)

        delivered.write_bytes(b'changed bytes\n')
        checked = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(self.path)],
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        result = json.loads(checked.stdout)
        self.assertEqual(result['file_coverage']['declared_file_count'], 1)
        self.assertTrue(any('stale final content binding' in item for item in result['blockers']))

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows file identity')
    def test_windows_case_alias_counts_once_without_changing_review_binding(self):
        delivered = self.root / 'Report.txt'
        alias = self.root / 'report.txt'
        data = b'original bytes'
        delivered.write_bytes(data)
        if not alias.exists():
            self.skipTest('fixture directory does not support case aliases')
        self.assertTrue(delivered.samefile(alias))

        state = self.initial()
        state['delivery_files'] = [alias.name]
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'status': 'DONE',
                                'files': [delivered.name]}]
        self.review(state)
        result = ledger.initialize(self.path, state)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['declared_file_count'], 1)
        saved = ledger.read_json(self.path)
        binding = saved['reviews'][0]['freshness']
        self.assertEqual(set(binding), {'files', 'work'})
        self.assertEqual([entry['path'] for entry in binding['files']], ['Report.txt', 'report.txt'])
        self.assertEqual(binding['work'][0]['files'], ['Report.txt'])
        for entry in binding['files']:
            self.assertEqual(set(entry), {'path', 'sha256', 'type', 'executable_bits'})

        native_fstat = os.fstat
        with mock.patch.object(os, 'fstat', side_effect=lambda fd: mock.Mock(
                st_mode=native_fstat(fd).st_mode, st_ino=0, st_dev=0)):
            result = ledger.readiness(saved, self.path)
            self.assertEqual(result['file_coverage']['declared_file_count'], 2)
            self.assertEqual(result['delivery'], 'PASS')

        replacement = self.root / 'replacement.txt'
        replacement.write_bytes(data)
        self.assertFalse(replacement.samefile(delivered))
        replacement.replace(delivered)
        result = ledger.readiness(saved, self.path)
        self.assertEqual(result['file_coverage']['declared_file_count'], 1)
        self.assertEqual(result['delivery'], 'PASS')  # Same bytes/path, new file identity.

        delivered.rename(self.root / 'moved.txt')
        result = ledger.readiness(saved, self.path)
        self.assertEqual(result['file_coverage']['declared_file_count'], 2)  # Both missing.
        self.assertEqual(result['file_coverage']['status'], 'OBSERVED')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertEqual(ledger.read_json(self.path), saved)

    def windows_case_sensitive_directory(self):
        directory = self.root / 'case-sensitive'
        directory.mkdir()
        try:
            enabled = subprocess.run(['fsutil', 'file', 'setCaseSensitiveInfo', str(directory), 'enable'],
                                     capture_output=True, text=True, timeout=15)
        except FileNotFoundError:
            self.skipTest('fsutil unavailable')
        if enabled.returncode:
            self.skipTest('fixture case sensitivity unavailable: ' + (enabled.stderr or enabled.stdout).strip())
        return directory

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows case-sensitive names')
    def test_windows_distinct_case_sensitive_files_count_separately(self):
        directory = self.windows_case_sensitive_directory()
        first, second = directory / 'Report.txt', directory / 'report.txt'
        first.write_bytes(b'identical bytes')
        with second.open('xb') as stream:
            stream.write(b'identical bytes')
        self.assertFalse(first.samefile(second))

        state = self.initial()
        state['delivery_files'] = [path.relative_to(self.root).as_posix() for path in (first, second)]
        self.review(state)
        result = ledger.initialize(self.path, state)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['declared_file_count'], 2)

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows case-sensitive names')
    def test_windows_case_sensitive_deliverables_distinct_from_store_on_init_and_update(self):
        directory = self.windows_case_sensitive_directory()
        path = directory / 'ledger.json'
        lock = directory / 'ledger.json.lock'
        distinct = (directory / 'Ledger.json', directory / 'Ledger.json.lock')
        names = [f'case-sensitive/{entry.name}' for entry in distinct]
        message = 'ledger and lock cannot be delivered files'
        for forbidden in (path, lock):
            state = self.initial()
            state['delivery_files'] = [f'case-sensitive/{forbidden.name}']
            with self.assertRaisesRegex(ValueError, message):
                ledger.initialize(path, state)
            self.assertFalse(path.exists())
            self.assertFalse(lock.exists())

        with distinct[0].open('xb') as stream:
            stream.write(b'a deliverable, not the ledger')
        state = self.initial()
        state['delivery_files'] = names
        self.review(state)
        result = ledger.initialize(path, state)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['declared_file_count'], 2)
        self.assertFalse(distinct[0].samefile(path))
        self.assertFalse(distinct[1].exists())
        saved = ledger.read_json(path)
        entries = saved['reviews'][-1]['freshness']['files']
        self.assertEqual([(entry['path'], entry['type']) for entry in entries],
                         [(names[0], 'regular'), (names[1], 'missing')])

        with distinct[1].open('xb') as stream:
            stream.write(b'a deliverable, not the lock')
        self.assertFalse(distinct[1].samefile(lock))
        distinct[0].unlink()
        self.review(saved)
        result = ledger.update(path, saved, 0, 'verify independent names after creation and deletion')
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(result['file_coverage']['declared_file_count'], 2)
        entries = ledger.read_json(path)['reviews'][-1]['freshness']['files']
        self.assertEqual([(entry['path'], entry['type']) for entry in entries],
                         [(names[0], 'missing'), (names[1], 'regular')])

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows missing-path aliases')
    def test_windows_absent_case_aliases_reserve_store_names_before_creation(self):
        (self.root / 'CaseProbe').touch()
        if not (self.root / 'caseprobe').exists():
            self.skipTest('fixture default lookup is case-sensitive')

        lock = self.path.with_suffix('.json.lock')
        message = 'ledger and lock cannot be delivered files'
        for filename in ('LEDGER.JSON', 'LEDGER.JSON.LOCK', 'ledger.json.'):
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, message):
                ledger.initialize(self.path, {**self.initial(), 'delivery_files': [filename]})
            self.assertFalse(self.path.exists())
            self.assertFalse(lock.exists())

        candidate = self.start()
        lock.unlink()
        candidate['delivery_files'] = ['LEDGER.JSON.LOCK']
        with self.assertRaisesRegex(ValueError, message):
            ledger.update(self.path, candidate, 0, 'reject case alias of missing lock')
        self.assertFalse(lock.exists())

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows hard links')
    def test_windows_store_hardlinks_hold_legacy_and_reject_init_update(self):
        def link(source, alias):
            try:
                os.link(source, alias)
            except OSError as error:
                self.skipTest(f'fixture cannot create a hard link: {error}')
            self.assertTrue(source.samefile(alias))

        lock = self.path.with_suffix('.json.lock')
        alias = self.root / 'store-link.txt'
        message = 'ledger and lock cannot be delivered files'
        lock.touch()
        link(lock, alias)
        with self.assertRaisesRegex(ValueError, message):
            ledger.initialize(self.path, {**self.initial(), 'delivery_files': [alias.name]})
        self.assertEqual(alias.read_bytes(), b'')  # Never initialized the lock through its other name.
        self.assertFalse(self.path.exists())
        alias.unlink()
        self.start()

        valid_target = self.root / 'report.txt'
        valid_alias = self.root / 'report-link.txt'
        valid_target.write_bytes(b'deliverable')
        link(valid_target, valid_alias)
        for store in (self.path, lock):
            with self.subTest(store=store.name):
                link(store, alias)
                before = self.path.read_bytes()
                saved = ledger.read_json(self.path)
                legacy = {**saved, 'delivery_files': [alias.name]}
                with self.assertRaisesRegex(ValueError, message):
                    ledger.update(self.path, legacy, saved['revision'], 'reject hard link')
                self.assertEqual(self.path.read_bytes(), before)

                self.path.write_text(json.dumps(legacy), encoding='utf-8')
                checked = ledger.readiness(ledger.read_json(self.path), self.path)
                self.assertTrue(checked['valid'])
                self.assertEqual(checked['delivery'], 'HOLD')
                self.assertEqual(checked['file_coverage']['status'], 'UNAVAILABLE')
                self.assertTrue(any(message in item for item in checked['blockers']))

                repaired = {**legacy, 'delivery_files': [valid_target.name, valid_alias.name]}
                self.review(repaired)
                result = ledger.update(self.path, repaired, saved['revision'], 'repair legacy declaration')
                self.assertEqual(result['delivery'], 'PASS')
                self.assertEqual(result['file_coverage']['declared_file_count'], 1)
                after = ledger.read_json(self.path)
                self.assertEqual(after['audit'][:-1], saved['audit'])
                self.assertEqual([row['path'] for row in after['reviews'][-1]['freshness']['files']],
                                 sorted([valid_target.name, valid_alias.name]))
                alias.unlink()

    def test_metadata_binding_requires_reverification_of_older_byte_only_review(self):
        state, _ = self.declared_review(status='DONE')
        binding = state['reviews'][-1]['freshness']['files'][0]
        self.assertEqual(binding['type'], 'regular')
        if sys.platform == 'win32':
            self.assertIsNone(binding['executable_bits'])
        del binding['type']
        del binding['executable_bits']
        self.assertTrue(ledger.readiness(state, self.path)['valid'])
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')

    def test_byte_change_with_unchanged_label_invalidates_delivery_and_completion(self):
        state, delivered = self.declared_review()
        original_binding = copy.deepcopy(state['reviews'][0]['freshness'])
        delivered.write_text('changed after review\n', encoding='utf-8')
        state['work_items'][0]['status'] = 'DONE'
        result = ledger.update(self.path, state, 1, 'mark complete without changing snapshot label')
        self.assertEqual(result['gate'], 'PASS')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertTrue(any('stale final content binding' in item for item in result['blockers']))
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['reviews'][0]['freshness'], original_binding)
        review = self.review(saved, id='fresh-after-completion')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 2, 'verify completed work', review)['delivery'], 'PASS')
        delivered.write_text('changed again without any ledger update\n', encoding='utf-8')
        result = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(self.path)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)['valid'])

    def test_generic_final_qa_cannot_refresh_material_closure_or_confirmations(self):
        delivered = self.root / 'result.py'
        delivered.write_bytes(b'verified implementation')
        state = self.initial()
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': ['result.py'], 'status': 'DONE'}]
        self.material(state)
        self.transfer(state)
        issue = state['issues'][0]
        issue['originators'].append({'reviewer': 'writer', 'role': 'Developer', 'statement': 'observed defect'})
        self.review(state, 'QA', 'original', verdict='REJECTED', issues=['bug'])
        closure = self.review(state, 'QA', 'closer', issues=['bug'])
        origin = self.review(state, 'Developer', 'writer', issues=['bug'])
        successor = self.review(state, 'QA', 'successor', issues=['bug'])
        issue.update(status='RESOLVED', closed_by=closure['id'])
        final = self.review(state)
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')
        original_reviews = ledger.read_json(self.path)['reviews']

        def record(review, revision, review_id, **changes):
            result = self.narrow_cli('record-review', revision, {**review, 'id': review_id, **changes})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        def assert_issue_stale(result):
            self.assertEqual((result['gate'], result['delivery']), ('PASS', 'HOLD'))
            self.assertEqual(result['blockers'], [
                'missing or stale material issue content binding; record-review for issue: bug'])

        delivered.write_bytes(b'changed implementation, same snapshot label')
        assert_issue_stale(record(final, 0, 'fresh generic FinalQA'))
        for stage, code in (('gate', 0), ('delivery', 1)):
            check = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(self.path),
                                    '--stage', stage], capture_output=True, text=True, timeout=15)
            self.assertEqual(check.returncode, code, check.stdout + check.stderr)
            assert_issue_stale(json.loads(check.stdout))
        # Refresh confirmations first: a stale closer alone must still block delivery.
        assert_issue_stale(record(origin, 1, 'fresh origin confirmation'))
        assert_issue_stale(record(successor, 2, 'fresh transfer confirmation'))
        result = record(closure, 3, 'fresh issue closure')
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))

        candidate = ledger.read_json(self.path)
        candidate['work_items'].append({'id': 'extra', 'owner': 'writer', 'files': [], 'status': 'DONE'})
        ledger.update(self.path, candidate, 4, 'change frontier without changing bytes')
        assert_issue_stale(record(final, 5, 'FinalQA for new frontier'))
        assert_issue_stale(record(closure, 6, 'closure for new frontier'))
        assert_issue_stale(record(origin, 7, 'origin confirmation for new frontier'))
        result = record(successor, 8, 'late transfer confirmation', verified_at='2026-10-31T10:02:00+00:00')
        self.assertEqual((result['gate'], result['delivery']), ('HOLD', 'HOLD'))
        result = record(successor, 9, 'transfer confirmation within original deadline')
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['reviews'][:len(original_reviews)], original_reviews)
        self.assertEqual(saved['issues'][0]['closed_by'], closure['id'])

    def test_legacy_issue_approval_without_binding_is_readable_until_matching_review(self):
        state = self.initial()
        self.material(state)
        self.review(state, 'QA', 'original', issues=['bug'])
        closure = self.review(state, 'QA', 'closer', issues=['bug'])
        state['issues'][0].update(status='RESOLVED', closed_by=closure['id'])
        self.review(state)
        self.assertEqual(ledger.initialize(self.path, state)['delivery'], 'PASS')
        legacy = ledger.read_json(self.path)
        del legacy['reviews'][0]['freshness']  # Only the originator lacks a binding.
        self.path.write_text(json.dumps(legacy), encoding='utf-8')
        result = ledger.readiness(ledger.read_json(self.path), self.path)
        self.assertTrue(result['valid'])
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'HOLD'))
        self.review(legacy, 'QA', 'original', issues=['bug'])
        self.assertEqual(ledger.update(self.path, legacy, 0, 'recheck legacy issue')['delivery'], 'PASS')
        self.assertNotIn('freshness', ledger.read_json(self.path)['reviews'][0])

    def test_unreadable_delivery_content_does_not_prevent_plan_issue_approval(self):
        delivered = self.root / 'result.py'
        delivered.write_bytes(b'result')
        state = self.initial()
        state['work_items'] = [{'id': 'job', 'owner': 'writer', 'files': ['result.py'], 'status': 'DONE'}]
        self.material(state)
        ledger.initialize(self.path, state)
        closure = self.review(state, 'QA', 'original', issues=['bug'])
        final = self.review(state)

        original_open = Path.open
        def unreadable(path, *args, **kwargs):
            if path == delivered:
                raise PermissionError('file cannot be read')
            return original_open(path, *args, **kwargs)

        with mock.patch.object(Path, 'open', unreadable):
            ledger.mutate(self.path, 'record-review', 0, 'record plan evidence', closure)
            result = ledger.mutate(self.path, 'update-issue', 1, 'resolve plan issue',
                                   {'id': 'bug', 'status': 'RESOLVED', 'closed_by': closure['id']})
            self.assertEqual((result['gate'], result['delivery']), ('PASS', 'HOLD'))
            self.assertEqual(result['file_coverage']['status'], 'UNAVAILABLE')
            with self.assertRaisesRegex(PermissionError, 'file cannot be read'):
                ledger.mutate(self.path, 'record-review', 2, 'attempt final review', final)

        saved = ledger.read_json(self.path)
        self.assertEqual(saved['revision'], 2)
        self.assertEqual(saved['reviews'], [closure])
        result = ledger.mutate(self.path, 'record-review', 2, 'record generic final review', final)
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'HOLD'))
        self.assertIn('missing or stale material issue content binding; record-review for issue: bug',
                      result['blockers'])
        refreshed = {**closure, 'id': 'refreshed-issue-review'}
        result = ledger.mutate(self.path, 'record-review', 3, 'bind issue evidence after recovery', refreshed)
        self.assertEqual((result['gate'], result['delivery']), ('PASS', 'PASS'))

    def test_metadata_only_completion_preserves_review_content_binding(self):
        state, _ = self.declared_review()
        binding = copy.deepcopy(state['reviews'][0]['freshness'])
        state['work_items'][0]['status'] = 'DONE'
        self.assertEqual(ledger.update(self.path, state, 1, 'metadata completion')['delivery'], 'PASS')
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['reviews'][0]['freshness'], binding)
        saved['work_items'][0]['owner'] = 'other-writer'
        self.assertEqual(ledger.update(self.path, saved, 2, 'change ownership frontier')['delivery'], 'HOLD')
        saved = ledger.read_json(self.path)
        review = self.review(saved, id='review-new-frontier')
        ledger.mutate(self.path, 'record-review', 3, 'verify changed frontier', review)
        saved = ledger.read_json(self.path)
        saved['work_items'].append({'id': 'extra', 'owner': 'writer', 'files': [], 'status': 'DONE'})
        self.assertEqual(ledger.update(self.path, saved, 4, 'new completed work')['delivery'], 'HOLD')

    def test_self_check_and_no_work_declared_files_are_content_bound(self):
        state, delivered = self.declared_review(self_check=True, no_work=True)
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'PASS')
        self.assertEqual(state['reviews'][0]['freshness']['work'], [])
        delivered.unlink()
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')
        review = self.review(state, role='SelfCheck', person='writer', id='verify-deletion')
        result = ledger.mutate(self.path, 'record-review', 1, 'verify intentional deletion', review)
        self.assertEqual(result['delivery'], 'PASS')
        self.assertEqual(ledger.read_json(self.path)['reviews'][-1]['freshness']['files'],
                         [{'path': 'result.py', 'sha256': None, 'type': 'missing', 'executable_bits': None}])

    def test_no_declared_files_has_explicit_empty_binding_and_legacy_holds(self):
        state = self.start()
        review = self.review(state)
        ledger.mutate(self.path, 'record-review', 0, 'non-file task verification', review)
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['reviews'][0]['freshness'], {'files': [], 'work': []})
        del saved['reviews'][0]['freshness']
        self.path.write_text(json.dumps(saved), encoding='utf-8')  # legacy persisted evidence
        self.assertEqual(ledger.readiness(saved, self.path)['delivery'], 'HOLD')
        result = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(self.path)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(json.loads(result.stdout)['valid'])
        review = self.review(saved, id='repaired')
        self.assertEqual(ledger.mutate(self.path, 'record-review', 1, 'repair legacy evidence', review)['delivery'], 'PASS')
        self.assertNotIn('freshness', ledger.read_json(self.path)['reviews'][0])

    def test_freshness_injection_is_rejected_by_all_review_recording_routes(self):
        state = self.initial()
        self.review(state, freshness={'files': [], 'work': []})
        with self.assertRaisesRegex(ValueError, 'helper-managed'):
            ledger.initialize(self.path, state)
        state = self.start()
        review = self.review(state, freshness={'files': [], 'work': []})
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'helper-managed'):
            ledger.update(self.path, state, 0, 'forged binding')
        with self.assertRaisesRegex(ValueError, 'unknown operation'):
            ledger.mutate(self.path, 'record-review', 0, 'forged binding', review)
        self.assertEqual(self.path.read_bytes(), before)

    def test_callers_cannot_supply_audit_append_order(self):
        state = self.initial()
        review = self.review(state)
        state['audit'] = [{'reviews_appended': [review['id']]}]
        with self.assertRaisesRegex(ValueError, 'helper-managed'):
            ledger.initialize(self.path, state)
        state = self.start()
        review = self.review(state)
        state['audit'][0]['reviews_appended'].append(review['id'])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'helper-managed'):
            ledger.update(self.path, state, 0, 'fake an earlier review')
        with self.assertRaisesRegex(ValueError, 'unknown operation'):
            ledger.mutate(self.path, 'record-review', 0, 'fake an earlier review',
                          {**review, 'reviews_appended': [review['id']]})
        self.assertEqual(self.path.read_bytes(), before)

    def test_stale_new_review_is_historical_without_current_content_binding(self):
        state, _ = self.declared_review(status='DONE')
        review = self.review(state, id='stale', snapshot='old')
        ledger.mutate(self.path, 'record-review', 1, 'record historical evidence', review)
        self.assertNotIn('freshness', ledger.read_json(self.path)['reviews'][-1])

    def test_unreadable_or_unsafe_content_holds_without_invalidating_history(self):
        state, delivered = self.declared_review(status='DONE')
        original_open = Path.open
        def unreadable(path, *args, **kwargs):
            if path == delivered:
                raise PermissionError('file cannot be read')
            return original_open(path, *args, **kwargs)
        with mock.patch.object(Path, 'open', unreadable):
            result = ledger.readiness(state, self.path)
        self.assertTrue(result['valid'])
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertTrue(any('cannot verify' in item for item in result['blockers']))
        with mock.patch.object(Path, 'is_symlink', return_value=True):
            self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')
        delivered.unlink()
        delivered.mkdir()
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')

    def test_delivery_paths_cannot_escape_or_hash_ledger_itself(self):
        for filename in ('../escape.py', str(self.root / 'absolute.py'), 'C:relative.py', '*.py', 'ledger.json'):
            state = self.initial()
            state['delivery_files'] = [filename]
            self.review(state)
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                ledger.initialize(self.path, state)
            self.assertFalse(self.path.exists())

    def test_store_declaration_preflight_and_legacy_repair_without_reviews(self):
        for collection, filename in (('delivery_files', 'ledger.json'), ('work_items', 'ledger.json.lock')):
            with self.subTest(collection=collection, filename=filename):
                path = self.root / collection / 'ledger.json'
                relative = f'{collection}/{filename}'
                declarations = {collection: [relative] if collection == 'delivery_files' else [
                    {'id': 'job', 'owner': 'writer', 'status': 'DONE', 'files': [relative]}]}
                message = 'ledger and lock cannot be delivered files'
                with self.assertRaisesRegex(ValueError, message):
                    ledger.initialize(path, {**self.initial(), **declarations})
                self.assertFalse(path.exists())
                lock = path.with_suffix('.json.lock')
                self.assertFalse(lock.exists())

                ledger.initialize(path, self.initial())
                lock.unlink()
                before = path.read_bytes()
                legacy = {**ledger.read_json(path), **declarations}
                with self.assertRaisesRegex(ValueError, message):
                    ledger.update(path, legacy, 0, 'reject invalid declarations without reviews')
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(lock.exists())

                path.write_text(json.dumps(legacy), encoding='utf-8')
                checked = subprocess.run([sys.executable, str(HELPER), 'check', '--ledger', str(path)],
                                         capture_output=True, text=True, timeout=15)
                self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                result = json.loads(checked.stdout)
                self.assertTrue(result['valid'])
                self.assertEqual(result['delivery'], 'HOLD')
                self.assertEqual(result['file_coverage']['status'], 'UNAVAILABLE')
                self.assertTrue(any(message in item for item in result['blockers']))

                repaired = ledger.read_json(path)
                if collection == 'work_items':
                    repaired['work_items'][0]['files'] = ['not-created.txt']
                else:
                    repaired['delivery_files'] = ['not-created.txt']
                self.review(repaired)
                result = ledger.update(path, repaired, 0, 'repair old invalid declaration')
                self.assertEqual(result['delivery'], 'PASS')
                self.assertEqual(result['revision'], 1)
                self.assertEqual(result['file_coverage']['declared_file_count'], 1)
                saved = ledger.read_json(path)
                self.assertEqual(saved['audit'][:-1], legacy['audit'])
                self.assertEqual(saved['reviews'][0]['freshness']['files'][0]['type'], 'missing')

    def test_delivery_reparse_point_ancestor_holds_even_without_symlink_flag(self):
        state, _ = self.declared_review(status='DONE')
        original_lstat = Path.lstat
        def reparse(path, *args, **kwargs):
            if path == self.root / 'result.py':
                return mock.Mock(st_file_attributes=0x400)
            return original_lstat(path, *args, **kwargs)
        with mock.patch.object(Path, 'is_symlink', return_value=False), mock.patch.object(Path, 'lstat', reparse):
            result = ledger.readiness(state, self.path)
        self.assertTrue(result['valid'])
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertTrue(any('junctions/reparse points' in item for item in result['blockers']))

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows junction test')
    def test_native_junction_ancestor_cannot_receive_final_content_binding(self):
        actual = self.root / 'actual'
        actual.mkdir()
        (actual / 'result.py').write_text('delivered bytes\n', encoding='utf-8')
        alias = self.root / 'alias'
        created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias), str(actual)],
                                 capture_output=True, text=True, timeout=15)
        if created.returncode != 0:
            self.skipTest('native junction creation unavailable: ' + created.stderr.strip())
        self.assertTrue(alias.lstat().st_file_attributes & 0x400)
        self.assertFalse(alias.is_symlink())
        state = self.initial()
        state['delivery_files'] = ['alias/result.py']
        self.review(state)
        with self.assertRaisesRegex(ValueError, 'junctions/reparse points'):
            ledger.initialize(self.path, state)
        self.assertFalse(self.path.exists())

    def assert_delivery_rejection_survives_native_directory_drift(self, *, self_check, full_update):
        original, delivered = self.declared_review(status='DONE', self_check=self_check, no_work=self_check)
        delivered.unlink()
        delivered.mkdir()
        role, person = ('SelfCheck', 'writer') if self_check else ('FinalQA', 'qa')
        before = self.path.read_bytes()

        def record(verdict, direct=True, **extra):
            state = ledger.read_json(self.path)
            review = self.review(state, role, person, verdict=verdict, directly_verified=direct, **extra)
            if full_update:
                return ledger.update(self.path, state, state['revision'], 'record verification')
            return ledger.mutate(self.path, 'record-review', state['revision'], 'record verification', review)

        for verdict, direct in (('APPROVED', True), ('REJECTED', False)):
            with self.subTest(verdict=verdict, direct=direct), self.assertRaisesRegex(ValueError, 'regular file'):
                record(verdict, direct)
            self.assertEqual(self.path.read_bytes(), before)

        invalid = ledger.read_json(self.path)
        invalid['delivery_files'] = ['ledger.json']
        self.review(invalid, role, person, verdict='REJECTED')
        with self.assertRaises(ValueError):
            ledger.update(self.path, invalid, invalid['revision'], 'reject but change to unsafe declaration')
        self.assertEqual(self.path.read_bytes(), before)

        changed_audit = ledger.read_json(self.path)
        changed_audit['audit'][0]['baseline']['gated'] = 0
        self.review(changed_audit, role, person, verdict='REJECTED')
        with self.assertRaises(ValueError):
            ledger.update(self.path, changed_audit, changed_audit['revision'], 'reject but change audit')
        self.assertEqual(self.path.read_bytes(), before)

        result = record('REJECTED', evidence='declared file is now a directory')
        self.assertEqual(result['file_coverage']['status'], 'UNAVAILABLE')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertIn('unresolved final verification rejection: ' + person + '/all', result['blockers'])
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['audit'][:-1], original['audit'])
        self.assertEqual(saved['reviews'][:-1], original['reviews'])
        self.assertNotIn('freshness', saved['reviews'][-1])

        (self.root / 'replacement.py').write_bytes(b'review the replacement')
        if self_check:
            saved['delivery_files'] = ['replacement.py']
        else:
            saved['work_items'][0]['files'] = ['replacement.py']
        result = ledger.update(self.path, saved, saved['revision'], 'replace drifted declaration')
        self.assertEqual(result['file_coverage']['status'], 'OBSERVED')
        self.assertEqual(result['delivery'], 'HOLD')
        self.assertEqual(record('APPROVED')['delivery'], 'PASS')
        repaired = ledger.read_json(self.path)
        self.assertEqual(repaired['reviews'][:-1], saved['reviews'])
        self.assertEqual(repaired['audit'][:len(saved['audit'])], saved['audit'])

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows directory drift')
    def test_windows_finalqa_rejection_and_work_file_repair_after_directory_drift(self):
        self.assert_delivery_rejection_survives_native_directory_drift(self_check=False, full_update=False)

    @unittest.skipUnless(sys.platform == 'win32', 'native Windows directory drift')
    def test_windows_selfcheck_rejection_and_standalone_file_repair_after_directory_drift(self):
        self.assert_delivery_rejection_survives_native_directory_drift(self_check=True, full_update=True)

    def test_add_issue_during_directory_drift(self):
        original, delivered = self.declared_review(status='DONE')
        ledger.mutate(self.path, 'consume-budget', original['revision'], 'reserve one repair',
                      counter_name='repairs', phase='reserve')
        original = ledger.read_json(self.path)
        delivered.unlink()
        delivered.mkdir()
        rejection = self.review(original, verdict='REJECTED', evidence='declared file is now a directory')
        result = ledger.mutate(self.path, 'record-review', original['revision'], 'record failed QA', rejection)
        self.assertEqual(result['gate'], 'PASS')
        self.assertEqual(result['delivery'], 'HOLD')
        failed = ledger.read_json(self.path)
        self.assertNotIn('freshness', failed['reviews'][-1])

        revision = failed['revision']
        draft = copy.deepcopy(failed)
        self.material(draft)
        issue = draft['issues'][0]
        issue['originators'] = [{'reviewer': 'qa', 'statement': 'declared file is now a directory'}]
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'regular file'):
            ledger.update(self.path, draft, revision, 'full update cannot carry directory drift')
        for invalid in ({**issue, 'status': 'RESOLVED'}, {**issue, 'scope': 'unknown'},
                        {**issue, 'closed_by': rejection['id']}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ledger.mutate(self.path, 'add-issue', revision, 'invalid issue append', invalid)
        self.assertEqual(self.path.read_bytes(), before)

        contested = {**issue, 'id': 'note', 'severity': 'MINOR', 'status': 'CONTESTED'}
        for payload in (issue, contested):
            with self.subTest(status=payload['status']):
                cli = self.narrow_cli('add-issue', revision, payload)
                self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
                result = json.loads(cli.stdout)
                revision += 1
                self.assertEqual(result['revision'], revision)
                self.assertEqual(result['gate'], 'HOLD')
                self.assertEqual(result['delivery'], 'HOLD')
                self.assertEqual(result['verification'], 'independent_final_qa')
                self.assertEqual(result['file_coverage']['status'], 'UNAVAILABLE')
                self.assertIn('unresolved material issue: bug', result['blockers'])
                self.assertIn('unresolved final verification rejection: qa/all', result['blockers'])

        added = ledger.read_json(self.path)
        changed = {'issues', 'revision', 'audit'}
        self.assertEqual({k: v for k, v in added.items() if k not in changed},
                         {k: v for k, v in failed.items() if k not in changed})
        self.assertEqual(added['issues'], [issue, contested])
        self.assertEqual(added['audit'][:len(failed['audit'])], failed['audit'])
        self.assertEqual([entry['action'] for entry in added['audit'][-2:]], ['add-issue', 'add-issue'])

        before = self.path.read_bytes()
        premature = self.narrow_cli('update-issue', revision,
                                    {'id': 'bug', 'status': 'RESOLVED', 'closed_by': rejection['id']})
        self.assertEqual(premature.returncode, 2, premature.stdout + premature.stderr)
        self.assertEqual(self.path.read_bytes(), before)

        (self.root / 'replacement.py').write_bytes(b'repaired content')
        added['work_items'][0]['files'] = ['replacement.py']
        repaired = ledger.update(self.path, added, revision, 'repair declared file')
        self.assertEqual(repaired['file_coverage']['status'], 'OBSERVED')
        self.assertEqual(repaired['delivery'], 'HOLD')
        confirmed = {**rejection, 'id': 'repair-verified', 'verdict': 'APPROVED',
                     'evidence': 'verified replacement content', 'issues': ['bug']}
        result = ledger.mutate(self.path, 'record-review', repaired['revision'], 'fresh issue-specific QA', confirmed)
        self.assertEqual(result['delivery'], 'HOLD')
        result = ledger.mutate(self.path, 'update-issue', result['revision'], 'resolve verified repair',
                               {'id': 'bug', 'status': 'RESOLVED', 'closed_by': confirmed['id']})
        self.assertEqual(result['delivery'], 'PASS')

    def test_update_preserves_json_types_in_preexisting_audit(self):
        original = self.start()
        before = self.path.read_bytes()
        original['audit'][0]['baseline']['gated'] = 0
        with self.assertRaisesRegex(ValueError, 'audit is helper-managed or immutable'):
            ledger.update(self.path, original, 0, 'update a task')
        self.assertEqual(self.path.read_bytes(), before)

    def stopped(self, operating_state='STOP_HOLD'):
        state = self.start()
        state['operating_state'] = operating_state
        state['counters']['repairs'] = {'reserved': 1, 'used': 1}
        self.material(state)
        ledger.update(self.path, state, 0, 'quota low' if operating_state == 'PAUSED' else 'repair evidence missing')
        return ledger.read_json(self.path)

    def resume_claim(self, state):
        reference, cause = ledger.stopped_reference(state)
        return {'stop_ref': reference, 'prior_cause': cause or 'recorded legacy stop cause',
                'changed_condition': 'required evidence is now available',
                'evidence': 'saved verification result E1',
                'authority': {'source': 'actual user instruction U1, checked by coordinator', 'scope': 'task'},
                **({'quota_ready': True} if state['operating_state'] == 'PAUSED' else {})}

    def test_plain_update_cannot_resume_or_launder_stopped_state(self):
        state = self.stopped()
        before = self.path.read_bytes()
        for operating_state in ('ACTIVE', 'EVIDENCE_MODE', 'PASS', 'PAUSED'):
            candidate = copy.deepcopy(state)
            candidate['operating_state'] = operating_state
            with self.subTest(operating_state=operating_state), self.assertRaisesRegex(ValueError, 'dedicated resume'):
                ledger.update(self.path, candidate, 1, 'continue')
            self.assertEqual(self.path.read_bytes(), before)

    def test_structured_resume_keeps_stop_cause_history_and_obligations(self):
        state = self.stopped()
        # A record made during HOLD must not replace the original stop cause.
        ledger.mutate(self.path, 'consume-budget', 1, 'reserve necessary repair', counter_name='repairs')
        state = ledger.read_json(self.path)
        claim = self.resume_claim(state)
        self.assertEqual(claim['stop_ref'], 'r1')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'original stopped audit event'):
            ledger.resume(self.path, {**claim, 'stop_ref': 'r2'}, 2, 'launder cause through benign update')
        self.assertEqual(self.path.read_bytes(), before)
        result = self.narrow_cli('resume', 2, claim)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = ledger.read_json(self.path)
        self.assertEqual(saved['operating_state'], 'ACTIVE')
        self.assertEqual(saved['counters'], state['counters'])
        self.assertEqual(saved['issues'], state['issues'])
        self.assertEqual(saved['reviews'], state['reviews'])
        self.assertEqual(saved['review_deadlines'], state['review_deadlines'])
        self.assertEqual(saved['audit'][:-1], state['audit'])
        self.assertEqual(saved['audit'][-1]['resume'], {**claim, 'prior_state': 'STOP_HOLD'})
        self.assertEqual(json.loads(result.stdout)['delivery'], 'HOLD')
        self.assertFalse(json.loads(result.stdout)['authority_claims_verified'])

    def test_resume_rejects_malformed_claims_cas_and_quota_without_write(self):
        state = self.stopped('PAUSED')
        valid = self.resume_claim(state)
        invalid = [None, [], {}, {**valid, 'stop_ref': 'r0'}, {**valid, 'prior_cause': 'continue'},
                   {**valid, 'changed_condition': ''}, {**valid, 'evidence': ''},
                   {**valid, 'authority': {'source': 'user', 'scope': 'other'}},
                   {**valid, 'quota_ready': False}, {k: v for k, v in valid.items() if k != 'quota_ready'},
                   {**valid, 'reset_counters': True}]
        before = self.path.read_bytes()
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                ledger.resume(self.path, payload, 1, 'resume claim')
            self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'stale expected revision'):
            ledger.resume(self.path, valid, 0, 'stale resume')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(ledger.resume(self.path, valid, 1, 'quota replenishment checked')['delivery'], 'HOLD')

    def test_resume_atomic_failure_preserves_prior_state_and_releases_lock(self):
        state = self.stopped()
        claim = self.resume_claim(state)
        before = self.path.read_bytes()
        with mock.patch('os.replace', side_effect=OSError('replace failed')):
            with self.assertRaises(OSError):
                ledger.resume(self.path, claim, 1, 'resume')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob('.*.tmp')), [])
        ledger.resume(self.path, claim, 1, 'retry same resume')

    def test_legacy_stopped_record_has_explicit_resume_repair_route(self):
        state = self.stopped()
        for event in state['audit']:
            event.pop('operating_state', None)
        self.path.write_text(json.dumps(state), encoding='utf-8')
        self.assertEqual(ledger.readiness(state, self.path)['delivery'], 'HOLD')
        claim = self.resume_claim(state)
        self.assertEqual(claim['stop_ref'], 'legacy:1')
        ledger.resume(self.path, claim, 1, 'resume legacy record with saved evidence')
        self.assertEqual(ledger.read_json(self.path)['audit'][:-1], state['audit'])


if __name__ == '__main__':
    unittest.main()
