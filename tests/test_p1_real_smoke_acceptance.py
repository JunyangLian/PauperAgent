"""Review fixes: p1_real_smoke independent acceptance, hard budget and refusal."""
import json
import sys
from pathlib import Path

import pytest

from kernel.web import Workbench
from scripts import p1_real_smoke

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
import test_p1_student_evidence as tp  # noqa: E402


def _inject_final_stage(monkeypatch, state, wire_handler):
    original = Workbench._execute_retail_workflow

    def wrapped(self, task, agent, task_event, frozen, workflow):
        state['executing'] = True
        try:
            return original(self, task, agent, task_event, frozen, workflow)
        finally:
            state['executing'] = False

    monkeypatch.setattr(Workbench, '_execute_retail_workflow', wrapped)


def test_smoke_success_has_independent_acceptance_and_budget(tmp_path):
    mock = tp.FlexMock()
    try:
        pool = tp._pool(tmp_path, mock.base_url, mock.base_url)
        ws = tmp_path / 'ws'
        report = p1_real_smoke.run(ws, pool)
        assert report['ok'] is True
        assert report['acceptance']['passed'] is True
        details = report['acceptance']['details']
        assert details['deliverable']['differences'] == []
        assert details['workflow']['actual'] == details['workflow']['expected']
        assert details['deployment']['task_selected'] == details['deployment']['student_registry_id']
        assert details['calls']['escalation']['used'] is False
        assert report['request_budget']['used'] <= 10
        assert report['request_budget']['blocked_attempts'] == 0
        assert report['request_budget']['client_retry_control']['internal_transport_retries_disabled'] is True
        assert len(mock.requests) == report['request_budget']['used']
        assert report['task_status'] == 'completed'
        identity = report['identity']
        assert identity['identity_verified'] is True
        assert identity['teacher']['verified'] is True
        assert [s['stage'] for s in identity['teacher']['stages']] == ['retail_demo', 'learn', 'retail_replay']
        assert identity['student_replay']['verified'] is True
        assert identity['student_replay']['calls']
        assert identity['final_business']['verified'] is True
        output = json.loads((ws / report['output_path']).read_text(encoding='utf-8'))['reviews']
        assert output['M1#A']['refund_pence'] == 200
        assert (ws / 'p1_smoke_report.json').is_file()
        # expected answers stay in the script, never sent as model instructions
        expected_text = json.dumps(p1_real_smoke.expected_reviews(), ensure_ascii=False)
        assert all(expected_text not in item['content'] for item in mock.requests)
    finally:
        mock.close()


def test_smoke_cli_success_exit_zero_writes_report(tmp_path, capsys):
    mock = tp.FlexMock()
    try:
        pool = tp._pool(tmp_path, mock.base_url, mock.base_url)
        ws = tmp_path / 'ws_cli_ok'
        report_path = tmp_path / 'report_cli_ok.json'
        code = p1_real_smoke.main([
            '--workspace', str(ws), '--models', str(pool),
            '--report', str(report_path), '--confirm-real-calls',
        ])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload['ok'] is True and payload['acceptance']['passed'] is True
        assert payload['identity']['identity_verified'] is True
        assert report_path.is_file()
        saved = json.loads(report_path.read_text(encoding='utf-8'))
        assert saved['ok'] is True and saved['reasons'] == []
        assert (ws / saved['output_path']).is_file()
    finally:
        mock.close()


