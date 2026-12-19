"""P0: continuous batch deliveries, idempotency, resume and offline adaptive routing."""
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
from kernel.retail_samples import (DEMO_ITEMS, DEMO_REVIEW, NEW_INPUTS,
                                   NEW_ITEMS, POLICY_JSON, TEACHER_RULES)
from kernel.web import RequestError, Workbench, make_server


def _extract_items(prompt):
    if '700001' in prompt:
        return NEW_ITEMS
    marker = prompt.find('{"messages"')
    if marker < 0:
        return DEMO_ITEMS
    data, _ = json.JSONDecoder().raw_decode(prompt[marker:])
    items = []
    for message in data.get('messages', []):
        order = next((o for o in data.get('orders', []) if o['order_id'] == message['order_id']), None)
        if not order or not order.get('lines'):
            continue
        items.append({'message_id': message['message_id'], 'sku': order['lines'][0]['sku'],
                      'action': 'refund', 'quantity': 1})
    return items


class MockLLM:
    """Scripted OpenAI-compatible endpoint; records every request."""
    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                messages = payload.get('messages') or []
                content = str((messages[-1] if messages else {}).get('content') or '')
                outer.requests.append({'model': payload.get('model'), 'content': content})
                if 'Complete one verified after-sales demonstration' in content:
                    text = json.dumps(DEMO_REVIEW, ensure_ascii=False)
                elif 'Extract the reusable extraction rules' in content:
                    text = json.dumps({'rules': TEACHER_RULES, 'escalations': []}, ensure_ascii=False)
                elif 'Extract every after-sales request' in content:
                    text = json.dumps({'items': _extract_items(content)}, ensure_ascii=False)
                else:
                    text = '{"sum": 42}'
                body = json.dumps({
                    'id': 'mock-1', 'model': payload.get('model'),
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': text},
                                 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 40, 'completion_tokens': 20, 'total_tokens': 60},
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

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode('utf-8'),
                                     headers={'Content-Type': 'application/json', 'X-Kernel-Token': self.csrf},
                                     method='POST')
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def wait_task(self, task_id, approve=True, on_approval=None):
        for _ in range(600):
            _, st = self.get(f'/api/tasks/{task_id}')
            if st.get('approval'):
                if on_approval is not None:
                    on_approval(self, st)
                    on_approval = None
                self.post(f"/api/tasks/{task_id}/approvals/{st['approval']['id']}", {'allowed': approve})
            if st.get('status') in {'completed', 'failed', 'stopped'}:
                return st
            time.sleep(0.03)
        raise TimeoutError('task timeout')


def _make_pool(tmp_path, llm, student_models=('student-a', 'student-b')):
    models_path = tmp_path / 'models.json'
    store = ModelRegistryStore(models_path)
    store.upsert_model({'registry_id': 'teacher-a', 'display_name': 'Teacher A', 'base_url': llm.base_url,
                        'model_id': 'wire-teacher', 'auth_mode': 'none',
                        'allowed_roles': ['main', 'teacher'], 'deployment_location': 'local', 'privacy_scope': 'core'})
    for index, rid in enumerate(student_models):
        store.upsert_model({'registry_id': rid, 'display_name': rid, 'base_url': llm.base_url,
                            'model_id': f'wire-{rid}', 'auth_mode': 'none',
                            'allowed_roles': ['student'], 'deployment_location': 'local', 'privacy_scope': 'core'})
    store.set_roles(role_bindings={'main': 'teacher-a', 'teacher': 'teacher-a', 'student': student_models[0]})
    return models_path


def _workbench(ws, models_path):
    return Workbench(ws, harness_profile='workbench', shell_backend='host', workflow_offline=False,
                     models_path=models_path)


def _publish(client):
    code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
    assert code == 200 and taught['acceptance']['passed'], taught
    candidate = taught['candidate']
    code, published = client.post(f"/api/workflows/candidates/{candidate['id']}/publish",
                                  {'candidate_sha256': candidate['candidate_sha256'],
                                   'acceptance_sha256': candidate['acceptance_sha256']})
    assert code == 200
    return published['workflow']


def _write_inputs(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding='utf-8')


