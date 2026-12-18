"""Correlate a Dot reply with its request in a rendered terminal screen."""

from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from ct_dot_review import (  # noqa: E402
    BATCH_REPLAY_COLUMNS, BATCH_REPLAY_ROWS, BACKSPACE, SHIFT_ENTER, ReviewError,
    _composer_has_separate_line, _dot_status, batch_from_screen, dispatch,
)


class DotScreenTests(unittest.TestCase):
    request_id = '2192fa84213a4c7192c10ba1cec3e6cc'
    old_request_id = '40583d4e3b4649499c6f33580b369120'

    def test_reads_completed_current_dot_reply_after_old_exchange(self):
        rows = [
            f'    09:04 dot │ BEGIN_{self.old_request_id}',
            '              │ Old review.',
            f'              │ END_{self.old_request_id}',
            f'    09:05 you │ BEGIN_{self.request_id}',
            f'              │ END_{self.request_id}',
            f'    09:06 dot │ BEGIN_{self.request_id}',
            '              │ Kiểm tra tại dòng 9.',
            '              │ Confirm handling of inline markers.',
            f'              │ END_{self.request_id}',
        ]
        body, _ = batch_from_screen(rows, self.request_id)
        self.assertEqual(body, 'Kiểm tra tại dòng 9.\nConfirm handling of inline markers.')

    def test_ignores_matching_envelope_echoed_in_user_prompt(self):
        rows = [
            f'    09:05 you │ BEGIN_{self.request_id}',
            '              │ This is the prompt, not the result.',
            f'              │ END_{self.request_id}',
        ]
        self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_ignores_complete_reply_to_a_different_request(self):
        rows = [
            f'    09:04 dot │ BEGIN_{self.old_request_id}',
            '              │ Old review.',
            f'              │ END_{self.old_request_id}',
            f'    09:05 dot │ BEGIN_{self.request_id}',
            '              │ Current review in progress.',
        ]
        self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_does_not_join_separate_messages_into_one_result(self):
        for interleaving in ('    09:06 you │ Other message.', '    09:06 dot │ Other reply.'):
            with self.subTest(interleaving=interleaving):
                rows = [
                    f'    09:05 dot │ BEGIN_{self.request_id}',
                    '              │ Review in progress.',
                    interleaving,
                    f'              │ END_{self.request_id}',
                ]
                self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_requires_exact_marker_lines(self):
        for begin, end in (
            (f'The marker is BEGIN_{self.request_id}', f'END_{self.request_id}'),
            (f'BEGIN_{self.request_id}', f'END_{self.request_id} followed by text'),
        ):
            with self.subTest(begin=begin, end=end):
                rows = [
                    f'    09:05 dot │ {begin}',
                    '              │ An incomplete review.',
                    f'              │ {end}',
                ]
                self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_reads_dot_status_after_other_terminal_shortcuts(self):
        footer = '← for agents · ? for shortcuts · Dot · idle · ctrl+/ to switch · ctrl+c to close'
        self.assertEqual(_dot_status([footer]), 'idle')
        self.assertIsNone(_dot_status([f'09:05 dot │ {footer}']))

    def test_batch_request_requires_a_standalone_composer_end_marker(self):
        marker = f'END_{self.request_id}'
        self.assertTrue(_composer_has_separate_line(['› Instructions.', f'  {marker}    '], marker))
        self.assertFalse(_composer_has_separate_line([f'› Instructions.{marker}'], marker))
        self.assertFalse(_composer_has_separate_line(['› Instructions.', f'  End.{marker}'], marker))
        self.assertFalse(_composer_has_separate_line([f'09:06 dot │ {marker}', '› Instructions.'], marker))
        self.assertFalse(_composer_has_separate_line(['› Instructions.', f'  {marker}', '  More input'],
                                                     marker, cursor_row=2))

    def test_batch_counts_only_messages_after_its_visible_request(self):
        rows = [
            '09:04 dot │ Earlier unrelated reply.',
            '09:05 you │ Batch instructions',
            f'          │ BEGIN_{self.request_id}',
            f'          │ END_{self.request_id}',
            '          │ Read 10:54',
            f'09:06 dot │ BEGIN_{self.request_id}',
            '          │ {"items": []}',
            f'          │ END_{self.request_id}',
        ]
        body, observation = batch_from_screen(rows, self.request_id)
        self.assertEqual(body, '{"items": []}')
        self.assertTrue(observation['only_final_message_observed'])
        self.assertTrue(observation['request_end_on_own_line_observed'])
        self.assertEqual(observation['dot_messages_visible_after_request'], 1)

        rows.insert(5, '09:05 dot │ I am starting the agents.')
        _, observation = batch_from_screen(rows, self.request_id)
        self.assertFalse(observation['only_final_message_observed'])
        self.assertEqual(observation['dot_messages_visible_after_request'], 2)

    def test_batch_counts_a_separate_dot_message_after_final_frame(self):
        rows = [
            f'09:05 you │ BEGIN_{self.request_id}',
            f'09:06 dot │ BEGIN_{self.request_id}',
            '          │ {}',
            f'          │ END_{self.request_id}',
            '09:07 dot │ Here is a summary.',
        ]
        body, observation = batch_from_screen(rows, self.request_id)
        self.assertEqual(body, '{}')
        self.assertFalse(observation['only_final_message_observed'])
        self.assertEqual(observation['dot_messages_visible_after_request'], 2)

    def test_batch_observation_requires_visible_request(self):
        final = [f'09:06 dot │ BEGIN_{self.request_id}', '          │ {}',
                 f'          │ END_{self.request_id}']
        body, observation = batch_from_screen(final, self.request_id)
        self.assertEqual(body, '{}')
        self.assertIsNone(observation['only_final_message_observed'])

    def test_batch_rejects_prose_surrounding_frame_in_the_same_dot_message(self):
        request = f'09:05 you │ BEGIN_{self.request_id}'
        body_and_end = ['          │ {}', f'          │ END_{self.request_id}']
        for rows in (
            ['09:06 dot │ Extra prose.', f'          │ BEGIN_{self.request_id}', *body_and_end],
            [f'09:06 dot │ BEGIN_{self.request_id}', *body_and_end, '          │ Extra prose.'],
        ):
            with self.subTest(rows=rows):
                self.assertIsNone(batch_from_screen([request, *rows], self.request_id))

    def test_batch_rejects_empty_dot_content_outside_frame(self):
        request = f'09:05 you │ BEGIN_{self.request_id}'
        payload = ['          │ {}', f'          │ END_{self.request_id}']
        for rows in (
            ['09:06 dot │ ', f'          │ BEGIN_{self.request_id}', *payload],
            [f'09:06 dot │ BEGIN_{self.request_id}', *payload, '          │ '],
        ):
            with self.subTest(rows=rows):
                self.assertIsNone(batch_from_screen([request, *rows], self.request_id))

    def test_batch_rejects_extra_indentation_or_text_on_marker_lines(self):
        request = f'09:05 you │ BEGIN_{self.request_id}'
        begin, end = f'BEGIN_{self.request_id}', f'END_{self.request_id}'
        for start, finish in (
            (' ' + begin, end),
            (begin, ' ' + end),
            (begin + ' ready', end),
            (begin, 'final ' + end),
        ):
            with self.subTest(start=start, finish=finish):
                rows = [request, f'09:06 dot │ {start}', '          │ {}', f'          │ {finish}']
                self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_batch_does_not_join_markers_from_separate_messages(self):
        rows = [
            f'09:05 you │ BEGIN_{self.request_id}',
            f'09:06 dot │ BEGIN_{self.request_id}',
            '          │ {}',
            f'09:06 dot │ END_{self.request_id}',
        ]
        self.assertIsNone(batch_from_screen(rows, self.request_id))

    def test_batch_observation_matches_one_visible_input_when_request_marker_scrolled_away(self):
        user = '09:05 you │ {"batch_id":"batch-1","items":[]}'
        final = [f'09:06 dot │ BEGIN_{self.request_id}', '          │ {}',
                 f'          │ END_{self.request_id}']
        _, observation = batch_from_screen([user, *final], self.request_id, batch_id='batch-1')
        self.assertTrue(observation['only_final_message_observed'])
        _, observation = batch_from_screen([user, user, *final], self.request_id, batch_id='batch-1')
        self.assertIsNone(observation['only_final_message_observed'])


