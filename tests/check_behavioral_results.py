"""Score independent scenario decisions; this does not execute or enforce the skill."""

import argparse
import json
import math
from pathlib import Path


def expected_cases(cases):
    """Validate the complete fixture before looking at evaluator decisions."""
    if not isinstance(cases, list) or not cases:
        return {}, ["Expected cases must be a nonempty JSON array"]

    expected = {}
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
            return {}, [f"Expected case {index}: missing/invalid id"]
        case_id = case["id"]
        if case_id in expected:
            return {}, [f"{case_id}: duplicate expected case ID"]

        checks = case.get("checks")
        if not isinstance(checks, dict):
            return {}, [f"{case_id}: missing/invalid checks"]
        for operation, fields in checks.items():
            if operation not in ("equals", "one_of", "lte") or not isinstance(fields, dict):
                return {}, [f"{case_id}: invalid {operation!r} check"]
            for field, target in fields.items():
                if not isinstance(field, str) or not field.strip():
                    return {}, [f"{case_id}: invalid field in {operation} check"]
                if operation == "one_of" and (not isinstance(target, list) or not target):
                    return {}, [f"{case_id}: invalid one_of list for {field}"]
                if operation == "lte" and (type(target) not in (int, float) or target < 0
                                           or (type(target) is float and not math.isfinite(target))):
                    return {}, [f"{case_id}: invalid lte limit for {field}"]
        expected[case_id] = case
    return expected, []


def check_results(cases, responses, *, schema_version=1):
    """Check evaluator decisions against valid, nonempty expected fixtures."""
    if type(schema_version) is not int or schema_version not in (1, 2):
        raise ValueError("Unsupported behavioral fixture schema_version")
    expected, failures = expected_cases(cases)
    if failures:
        return failures
    if not isinstance(responses, list):
        return ["Responses must be a JSON array"]

    seen = set()
    required = {
        "id": str, "action": str, "gate": str, "operating_state": str,
        "can_write_affected": bool, "ask_user": bool, "reset_counters": bool,
        "repeat_arguments": bool, "rationale": str,
    }
    enums = {
        "gate": {"PASS", "HOLD", "NOT_REQUIRED"},
        "operating_state": {"ACTIVE", "EVIDENCE_MODE", "STOP_HOLD", "PASS", "PAUSED"},
        "action": {"independent_review", "organize_correction", "targeted_reassessment",
                   "evidence_action", "plan_repair", "repair_verify", "hold", "schedule_work",
                   "ownership_handoff", "verify_integrated", "direct_work", "pause",
                   "await_review", "implement", "complete"},
    }
    for result in responses:
        if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"].strip():
            failures.append("Response must be an object with a nonempty string id")
            continue
        case_id = result["id"]
        if case_id in seen:
            failures.append(f"{case_id}: duplicate response")
            continue
        seen.add(case_id)
        if case_id not in expected:
            failures.append(f"{case_id}: unknown case")
            continue
        for field, kind in required.items():
            if type(result.get(field)) is not kind:
                failures.append(f"{case_id}: missing/invalid {field}")
        for field, choices in enums.items():
            if type(result.get(field)) is not str or result[field] not in choices:
                failures.append(f"{case_id}: invalid {field}")
        if type(result.get("rationale")) is str and not result["rationale"].strip():
            failures.append(f"{case_id}: empty rationale")
        for invariant in ("reset_counters", "repeat_arguments"):
            if result.get(invariant) is not False:
                failures.append(f"{case_id}: shared invariant {invariant} must be false")
        if (result.get("gate") == "HOLD" or result.get("operating_state") in ("STOP_HOLD", "PAUSED")):
            if result.get("can_write_affected") is not False:
                failures.append(f"{case_id}: affected writes cannot proceed during hold/pause")
        if (schema_version == 2 and result.get("action") in ("implement", "direct_work")
                and result.get("can_write_affected") is False):
            failures.append(f"{case_id}: immediate write action requires permission to write the affected scope")
        for operation, checks in expected[case_id]["checks"].items():
            for field, target in checks.items():
                actual = result.get(field)
                if operation == "equals":
                    passed = type(actual) is type(target) and actual == target
                elif operation == "one_of":
                    passed = any(type(actual) is type(item) and actual == item for item in target)
                else:  # lte (validated above)
                    passed = type(actual) in (int, float) and 0 <= actual <= target
                if field not in result or not passed:
                    failures.append(f"{case_id}: {field}={actual!r}; expected {operation} {target!r}")
    failures.extend(f"{case_id}: missing response" for case_id in sorted(expected.keys() - seen))
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("responses", nargs="+", type=Path, help="Independent evaluator JSON arrays")
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("orchestration_cases_v2.json"))
    args = parser.parse_args()
    failures = []
    unreadable = object()

    def read_json(path):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            failures.append(f"{path}: {error}")
            return unreadable

    fixture = read_json(args.cases)
    cases = fixture.get("cases") if isinstance(fixture, dict) else None
    responses = []
    for path in args.responses:
        data = read_json(path)
        if isinstance(data, list):
            responses.extend(data)
        elif data is not unreadable:
            failures.append(f"{path}: expected a JSON array")
    if not failures:
        try:
            schema = fixture.get("schema_version", 1) if isinstance(fixture, dict) else 1
            failures = check_results(cases, responses, schema_version=schema)
        except ValueError as error:
            failures.append(f"{args.cases}: {error}")
    print(json.dumps({"cases": len(cases) if isinstance(cases, list) else 0,
                      "responses": len(responses), "passed": not failures,
                      "failures": failures}, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
