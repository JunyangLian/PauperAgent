"""Independent Student replay and paired baseline/candidate evidence.

Three evidence layers stay separate:
- rule acceptance (`retail_admission.evaluate`): host checks rules on known items;
- Student replay (this module): the current deployment processes independent
  public-structure inputs while expected outputs stay in the host;
- teaching gain: paired baseline vs candidate replay on the same deployment.
"""
from __future__ import annotations

import hashlib
import json
import time

from .retail_flow import (DEFAULT_RULES, RetailFlowError, compile_retail_flow,
                          execute_retail_flow, rules_digest)
from .retail_samples import NEW_INPUTS, POLICY_JSON

GUIDANCE_PREFIX = 'Give one short targeted guidance for an extraction model'


def _explicit_inputs():
    messages = json.loads(NEW_INPUTS['messages.json'])
    messages['messages'][1]['order_line_no'] = 2
    return {**NEW_INPUTS, 'messages.json': json.dumps(messages, ensure_ascii=False)}


def _expected_cups():
    return {'reviews': {
        'M1#A': {
            'order_id': '700001', 'line_no': 1, 'sku': 'A', 'decision': 'refund',
            'quantity': 2, 'refund_pence': 200, 'policy_version': 'v1', 'reason': 'within_policy',
            'evidence': ['messages.json:M1', 'orders.json:700001:1', 'policy.json:v1'],
        },
        'M2#B': {
            'order_id': '700001', 'line_no': 0, 'sku': 'B', 'decision': 'hold',
            'quantity': 0, 'refund_pence': 0, 'policy_version': 'v1', 'reason': 'ambiguous_order_line',
            'evidence': ['messages.json:M2', 'orders.json:700001:2', 'orders.json:700001:3', 'policy.json:v1'],
        },
    }}


def _expected_explicit():
    review = _expected_cups()
    review['reviews']['M2#B'] = {
        'order_id': '700001', 'line_no': 2, 'sku': 'B', 'decision': 'refund',
        'quantity': 1, 'refund_pence': 900, 'policy_version': 'v1', 'reason': 'within_policy',
        'evidence': ['messages.json:M2', 'orders.json:700001:2', 'policy.json:v1'],
    }
    return review


def replay_cases():
    """Host-owned replay cases; inputs are public-structure synthetic orders."""
    return [
        {
            'id': 'new_order_missing_line_hold',
            'title': '新订单：红杯窗口内退款；同 SKU 蓝杯缺行号暂缓',
            'inputs': dict(NEW_INPUTS),
            'expected': _expected_cups(),
            'states': ['normal_delivery', 'missing_info_hold'],
        },
        {
            'id': 'new_order_explicit_line_refund',
            'title': '新订单：仅补充 M2 order_line_no=2 后蓝杯第 2 行退款',
            'inputs': _explicit_inputs(),
            'expected': _expected_explicit(),
            'states': ['supplemented_delivery'],
        },
    ]


def evidence_states():
    return ['normal_delivery', 'missing_info_hold', 'supplemented_delivery']


