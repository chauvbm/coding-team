"""Export a skill snapshot and case inputs without expected checks for a coordinator."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

from ct_storage import LinkedPathError, reject_links


FOLDERS = ('references', 'scripts', 'agents', 'platforms')


def check_resources(root):
    """Reject linked operational resources before creating an export destination."""
    pending = [root / name for name in ('SKILL.md',) + FOLDERS]
    while pending:
        path = pending.pop()
        try:
            reject_links(path, path)
        except LinkedPathError:
            raise ValueError('linked skill resource cannot be exported: ' + str(path.relative_to(root))) from None
        if path.is_dir():
            pending.extend(path.iterdir())


def export_inputs(skill_root, cases_path, output=None):
    root = Path(skill_root).resolve()
    data = json.loads(Path(cases_path).read_text(encoding='utf-8-sig'))
    if not isinstance(data.get('instructions'), str) or not isinstance(data.get('cases'), list):
        raise ValueError('fixture requires instructions and cases')
    cases = data['cases']
    ids = [c.get('id') for c in cases if isinstance(c, dict)]
    if (len(ids) != len(cases) or not all(isinstance(i, str) and i for i in ids)
            or len(ids) != len(set(ids)) or not all(isinstance(c.get('input'), str) for c in cases)):
        raise ValueError('cases require unique string IDs and string inputs')
    check_resources(root)
    if output is None:
        out = Path(tempfile.mkdtemp(prefix='coding-team-eval-'))
    else:
        out = Path(output).resolve()
        if out.is_relative_to(root):
            raise ValueError('export outside the skill to avoid recursive copies or accidental commits')
        out.mkdir(parents=True, exist_ok=False)
    skill = out / 'skill'
    skill.mkdir()
    shutil.copy2(root / 'SKILL.md', skill / 'SKILL.md')
    for folder in FOLDERS:
        if (root / folder).exists():
            shutil.copytree(root / folder, skill / folder,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    inputs = out / 'inputs'
    inputs.mkdir()
    for number, case in enumerate(cases, 1):
        payload = {'instructions': data['instructions'],
                   'case': {'id': case['id'], 'input': case['input']}}
        (inputs / f'{number:02d}.json').write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    return out


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=root / 'tests/orchestration_cases_v2.json')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        print(export_inputs(root, args.cases, args.output))
        return 0
    except (OSError, ValueError, TypeError) as error:
        print(json.dumps({'error': str(error)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
