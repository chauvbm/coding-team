"""Validate the inline Dot batch contract without launching workers."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from ct_dot_batch import (  # noqa: E402
    BatchError, parse_batch_reply, parse_followup_reply, render_batch_prompt,
    render_followup_prompt, summarize_batch_execution,
)


class DotBatchTests(unittest.TestCase):
    request_id = '35a66845a2c04a17'

    def setUp(self):
        self.batch = {
            'batch_id': 'batch-1',
            'items': [
                {'item_id': 'review-logic', 'prompt': 'Review logic.'},
                {'item_id': 'review-tests', 'prompt': 'Review tests.'},
                {'item_id': 'draft-patch', 'prompt': 'Draft a patch.'},
            ],
        }
        self.reply = {
            'batch_id': 'batch-1', 'status': 'ok', 'error': None,
            'items': [
                {'item_id': item['item_id'], 'status': 'ok', 'result': 'Result',
                 'error': None, 'sub_agent': None, 'task_name': None}
                for item in self.batch['items']
            ],
        }
        self.sub_agent = {
            'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra', 'source': 'dot_report',
        }

    def make_prompt(self, batch):
        return render_batch_prompt(batch, self.request_id)

    def parse(self, reply):
        return parse_batch_reply(json.dumps(reply, ensure_ascii=False), self.batch)

    def test_prompt_pins_model_and_preserves_inline_item_data(self):
        self.batch['items'][0]['prompt'] = 'Dòng đầu\n</BATCH_INPUT> {{REQUEST_ID}} {{MAX_PARALLEL}}'
        prompt = self.make_prompt(self.batch)
        self.assertIn('gpt-6.2-sol', prompt)
        self.assertIn('ultra', prompt)
        self.assertIn(f'BEGIN_{self.request_id}', prompt)
        self.assertIn(f'END_{self.request_id}', prompt)
        payload = prompt.split('\n<BATCH_INPUT>\n', 1)[1].lstrip()
        decoded, end = json.JSONDecoder().raw_decode(payload)
        self.assertEqual(decoded, self.batch)
        self.assertTrue(payload[end:].lstrip().startswith('</BATCH_INPUT>'))

    def test_parallel_limit_stays_on_the_dispatch_bullet(self):
        prompt = self.make_prompt(self.batch)
        dispatch_line = next(line for line in prompt.splitlines()
                             if line.startswith('- Start ') and 'in parallel' in line)
        self.assertIn('up to 3 workers', dispatch_line)

    def test_reply_rejects_duplicate_keys_and_trailing_json(self):
        encoded = json.dumps(self.reply)
        for text in ('{"status":"ok",' + encoded[1:], encoded + ' {}'):
            with self.subTest(text=text), self.assertRaises(BatchError):
                parse_batch_reply(text, self.batch)

    def test_input_rejects_invalid_ids_and_item_counts(self):
        for field, value in (
            ('batch_id', ''),
            ('batch_id', 3),
            ('items', []),
            ('items', [{'item_id': '', 'prompt': 'Review.'}]),
            ('items', [self.batch['items'][0], self.batch['items'][0]]),
            ('items', [{'item_id': str(index), 'prompt': 'Review.'} for index in range(7)]),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(BatchError):
                self.make_prompt({**self.batch, field: value})

    def test_input_rejects_missing_or_nonstring_prompt_and_unknown_fields(self):
        for item in (
            {'item_id': 'review'},
            {'item_id': 'review', 'prompt': []},
            {'item_id': 'review', 'prompt': ''},
            {'item_id': 'review', 'prompt': 'Review.', 'model': 'other'},
        ):
            with self.subTest(item=item), self.assertRaises(BatchError):
                self.make_prompt({**self.batch, 'items': [item]})

    def test_success_preserves_agent_output_verbatim(self):
        self.reply['items'][0]['result'] = '  Dòng đầu\n{"snippet":"a\\b"}\n  '
        self.reply['items'][0]['sub_agent'] = self.sub_agent
        self.assertEqual(self.parse(self.reply), self.reply)

    def test_success_preserves_reported_effective_and_submitted_dispatch_sources(self):
        effective_item, dispatch_item, _ = self.reply['items']
        effective_item['sub_agent'] = self.sub_agent
        dispatch_item.update(task_name='test-worker', sub_agent={
            **self.sub_agent, 'source': 'dot_dispatch_request',
        })
        self.assertEqual(self.parse(self.reply), self.reply)

    def test_partial_reply_requires_results_and_errors_for_their_respective_items(self):
        self.reply['status'] = 'partial'
        self.reply['items'][2].update(
            status='error', result=None,
            error={'code': 'task_state_unknown', 'message': 'Chưa xác nhận được đầu ra.'},
        )
        self.assertEqual(self.parse(self.reply), self.reply)

    def test_success_rejects_model_or_effort_mismatches_for_either_source(self):
        item = self.reply['items'][0]
        item['task_name'] = 'logic-worker'
        for source in ('dot_report', 'dot_dispatch_request'):
            for mismatch in ({'model': 'different-model'}, {'reasoning_effort': 'high'}):
                with self.subTest(source=source, mismatch=mismatch), self.assertRaises(BatchError):
                    item['sub_agent'] = {**self.sub_agent, 'source': source, **mismatch}
                    self.parse(self.reply)

    def test_failed_item_can_report_a_model_or_effort_mismatch(self):
        self.reply['status'] = 'partial'
        self.reply['items'][0].update(
            status='error', result=None,
            error={'code': 'task_failed', 'message': 'Worker ran with a different configuration.'},
        )
        for mismatch in ({'model': 'different-model'}, {'reasoning_effort': 'high'}):
            with self.subTest(mismatch=mismatch):
                self.reply['items'][0]['sub_agent'] = {**self.sub_agent, **mismatch}
                self.assertEqual(self.parse(self.reply), self.reply)
                self.reply['items'][0]['sub_agent']['source'] = 'dot_dispatch_request'
                with self.assertRaises(BatchError):
                    self.parse(self.reply)

    def test_unstarted_or_invalid_item_cannot_report_a_worker(self):
        self.reply['status'] = 'partial'
        for code in ('task_not_started', 'invalid_item'):
            with self.subTest(code=code), self.assertRaises(BatchError):
                self.reply['items'][0].update(
                    status='error', result=None, error={'code': code, 'message': 'Item did not start.'},
                    sub_agent=self.sub_agent,
                )
                self.parse(self.reply)

    def test_missing_or_malformed_sub_agent_evidence_is_rejected(self):
        without_evidence = deepcopy(self.reply)
        del without_evidence['items'][0]['sub_agent']
        with self.assertRaises(BatchError):
            self.parse(without_evidence)

        for evidence in (
            [], 'reported', {'model': 'gpt-6.2-sol'},
            {**self.sub_agent, 'source': 'runtime_verified'},
            {**self.sub_agent, 'reasoning_effort': '\t'},
            {**self.sub_agent, 'model': 62},
            {**self.sub_agent, 'worker_id': 'agent-1'},
        ):
            with self.subTest(evidence=evidence), self.assertRaises(BatchError):
                self.reply['items'][0]['sub_agent'] = evidence
                self.parse(self.reply)

    def test_task_name_is_required_and_nullable(self):
        self.assertEqual(self.parse(self.reply), self.reply)
        del self.reply['items'][0]['task_name']
        with self.assertRaises(BatchError):
            self.parse(self.reply)

    def test_task_name_is_preserved(self):
        self.reply['items'][0]['task_name'] = 'logic-review-worker'
        self.assertEqual(self.parse(self.reply), self.reply)

    def test_rejects_blank_or_nonstring_task_names(self):
        for task_name in ('', ' \t', 3):
            with self.subTest(task_name=task_name), self.assertRaises(BatchError):
                self.reply['items'][0]['task_name'] = task_name
                self.parse(self.reply)

    def test_invalid_or_unstarted_task_cannot_report_a_task_name(self):
        self.reply['status'] = 'partial'
        for code in ('invalid_item', 'task_not_started'):
            with self.subTest(code=code), self.assertRaises(BatchError):
                self.reply['items'][0].update(
                    status='error', result=None, error={'code': code, 'message': 'Item did not start.'},
                    task_name='logic-review-worker',
                )
                self.parse(self.reply)

    def test_summary_counts_distinct_nonnull_task_names(self):
        first, second, third = self.reply['items']
        first['task_name'] = 'logic-worker'
        second['task_name'] = 'test-worker'
        for name, distinct_count, all_distinct in (
            (None, 2, False), ('logic-worker', 2, False), ('patch-worker', 3, True),
        ):
            with self.subTest(name=name):
                third['task_name'] = name
                self.assertEqual(summarize_batch_execution(self.parse(self.reply)), {
                    'distinct_task_names_observed': distinct_count,
                    'all_items_have_distinct_task_names': all_distinct,
                })

    def test_legacy_mode_discards_only_item_timing_from_an_older_reply(self):
        self.reply['items'][0].update(task_name='logic-worker', sub_agent=self.sub_agent)
        self.reply['items'][0]['result'] = 'Result with a "timing" field in its text.'
        older_reply = deepcopy(self.reply)
        for item in older_reply['items']:
            item['timing'] = None
        older_reply['items'][0]['timing'] = {
            'started_at': '2026-12-18T10:01:00Z',
            'finished_at': '2026-12-18T10:03:00Z',
            'source': 'dot_report',
        }

        with self.assertRaises(BatchError):
            self.parse(older_reply)
        parsed = parse_batch_reply(json.dumps(older_reply), self.batch, allow_legacy_timing=True)
        self.assertEqual(parsed, self.reply)
        self.assertIn('timing', older_reply['items'][0])

        older_reply['items'][0]['runtime_verified'] = True
        with self.assertRaises(BatchError):
            parse_batch_reply(json.dumps(older_reply), self.batch, allow_legacy_timing=True)

    def test_all_item_errors_are_distinct_from_a_whole_batch_error(self):
        self.reply['status'] = 'error'
        for item in self.reply['items']:
            item.update(status='error', result=None,
                        error={'code': 'task_not_started', 'message': 'Mục chưa chạy.'})
        self.assertEqual(self.parse(self.reply), self.reply)
        unavailable = {
            'batch_id': self.batch['batch_id'], 'status': 'error', 'items': [],
            'error': {'code': 'service_unavailable', 'message': 'Không có cấu hình yêu cầu.'},
        }
        self.assertEqual(self.parse(unavailable), unavailable)
        self.assertEqual(summarize_batch_execution(unavailable), {
            'distinct_task_names_observed': 0,
            'all_items_have_distinct_task_names': False,
        })
        with self.assertRaises(BatchError):
            self.parse({**unavailable, 'items': self.reply['items']})

    def test_reply_rejects_wrong_batch_item_ids_or_order(self):
        for items in (
            self.reply['items'][::-1],
            self.reply['items'][:-1],
            [self.reply['items'][0], self.reply['items'][0], self.reply['items'][2]],
            [{**self.reply['items'][0], 'item_id': 'extra'}, *self.reply['items'][1:]],
        ):
            with self.subTest(items=items), self.assertRaises(BatchError):
                self.parse({**self.reply, 'items': items})
        with self.assertRaises(BatchError):
            self.parse({**self.reply, 'batch_id': 'different-batch'})

    def test_reply_rejects_unrecognized_or_inconsistent_item_fields(self):
        for changes in (
            {'status': 'error'},
            {'status': 'done'},
            {'result': None},
            {'result': {'text': 'must be a string'}},
            {'execution': {'agent_count': 3}},
            {'status': 'error', 'result': None, 'error': {'code': 'invented', 'message': 'Error'}},
            {'status': 'error', 'result': 'Partial result',
             'error': {'code': 'task_failed', 'message': 'Error'}},
        ):
            with self.subTest(changes=changes), self.assertRaises(BatchError):
                updated = deepcopy(self.reply)
                updated['items'][0].update(changes)
                self.parse(updated)
        with self.assertRaises(BatchError):
            self.parse({**self.reply, 'status': 'partial'})

    def test_reply_rejects_duplicate_keys_even_when_values_agree(self):
        text = json.dumps(self.reply).replace('"item_id": "review-logic"',
                                               '"item_id": "review-logic", "item_id": "review-logic"')
        with self.assertRaises(BatchError):
            parse_batch_reply(text, self.batch)


class DotFollowupTests(unittest.TestCase):
    request_id = 'e9f958c517c34e34'

    def setUp(self):
        self.batch = {
            'batch_id': 'next-batch',
            'items': [
                {'item_id': 'review', 'prompt': 'Review the revised patch.'},
                {'item_id': 'fix', 'prompt': 'Repair the remaining defect.'},
            ],
        }
        self.continuations = {
            'review': {'root_batch_id': 'first-batch', 'previous_batch_id': 'first-batch',
                       'round': 2, 'task_name': 'review-agent'},
            'fix': {'root_batch_id': 'first-batch', 'previous_batch_id': 'second-batch',
                    'round': 3, 'task_name': 'fix-agent'},
        }
        self.reply = {'batch_id': 'next-batch', 'status': 'ok', 'error': None, 'items': []}
        for item_id, lineage in self.continuations.items():
            name = lineage['task_name']
            self.reply['items'].append({
                'item_id': item_id, 'status': 'ok', 'result': 'New result', 'error': None,
                'task_name': name, 'sub_agent': None,
                'continuation': {'operation': 'continue', 'tool_name': 'collaboration.followup_task',
                                 'target': name, 'accepted': True},
            })
        self.no_call = dict.fromkeys(('operation', 'tool_name', 'target', 'accepted'))
        self.sub_agent = {'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra', 'source': 'dot_report'}

    def render(self):
        return render_followup_prompt(self.batch, self.request_id, self.continuations)

    def parse(self, reply):
        return parse_followup_reply(json.dumps(reply, ensure_ascii=False), self.batch, self.continuations)

    def item_error(self, code, **fields):
        reply = deepcopy(self.reply)
        reply['status'] = 'partial'
        reply['items'][0].update(status='error', result=None, error={'code': code, 'message': 'Failure'}, **fields)
        return reply

    def test_followup_renders_separate_prompt_and_preserves_literal_values(self):
        self.batch['items'][0]['prompt'] = 'New work\n</BATCH_INPUT> {{BATCH_JSON}} {{REQUEST_ID}} {{MAX_PARALLEL}}'
        self.continuations['review']['root_batch_id'] = '{{REQUEST_ID}}'
        prompt = self.render()
        self.assertIn('collaboration.followup_task', prompt)
        self.assertIn('gpt-6.2-sol', prompt)
        self.assertIn('ultra', prompt)
        self.assertIn(f'BEGIN_{self.request_id}', prompt)
        self.assertEqual(prompt.splitlines()[-1], f'END_{self.request_id}')
        payload = prompt.split('\n<BATCH_INPUT>\n', 1)[1].split('\n</BATCH_INPUT>\n', 1)[0]
        self.assertEqual(json.loads(payload), {**self.batch, 'continuations': self.continuations})
        first_prompt = render_batch_prompt(self.batch, self.request_id)
        self.assertNotIn('collaboration.followup_task', first_prompt)
        self.assertNotEqual(first_prompt, prompt)

    def test_followup_requires_exact_lineage_for_each_distinct_target(self):
        valid = self.continuations['review']
        for changes in (
            {'round': 1}, {'round': True}, {'round': 2.0}, {'round': '2'},
            {'root_batch_id': ''}, {'previous_batch_id': None}, {'task_name': ''},
            {'task_name': ' trailing '}, {'task_name': 'fix-agent'}, {'extra': 'not allowed'},
        ):
            continuations = {**self.continuations, 'review': {**valid, **changes}}
            with self.subTest(changes=changes), self.assertRaises(BatchError):
                render_followup_prompt(self.batch, self.request_id, continuations)
        for continuations in (
            [], {'review': valid}, {**self.continuations, 'unexpected': valid},
            {**self.continuations, 'review': {'task_name': 'review-agent'}},
        ):
            with self.subTest(continuations=continuations), self.assertRaises(BatchError):
                render_followup_prompt(self.batch, self.request_id, continuations)

    def test_accepted_continuations_preserve_new_output_and_report_sources(self):
        self.reply['items'][0]['result'] = '  new\nworker output\n  '
        self.reply['items'][0]['sub_agent'] = self.sub_agent
        self.reply['items'][1]['sub_agent'] = {**self.sub_agent, 'source': 'dot_dispatch_request'}
        self.assertEqual(self.parse(self.reply), self.reply)
        self.reply['items'][1]['sub_agent'] = None
        self.assertEqual(self.parse(self.reply), self.reply)

    def test_followup_requires_actual_accepted_call_and_assigned_task_name(self):
        for changes in (
            {'operation': 'spawn'}, {'operation': None},
            {'tool_name': 'collaboration.spawn_agent'}, {'tool_name': 'followup_task'},
            {'target': 'fix-agent'}, {'target': 'new-agent'},
            {'accepted': False}, {'accepted': None}, {'accepted': 1}, {'accepted': 'true'},
        ):
            reply = deepcopy(self.reply)
            reply['items'][0]['continuation'].update(changes)
            with self.subTest(changes=changes), self.assertRaises(BatchError):
                self.parse(reply)
        for name in (None, 'fix-agent', 'new-agent'):
            reply = deepcopy(self.reply)
            reply['items'][0]['task_name'] = name
            with self.subTest(name=name), self.assertRaises(BatchError):
                self.parse(reply)

    def test_followup_rejects_switched_item_associations(self):
        reply = deepcopy(self.reply)
        reply['items'][0]['continuation'], reply['items'][1]['continuation'] = (
            reply['items'][1]['continuation'], reply['items'][0]['continuation'])
        with self.assertRaises(BatchError):
            self.parse(reply)
        with self.assertRaises(BatchError):
            self.parse({**self.reply, 'items': self.reply['items'][::-1]})

    def test_followup_separates_initial_schema_and_requires_exact_evidence_keys(self):
        reply = deepcopy(self.reply)
        del reply['items'][0]['continuation']
        with self.assertRaises(BatchError):
            self.parse(reply)
        with self.assertRaises(BatchError):
            parse_batch_reply(json.dumps(self.reply), self.batch)
        for report in (None, [], self.no_call, {'operation': 'continue'},
                       {**self.reply['items'][0]['continuation'], 'runtime_verified': True}):
            with self.subTest(report=report), self.assertRaises(BatchError):
                self.parse({**self.reply, 'items': [
                    {**self.reply['items'][0], 'continuation': report}, self.reply['items'][1]]})
        duplicate = json.dumps(self.reply).replace('"accepted": true', '"accepted": true, "accepted": true', 1)
        with self.assertRaises(BatchError):
            parse_followup_reply(duplicate, self.batch, self.continuations)

    def test_definite_rejection_or_no_attempt_cannot_report_a_worker(self):
        rejected = {**self.reply['items'][0]['continuation'], 'accepted': False}
        for evidence in (self.no_call, rejected):
            reply = self.item_error('task_not_started', continuation=evidence, task_name=None)
            self.assertEqual(self.parse(reply), reply)
            reply['items'][0]['sub_agent'] = self.sub_agent
            with self.assertRaises(BatchError):
                self.parse(reply)
        invalid = self.item_error('invalid_item', continuation=self.no_call, task_name=None)
        self.assertEqual(self.parse(invalid), invalid)
        invalid['items'][0]['continuation'] = rejected
        with self.assertRaises(BatchError):
            self.parse(invalid)

    def test_unknown_continuation_distinguishes_unconfirmed_from_accepted(self):
        unconfirmed = {**self.reply['items'][0]['continuation'], 'accepted': None}
        for evidence in (self.no_call, unconfirmed):
            reply = self.item_error('task_state_unknown', continuation=evidence, task_name=None)
            self.assertEqual(self.parse(reply), reply)
            reply['items'][0]['sub_agent'] = self.sub_agent
            with self.assertRaises(BatchError):
                self.parse(reply)
            reply['items'][0].update(sub_agent=None, task_name='review-agent')
            with self.assertRaises(BatchError):
                self.parse(reply)
        accepted = self.item_error('task_state_unknown', sub_agent=self.sub_agent)
        self.assertEqual(self.parse(accepted), accepted)
        accepted['items'][0]['continuation']['accepted'] = False
        accepted['items'][0].update(task_name=None, sub_agent=None)
        with self.assertRaises(BatchError):
            self.parse(accepted)

    def test_failure_requires_accepted_continuation_and_can_report_an_effective_mismatch(self):
        reply = self.item_error('task_failed', sub_agent={**self.sub_agent, 'reasoning_effort': 'high'})
        self.assertEqual(self.parse(reply), reply)
        reply['items'][0]['sub_agent']['source'] = 'dot_dispatch_request'
        with self.assertRaises(BatchError):
            self.parse(reply)
        reply['items'][0]['sub_agent'] = None
        reply['items'][0]['continuation']['accepted'] = None
        with self.assertRaises(BatchError):
            self.parse(reply)
        reply['items'][0]['continuation']['accepted'] = True
        reply['items'][0].update(error={'code': 'task_not_started', 'message': 'Not started.'}, task_name=None)
        with self.assertRaises(BatchError):
            self.parse(reply)

    def test_whole_batch_error_has_no_item_evidence(self):
        for code in ('invalid_input', 'service_unavailable'):
            reply = {'batch_id': self.batch['batch_id'], 'status': 'error', 'items': [],
                     'error': {'code': code, 'message': 'Cannot continue'}}
            self.assertEqual(self.parse(reply), reply)
            reply['items'] = self.reply['items']
            with self.assertRaises(BatchError):
                self.parse(reply)


if __name__ == '__main__':
    unittest.main()
