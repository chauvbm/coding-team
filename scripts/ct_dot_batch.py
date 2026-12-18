"""Inline request batches and strict final replies for managed Dot workers."""

import json
from pathlib import Path
import re


MAX_ITEMS = 6
MAX_INPUT_BYTES = 8 * 1024
MAX_REPLY_BYTES = 16 * 1024
TEMPLATE = Path(__file__).resolve().parents[1] / 'references' / 'dot-batch-prompt.md'
FOLLOWUP_TEMPLATE = TEMPLATE.with_name('dot-followup-prompt.md')
_PLACEHOLDERS = re.compile(r'\{\{(?:REQUEST_ID|MAX_PARALLEL|BATCH_JSON|WORKER_MODEL|REASONING_EFFORT)\}\}')
_REQUEST_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
_MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}')
_EFFORT_ID = re.compile(r'[a-z][a-z0-9_-]{0,63}')
_INLINE_ESCAPE = re.compile(r'[<>\x7f-\x9f\u2028\u2029]')
_BATCH_ERRORS = ('invalid_input', 'service_unavailable')
_ITEM_ERRORS = ('invalid_item', 'task_not_started', 'task_failed', 'task_state_unknown')
WORKER_MODEL = 'gpt-6.2-sol'
REASONING_EFFORT = 'ultra'


class BatchError(ValueError):
    """The batch input or final reply does not satisfy the relay contract."""


def valid_worker_settings(model, reasoning_effort) -> bool:
    """Accept settings which are safe to interpolate as single identifiers."""
    return (isinstance(model, str) and _MODEL_ID.fullmatch(model) is not None
            and isinstance(reasoning_effort, str) and _EFFORT_ID.fullmatch(reasoning_effort) is not None)


def _validate_worker_settings(model, reasoning_effort):
    if not valid_worker_settings(model, reasoning_effort):
        raise BatchError('invalid Dot worker model or reasoning effort')


def _unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise BatchError('duplicate key in Dot batch JSON')
        data[key] = value
    return data


def _invalid_constant(_):
    raise BatchError('invalid constant in Dot batch JSON')


def _parse_object(text):
    try:
        data = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise BatchError('expected one valid JSON object for the Dot batch') from exc
    if not isinstance(data, dict):
        raise BatchError('expected one valid JSON object for the Dot batch')
    return data


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _batch_ids(batch):
    if (not isinstance(batch, dict) or batch.keys() != {'batch_id', 'items'}
            or not _nonblank(batch['batch_id'])):
        raise BatchError('Dot batch requires batch_id and items')
    items = batch['items']
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise BatchError(f'Dot batch requires between 1 and {MAX_ITEMS} items')
    ids = []
    for item in items:
        if (not isinstance(item, dict) or item.keys() != {'item_id', 'prompt'}
                or not _nonblank(item['item_id']) or not _nonblank(item['prompt'])):
            raise BatchError('each Dot batch item requires nonempty item_id and prompt strings')
        ids.append(item['item_id'])
    if len(set(ids)) != len(ids):
        raise BatchError('item IDs must be unique within a Dot batch')
    return ids


def _render_prompt(data, request_id, item_count, template_path, model, reasoning_effort):
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise BatchError('invalid Dot batch request ID')
    _validate_worker_settings(model, reasoning_effort)
    inline = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    # Keep tags and terminal control characters in the JSON data layer.
    inline = _INLINE_ESCAPE.sub(lambda match: f'\\u{ord(match[0]):04x}', inline)
    try:
        if len(inline.encode('utf-8')) > MAX_INPUT_BYTES:
            raise BatchError('Dot batch input exceeds the inline limit')
        template = template_path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise BatchError('could not encode the Dot batch or read its prompt template') from exc
    values = {'{{REQUEST_ID}}': request_id, '{{MAX_PARALLEL}}': str(item_count),
              '{{BATCH_JSON}}': inline, '{{WORKER_MODEL}}': model,
              '{{REASONING_EFFORT}}': reasoning_effort}
    return _PLACEHOLDERS.sub(lambda match: values[match[0]], template)