def test_smoke_wrong_quantity_cli_fails_nonzero_and_keeps_failed_batch(tmp_path, capsys):
    mock = tp.FlexMock()
    state = {'executing': False}
    try:
        pool = tp._pool(tmp_path, mock.base_url, mock.base_url)

        def handler(content):
            if state['executing'] and 'Extract every after-sales request' in content:
                return json.dumps({'items': [{**tp.NEW_ITEMS[0], 'quantity': 1}, tp.NEW_ITEMS[1]]},
                                  ensure_ascii=False)
            return tp._good_reply(content)

        mock.handlers['wire-s1'] = handler
        # monkeypatch via pytest.MonkeyPatch for this test
        mp = pytest.MonkeyPatch()
        try:
            _inject_final_stage(mp, state, handler)
            code = p1_real_smoke.main([
                '--workspace', str(tmp_path / 'ws'), '--models', str(pool),
                '--confirm-real-calls',
            ])
        finally:
            mp.undo()
        assert code == 1
        output = capsys.readouterr().out
        payload = json.loads(output)
        assert payload['ok'] is False
        assert any('M1#A.refund_pence' in item for item in payload['reasons'])
        assert any('M1#A.quantity' in item for item in payload['reasons'])
        assert payload['request_budget']['used'] <= 10
        # failed original batch is kept, report written, output carries wrong 100 pence
        ws = tmp_path / 'ws'
        report = json.loads((ws / 'p1_smoke_report.json').read_text(encoding='utf-8'))
        assert report['ok'] is False
        assert report['acceptance']['details']['deliverable']['differences']
        draft = json.loads((ws / report['output_path']).read_text(encoding='utf-8'))
        assert draft['reviews']['M1#A']['refund_pence'] == 100
    finally:
        mock.close()


def test_smoke_unexpected_teacher_takeover_fails_acceptance(tmp_path):
    mock = tp.FlexMock()
    state = {'executing': False}
    try:
        pool = tp._pool(tmp_path, mock.base_url, mock.base_url)

        def handler(content):
            if state['executing'] and 'Extract every after-sales request' in content:
                return json.dumps({'items': tp.NEW_ITEMS[:1]}, ensure_ascii=False)
            return tp._good_reply(content)

        mock.handlers['wire-s1'] = handler
        mp = pytest.MonkeyPatch()
        try:
            _inject_final_stage(mp, state, handler)
            with pytest.raises(p1_real_smoke.SmokeFailure) as caught:
                p1_real_smoke.run(tmp_path / 'ws', pool)
        finally:
            mp.undo()
        assert 'unexpected_takeover' in caught.value.reasons
        ws = tmp_path / 'ws'
        report = json.loads((ws / 'p1_smoke_report.json').read_text(encoding='utf-8'))
        assert report['ok'] is False
        assert report['acceptance']['details']['calls']['escalation']['used'] is True
        assert report['request_budget']['used'] <= 10
    finally:
        mock.close()


