"""Worker model policy: allowed vendors and families, latest version within each family."""
import json
from pathlib import Path
import shutil
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_worker_models as wm  # noqa: E402

AGY_IDS = ['gemini-4-neon-high', 'gemini-4-hydrogen-xhigh', 'gemini-4-carbon-low', 'gemini-pro-orchestrator-neon',
           'claude-opus-5-5-high', 'claude-sonnet-5-5-low']
CODEX_IDS = ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6.1-sol', 'gpt-6-luna', 'gpt-5.6-luna',
             'codex-auto-review']


def models(ids):
    return [{'id': model, 'label': model} for model in ids]


def verdicts(provider, ids, policy=None):
    policy = wm.load_policy(ROOT) if policy is None else policy
    return {m['id']: m['ineligible_reason'] if not m['eligible'] else 'OK'
            for m in wm.annotate(provider, models(ids), policy)}


class ParseTests(unittest.TestCase):
    def test_parses_vendor_version_family(self):
        self.assertEqual(wm.parse('gemini-4-neon-high'), ('gemini', (4,), 'neon'))
        self.assertEqual(wm.parse('gpt-6.2-sol'), ('gpt', (6, 2), 'sol'))
        self.assertEqual(wm.parse('gpt-6-luna'), ('gpt', (6,), 'luna'))
        self.assertEqual(wm.parse('claude-opus-5-5-low'), ('claude', (5, 5), 'opus'))
        for unknown in ('gemini-pro-orchestrator', 'codex-auto-review', 'gpt-reserve', 'model-a'):
            with self.subTest(model=unknown):
                self.assertIsNone(wm.parse(unknown))

    def test_minor_version_is_newer_than_major(self):
        self.assertLess((6,), (6, 2))


class PolicyTests(unittest.TestCase):
    def test_agy_is_gemini_only_latest_version(self):
        self.assertEqual(verdicts('agy', AGY_IDS), {
            'gemini-4-neon-high': 'OK', 'gemini-4-hydrogen-xhigh': 'OK', 'gemini-4-carbon-low': 'OK',
            'gemini-pro-orchestrator-neon': 'UNRECOGNIZED_MODEL',
            'claude-opus-5-5-high': 'VENDOR_NOT_ALLOWED', 'claude-sonnet-5-5-low': 'VENDOR_NOT_ALLOWED'})

    def test_codex_uses_latest_sol_and_latest_astra(self):
        self.assertEqual(verdicts('codex', CODEX_IDS), {
            'gpt-6.2-sol': 'OK', 'gpt-6.2-astra': 'OK', 'gpt-6.1-terra': 'FAMILY_NOT_ALLOWED',
            'gpt-6.1-sol': 'OLDER_VERSION', 'gpt-6-luna': 'FAMILY_NOT_ALLOWED', 'gpt-5.6-luna': 'FAMILY_NOT_ALLOWED',
            'codex-auto-review': 'UNRECOGNIZED_MODEL'})

    def test_newer_premium_family_does_not_retire_the_economical_one(self):
        # Families are parallel price tiers: a newer Astra must not make the current Sol ineligible.
        self.assertEqual(verdicts('codex', ['gpt-6.3-astra', 'gpt-6.2-sol']),
                         {'gpt-6.3-astra': 'OK', 'gpt-6.2-sol': 'OK'})

    def test_latest_version_is_computed_per_family(self):
        result = verdicts('codex', ['gpt-6.3-sol', 'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.4-terra'])
        self.assertEqual(result, {'gpt-6.3-sol': 'OK', 'gpt-6.2-sol': 'OLDER_VERSION', 'gpt-6.2-astra': 'OK',
                                  'gpt-6.4-terra': 'FAMILY_NOT_ALLOWED'})

    def test_new_release_moves_eligibility_forward_within_a_family(self):
        result = verdicts('agy', ['gemini-4-neon-high', 'gemini-4.5-neon-low', 'gemini-4-hydrogen-high'])
        self.assertEqual(result, {'gemini-4-neon-high': 'OLDER_VERSION', 'gemini-4.5-neon-low': 'OK',
                                  'gemini-4-hydrogen-high': 'OK'})

    def test_provider_without_policy_is_unconstrained(self):
        annotated = wm.annotate('other', models(['model-a']), wm.load_policy(ROOT))
        self.assertTrue(annotated[0]['eligible'])
        self.assertIsNone(annotated[0]['ineligible_reason'])

    def test_annotate_does_not_mutate_input(self):
        source = models(['gpt-6.2-sol'])
        wm.annotate('codex', source, wm.load_policy(ROOT))
        self.assertEqual(source, models(['gpt-6.2-sol']))


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.root = ROOT / ('.wm-test-' + uuid.uuid4().hex)
        (self.root / 'references').mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, data):
        (self.root / 'references' / 'worker-model-policy.json').write_text(json.dumps(data), encoding='utf-8')

    def test_invalid_policy_is_rejected(self):
        for data in ({'schema_version': 2, 'providers': {}},
                     {'schema_version': 1, 'providers': {'agy': {'vendors': []}}},
                     {'schema_version': 1, 'providers': {'agy': {'vendors': ['gemini'], 'families': 'neon'}}},
                     {'schema_version': 1, 'providers': {'agy': {'vendors': ['gemini'], 'extra': 1}}}):
            with self.subTest(data=data):
                self.write(data)
                with self.assertRaises(ValueError):
                    wm.load_policy(self.root)

    def test_missing_policy_is_an_error(self):
        with self.assertRaises(ValueError):
            wm.load_policy(self.root)

    def test_shipped_policy_loads(self):
        self.assertEqual(wm.load_policy(ROOT), {
            'agy': {'vendors': frozenset({'gemini'}), 'families': None},
            'codex': {'vendors': frozenset({'gpt'}), 'families': frozenset({'sol', 'astra'})},
        })

    def test_rejects_missing_families_null_codex_families_and_empty_vendors(self):
        cases = (
            ('missing families', 'agy', {'vendors': ['gemini']}),
            ('null Codex families', 'codex', {'vendors': ['gpt'], 'families': None}),
            ('empty vendors', 'agy', {'vendors': [], 'families': None}),
        )
        for case, provider, rule in cases:
            with self.subTest(case=case):
                providers = {'agy': {'vendors': ['gemini'], 'families': None},
                             'codex': {'vendors': ['gpt'], 'families': ['sol']}}
                providers[provider] = rule
                self.write({'schema_version': 1, 'providers': providers})
                with self.assertRaises(ValueError):
                    wm.load_policy(self.root)

    def test_both_worker_providers_are_required_and_each_must_be_valid(self):
        valid = {'agy': {'vendors': ['gemini'], 'families': None},
                 'codex': {'vendors': ['gpt'], 'families': ['sol']}}
        self.write({'schema_version': 1, 'providers': valid})
        self.assertEqual(set(wm.load_policy(self.root)), {'agy', 'codex'})

        for provider in valid:
            for malformed in (False, True):
                with self.subTest(provider=provider, malformed=malformed):
                    providers = dict(valid)
                    if malformed:
                        providers[provider] = {'vendors': ['']}
                    else:
                        del providers[provider]
                    self.write({'schema_version': 1, 'providers': providers})
                    with self.assertRaises(ValueError):
                        wm.load_policy(self.root)


if __name__ == '__main__':
    unittest.main()
