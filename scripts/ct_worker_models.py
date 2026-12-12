"""External worker model policy.

Workers may use only allowed vendors and families, and only the newest version
within each family. Families are parallel price tiers (for example economical
Sol beside premium Astra) with their own release cadence, so a newer premium
release must not retire the current economical model; the Leader picks the
family by difficulty. An older version of the same family is never eligible.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

POLICY_FILE = Path('references') / 'worker-model-policy.json'
REQUIRED_PROVIDERS = ('agy', 'codex')
_EFFORT = r'(?:-(?:minimal|low|medium|high|xhigh|max|ultra))?'
_VERSION = r'(\d+(?:\.\d+)?)'
_PATTERNS = (
    ('gemini', re.compile(r'gemini-' + _VERSION + r'-([a-z]+)' + _EFFORT)),
    ('gpt', re.compile(r'gpt-' + _VERSION + r'-([a-z]+)' + _EFFORT)),
)
_CLAUDE = re.compile(r'claude-([a-z]+)-(\d+)(?:-(\d+))?' + _EFFORT)


def parse(model_id):
    """Return (vendor, version tuple, family) or None for an unrecognized id."""
    if not isinstance(model_id, str):
        return None
    for vendor, pattern in _PATTERNS:
        match = pattern.fullmatch(model_id)
        if match:
            return vendor, tuple(int(part) for part in match.group(1).split('.')), match.group(2)
    match = _CLAUDE.fullmatch(model_id)
    if match:
        version = (int(match.group(2)),) + ((int(match.group(3)),) if match.group(3) else ())
        return 'claude', version, match.group(1)
    return None


def _names(value, *, nullable):
    if value is None and nullable:
        return None
    if (not isinstance(value, list) or not value
            or any(not isinstance(item, str) or not re.fullmatch(r'[a-z][a-z0-9]{0,31}', item) for item in value)):
        raise ValueError('invalid worker model policy')
    return frozenset(value)


def load_policy(source_root):
    """Load and validate the policy shipped with the skill. Raises ValueError."""
    try:
        data = json.loads((Path(source_root) / POLICY_FILE).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError('worker model policy unavailable') from None
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'providers'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1
            or not isinstance(data['providers'], dict)):
        raise ValueError('invalid worker model policy')
    policy = {}
    for provider, rule in data['providers'].items():
        if not isinstance(rule, dict) or set(rule) != {'vendors', 'families'}:
            raise ValueError('invalid worker model policy')
        policy[provider] = {'vendors': _names(rule['vendors'], nullable=False),
                            'families': _names(rule['families'], nullable=provider != 'codex')}
    if not set(REQUIRED_PROVIDERS) <= set(policy):
        raise ValueError('invalid worker model policy')
    return policy


def annotate(provider, models, policy):
    """Return copies of catalog entries with eligible / ineligible_reason / vendor / version / family."""
    rule = (policy or {}).get(provider)
    parsed = [parse(model.get('id')) for model in models]
    latest = {}
    for item in parsed:
        if item is not None and item[1] > latest.get((item[0], item[2]), ()):
            latest[(item[0], item[2])] = item[1]
    result = []
    for model, item in zip(models, parsed):
        entry = dict(model)
        entry.update(vendor=item and item[0], version=item and '.'.join(map(str, item[1])),
                     family=item and item[2])
        reason = None
        if rule is not None:
            if item is None:
                reason = 'UNRECOGNIZED_MODEL'
            elif item[0] not in rule['vendors']:
                reason = 'VENDOR_NOT_ALLOWED'
            elif rule['families'] is not None and item[2] not in rule['families']:
                reason = 'FAMILY_NOT_ALLOWED'
            elif item[1] != latest[(item[0], item[2])]:
                reason = 'OLDER_VERSION'
        entry.update(eligible=reason is None, ineligible_reason=reason)
        result.append(entry)
    return result