def test_acceptance_checks_reject_missing_identity_write_failure(tmp_path):
    ws = tmp_path / 'ws'
    (ws / 'deliveries' / 'wf' / 'batch').mkdir(parents=True)
    out_rel = 'deliveries/wf/batch/after_sales_review.json'
    binding = {'model_source': 'model_pool', 'simulated': False,
               'student_registry_id': 'student-a', 'student_model': 'wire-s1',
               'student_deployment_fingerprint': 'fp'}
    summary = {
        'status': 'completed', 'name': 'wf', 'version': 1, 'sha256': 'sha',
        'role_decision': {'decisions': {'student': {'selected': 'student-a', 'selected_meta': {
            'model_id': 'wire-s1', 'deployment_fingerprint': 'fp'}}}},
        'counts': {'model_calls': 1, 'student_calls': 1, 'teacher_calls': 0,
                   'reviewer_calls': 0, 'simulated_responses': 0, 'escalations': 0},
        'escalation': {'used': False, 'reason': ''},
        'calls': [{'stage': 'retail_extract', 'role': 'worker', 'model': 'wire-s1',
                   'requested_model': 'wire-s1', 'response_model': 'wire-s1'}],
        'delivery': {'written': 1, 'existing_verified': 0, 'rejected': 0, 'failed': 0, 'conflicts': 0},
        'output_path': out_rel,
    }
    finished = {'id': 'task1', 'status': 'completed', 'workflow_summary': summary}
    taught = {'acceptance': {'passed': True},
              'student_replay': {'summary': {'passed': True}, 'binding': binding},
              'student_binding': binding,
              'roles': {'teacher': 'wire-teacher'},
              'calls': [{'stage': stage, 'status': 'completed',
                         'requested_model': 'wire-teacher', 'response_model': 'wire-teacher',
                         'duration_ms': 1, 'input_tokens': 10, 'output_tokens': 5}
                        for stage in ('retail_demo', 'learn', 'retail_replay')]}
    published = {'workflow': {'name': 'wf', 'version': 1, 'sha256': 'sha'}}
    # frozen workflow must exist for the positive baseline check
    from kernel.repeatable import WorkflowStore
    WorkflowStore(ws).freeze({'name': 'wf', 'family': 'retail_after_sales', 'steps': ['s'],
                              'parameters': ['p'], 'outputs': ['after_sales_review.json'],
                              'checks': ['c'], 'escalations': ['e']})
    # use the actual frozen sha for stable identity
    frozen = WorkflowStore(ws).load('wf', 1)
    summary['sha256'] = frozen['sha256']
    published['workflow']['sha256'] = frozen['sha256']
    (ws / out_rel).write_text(json.dumps({'reviews': p1_real_smoke.expected_reviews()}), encoding='utf-8')
    issues, _details = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
    assert issues == []
    # missing record
    partial = p1_real_smoke.expected_reviews()
    partial.pop('M2#B')
    (ws / out_rel).write_text(json.dumps({'reviews': partial}), encoding='utf-8')
    issues, _ = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
    assert any('M2#B:missing' in item or 'record_ids' in item for item in issues)
    # identity mismatch
    (ws / out_rel).write_text(json.dumps({'reviews': p1_real_smoke.expected_reviews()}), encoding='utf-8')
    summary['role_decision']['decisions']['student']['selected_meta']['model_id'] = 'other-model'
    issues, _ = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
    assert 'deployment_model_mismatch' in issues
    summary['role_decision']['decisions']['student']['selected_meta']['model_id'] = 'wire-s1'
    # write failure and missing file
    summary['delivery']['written'] = 0
    (ws / out_rel).unlink()
    issues, _ = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
    assert 'write_delivery_failed' in issues and 'output_file_missing' in issues
    summary['delivery']['written'] = 1
    # unexpected takeover
    summary['escalation'] = {'used': True, 'reason': 'teacher'}
    summary['counts']['teacher_calls'] = 1
    (ws / out_rel).write_text(json.dumps({'reviews': p1_real_smoke.expected_reviews()}), encoding='utf-8')
    issues, _ = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
    assert 'unexpected_takeover' in issues
    summary['escalation'] = {'used': False, 'reason': ''}
    summary['counts']['teacher_calls'] = 0
    # response model missing / empty / mismatched on final business call
    for bad_response, expected_code in ((None, 'response_model_missing'),
                                        ('', 'response_model_missing'),
                                        ('unexpected-test-model', 'response_model_mismatch')):
        summary['calls'][0]['response_model'] = bad_response
        issues, details = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
        assert expected_code in issues, (bad_response, issues)
        assert details['identity']['final_business']['verified'] is False
    summary['calls'][0]['response_model'] = 'wire-s1'
    # teacher stage missing and teacher response ID mismatch are reported separately
    broken_taught = dict(taught)
    broken_taught['calls'] = [dict(call) for call in taught['calls'][:2]]
    issues, details = p1_real_smoke._acceptance_checks(finished, broken_taught, published, ws, 'deliveries')
    assert 'teacher_stage_missing:retail_replay' in issues
    assert details['identity']['teacher']['missing_stages'] == ['retail_replay']
    bad_teacher = dict(taught)
    bad_teacher['calls'] = [dict(call) for call in taught['calls']]
    bad_teacher['calls'][0]['response_model'] = 'unexpected-teacher-response'
    issues, details = p1_real_smoke._acceptance_checks(finished, bad_teacher, published, ws, 'deliveries')
    assert 'teacher_response_model_mismatch:retail_demo' in issues
    assert details['identity']['teacher']['missing_response_ids'] == []
    assert 'retail_demo' in details['identity']['teacher']['mismatches']
    # deliverable JSON shape: empty object, missing reviews, null, list, invalid JSON, empty reviews
    samples = [
        ({}, 'output_missing_reviews'),
        ({'reviews': None}, 'output_invalid_reviews_type'),
        ({'reviews': []}, 'output_invalid_reviews_type'),
        ({'reviews': {}}, 'business_mismatch:record_ids'),
        ({'reviews': {'M1#A': {**p1_real_smoke.expected_reviews()['M1#A'], 'refund_pence': 100},
                      'M2#B': p1_real_smoke.expected_reviews()['M2#B']}}, 'business_mismatch:M1#A.refund_pence'),
    ]
    for body, expected_code in samples:
        (ws / out_rel).write_text(json.dumps(body), encoding='utf-8')
        issues, details = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
        assert expected_code in issues, (body, issues)
        assert details['deliverable']['output_valid'] is False
    for raw, expected_code in (('[]', 'output_not_object'), (None, 'output_invalid_json'),
                               ('null', 'output_not_object')):
        if raw is None:
            (ws / out_rel).write_text('{not json', encoding='utf-8')
        else:
            (ws / out_rel).write_text(raw, encoding='utf-8')
        issues, _ = p1_real_smoke._acceptance_checks(finished, taught, published, ws, 'deliveries')
        assert expected_code in issues, (raw, issues)