class DotTransportTests(unittest.TestCase):
    request_id = '2192fa84213a4c7192c10ba1cec3e6cc'
    end = f'END_{request_id}'
    room = 'Your Dot'
    command = 'Codex'
    working = 'Dot · working · ctrl+c to close'

    def setUp(self):
        class Screen:
            def __init__(self, columns, rows):
                self.title = ''

        self.workspace = ROOT / 'worktree'
        self.env = {'TERM': 'xterm-256color'}
        self.response = {'delivery': 'not_sent'}
        self.authorize = Mock(side_effect=AssertionError('unexpected authorization'))
        self.process = Mock()
        self.spawn = Mock(return_value=self.process)
        self.terminal = Mock()
        self.frames = {
            'opening the Codex prompt': [(self.command, 2, 0, ['› Ask Codex to do anything'])],
            'entering the Dot command': [(self.command, 6, 0, ['› /dot'])],
            'opening the Dot room': [(self.room, 2, 0, ['› Send a message'])],
            'verifying the Dot multiline key': [(self.room, 16, 1, ['› ', '  DOT-LINE-CHECK'])],
            'clearing the Dot multiline key check': [(self.room, 2, 0, ['› Send a message'])],
            'composing the Dot request': [(self.room, 2 + len(self.end), 1, ['› Prompt', f'  {self.end}'])],
            'waiting for the framed Dot reply': [(self.room, 2, 0, self.reply_rows())],
            'reading the previous Dot batch reply': [(self.room, 2, 0, self.reply_rows())],
        }
        self.enterContext(patch('ct_dot_review.sys.platform', 'win32'))
        self.enterContext(patch.dict(sys.modules, {
            'pyte': SimpleNamespace(Screen=Screen, Stream=Mock()),
            'winpty': SimpleNamespace(PtyProcess=SimpleNamespace(spawn=self.spawn)),
        }))
        self.enterContext(patch('ct_dot_review.Terminal', side_effect=self.make_terminal))

    def reply_rows(self):
        return [f'09:05 you │ BEGIN_{self.request_id}', f'          │ {self.end}',
                f'09:06 dot │ BEGIN_{self.request_id}', '          │ {"items": []}', f'          │ {self.end}']

    def make_terminal(self, process, screen, stream):
        def wait(predicate, deadline, stage):
            for title, x, y, rows in self.frames[stage]:
                screen.title = title
                screen.cursor = SimpleNamespace(x=x, y=y)
                if result := predicate(rows):
                    return result
            raise ReviewError(f'timed out while {stage}')

        self.terminal.wait.side_effect = wait
        return self.terminal

    def run_transport(self, *, reconcile=False, prompt=None):
        return dispatch(ROOT / 'codex.exe', prompt if reconcile or prompt is not None else f'Prompt\n{self.end}\n',
                        self.request_id, 20, self.response, workspace=self.workspace, env=self.env,
                        batch_id='batch-1', reconcile=reconcile, authorize_send=self.authorize)

    def test_submits_only_inside_the_controller_authorization(self):
        @contextmanager
        def authorize():
            self.assertEqual(self.response['delivery'], 'not_sent')
            self.assertTrue(self.response['request_end_on_own_line_in_composer'])
            self.assertEqual(self.process.write.call_args_list, [
                call('/dot'), call('\r'), call(SHIFT_ENTER), call('DOT-LINE-CHECK'),
                call(BACKSPACE * 15), call(f'Prompt{SHIFT_ENTER}{self.end}'),
            ])
            yield
            self.assertEqual(self.response['delivery'], 'unknown')
            self.assertEqual(self.process.write.call_args, call('\r'))

        self.authorize.side_effect = authorize
        self.assertEqual(self.run_transport(), '{"items": []}')
        self.authorize.assert_called_once_with()
        self.assertEqual(self.spawn.call_args.kwargs['cwd'], str(self.workspace))
        self.assertEqual(self.spawn.call_args.kwargs['env'], {**self.env, 'TERM': 'xterm-256color'})
        self.assertTrue(self.response['room_observation']['only_final_message_observed'])
        self.terminal.close.assert_called_once_with()

    def test_replays_the_existing_batch_without_drafting_or_authorizing(self):
        self.response['delivery'] = 'unknown'
        self.assertEqual(self.run_transport(reconcile=True), '{"items": []}')
        self.assertEqual(self.spawn.call_args.kwargs['dimensions'], (BATCH_REPLAY_ROWS, BATCH_REPLAY_COLUMNS))
        self.assertEqual(self.process.write.call_args_list, [call('/dot'), call('\r')])
        self.authorize.assert_not_called()
        self.assertEqual(self.response['delivery'], 'unknown')
        self.assertNotIn('request_end_on_own_line_in_composer', self.response)
        self.terminal.close.assert_called_once_with()

    def test_a_visible_working_footer_blocks_composition_and_replay(self):
        self.frames['opening the Dot room'] = [(self.room, 2, 0, ['› Send a message', self.working])]
        self.frames['reading the previous Dot batch reply'] = [(self.room, 2, 0, [*self.reply_rows(), self.working])]
        for reconcile in (False, True):
            with self.subTest(reconcile=reconcile):
                self.process.reset_mock()
                with self.assertRaisesRegex(ReviewError, 'timed out'):
                    self.run_transport(reconcile=reconcile)
                self.assertEqual(self.process.write.call_args_list, [call('/dot'), call('\r')])
        self.authorize.assert_not_called()

    def test_echoed_dot_command_in_room_cannot_trigger_return(self):
        self.frames['entering the Dot command'] = [(self.room, 6, 0, ['› /dot'])]
        with self.assertRaisesRegex(ReviewError, 'entering the Dot command'):
            self.run_transport(reconcile=True)
        self.assertEqual(self.process.write.call_args_list, [call('/dot')])
        self.authorize.assert_not_called()

    def test_workspace_trust_prompt_stops_before_composition(self):
        self.frames['opening the Dot room'] = [(self.command, 2, 0, ['Trust this folder?'])]
        with self.assertRaises(ReviewError) as caught:
            self.run_transport()
        self.assertEqual(caught.exception.reason, 'DOT_WORKSPACE_NOT_TRUSTED')
        self.assertEqual(self.process.write.call_args_list, [call('/dot'), call('\r')])
        self.authorize.assert_not_called()

    def test_unverified_end_line_never_reaches_authorization(self):
        self.frames['composing the Dot request'] = [(self.room, 2 + len(self.end), 0, [f'› Prompt {self.end}'])]
        with self.assertRaisesRegex(ReviewError, 'composing the Dot request'):
            self.run_transport()
        self.authorize.assert_not_called()
        self.assertEqual(self.response['delivery'], 'not_sent')
        self.assertEqual(self.process.write.call_args_list.count(call('\r')), 1)

    def test_denied_authorization_does_not_submit(self):
        @contextmanager
        def deny():
            raise ValueError('controller denied the attempt')
            yield

        self.authorize.side_effect = deny
        with self.assertRaisesRegex(ValueError, 'controller denied the attempt'):
            self.run_transport()
        self.assertEqual(self.response['delivery'], 'not_sent')
        self.assertEqual(self.process.write.call_args_list.count(call('\r')), 1)
        self.terminal.close.assert_called_once_with()

    def test_failed_send_keeps_delivery_unknown(self):
        @contextmanager
        def authorize():
            self.process.write.side_effect = EOFError('terminal closed')
            yield

        self.authorize.side_effect = authorize
        with self.assertRaisesRegex(ReviewError, 'could not write'):
            self.run_transport()
        self.assertEqual(self.response['delivery'], 'unknown')
        self.terminal.close.assert_called_once_with()

    def test_terminal_control_characters_fail_before_spawning(self):
        for character in ('\r', '\x1b', '\x85'):
            with self.subTest(character=character):
                with self.assertRaisesRegex(ReviewError, 'invalid terminal input'):
                    self.run_transport(prompt=f'Prompt{character}\n{self.end}')
        self.spawn.assert_not_called()
        self.authorize.assert_not_called()

    def test_missing_terminal_dependency_fails_before_spawning(self):
        with patch.dict(sys.modules, {'pyte': None}):
            with self.assertRaisesRegex(ReviewError, 'needs pywinpty'):
                self.run_transport()
        self.spawn.assert_not_called()
        self.authorize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