def _synthetic_inputs(index):
    order_id = f'B{index:03d}'
    sku = f'S{index:03d}'
    price = 100 + index * 10
    order = {'order_id': order_id, 'order_time': '2011-05-01T00:00:00', 'customer': 'C-syn',
             'lines': [{'line_no': 1, 'sku': sku, 'description': f'SYNTH ITEM {index}',
                        'quantity': 1, 'unit_price_pence': price}]}
    late = index == 10
    received = '2011-07-01T00:00:00' if late else '2011-05-05T00:00:00'
    message = {'message_id': 'M1', 'order_id': order_id, 'customer': 'C-syn', 'received_time': received,
               'text': f'Please refund one synthetic item from order {order_id}.'}
    files = {
        'orders.json': json.dumps({'orders': [order]}, ensure_ascii=False),
        'cancellations.json': json.dumps({'cancellations': []}),
        'messages.json': json.dumps({'messages': [message]}, ensure_ascii=False),
        'policy.json': POLICY_JSON,
        'policy.txt': 'Synthetic policy fixture.\n',
    }
    expected = {'M1#' + sku: {'decision': 'reject' if late else 'refund',
                              'refund_pence': 0 if late else price,
                              'reason': 'outside_window' if late else 'within_policy'}}
    return files, expected


def _submit(client, workflow, *, input_dir='', mode='normal', **extra):
    request_id = extra.pop('request_id', f'req-{mode}-{input_dir or "root"}-{time.time_ns()}'[:64])
    body = {'prompt': f'batch {input_dir or "root"}', 'policy': 'ask',
            'workflow': {'name': workflow['name'], 'version': workflow['version'],
                         'sha256': workflow['sha256'], 'input_dir': input_dir,
                         'auto_delivery': True, 'output_parent': 'deliveries',
                         'request_id': request_id, **extra},
            'adaptive_routing': mode == 'adaptive'}
    return client.post('/api/tasks', body)


