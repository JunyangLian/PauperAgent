"""P1: independent Student replay, paired evidence, revalidation and feedback attribution."""
import http.cookiejar
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kernel.model_registry import ModelRegistryStore
from kernel.retail_flow import policy_digest
from kernel.retail_samples import (DEMO_ITEMS, DEMO_REVIEW, NEW_INPUTS, NEW_ITEMS,
                                   POLICY_JSON, TEACHER_RULES)
from kernel.student_replay import paired_replay, replay_cases
from kernel.web import Workbench, make_server

BASE_EXECUTABLE = {
    'kind': 'retail_after_sales', 'version': 1,
    'policy_sha256': policy_digest(POLICY_JSON), 'extraction_version': 'messages-v1',
    'steps': ['extract'], 'escalations': ['invalid'],
}


def _good_reply(content):
    if 'Give one short targeted guidance' in content:
        return '- Match the exact SKU; hold duplicate SKU when order_line_no is missing.'
    if 'Complete one verified after-sales demonstration' in content:
        return json.dumps(DEMO_REVIEW, ensure_ascii=False)
    if 'Extract the reusable extraction rules' in content:
        return json.dumps({'rules': TEACHER_RULES, 'escalations': []}, ensure_ascii=False)
    if 'Extract every after-sales request' in content:
        items = DEMO_ITEMS if '554495' in content else NEW_ITEMS
        return json.dumps({'items': items}, ensure_ascii=False)
    return '{"sum": 42}'


def _drop_one(content):
    if 'Extract every after-sales request' in content:
        return json.dumps({'items': NEW_ITEMS[:1]}, ensure_ascii=False)
    return _good_reply(content)


def _invalid_extraction(content):
    if 'Extract every after-sales request' in content:
        return 'not a json extraction'
    return _good_reply(content)