def test_smoke_budget_cap_existing_baseline_and_workspace_refusal(tmp_path):
    mock = tp.FlexMock()
    try:
        pool = tp._pool(tmp_path, mock.base_url, mock.base_url)
        # fresh success stays under the cap without blocked attempts
        fresh = tmp_path / 'fresh_ws'
        report = p1_real_smoke.run(fresh, pool)
        assert report['ok'] is True
        assert report['request_budget']['used'] <= 10 and report['request_budget']['blocked_attempts'] == 0
        # workspace with arbitrary user content is refused before any model call
        user_ws = tmp_path / 'user_ws'
        user_ws.mkdir()
        (user_ws / 'private.txt').write_text('keep', encoding='utf-8')
        mock.requests.clear()
        with pytest.raises(p1_real_smoke.SmokeFailure) as refused:
            p1_real_smoke.run(user_ws, pool)
        assert 'workspace_not_empty' in refused.value.reasons
        assert mock.requests == []
        assert (user_ws / 'private.txt').read_text(encoding='utf-8') == 'keep'
        # existing public baseline: good Student passes within <=10
        base_ws = tmp_path / 'baseline_ws'
        base_ws.mkdir()
        app = Workbench(base_ws, harness_profile='workbench', shell_backend='host',
                        workflow_offline=False, models_path=pool)
        app.teach_workflow({'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
        mock.requests.clear()
        report2 = p1_real_smoke.run(base_ws, pool)
        assert report2['ok'] is True
        assert report2['workspace_mode'] == 'existing_baseline'
        assert report2['request_budget']['used'] <= 10
        assert len(mock.requests) <= 10
        # existing baseline + failing Student: stops at cap, 11th request never sent
        fail_ws = tmp_path / 'baseline_fail_ws'
        fail_ws.mkdir()
        app2 = Workbench(fail_ws, harness_profile='workbench', shell_backend='host',
                         workflow_offline=False, models_path=pool)
        app2.teach_workflow({'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
        mock.requests.clear()
        mock.handlers['wire-s1'] = lambda content: tp._drop_one(content)
        try:
            with pytest.raises(p1_real_smoke.SmokeFailure) as budget:
                p1_real_smoke.run(fail_ws, pool)
        finally:
            mock.handlers.pop('wire-s1', None)
        assert 'model_request_budget_exceeded' in budget.value.reasons
        assert len(mock.requests) == 10
        assert budget.value.report['request_budget']['used'] == 10
        assert budget.value.report['request_budget']['blocked_attempts'] >= 1
        assert budget.value.report['workspace_mode'] == 'existing_baseline'
    finally:
        mock.close()


def test_smoke_cli_requires_confirmation(tmp_path):
    assert p1_real_smoke.main(['--workspace', str(tmp_path / 'ws'), '--models', str(tmp_path / 'models.json')]) == 2