def render_batch_prompt(batch: dict, request_id: str, *, model=WORKER_MODEL,
                        reasoning_effort=REASONING_EFFORT) -> str:
    return _render_prompt(batch, request_id, len(_batch_ids(batch)), TEMPLATE, model, reasoning_effort)


def _check_continuations(batch, continuations):
    item_ids = _batch_ids(batch)
    if not isinstance(continuations, dict) or continuations.keys() != set(item_ids):
        raise BatchError('Dot follow-up requires one continuation per item')
    names = set()
    for item_id in item_ids:
        continuation = continuations[item_id]
        if (not isinstance(continuation, dict)
                or continuation.keys() != {'root_batch_id', 'previous_batch_id', 'round', 'task_name'}
                or not _nonblank(continuation['root_batch_id'])
                or not _nonblank(continuation['previous_batch_id'])
                or type(continuation['round']) is not int or continuation['round'] < 2
                or not _nonblank(continuation['task_name'])
                or continuation['task_name'] != continuation['task_name'].strip()):
            raise BatchError('invalid Dot follow-up continuation')
        if continuation['task_name'] in names:
            raise BatchError('Dot follow-up task names must be unique within a batch')
        names.add(continuation['task_name'])
    return item_ids


def render_followup_prompt(batch: dict, request_id: str, continuations: dict, *,
                           model=WORKER_MODEL, reasoning_effort=REASONING_EFFORT) -> str:
    item_ids = _check_continuations(batch, continuations)
    return _render_prompt({**batch, 'continuations': continuations}, request_id,
                          len(item_ids), FOLLOWUP_TEMPLATE, model, reasoning_effort)


def _valid_error(value, codes):
    return (isinstance(value, dict) and value.keys() == {'code', 'message'}
            and value['code'] in codes and _nonblank(value['message']))


def _check_sub_agent(report, error, model, reasoning_effort):
    if report is None:
        return
    if (not isinstance(report, dict) or report.keys() != {'model', 'reasoning_effort', 'source'}
            or report['source'] not in ('dot_report', 'dot_dispatch_request') or not _nonblank(report['model'])
            or not _nonblank(report['reasoning_effort'])):
        raise BatchError('invalid Dot batch sub_agent report')
    if error is not None and error['code'] in ('invalid_item', 'task_not_started'):
        raise BatchError('Dot batch sub_agent report for an item that did not run')
    if (report['model'], report['reasoning_effort']) != (model, reasoning_effort):
        if report['source'] == 'dot_dispatch_request':
            raise BatchError('Dot batch sub_agent reported submitting a disallowed configuration')
        if error is None or error['code'] != 'task_failed':
            raise BatchError('Dot batch sub_agent reported a configuration mismatch without task_failed')


def _check_task_name(task_name, error):
    if task_name is None:
        return
    if not _nonblank(task_name) or task_name != task_name.strip():
        raise BatchError('invalid Dot batch task_name')
    if error is not None and error['code'] in ('invalid_item', 'task_not_started'):
        raise BatchError('Dot batch task_name for an item that did not run')


def summarize_batch_execution(reply: dict) -> dict:
    """Summarize the task names in a validated Dot reply."""
    items = reply['items']
    names = {item['task_name'] for item in items if item['task_name'] is not None}
    return {
        'distinct_task_names_observed': len(names),
        'all_items_have_distinct_task_names': bool(items) and len(names) == len(items),
    }