@pytest.mark.parametrize('mode', ['normal', 'adaptive'])
def test_ten_continuous_batches_keep_all_deliveries(tmp_path, mode):
    llm = MockLLM()
    try:
        models_path = _make_pool(tmp_path, llm)
        ws = tmp_path / 'workspace'
        ws.mkdir()
        _write_inputs(ws / 'batch_a', NEW_INPUTS)
        explicit = dict(NEW_INPUTS)
        messages = json.loads(NEW_INPUTS['messages.json'])
        messages['messages'][1]['order_line_no'] = 2
        explicit['messages.json'] = json.dumps(messages, ensure_ascii=False)
        _write_inputs(ws / 'batch_b', explicit)
        expected_by_batch = {
            'batch_a': {'M1#A': ('refund', 200), 'M2#B': ('hold', 0)},
            'batch_b': {'M1#A': ('refund', 200), 'M2#B': ('refund', 900)},
        }
        for index in range(3, 11):
            files, expected = _synthetic_inputs(index)
            _write_inputs(ws / f'batch_{index:02d}', files)
            expected_by_batch[f'batch_{index:02d}'] = {key: (value['decision'], value['refund_pence'])
                                                         for key, value in expected.items()}
        app = _workbench(ws, models_path)
        server = make_server(app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            client = Client(base)
            _, cfg = client.get('/api/config')
            client.csrf = cfg['csrf']
            workflow = _publish(client)
            rows = []
            for input_dir in ['batch_a', 'batch_b'] + [f'batch_{i:02d}' for i in range(3, 11)]:
                code, job = _submit(client, workflow, input_dir=input_dir, mode=mode)
                assert code == 202, (input_dir, job)
                st = client.wait_task(job['id'])
                assert st['status'] == 'completed', (input_dir, st)
                summary = st['workflow_summary']
                assert summary['sha256'] == workflow['sha256']
                assert summary['output_path'] == f"deliveries/{workflow['name']}/{job['id'][:12]}/after_sales_review.json"
                target = ws / summary['output_path']
                assert target.is_file()
                written = json.loads(target.read_text(encoding='utf-8'))['reviews']
                actual = {key: (item['decision'], item['refund_pence']) for key, item in written.items()}
                assert actual == expected_by_batch[input_dir], (input_dir, actual)
                assert summary['writes'] == [{'path': summary['output_path'], 'status': 'committed'}]
                rows.append(summary['output_path'])
            assert len(set(rows)) == 10
            for rel in rows:
                assert (ws / rel).is_file(), rel
            # delivered folders are never read as next-batch raw inputs
            root_files = dict(__import__('kernel.retail_samples', fromlist=['DEMO_INPUTS']).DEMO_INPUTS)
            _write_inputs(ws, root_files)
            code, job = _submit(client, workflow, input_dir='', mode=mode)
            assert code == 202
            st = client.wait_task(job['id'])
            assert st['status'] == 'completed'
            run = json.loads((ws / '.kernel/repeat' / st['workflow_summary']['run_id'] / 'run.json').read_text(encoding='utf-8'))
            assert sorted(run['inputs']) == ['cancellations.json', 'messages.json', 'orders.json', 'policy.json', 'policy.txt']
            assert not any('deliveries' in path for path in run['inputs'])
        finally:
            server.shutdown()
            server.server_close()
    finally:
        llm.close()


def test_request_id_idempotency_duplicate_choice_and_rerun_with_new_student(tmp_path):
    llm = MockLLM()
    try:
        models_path = _make_pool(tmp_path, llm)
        ws = tmp_path / 'workspace'
        ws.mkdir()
        _write_inputs(ws / 'batch_a', NEW_INPUTS)
        app = _workbench(ws, models_path)
        server = make_server(app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            client = Client(base)
            _, cfg = client.get('/api/config')
            client.csrf = cfg['csrf']
            workflow = _publish(client)
            request_id = 'same-request-id-0001'
            code, job = _submit(client, workflow, input_dir='batch_a', request_id=request_id)
            assert code == 202
            # repeated click / network retry with the same request id returns the same task
            code, again = _submit(client, workflow, input_dir='batch_a', request_id=request_id)
            assert code == 202 and again['id'] == job['id']
            st = client.wait_task(job['id'])
            assert st['status'] == 'completed'
            first_path = ws / st['workflow_summary']['output_path']
            first_bytes = first_path.read_bytes()
            # same inputs, new request id: must ask the user to choose
            code, dup = _submit(client, workflow, input_dir='batch_a')
            assert code == 409 and dup.get('code') == 'duplicate_input'
            assert dup['previous']['task_id'] == job['id']
            assert dup['previous']['output_path'] == st['workflow_summary']['output_path']
            # reuse last result returns the previous task without running again
            code, reused = _submit(client, workflow, input_dir='batch_a', duplicate_action='reuse')
            assert code == 202 and reused['id'] == job['id']
            # new batch writes a separate folder and keeps the previous one intact
            code, second = _submit(client, workflow, input_dir='batch_a', duplicate_action='new_batch')
            assert code == 202 and second['id'] != job['id']
            st2 = client.wait_task(second['id'])
            assert st2['status'] == 'completed'
            second_path = ws / st2['workflow_summary']['output_path']
            assert second_path != first_path and second_path.is_file()
            assert first_path.read_bytes() == first_bytes
            # active rerun after switching Student uses the new deployment, never reuses old result
            code, roles = client.post('/api/models/pool/roles',
                                      {'role_bindings': {'main': 'teacher-a', 'teacher': 'teacher-a', 'student': 'student-b'}})
            assert code == 200
            before = len([r for r in llm.requests if r['model'] == 'wire-student-b'])
            code, third = _submit(client, workflow, input_dir='batch_a', duplicate_action='new_batch', mode='normal')
            assert code == 202
            st3 = client.wait_task(third['id'])
            assert st3['status'] == 'completed'
            summary3 = st3['workflow_summary']
            assert summary3['role_decision']['decisions']['student']['selected'] == 'student-b'
            assert summary3['output_path'] not in {st['workflow_summary']['output_path'], st2['workflow_summary']['output_path']}
            assert (ws / summary3['output_path']).is_file()
            assert any(r['model'] == 'wire-student-b' for r in llm.requests[before:])
        finally:
            server.shutdown()
            server.server_close()
    finally:
        llm.close()


def test_reject_then_resume_and_restart_reuse_original_plan_target(tmp_path):
    llm = MockLLM()
    try:
        models_path = _make_pool(tmp_path, llm)
        ws = tmp_path / 'workspace'
        ws.mkdir()
        _write_inputs(ws / 'batch_a', NEW_INPUTS)
        app = _workbench(ws, models_path)
        server = make_server(app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            client = Client(base)
            _, cfg = client.get('/api/config')
            client.csrf = cfg['csrf']
            workflow = _publish(client)
            calls_after_teach = len(llm.requests)
            code, job = _submit(client, workflow, input_dir='batch_a')
            assert code == 202
            st = client.wait_task(job['id'], approve=False)
            assert st['status'] == 'failed'
            plan = st['workflow_plan']
            plan_doc = json.loads((ws / plan['path']).read_text(encoding='utf-8'))
            target_rel = plan_doc['target_path']
            assert target_rel.startswith('deliveries/') and not (ws / target_rel).exists()
            assert plan_doc['delivery_id'] and plan_doc['inputs_sha256']
            assert plan_doc['deployment_snapshot']
            calls_before_resume = len(llm.requests)
            code, resumed = client.post(f"/api/tasks/{job['id']}/resume", {})
            assert code == 202, resumed
            st2 = client.wait_task(resumed['id'])
            assert st2['status'] == 'completed', st2
            summary = st2['workflow_summary']
            assert summary['resumed'] is True and summary['model_calls'] == 0
            assert summary['plan_id'] == plan_doc['plan_id']
            assert summary['output_path'] == target_rel and (ws / target_rel).is_file()
            assert len(llm.requests) == calls_before_resume
            # restart with a fresh Workbench instance on the same workspace
            _write_inputs(ws / 'batch_c', NEW_INPUTS)
            app2 = _workbench(ws, models_path)
            server2 = make_server(app2, 0)
            threading.Thread(target=server2.serve_forever, daemon=True).start()
            client2 = Client(f'http://127.0.0.1:{server2.server_port}')
            _, cfg2 = client2.get('/api/config')
            client2.csrf = cfg2['csrf']
            code, job2 = _submit(client2, workflow, input_dir='batch_c', duplicate_action='new_batch')
            assert code == 202
            st_restart = client2.wait_task(job2['id'], approve=False)
            assert st_restart['status'] == 'failed'
            second_target = st_restart['workflow_plan']
            code, resumed2 = client2.post(f"/api/tasks/{job2['id']}/resume", {})
            assert code == 202, resumed2
            st3 = client2.wait_task(resumed2['id'])
            assert st3['status'] == 'completed'
            assert (ws / st3['workflow_summary']['output_path']).is_file()
            assert (ws / target_rel).is_file()
            assert st3['workflow_summary']['plan_id'] == second_target['plan_id']
            server2.shutdown()
            server2.server_close()
        finally:
            server.shutdown()
            server.server_close()
    finally:
        llm.close()


def test_input_change_during_approval_terminates_planned_write(tmp_path):
    llm = MockLLM()
    try:
        models_path = _make_pool(tmp_path, llm)
        ws = tmp_path / 'workspace'
        ws.mkdir()
        _write_inputs(ws / 'batch_a', NEW_INPUTS)
        app = _workbench(ws, models_path)
        server = make_server(app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            client = Client(base)
            _, cfg = client.get('/api/config')
            client.csrf = cfg['csrf']
            workflow = _publish(client)
            code, job = _submit(client, workflow, input_dir='batch_a')
            assert code == 202

            def mutate(_client, _st):
                messages = json.loads(NEW_INPUTS['messages.json'])
                messages['messages'][0]['text'] += ' changed during approval'
                (ws / 'batch_a' / 'messages.json').write_text(json.dumps(messages), encoding='utf-8')

            st = client.wait_task(job['id'], approve=True, on_approval=mutate)
            assert st['status'] == 'failed'
            target = ws / st['workflow_summary']['output_path']
            assert not target.exists()
            assert '输入已变化' in (st['workflow_summary'].get('reason') or '')
            assert any(event.get('event') == 'workflow_write_blocked' for event in st.get('events', []))
        finally:
            server.shutdown()
            server.server_close()
    finally:
        llm.close()


def test_invalid_output_parent_and_legacy_conflict_are_rejected_safely(tmp_path):
    llm = MockLLM()
    try:
        models_path = _make_pool(tmp_path, llm)
        ws = tmp_path / 'workspace'
        ws.mkdir()
        _write_inputs(ws, NEW_INPUTS)
        (ws / 'after_sales_review.json').write_text('{"reviews": {"other": {}}}', encoding='utf-8')
        app = _workbench(ws, models_path)
        server = make_server(app, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            client = Client(base)
            _, cfg = client.get('/api/config')
            client.csrf = cfg['csrf']
            workflow = _publish(client)
            for bad_parent in ['../escape', '.kernel', 'C:/abs']:
                code, resp = client.post('/api/tasks', {
                    'prompt': 'bad parent', 'policy': 'ask',
                    'workflow': {'name': workflow['name'], 'version': workflow['version'],
                                 'sha256': workflow['sha256'], 'input_dir': '',
                                 'auto_delivery': True, 'output_parent': bad_parent}})
                assert code == 400, (bad_parent, resp)
            # legacy path (no auto_delivery) preserves existing different file and reports conflict
            code, job = client.post('/api/tasks', {
                'prompt': 'legacy', 'policy': 'ask',
                'workflow': {'name': workflow['name'], 'version': workflow['version'],
                             'sha256': workflow['sha256'], 'input_dir': ''}})
            assert code == 202
            st = client.wait_task(job['id'])
            assert st['status'] == 'failed'
            assert st['workflow_summary']['delivery']['conflicts'] == 1
            assert (ws / 'after_sales_review.json').read_text(encoding='utf-8') == '{"reviews": {"other": {}}}'
        finally:
            server.shutdown()
            server.server_close()
    finally:
        llm.close()


def test_offline_demo_adaptive_toggle_is_supported_and_isolated(tmp_path):
    ws = tmp_path / 'real_workspace'
    ws.mkdir()
    (ws / 'private.txt').write_text('keep-private', encoding='utf-8')
    app = _workbench(ws, tmp_path / 'pool.json')
    server = make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        client = Client(base)
        code, html = client.get('/?retail_demo=1')
        assert code == 200 and 'repeat-hub-dialog' in html
        _, cfg = client.get('/api/config')
        client.csrf = cfg['csrf']
        assert cfg['repeat_mode'] == 'offline'
        demo_root = Path(cfg['repeat_demo_info']['workspace'])
        code, taught = client.post('/api/workflows/teach', {'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
        assert code == 200
        candidate = taught['candidate']
        code, published = client.post(f"/api/workflows/candidates/{candidate['id']}/publish",
                                      {'candidate_sha256': candidate['candidate_sha256'],
                                       'acceptance_sha256': candidate['acceptance_sha256']})
        assert code == 200
        wf = published['workflow']
        # adaptive_routing=true no longer crashes and still writes the expected draft
        code, job = client.post('/api/tasks', {'prompt': 'demo adaptive cups', 'policy': 'ask', 'adaptive_routing': True,
                                               'workflow': {'name': wf['name'], 'version': wf['version'],
                                                            'sha256': wf['sha256'], 'input_dir': ''}})
        assert code == 202
        st = client.wait_task(job['id'])
        assert st['status'] == 'completed', st
        assert st['workflow_summary']['adaptive_summary']['adaptive_routing'] is True
        out = json.loads((demo_root / 'after_sales_review.json').read_text(encoding='utf-8'))['reviews']
        assert out['M1#A']['refund_pence'] == 200 and out['M2#B']['decision'] == 'hold'
        # explicit condition also works with adaptive enabled
        code, _ = client.post('/api/retail-demo/condition', {'condition': 'explicit'})
        assert code == 200
        code, job2 = client.post('/api/tasks', {'prompt': 'demo adaptive explicit', 'policy': 'ask', 'adaptive_routing': True,
                                                'workflow': {'name': wf['name'], 'version': wf['version'],
                                                             'sha256': wf['sha256'], 'input_dir': ''}})
        assert code == 202
        st2 = client.wait_task(job2['id'])
        assert st2['status'] == 'completed'
        out2 = json.loads((demo_root / 'after_sales_review.json').read_text(encoding='utf-8'))['reviews']
        assert out2['M2#B']['decision'] == 'refund' and out2['M2#B']['refund_pence'] == 900
        # reject approval keeps zero writes for the new run
        (demo_root / 'after_sales_review.json').unlink(missing_ok=True)
        code, job3 = client.post('/api/tasks', {'prompt': 'demo adaptive reject', 'policy': 'ask', 'adaptive_routing': True,
                                                'workflow': {'name': wf['name'], 'version': wf['version'],
                                                             'sha256': wf['sha256'], 'input_dir': ''}})
        assert code == 202
        st3 = client.wait_task(job3['id'], approve=False)
        assert st3['status'] == 'failed' and not (demo_root / 'after_sales_review.json').exists()
        # real workspace untouched and no external request from the offline fixture
        assert (ws / 'private.txt').read_text(encoding='utf-8') == 'keep-private'
        assert not (ws / 'after_sales_review.json').exists()
    finally:
        server.shutdown()
        server.server_close()
