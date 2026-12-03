"""Regression tests for Windows paths in Coding Team commands."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ct_cli_workers as workers


class MsysCommandTests(unittest.TestCase):
    def test_absolute_windows_paths_are_normalized(self):
        cases = (
            ('C:/Program Files/Git/coding-team status', '/coding-team status'),
            (r'D:\tools\Git\coding-team help', '/coding-team help'),
            ('c:/git/CODING-TEAM status', '/coding-team status'),
            ('C:/Program Files/Git/coding-team', '/coding-team'),
            (' \tC:/git/coding-team\t status  ', '/coding-team\t status  '),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(workers.normalize_command(command), expected)

    def test_nonmatching_commands_are_unchanged(self):
        cases = (
            'C:/x/coding-teamx status',
            'Git/coding-team status',
            '/coding-team status',
            '$coding-team status',
            'C:/x/coding-team status\nnext line',
            'C:/x/coding-team\r\nstatus',
            'C:/coding-team/foo status',
            ' \tGit/coding-team status',
        )
        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(workers.normalize_command(command), command)

    def test_windows_path_help_command_through_cli(self):
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / 'scripts' / 'coding_team.py'),
                'command',
                'C:/Program Files/Git/coding-team help',
                '--platform',
                'claude-code',
            ],
            cwd=ROOT,
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
            capture_output=True,
            encoding='utf-8',
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        output = json.loads(result.stdout)
        self.assertIn('help', output)
        self.assertIsInstance(output['help'], list)