class FlexMock:
    def __init__(self, default=_good_reply):
        self.requests = []
        self.handlers = {}
        self.default = default
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                model = str(payload.get('model') or '')
                messages = payload.get('messages') or []
                content = str((messages[-1] if messages else {}).get('content') or '')
                outer.requests.append({'model': model, 'content': content})
                handler = outer.handlers.get(model) or (lambda _c: None)
                text = handler(content)
                if text is None:
                    text = outer.default(content)
                body = json.dumps({
                    'id': 'req', 'model': model,
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': text},
                                 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 30, 'completion_tokens': 15, 'total_tokens': 45},
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f'http://127.0.0.1:{self.server.server_port}/v1'

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar),
                                                  urllib.request.ProxyHandler({}))
        self.csrf = ''

    def get(self, path):
        with self.opener.open(self.base + path, timeout=20) as r:
            raw = r.read().decode('utf-8')
            return r.status, (json.loads(raw) if 'json' in r.headers.get('Content-Type', '') else raw)

    def post(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode('utf-8'),
                                     headers={'Content-Type': 'application/json', 'X-Kernel-Token': self.csrf},
                                     method='POST')
        try:
            with self.opener.open(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def wait_task(self, task_id, approve=True):
        for _ in range(600):
            _, st = self.get(f'/api/tasks/{task_id}')
            if st.get('approval'):
                self.post(f"/api/tasks/{task_id}/approvals/{st['approval']['id']}", {'allowed': approve})
            if st.get('status') in {'completed', 'failed', 'stopped'}:
                return st
            time.sleep(0.03)
        raise TimeoutError('task timeout')


def _pool(tmp_path, url_teacher, url_student):
    models_path = tmp_path / 'models.json'
    store = ModelRegistryStore(models_path)
    store.upsert_model({'registry_id': 'teacher-a', 'display_name': 'Teacher A', 'base_url': url_teacher,
                        'model_id': 'wire-teacher', 'auth_mode': 'none',
                        'allowed_roles': ['main', 'teacher'], 'deployment_location': 'local', 'privacy_scope': 'core'})
    store.upsert_model({'registry_id': 'student-a', 'display_name': 'Student A', 'base_url': url_student,
                        'model_id': 'wire-s1', 'auth_mode': 'none',
                        'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
    store.upsert_model({'registry_id': 'student-b', 'display_name': 'Student B', 'base_url': url_student,
                        'model_id': 'wire-s2', 'auth_mode': 'none',
                        'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
    store.set_roles(role_bindings={'main': 'teacher-a', 'teacher': 'teacher-a', 'student': 'student-a'})
    return models_path


def _serve(ws, models_path):
    app = Workbench(ws, harness_profile='workbench', shell_backend='host', workflow_offline=False,
                    models_path=models_path)
    server = make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    client = Client(base)
    _, cfg = client.get('/api/config')
    client.csrf = cfg['csrf']
    return app, server, client


def test_s1_passes_s2_fails_swap_binding_and_rollback_restores_state(tmp_path):
    teacher = FlexMock()
    s1 = FlexMock()
    s2 = FlexMock()
    s2.handlers['wire-s2'] = lambda c: _drop_one(c)
    teacher_server = FlexMock()  # separate teacher endpoint
    try:
        models_path = tmp_path / 'models.json'
        store = ModelRegistryStore(models_path)
        store.upsert_model({'registry_id': 'teacher-a', 'display_name': 'Teacher A', 'base_url': teacher_server.base_url,
                            'model_id': 'wire-teacher', 'auth_mode': 'none',
                            'allowed_roles': ['main', 'teacher'], 'deployment_location': 'local', 'privacy_scope': 'core'})
        store.upsert_model({'registry_id': 'student-a', 'display_name': 'Student A', 'base_url': s1.base_url,
                            'model_id': 'wire-s1', 'auth_mode': 'none',
                            'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
        store.upsert_model({'registry_id': 'student-b', 'display_name': 'Student B', 'base_url': s2.base_url,
                            'model_id': 'wire-s2', 'auth_mode': 'none',
                            'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
        store.set_roles(role_bindings={'main': 'teacher-a', 'teacher': 'teacher-a', 'student': 'student-a'})
        ws = tmp_path / 'ws'
        ws.mkdir()
        app, server, client = _serve(ws, models_path)
        try:
            code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
            assert code == 200, taught
            replay1 = taught['student_replay']
            assert replay1['summary']['passed'] is True
            assert replay1['binding']['student_registry_id'] == 'student-a'
            assert all(row['candidate_passed'] for row in replay1['cases'])
            # actual replay requests went to S1 endpoint wire
            assert any(r['model'] == 'wire-s1' for r in s1.requests)
            assert not any(r['model'] == 'wire-s2' for r in s2.requests)
            candidate = taught['candidate']
            code, published = client.post(f"/api/workflows/candidates/{candidate['id']}/publish",
                                          {'candidate_sha256': candidate['candidate_sha256'],
                                           'acceptance_sha256': candidate['acceptance_sha256']})
            assert code == 200
            # switching to S2 marks prior candidate stale; a candidate taught under S2 fails its replay
            code, roles = client.post('/api/models/pool/roles',
                                      {'role_bindings': {'main': 'teacher-a', 'teacher': 'teacher-a', 'student': 'student-b'}})
            assert code == 200
            _, cfg = client.get('/api/config')
            c1 = next(c for c in cfg['workflow_candidates'] if c['id'] == candidate['id'])
            assert c1['pending_revalidation'] is True and c1['binding_matches'] is False
            code, taught2 = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
            assert code == 200
            replay2 = taught2['student_replay']
            assert replay2['binding']['student_registry_id'] == 'student-b'
            assert replay2['summary']['passed'] is False
            assert any(not row['candidate_passed'] for row in replay2['cases'])
            assert any(r['model'] == 'wire-s2' for r in s2.requests)
            c2 = taught2['candidate']
            code, blocked = client.post(f"/api/workflows/candidates/{c2['id']}/publish",
                                        {'candidate_sha256': c2['candidate_sha256'],
                                         'acceptance_sha256': c2['acceptance_sha256']})
            assert code == 409 and '回放' in blocked['error']
            # explicit revalidation under the bad Student still fails; publish stays blocked
            code, reval_bad = client.post(f"/api/workflows/candidates/{c2['id']}/revalidate", {})
            assert code == 200 and reval_bad['student_replay']['summary']['passed'] is False
            # rollback restores S1 binding, candidate needs revalidation under S1 then passes
            code, rolled = client.post('/api/models/pool/rollback', {})
            assert code == 200, rolled
            _, cfg = client.get('/api/config')
            c2_now = next(c for c in cfg['workflow_candidates'] if c['id'] == c2['id'])
            assert c2_now['pending_revalidation'] is True  # evidence is still S2-bound
            code, reval = client.post(f"/api/workflows/candidates/{c2['id']}/revalidate", {})
            assert code == 200 and reval['student_replay']['summary']['passed'] is True
            assert reval['student_replay']['binding']['student_registry_id'] == 'student-a'
            updated = reval['candidate']
            code, published2 = client.post(f"/api/workflows/candidates/{c2['id']}/publish",
                                           {'candidate_sha256': updated['candidate_sha256'],
                                            'acceptance_sha256': updated['acceptance_sha256']})
            assert code == 200, published2
        finally:
            server.shutdown()
            server.server_close()
    finally:
        for server in (teacher, s1, s2, teacher_server):
            server.close()


def test_candidate_equal_baseline_is_selectable_but_reports_no_gain(tmp_path):
    mock = FlexMock()
    try:
        models_path = _pool(tmp_path, mock.base_url, mock.base_url)
        ws = tmp_path / 'ws'
        ws.mkdir()
        app, server, client = _serve(ws, models_path)
        try:
            code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
            assert code == 200
            summary = taught['student_replay']['summary']
            assert summary['passed'] is True
            assert summary['equal_no_gain'] == len(replay_cases())
            assert summary['fixes'] == 0 and summary['regressions'] == 0
            assert summary['improvement_observed'] is False
            assert summary['improvement_text'] == '未观察到提升'
            assert summary['development_replay'] is False
            candidate = taught['candidate']
            code, published = client.post(f"/api/workflows/candidates/{candidate['id']}/publish",
                                          {'candidate_sha256': candidate['candidate_sha256'],
                                           'acceptance_sha256': candidate['acceptance_sha256']})
            assert code == 200
            # baseline still default
            _, cfg = client.get('/api/config')
            assert any(w['default'] and w['name'] == 'retail-after-sales-baseline' for w in cfg['workflows'])
        finally:
            server.shutdown()
            server.server_close()
    finally:
        mock.close()


def test_paired_replay_fix_with_regression_and_guidance_once():
    calls = []

    def call_fn(prompt):
        calls.append(prompt)
        # candidate rules marked with a trigger phrase break the cups case only
        items = NEW_ITEMS
        cups_case = '"message_id": "M2", "order_id": "700001", "order_line_no": null' in prompt
        if 'REGRESS_CASE' in prompt and cups_case:
            items = NEW_ITEMS[:1]
        return json.dumps({'items': items}, ensure_ascii=False), {'input_tokens': 10, 'output_tokens': 5}

    base_rules = {**TEACHER_RULES, 'line_selection': 'unique_sku_only'}
    candidate_rules = {**TEACHER_RULES, 'request_detection': list(TEACHER_RULES['request_detection']) + ['REGRESS_CASE']}
    paired = paired_replay(BASE_EXECUTABLE, candidate_rules, call_fn, baseline_rules=base_rules)
    summary = paired['summary']
    assert summary['fixes'] >= 1 and summary['regressions'] >= 1
    assert summary['improvement_observed'] is False
    assert '退化' in summary['improvement_text']
    assert summary['passed'] is False
    # guidance is attempted once and marked development-only when used
    guidance_calls = []

    # candidate first pass fails via a broken extractor; one guided retry succeeds
    state = {'first': True}

    def call_fn_two(prompt):
        if 'Teacher guidance' in prompt:
            return json.dumps({'items': NEW_ITEMS}, ensure_ascii=False), {'input_tokens': 10, 'output_tokens': 5}
        if 'Treat a message as a request' in prompt and state['first']:  # candidate rules, first pass
            state['first'] = False
            return json.dumps({'items': NEW_ITEMS[:1]}, ensure_ascii=False), {'input_tokens': 10, 'output_tokens': 5}
        return json.dumps({'items': NEW_ITEMS}, ensure_ascii=False), {'input_tokens': 10, 'output_tokens': 5}

    guided = paired_replay(BASE_EXECUTABLE, TEACHER_RULES, call_fn_two, teacher_guidance_fn=lambda summary: (
        guidance_calls.append(summary) or '- apply the order line rule'))
    assert len(guidance_calls) == 1
    gs = guided['summary']
    assert guided['guidance_retry']['used'] is True
    assert guided['guidance_retry']['development_replay_only'] is True
    assert gs['development_replay'] is True and gs['insufficient_evidence'] is True
    assert gs['guided_cases']
    assert '开发回放' in gs['verdict_text']


def test_endpoint_swap_tamper_and_restart_require_revalidation(tmp_path):
    old = FlexMock()
    new = FlexMock()
    teacher_mock = FlexMock()
    try:
        models_path = tmp_path / 'models.json'
        store = ModelRegistryStore(models_path)
        store.upsert_model({'registry_id': 'teacher-a', 'display_name': 'Teacher A', 'base_url': teacher_mock.base_url,
                            'model_id': 'wire-teacher', 'auth_mode': 'none',
                            'allowed_roles': ['main', 'teacher'], 'deployment_location': 'local', 'privacy_scope': 'core'})
        store.upsert_model({'registry_id': 'student-a', 'display_name': 'Student A', 'base_url': old.base_url,
                            'model_id': 'wire-s1', 'auth_mode': 'none',
                            'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
        store.set_roles(role_bindings={'main': 'teacher-a', 'teacher': 'teacher-a', 'student': 'student-a'})
        ws = tmp_path / 'ws'
        ws.mkdir()
        app, server, client = _serve(ws, models_path)
        try:
            code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
            assert code == 200
            cand = taught['candidate']
            # tamper the stored replay receipt -> integrity check fails
            cand_path = ws / '.kernel/workflow_candidates' / (cand['id'] + '.json')
            doc = json.loads(cand_path.read_text(encoding='utf-8'))
            original = cand_path.read_bytes()
            doc['student_replay']['summary']['improvement_observed'] = True
            cand_path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
            code, bad = client.post(f"/api/workflows/candidates/{cand['id']}/publish",
                                    {'candidate_sha256': cand['candidate_sha256'],
                                     'acceptance_sha256': cand['acceptance_sha256']})
            assert code == 409 and ('完整性' in bad['error'] or 'integrity' in bad['error'])
            cand_path.write_bytes(original)
            # same registry name/display name, different endpoint -> fingerprint changes
            code, upsert = client.post('/api/models/pool/upsert', {
                'registry_id': 'student-a', 'display_name': 'Student A', 'base_url': new.base_url,
                'model_id': 'wire-s1', 'auth_mode': 'none', 'allowed_roles': ['student'],
                'deployment_location': 'local', 'privacy_scope': 'core'})
            assert code == 200, upsert
            _, cfg = client.get('/api/config')
            row = next(c for c in cfg['workflow_candidates'] if c['id'] == cand['id'])
            assert row['pending_revalidation'] is True and row['binding_matches'] is False
            code, stale = client.post(f"/api/workflows/candidates/{cand['id']}/publish",
                                      {'candidate_sha256': cand['candidate_sha256'],
                                       'acceptance_sha256': cand['acceptance_sha256']})
            assert code == 409 and ('待复验' in stale['error'] or '不一致' in stale['error'])
            code, reval = client.post(f"/api/workflows/candidates/{cand['id']}/revalidate", {})
            assert code == 200
            updated = reval['candidate']
            assert updated['candidate_sha256'] != cand['candidate_sha256']
            assert reval['student_replay']['binding']['student_registry_id'] == 'student-a'
            # restart: evidence and candidate hash persist and publish uses no extra model calls
            new.requests.clear()
            app2, server2, client2 = _serve(ws, models_path)
            try:
                code, pub = client2.post(f"/api/workflows/candidates/{cand['id']}/publish",
                                         {'candidate_sha256': updated['candidate_sha256'],
                                          'acceptance_sha256': updated['acceptance_sha256']})
                assert code == 200, pub
                assert new.requests == []  # publish reuses verified evidence, no repeated payment
            finally:
                server2.shutdown()
                server2.server_close()
        finally:
            server.shutdown()
            server.server_close()
    finally:
        for m in (old, new, teacher_mock):
            m.close()


def test_teacher_takeover_not_counted_as_student_success_and_feedback_attribution(tmp_path):
    teacher_mock = FlexMock()
    student_mock = FlexMock(default=_invalid_extraction)
    student_mock.handlers['wire-s1'] = lambda c: _invalid_extraction(c)
    try:
        models_path = _pool(tmp_path, teacher_mock.base_url, student_mock.base_url)
        ws = tmp_path / 'ws'
        ws.mkdir()
        for name, text in NEW_INPUTS.items():
            (ws / name).write_text(text, encoding='utf-8')
        app, server, client = _serve(ws, models_path)
        try:
            # no baseline yet -> student check recommends teaching
            code, check0 = client.post('/api/workflows/student-check', {})
            assert code == 200 and check0['has_baseline'] is False and check0['recommended'] == 'teach'
            # teach creates baseline; candidate replay fails because Student extraction is broken
            code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
            assert code == 200, taught
            assert taught['student_replay']['summary']['passed'] is False
            code, check1 = client.post('/api/workflows/student-check', {})
            assert code == 200 and check1['has_baseline'] is True and check1['recommended'] == 'teach'
            # run the baseline: Student extraction fails -> Teacher escalation succeeds
            code, job = client.post('/api/tasks', {'prompt': 'baseline run', 'policy': 'ask',
                                                   'workflow': {'name': 'retail-after-sales-baseline', 'version': 1,
                                                                'input_dir': ''}})
            assert code == 202, job
            st = client.wait_task(job['id'])
            assert st['status'] == 'completed', st
            assert st['workflow_summary']['escalation']['used'] is True
            run_id = st['workflow_summary']['run_id']
            # approval alone never counts as Student success
            _, cfg = client.get('/api/config')
            student_records_before = [r for r in ((cfg.get('role_capabilities') or {}).get('records') or {}).values()
                                      if str(r.get('role')) == 'student']
            assert all(not r.get('sample_count') for r in student_records_before)
            code, fb = client.post(f'/api/workflows/runs/{run_id}/feedback', {'verdict': 'accepted'})
            assert code == 200, fb
            student_records = [r for r in ((fb.get('role_capabilities') or {}).get('records') or {}).values()
                               if str(r.get('role')) == 'student']
            assert any(r.get('teacher_escalated_runs', 0) >= 1 for r in student_records)
            assert all(not r.get('sample_count') for r in student_records)  # takeover success not counted
            # requirement change / service failure are recorded separately, never as pass/fail
            code, fb2 = client.post(f'/api/workflows/runs/{run_id}/feedback', {'verdict': 'requirement_changed'})
            assert code == 200 and fb2['feedback']['verdict'] == 'requirement_changed'
            records = ((fb2.get('role_capabilities') or {}).get('records') or {}).values()
            assert any(r.get('requirement_changed_outcomes', 0) >= 1 for r in records)
            assert all(not r.get('sample_count') for r in records if str(r.get('role')) == 'student')
            code, job2 = client.post('/api/tasks', {'prompt': 'second baseline run', 'policy': 'ask',
                                                    'workflow': {'name': 'retail-after-sales-baseline', 'version': 1,
                                                                 'input_dir': ''}})
            assert code == 202, job2
            st2 = client.wait_task(job2['id'])
            assert st2['status'] == 'completed', st2
            run_id2 = st2['workflow_summary']['run_id']
            assert run_id2 != run_id
            code, fb3 = client.post(f'/api/workflows/runs/{run_id2}/feedback', {'verdict': 'infra_error'})
            assert code == 200 and fb3['feedback']['verdict'] == 'infra_error'
            records = ((fb3.get('role_capabilities') or {}).get('records') or {}).values()
            assert any(r.get('requirement_changed_outcomes', 0) >= 1 for r in records)
            assert any(r.get('infrastructure_failures', 0) >= 1 for r in records)
            assert all(not r.get('sample_count') for r in records if str(r.get('role')) == 'student')
        finally:
            server.shutdown()
            server.server_close()
    finally:
        for m in (teacher_mock, student_mock):
            m.close()