def _check_followup_item(item, assigned):
    report = item['continuation']
    if (not isinstance(report, dict)
            or report.keys() != {'operation', 'tool_name', 'target', 'accepted'}):
        raise BatchError('invalid Dot follow-up continuation report')
    expected_name = assigned['task_name']
    accepted = report['accepted']
    no_call = all(value is None for value in report.values())
    exact_call = (report['operation'] == 'continue'
                  and report['tool_name'] == 'collaboration.followup_task'
                  and report['target'] == expected_name
                  and (accepted is None or type(accepted) is bool))
    if not (no_call or exact_call):
        raise BatchError('Dot follow-up report does not identify the assigned continuation')
    code = item['error']['code'] if item['error'] is not None else None
    name, agent = item['task_name'], item['sub_agent']
    if name is not None and name != expected_name:
        raise BatchError('Dot follow-up reported a different task name')
    if code in (None, 'task_failed'):
        if not exact_call or accepted is not True or name != expected_name:
            raise BatchError('Dot follow-up outcome lacks an accepted continuation')
    elif code == 'invalid_item':
        if not no_call:
            raise BatchError('Dot follow-up invalid item reported a continuation call')
    elif code == 'task_not_started':
        if not no_call and accepted is not False:
            raise BatchError('Dot follow-up has no definite rejection')
    elif code == 'task_state_unknown':
        if accepted is False or (accepted is not True and (name is not None or agent is not None)):
            raise BatchError('Dot follow-up unknown state contradicts its continuation evidence')


def _parse_reply(text, batch, *, model, reasoning_effort, allow_legacy_timing=False, continuations=None):
    _validate_worker_settings(model, reasoning_effort)
    try:
        if len(text) > MAX_REPLY_BYTES or len(text.encode('utf-8')) > MAX_REPLY_BYTES:
            raise BatchError('Dot batch reply exceeds the response limit')
    except UnicodeError as exc:
        raise BatchError('Dot batch reply is not valid UTF-8') from exc
    body = _parse_object(text)
    if (body.keys() != {'batch_id', 'status', 'error', 'items'}
            or body['batch_id'] != batch['batch_id'] or not isinstance(body['items'], list)):
        raise BatchError('Dot batch reply does not match the dispatched batch')
    items, error, status = body['items'], body['error'], body['status']
    if error is not None:
        if status != 'error' or items or not _valid_error(error, _BATCH_ERRORS):
            raise BatchError('invalid whole-batch Dot error')
        return body

    expected_ids = _batch_ids(batch)
    if len(items) != len(expected_ids):
        raise BatchError('Dot batch reply has the wrong number of items')
    ok = 0
    fields = {'item_id', 'status', 'result', 'error', 'sub_agent', 'task_name'}
    if continuations is not None:
        fields.add('continuation')
    for item_id, item in zip(expected_ids, items, strict=True):
        if allow_legacy_timing and isinstance(item, dict):
            item.pop('timing', None)
        if (not isinstance(item, dict)
                or item.keys() != fields
                or item['item_id'] != item_id):
            raise BatchError('Dot batch reply has unexpected item fields, IDs or order')
        if item['status'] == 'ok' and isinstance(item['result'], str) and item['error'] is None:
            ok += 1
        elif (item['status'] != 'error' or item['result'] is not None
              or not _valid_error(item['error'], _ITEM_ERRORS)):
            raise BatchError('invalid Dot batch item status, result or error')
        _check_sub_agent(item['sub_agent'], item['error'], model, reasoning_effort)
        _check_task_name(item['task_name'], item['error'])
        if continuations is not None:
            _check_followup_item(item, continuations[item_id])
    expected_status = 'ok' if ok == len(items) else 'partial' if ok else 'error'
    if status != expected_status:
        raise BatchError('Dot batch status does not agree with the item statuses')
    return body


def parse_batch_reply(text: str, batch: dict, *, model=WORKER_MODEL, reasoning_effort=REASONING_EFFORT,
                      allow_legacy_timing=False) -> dict:
    return _parse_reply(text, batch, model=model, reasoning_effort=reasoning_effort,
                        allow_legacy_timing=allow_legacy_timing)


def parse_followup_reply(text: str, batch: dict, continuations: dict, *,
                         model=WORKER_MODEL, reasoning_effort=REASONING_EFFORT) -> dict:
    _check_continuations(batch, continuations)
    return _parse_reply(text, batch, model=model, reasoning_effort=reasoning_effort, continuations=continuations)