def replay_set_sha256(cases=None):
    cases = cases if cases is not None else replay_cases()
    body = [{'id': case['id'], 'inputs': case['inputs'], 'expected': case['expected']}
            for case in cases]
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def evidence_digest(value):
    body = {key: item for key, item in value.items() if key != 'digest'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


COMPARE_FIELDS = ('order_id', 'line_no', 'sku', 'decision', 'quantity', 'refund_pence',
                  'reason', 'evidence', 'policy_version')


def check_actual(actual_reviews, expected):
    failures = []
    false_approval = False
    omission = False
    for key, wanted in expected['reviews'].items():
        got = (actual_reviews or {}).get(key)
        if got is None:
            omission = True
            failures.append({'item': key, 'field': 'missing'})
            continue
        if wanted.get('decision') in {'hold', 'reject'} and got.get('decision') in {'refund', 'exchange'}:
            false_approval = True
        for field in COMPARE_FIELDS:
            if got.get(field) != wanted.get(field):
                failures.append({'item': key, 'field': field})
    for key in sorted(set(actual_reviews or {}) - set(expected['reviews'])):
        failures.append({'item': key, 'field': 'unexpected_review'})
    return {'passed': not failures, 'failures': failures,
            'false_approval': false_approval, 'omission': omission}


class CallStats:
    def __init__(self):
        self.calls = 0
        self.duration_ms = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.tokens_reported = False
        self.responses = []

    def as_dict(self):
        return {
            'calls': self.calls, 'duration_ms': self.duration_ms,
            'input_tokens': self.input_tokens if self.tokens_reported else None,
            'output_tokens': self.output_tokens if self.tokens_reported else None,
            'usage_reported': self.tokens_reported,
            'responses': list(self.responses[-6:]),
        }


def _usage(meta):
    meta = meta if isinstance(meta, dict) else {}
    inp = meta.get('input_tokens')
    out = meta.get('output_tokens')
    if not isinstance(inp, int) or not isinstance(out, int):
        usage = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
        inp = usage.get('prompt_tokens') if isinstance(usage.get('prompt_tokens'), int) else inp
        out = usage.get('completion_tokens') if isinstance(usage.get('completion_tokens'), int) else out
    return inp if isinstance(inp, int) else None, out if isinstance(out, int) else None


def make_extractor(call_fn, stats, suffix=''):
    """Wrap one Student call function into the extractor protocol with stats."""
    def extractor(prompt):
        started = time.monotonic()
        text, meta = call_fn(prompt + suffix)
        elapsed = int((time.monotonic() - started) * 1000)
        stats.calls += 1
        stats.duration_ms += elapsed
        inp, out = _usage(meta)
        if inp is not None and out is not None:
            stats.tokens_reported = True
            stats.input_tokens += inp
            stats.output_tokens += out
        text = str(text or '')
        stats.responses.append({'duration_ms': elapsed, 'input_tokens': inp, 'output_tokens': out,
                                'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                                'preview': text[:200]})
        return text
    return extractor


def _run_cases(executable, cases, call_fn, suffix=''):
    spec = compile_retail_flow(executable)
    stats = CallStats()
    extractor = make_extractor(call_fn, stats, suffix)
    rows = []
    for case in cases:
        prompt_holder = {}

        def capturing_extractor(prompt, _case_id=case['id']):
            prompt_holder.setdefault('prompt_sha256', hashlib.sha256(prompt.encode('utf-8')).hexdigest())
            return extractor(prompt)

        try:
            result, trace = execute_retail_flow(spec, case['inputs'], extractor=capturing_extractor)
        except (RetailFlowError, ValueError, TypeError, KeyError) as exc:
            rows.append({'case': case['id'], 'title': case['title'], 'status': 'error',
                         'reason': str(exc)[:160], 'failures': [{'field': 'replay_error'}],
                         'false_approval': False, 'omission': True})
            continue
        if result.get('status') != 'completed':
            rows.append({'case': case['id'], 'title': case['title'], 'status': 'error',
                         'reason': str(result.get('reason') or 'not_completed'),
                         'failures': [{'field': 'replay_error'}],
                         'false_approval': False, 'omission': True})
            continue
        actual = json.loads(result['writes']['after_sales_review.json'])
        checked = check_actual(actual.get('reviews'), case['expected'])
        rows.append({'case': case['id'], 'title': case['title'],
                     'status': 'passed' if checked['passed'] else 'failed',
                     'failures': checked['failures'],
                     'false_approval': checked['false_approval'],
                     'omission': checked['omission'],
                     'prompt_sha256': prompt_holder.get('prompt_sha256', '')})
    return rows, stats.as_dict()


def _clean_base(base_executable):
    return {key: value for key, value in (base_executable or {}).items() if key != 'rules'}


def single_replay(base_executable, call_fn):
    """Run the host-owned replay cases with one deployment (baseline calibration)."""
    rows, stats = _run_cases(_clean_base(base_executable), replay_cases(), call_fn)
    passed = sum(1 for row in rows if row['status'] == 'passed')
    false_approvals = sum(1 for row in rows if row.get('false_approval'))
    omissions = sum(1 for row in rows if row.get('omission'))
    total = len(rows)
    return {
        'version': 1, 'kind': 'student_single_replay',
        'replay_set_sha256': replay_set_sha256(),
        'rules_sha256': rules_digest(DEFAULT_RULES),
        'cases': rows,
        'summary': {
            'total': total, 'passed_cases': passed, 'failed_cases': total - passed,
            'false_approvals': false_approvals, 'omissions': omissions,
            'passed': total > 0 and passed == total and false_approvals == 0 and omissions == 0,
            'evidence_states': evidence_states(),
            'verdict': ('passed' if total > 0 and passed == total else 'failed'),
            'verdict_text': ('当前 Student 通过独立回放' if total > 0 and passed == total
                             else '当前 Student 未通过独立回放或证据不足'),
        },
        'stats': stats,
    }


def guidance_prompt(failure_summary):
    return (GUIDANCE_PREFIX + ' on independent synthetic replay cases. '
            'The expected answers are held by the host and are not included here. '
            'Return plain text with at most three bullet points, no final amounts or decisions.\n\n'
            + json.dumps(failure_summary, ensure_ascii=False))


def paired_replay(base_executable, candidate_rules, call_fn, *,
                  baseline_rules=None, teacher_guidance_fn=None, allow_guidance=True):
    """Paired baseline vs candidate replay on the same Student deployment.

    When a candidate fails a case and a teacher callback is available, Teacher
    may give one targeted guidance from a sanitized failure summary; the same
    Student is replayed once. Guided cases count as development replay only.
    """
    base = _clean_base(base_executable)
    baseline_rules = baseline_rules if baseline_rules is not None else DEFAULT_RULES
    cases = replay_cases()
    base_rows, base_stats = _run_cases({**base, 'rules': baseline_rules}, cases, call_fn)
    cand_rows, cand_stats = _run_cases({**base, 'rules': candidate_rules}, cases, call_fn)
    case_pairs = []
    fixes = regressions = equal_no_gain = both_failed = 0
    severe_false = omissions = 0
    for base_row, cand_row in zip(base_rows, cand_rows):
        base_ok = base_row['status'] == 'passed'
        cand_ok = cand_row['status'] == 'passed'
        if base_ok and cand_ok:
            classification = 'equal_no_gain'
            equal_no_gain += 1
        elif not base_ok and cand_ok:
            classification = 'fixed'
            fixes += 1
        elif base_ok and not cand_ok:
            classification = 'regressed'
            regressions += 1
        else:
            classification = 'both_failed'
            both_failed += 1
        if cand_row.get('false_approval'):
            severe_false += 1
        if cand_row.get('omission'):
            omissions += 1
        case_pairs.append({
            'case': cand_row['case'], 'title': cand_row.get('title', ''),
            'classification': classification,
            'baseline_passed': base_ok, 'candidate_passed': cand_ok,
            'baseline_status': base_row['status'], 'candidate_status': cand_row['status'],
            'baseline_failures': base_row.get('failures', []),
            'candidate_failures': cand_row.get('failures', []),
            'candidate_false_approval': bool(cand_row.get('false_approval')),
            'candidate_omission': bool(cand_row.get('omission')),
        })
    failed_cases = [row['case'] for row in cand_rows if row['status'] != 'passed']
    guidance_retry = None
    guided_cases = []
    if failed_cases and allow_guidance and teacher_guidance_fn is not None:
        failure_summary = [{'case': row['case'], 'title': row.get('title', ''),
                            'failure_fields': sorted({item.get('field', '') for item in row.get('failures', [])}),
                            'false_approval': bool(row.get('false_approval')),
                            'omission': bool(row.get('omission'))}
                           for row in cand_rows if row['status'] != 'passed']
        guidance_text = ''
        try:
            guidance_text = str(teacher_guidance_fn(failure_summary) or '').strip()
        except Exception:  # noqa: BLE001 - guidance is bounded and optional
            guidance_text = ''
        guided_cases = list(failed_cases)
        if guidance_text:
            retry_cases = [case for case in cases if case['id'] in failed_cases]
            retry_rows, retry_stats = _run_cases(
                {**base, 'rules': candidate_rules}, retry_cases, call_fn,
                suffix='\n\nTeacher guidance (one-time):\n' + guidance_text[:1200])
            for row in retry_rows:
                row['development_replay'] = True
            guidance_retry = {
                'used': True, 'case_ids': guided_cases,
                'guidance_sha256': hashlib.sha256(guidance_text.encode('utf-8')).hexdigest(),
                'guidance_preview': guidance_text[:200],
                'cases': retry_rows, 'stats': retry_stats,
                'passed_after_guidance': sum(1 for row in retry_rows if row['status'] == 'passed'),
                'development_replay_only': True,
            }
        else:
            guidance_retry = {'used': False, 'case_ids': guided_cases,
                              'reason': 'guidance_unavailable', 'cases': [], 'stats': {}}
    total = len(cases)
    cand_passed = sum(1 for row in cand_rows if row['status'] == 'passed')
    base_passed = sum(1 for row in base_rows if row['status'] == 'passed')
    candidate_all_passed = total > 0 and cand_passed == total
    improvement_observed = fixes > 0 and regressions == 0 and severe_false == 0 and omissions == 0
    guidance_used = bool(guidance_retry and guidance_retry.get('used'))
    insufficient = total == 0 or guidance_used or not candidate_all_passed
    if fixes == 0:
        improvement_text = '未观察到提升'
    elif regressions or severe_false or omissions:
        improvement_text = '修复伴随退化或严重错误，不能作为提升证据'
    else:
        improvement_text = '观察到修复'
    if total == 0:
        verdict_text = '证据不足'
    elif not candidate_all_passed:
        verdict_text = '当前 Student 独立回放未全部通过'
        if guidance_used:
            verdict_text += '；含一次性指导复验，仅算开发回放；证据不足'
    elif guidance_used:
        verdict_text = '部分样例经 Teacher 一次性指导后复验，只算开发回放；证据不足，不能据此宣称迁移提升'
    elif severe_false or omissions:
        verdict_text = '存在严重误批或遗漏'
    elif fixes == 0:
        verdict_text = '当前 Student 通过独立回放；未观察到提升'
    else:
        verdict_text = '当前 Student 通过独立回放；观察到相对基线修复'
    result = {
        'version': 1, 'kind': 'paired_student_replay',
        'replay_set_sha256': replay_set_sha256(),
        'baseline_rules_sha256': rules_digest(baseline_rules),
        'candidate_rules_sha256': rules_digest(candidate_rules),
        'cases': case_pairs,
        'guidance_retry': guidance_retry,
        'summary': {
            'total': total,
            'baseline_passed_cases': base_passed,
            'candidate_passed_cases': cand_passed,
            'candidate_all_passed': candidate_all_passed,
            'passed': candidate_all_passed and not (severe_false or omissions),
            'fixes': fixes, 'regressions': regressions,
            'equal_no_gain': equal_no_gain, 'both_failed': both_failed,
            'severe_false_approvals': severe_false, 'omissions': omissions,
            'improvement_observed': improvement_observed,
            'improvement_text': improvement_text,
            'development_replay': guidance_used,
            'guided_cases': guided_cases,
            'insufficient_evidence': insufficient,
            'evidence_states': evidence_states(),
            'verdict': ('passed' if candidate_all_passed and not (severe_false or omissions)
                        else 'failed'),
            'verdict_text': verdict_text,
        },
        'baseline_stats': base_stats, 'candidate_stats': cand_stats,
    }
    result['digest'] = evidence_digest(result)
    return result
