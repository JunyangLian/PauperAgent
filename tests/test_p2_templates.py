"""P2: three template families, shared delivery interface, sample-import workflows."""
import json
import threading
import time
from pathlib import Path

import pytest

from kernel.web import Workbench, make_server
from kernel.retail_samples import NEW_INPUTS


def _wait(app, task_id, approve=True, on_approval=None):
    task = app.task(task_id)
    with task.condition:
        task.condition.wait_for(lambda: task.finished is not None or task.approval is not None, timeout=30)
    if task.approval:
        if on_approval is not None:
            on_approval(task.approval)
        app.approve(task_id, task.approval['id'], approve)
        with task.condition:
            task.condition.wait_for(lambda: task.finished is not None, timeout=30)
    return task.view()


def _submit(app, workflow, input_dir, *, prompt='template batch', approve=True, on_approval=None,
            extra=None, request_id=''):
    body = {'name': workflow['name'], 'version': workflow['version'], 'sha256': workflow['sha256'],
            'input_dir': input_dir, 'auto_delivery': True, 'output_parent': 'deliveries'}
    if request_id:
        body['request_id'] = request_id
    if extra:
        body.update(extra)
    view = app.submit({'prompt': prompt, 'policy': 'ask', 'workflow': body})
    return _wait(app, view['id'], approve=approve, on_approval=on_approval)


def _workflow(app, family, name=None):
    rows = [w for w in app.config()['workflows'] if w['family'] == family]
    if name:
        rows = [w for w in rows if w['name'] == name]
    assert rows, ('missing workflow', family, name)
    rows.sort(key=lambda w: w['version'], reverse=True)
    return rows[0]


def _load(app, family, sample_id):
    return app.template_load_sample({'family': family, 'sample_id': sample_id})


def test_literature_two_batches_boundaries_evidence_and_drift_zero_write(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    wf = _workflow(app, 'literature_screening')
    loaded1 = _load(app, 'literature_screening', 'literature_batch1')
    st1 = _submit(app, wf, loaded1['input_dir'], request_id='lit-batch-0001')
    assert st1['status'] == 'completed'
    out1_path = tmp_path / st1['workflow_summary']['output_path']
    out1 = json.loads(out1_path.read_text(encoding='utf-8'))['decisions']
    by_id = {row['paper_id']: row for row in out1}
    assert by_id['P1']['decision'] == 'include' and by_id['P1']['reason_code'] == 'meets_criteria'
    assert by_id['P4']['decision'] == 'include'  # min_year boundary included
    assert by_id['P2']['decision'] == 'exclude' and by_id['P2']['reason_code'] == 'background_mention_only'
    assert by_id['P3']['decision'] == 'exclude' and by_id['P3']['reason_code'] == 'out_of_year_range'
    assert by_id['P5']['decision'] == 'exclude' and by_id['P5']['reason_code'] == 'duplicate_preprint'
    assert by_id['P6']['decision'] == 'exclude' and by_id['P6']['reason_code'] == 'off_target_dataset'
    assert by_id['P7']['decision'] == 'exclude' and by_id['P7']['reason_code'] == 'non_empirical'
    assert by_id['P8']['decision'] == 'uncertain' and by_id['P8']['reason_code'] == 'insufficient_evidence'
    assert by_id['P9']['decision'] == 'uncertain' and by_id['P9']['reason_code'] == 'insufficient_evidence'
    # every item cites existing sentence IDs
    papers = json.loads((tmp_path / loaded1['input_dir'] / 'papers.json').read_text(encoding='utf-8'))['papers']
    sids = {p['paper_id']: {s['sid'] for s in p['sentences']} for p in papers}
    for row in out1:
        assert row['evidence_sids'] and set(row['evidence_sids']) <= sids[row['paper_id']]
    # batch2: split files + alias key + changed dynamic year params
    loaded2 = _load(app, 'literature_screening', 'literature_batch2')
    st2 = _submit(app, wf, loaded2['input_dir'], request_id='lit-batch-0002')
    assert st2['status'] == 'completed'
    assert st2['workflow_summary']['output_path'] != st1['workflow_summary']['output_path']
    out2 = json.loads((tmp_path / st2['workflow_summary']['output_path']).read_text(encoding='utf-8'))['decisions']
    by2 = {row['paper_id']: row for row in out2}
    assert by2['Q1']['decision'] == 'include'  # 2021..2022 boundary
    assert by2['Q2']['decision'] == 'exclude' and by2['Q2']['reason_code'] == 'out_of_year_range'
    assert by2['Q3']['decision'] == 'exclude' and by2['Q3']['reason_code'] == 'duplicate_preprint'
    assert by2['Q4']['decision'] == 'uncertain'
    assert out1_path.is_file()  # prior deliverable preserved
    # controlled exception: protocol drift stops with zero writes and located reason
    loaded3 = _load(app, 'literature_screening', 'literature_protocol_drift')
    st3 = _submit(app, wf, loaded3['input_dir'], request_id='lit-batch-0003')
    assert st3['status'] == 'failed'
    summary3 = st3['workflow_summary']
    assert summary3['status'] == 'needs_review'
    assert summary3['reason'] == 'unsupported_policy_version'
    assert summary3['delivery']['written'] == 0
    assert not (tmp_path / summary3['output_path']).exists()
    assert any(item.get('file') == 'protocol.json' and item.get('field') == 'protocol_version'
               for item in summary3['issues'])
    assert 'protocol_version' in st3['answer']


def test_literature_invalid_unknown_and_missing_inputs_are_located(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    wf = _workflow(app, 'literature_screening')
    base = Path(app.root)
    # unknown file beside contract inputs must not be silently dropped
    bad = base / 'lit_bad'
    bad.mkdir()
    sample = app.template_sample({'family': 'literature_screening', 'sample_id': 'literature_batch1'})['files']
    for name, text in sample.items():
        (bad / name).write_text(text, encoding='utf-8')
    (bad / 'expected_answer.json').write_text('{"decisions": []}', encoding='utf-8')
    st = _submit(app, wf, 'lit_bad')
    assert st['status'] == 'failed'
    assert st['workflow_summary']['reason'] == 'unexpected_input_file'
    assert any(item.get('file') == 'expected_answer.json' for item in st['workflow_summary']['issues'])
    assert not (tmp_path / st['workflow_summary']['output_path']).exists()
    # a bad paper field is located by file/paper_id/field
    bad2 = base / 'lit_bad2'
    bad2.mkdir()
    for name, text in sample.items():
        (bad2 / name).write_text(text, encoding='utf-8')
    papers = json.loads(sample['papers.json'])
    papers['papers'][0]['year'] = 'twenty'
    papers['papers'][0]['extra_field'] = True
    (bad2 / 'papers.json').write_text(json.dumps(papers), encoding='utf-8')
    st2 = _submit(app, wf, 'lit_bad2')
    assert st2['status'] == 'failed' and st2['workflow_summary']['reason'] == 'invalid_input_schema'
    assert any(item.get('paper_id') == 'P1' for item in st2['workflow_summary']['issues'])
    # missing papers file
    bad3 = base / 'lit_bad3'
    bad3.mkdir()
    (bad3 / 'protocol.json').write_text(sample['protocol.json'], encoding='utf-8')
    (bad3 / 'params.json').write_text(sample['params.json'], encoding='utf-8')
    st3 = _submit(app, wf, 'lit_bad3')
    assert st3['status'] == 'failed' and st3['workflow_summary']['reason'] == 'missing_input'
    assert any(item.get('file') == 'papers.json' for item in st3['workflow_summary']['issues'])
    assert not (tmp_path / st3['workflow_summary']['output_path']).exists()


def test_ledger_two_months_conservation_ambiguity_and_zero_write_drift(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    wf = _workflow(app, 'personal_ledger')
    loaded1 = _load(app, 'personal_ledger', 'ledger_month_2026_11')
    st1 = _submit(app, wf, loaded1['input_dir'], request_id='ledger-batch-01')
    assert st1['status'] == 'completed'
    path1 = tmp_path / st1['workflow_summary']['output_path']
    out1 = json.loads(path1.read_text(encoding='utf-8'))
    entries = {item['entry_id']: item for item in out1['entries']}
    # integer cents conservation
    assert out1['total_net_expense_cents'] == sum(e['net_expense_cents'] for e in out1['entries'])
    assert out1['total_net_expense_cents'] == sum(out1['category_totals'].values()) == 8000
    assert out1['category_totals'] == {'dining': 3000, 'reimbursable': 0, 'shopping': 2300, 'transport': 2700}
    assert entries['T3']['kind'] == 'self_transfer' and entries['T3']['net_expense_cents'] == 0
    assert entries['T4']['kind'] == 'refund_offset' and entries['T4']['net_expense_cents'] == -500
    assert entries['T4']['linked_entry_id'] == 'T1' and entries['T4']['category'] == 'dining'
    assert entries['T6']['kind'] == 'work_advance' and entries['T6']['net_expense_cents'] == 20000
    assert entries['T7']['kind'] == 'reimbursement' and entries['T7']['net_expense_cents'] == -20000
    assert entries['T7']['linked_entry_id'] == 'T6'
    assert entries['T5']['kind'] == 'out_of_period' and entries['T5']['net_expense_cents'] == 0
    # same amount at different times are distinct; cross-channel mirror and external_ref dedupe
    assert 'T8' in entries and 'T9' in entries and entries['T8']['net_expense_cents'] == 700
    assert entries['T12']['source_tx_ids'] == ['T12', 'T13']
    assert entries['T14']['source_tx_ids'] == ['T14', 'T15']
    pending = {item['source_tx_ids'][0]: item for item in out1['pending']}
    assert set(pending) == {'T10', 'T11'}
    assert pending['T10']['reason'] == 'ambiguous_refund'
    assert pending['T10']['candidate_entry_ids'] == ['T8', 'T9']
    assert pending['T11']['reason'] == 'incomplete_memo'
    covered = sorted([tid for e in out1['entries'] for tid in e['source_tx_ids']]
                     + [tid for p in out1['pending'] for tid in p['source_tx_ids']])
    assert covered == sorted(f'T{i}' for i in range(1, 16))
    # month change + split files + aliases
    loaded2 = _load(app, 'personal_ledger', 'ledger_month_2026_12')
    st2 = _submit(app, wf, loaded2['input_dir'], request_id='ledger-batch-02')
    assert st2['status'] == 'completed'
    assert st2['workflow_summary']['output_path'] != st1['workflow_summary']['output_path']
    out2 = json.loads((tmp_path / st2['workflow_summary']['output_path']).read_text(encoding='utf-8'))
    assert out2['category_totals'] == {'dining': 1700, 'transport': 900}
    assert out2['total_net_expense_cents'] == 2600
    assert path1.is_file()
    # policy drift zero writes
    loaded3 = _load(app, 'personal_ledger', 'ledger_policy_drift')
    st3 = _submit(app, wf, loaded3['input_dir'], request_id='ledger-batch-03')
    assert st3['status'] == 'failed'
    assert st3['workflow_summary']['reason'] == 'stop_policy_drift'
    assert st3['workflow_summary']['delivery']['written'] == 0
    assert not (tmp_path / st3['workflow_summary']['output_path']).exists()
    assert any(item.get('file') == 'policy.json' and item.get('field') == 'policy_version'
               for item in st3['workflow_summary']['issues'])


def test_ledger_fx_missing_and_unsupported_foreign_currency_stop_zero_write(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    wf = _workflow(app, 'personal_ledger')
    sample = app.template_sample({'family': 'personal_ledger', 'sample_id': 'ledger_month_2026_11'})['files']
    fx = tmp_path / 'ledger_fx'
    fx.mkdir()
    for name, text in sample.items():
        (fx / name).write_text(text, encoding='utf-8')
    policy = json.loads(sample['policy.json'])
    policy['requires_fx_rate_lookup'] = True
    (fx / 'policy.json').write_text(json.dumps(policy), encoding='utf-8')
    txns = json.loads(sample['txns.json'])
    txns['transactions'][0]['currency'] = 'USD'
    (fx / 'txns.json').write_text(json.dumps(txns), encoding='utf-8')
    st = _submit(app, wf, 'ledger_fx')
    assert st['status'] == 'failed' and st['workflow_summary']['reason'] == 'out_of_capability'
    assert any(item.get('tx_id') == 'T1' and item.get('field') == 'currency'
               for item in st['workflow_summary']['issues'])
    assert not (tmp_path / st['workflow_summary']['output_path']).exists()
    # missing transactions file
    miss = tmp_path / 'ledger_missing'
    miss.mkdir()
    for name in ('policy.json', 'params.json', 'accounts.json'):
        (miss / name).write_text(sample[name], encoding='utf-8')
    st2 = _submit(app, wf, 'ledger_missing')
    assert st2['status'] == 'failed' and st2['workflow_summary']['reason'] == 'missing_input'
    assert any(item.get('file') == 'txns.json' for item in st2['workflow_summary']['issues'])


def test_retail_template_samples_preview_and_missing_input_zero_write(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    # three families visible from desktop catalog with samples and editable params
    templates = {item['family']: item for item in app.config()['task_templates']}
    assert set(templates) == {'retail_after_sales', 'literature_screening', 'personal_ledger'}
    assert len(templates['retail_after_sales']['samples']) >= 3
    assert any(p['key'] == 'min_year' for p in templates['literature_screening']['editable_params'])
    assert any(p['key'] == 'reporting_month' for p in templates['personal_ledger']['editable_params'])
    # preview responds to edited params for deterministic templates
    p_wide = app.template_preview({'family': 'literature_screening', 'sample_id': 'literature_batch1',
                                   'params': {'min_year': 2019, 'max_year': 2023}})
    p_narrow = app.template_preview({'family': 'literature_screening', 'sample_id': 'literature_batch1',
                                     'params': {'min_year': 2021, 'max_year': 2022}})
    assert p_wide['status'] == p_narrow['status'] == 'completed'
    by_wide = {d['paper_id']: d['decision'] for d in p_wide['output']['decisions']}
    by_narrow = {d['paper_id']: d['decision'] for d in p_narrow['output']['decisions']}
    assert by_wide['P3'] == 'include'  # 2019 included when min_year=2019
    assert by_narrow['P3'] == 'exclude' and by_narrow['P4'] == 'exclude' and by_narrow['P1'] == 'include'
    # retail preview shows expected decisions, not zero or placeholders
    p_retail = app.template_preview({'family': 'retail_after_sales', 'sample_id': 'retail_explicit_refund'})
    assert p_retail['status'] == 'completed'
    row = {r['key']: r for r in p_retail['preview']}
    assert row['M1#A']['decision'] == 'refund' and row['M1#A']['refund_pence'] == 200
    assert row['M2#B']['decision'] == 'refund' and row['M2#B']['refund_pence'] == 900
    # retail sample loading preserves existing output and missing-input exception stops cleanly
    loaded = _load(app, 'retail_after_sales', 'retail_cups_hold')
    assert loaded['kind'] == 'success'
    missing = _load(app, 'retail_after_sales', 'retail_missing_input')
    assert missing['kind'] == 'exception'
    # missing messages.json is rejected before any model call / write
    from kernel.web import RequestError
    with pytest.raises(RequestError, match='messages.json'):
        app._workflow_inputs({'executable': {'kind': 'retail_after_sales'}}, missing['input_dir'])
    assert not (tmp_path / 'deliveries' / 'retail_after_sales').exists()


def test_sample_import_creates_two_versions_and_reruns_on_new_data(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    for family, samples, p1, p2 in (
        ('literature_screening', ('literature_batch1', 'literature_batch2'),
         {'min_year': 2020, 'max_year': 2023}, {'min_year': 2021, 'max_year': 2022}),
        ('personal_ledger', ('ledger_month_2026_11', 'ledger_month_2026_12'),
         {'reporting_month': '2026-11',
          'category_keywords': {'dining': ['coffee', 'lunch', 'restaurant'],
                                'transport': ['metro', 'taxi', 'train'],
                                'shopping': ['book', 'store', 'market']}},
         {'reporting_month': '2026-12',
          'category_keywords': {'dining': ['coffee', 'lunch', 'restaurant'],
                                'transport': ['metro', 'taxi', 'train'],
                                'shopping': ['book', 'store', 'market']}}),
    ):
        ex = app.template_sample({'family': family, 'sample_id': samples[0]})['files']
        ver = app.template_sample({'family': family, 'sample_id': samples[1]})['files']
        name = family + '-custom'
        results = []
        for idx, params in enumerate((p1, p2), 1):
            target = app.template_preview({'family': family, 'files': ex, 'params': params})['output']
            ver_target = app.template_preview({'family': family, 'files': ver, 'params': params})['output']
            res = app.template_create_workflow({
                'family': family, 'name': name, 'params': params,
                'mutable_fields': ([f for f in ('params.min_year', 'params.max_year')]
                                   if family == 'literature_screening'
                                   else ['params.reporting_month', 'params.category_keywords']),
                'stop_conditions': (['protocol_version_mismatch', 'missing_required_input',
                                     'unexpected_input_file', 'invalid_input_schema', 'undeclared_param_change']
                                    if family == 'literature_screening'
                                    else ['policy_version_mismatch', 'missing_required_input',
                                          'unexpected_input_file', 'invalid_input_schema',
                                          'undeclared_param_change', 'foreign_currency_requires_fx']),
                'example': {'files': ex, 'target': target},
                'verification': {'files': ver, 'target': ver_target},
            })
            assert res['status'] == 'frozen' and res['workflow']['version'] == idx
            results.append(res['workflow'])
        assert results[0]['sha256'] != results[1]['sha256']
        # wrong target JSON is rejected with a located mismatch
        bad_target = json.loads(json.dumps(target))
        if family == 'literature_screening':
            bad_target['decisions'][0]['decision'] = 'exclude'
        else:
            bad_target['total_net_expense_cents'] += 1
        with pytest.raises(Exception) as caught:
            app.template_create_workflow({
                'family': family, 'name': name + '-bad', 'params': p1,
                'example': {'files': ex, 'target': bad_target},
                'verification': {'files': ver, 'target': ver_target},
            })
        message = str(caught.value)
        assert '校验未通过' in message or 'target_mismatch' in message or 'total_net' in message
        # rerun version 1 on new data (a fresh batch directory) with the same template contract
        new_dir = tmp_path / ('new_' + family)
        new_dir.mkdir()
        new_files = dict(ex)
        if family == 'literature_screening':
            papers = json.loads(new_files['papers.json'])
            papers['papers'] = [papers['papers'][0], papers['papers'][3]]
            new_files['papers.json'] = json.dumps(papers, ensure_ascii=False)
            new_files['params.json'] = json.dumps(p1, ensure_ascii=False)
        else:
            txns = json.loads(new_files['txns.json'])
            txns['transactions'] = txns['transactions'][:2]
            new_files['txns.json'] = json.dumps(txns, ensure_ascii=False)
            new_files['params.json'] = json.dumps(p1, ensure_ascii=False)
        for file_name, text in new_files.items():
            (new_dir / file_name).write_text(text, encoding='utf-8')
        st = _submit(app, results[0], 'new_' + family)
        assert st['status'] == 'completed'
        out = json.loads((tmp_path / st['workflow_summary']['output_path']).read_text(encoding='utf-8'))
        if family == 'literature_screening':
            assert all(row['decision'] == 'include' for row in out['decisions'])
        else:
            assert out['total_net_expense_cents'] == sum(e['net_expense_cents'] for e in out['entries'])
    # retail creation entry routes to teaching instead of pretending generic learning
    with pytest.raises(Exception) as retail_exc:
        app.template_create_workflow({'family': 'retail_after_sales', 'name': 'r'})
    assert '教学' in str(retail_exc.value)


def test_template_task_reject_resume_restart_and_approval_input_change(tmp_path):
    app = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    wf = _workflow(app, 'personal_ledger')
    loaded = _load(app, 'personal_ledger', 'ledger_month_2026_11')
    view = app.submit({'prompt': 'reject then resume', 'policy': 'ask', 'workflow': {
        'name': wf['name'], 'version': wf['version'], 'sha256': wf['sha256'],
        'input_dir': loaded['input_dir'], 'auto_delivery': True, 'output_parent': 'deliveries',
        'request_id': 'ledger-resume-0001'}})
    st = _wait(app, view['id'], approve=False)
    assert st['status'] == 'failed'
    plan = st['workflow_plan']
    plan_doc = json.loads((tmp_path / plan['path']).read_text(encoding='utf-8'))
    assert plan_doc['kind'] == 'personal_ledger' and plan_doc['logical_path'] == 'ledger.json'
    target_rel = plan_doc['target_path']
    assert not (tmp_path / target_rel).exists()
    resumed = app.resume(view['id'])
    st2 = _wait(app, resumed['id'], approve=True)
    assert st2['status'] == 'completed'
    assert st2['workflow_summary']['plan_id'] == plan_doc['plan_id']
    assert st2['workflow_summary']['output_path'] == target_rel
    assert (tmp_path / target_rel).is_file()
    # restart on same workspace: history and output stay readable and identical-run is detected
    app2 = Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    cfg2 = app2.config()
    rows = [r for r in cfg2['repeatable'] if r.get('output_path') == target_rel]
    assert rows and rows[0]['status'] == 'completed'
    assert any(w['family'] == 'personal_ledger' for w in cfg2['workflows'])
    # approval-time input change blocks the planned write and leaves disk unchanged
    loaded2 = _load(app, 'literature_screening', 'literature_batch1')
    wf2 = _workflow(app, 'literature_screening')
    before = len(app2.config()['repeatable'])

    def mutate(_approval):
        path = tmp_path / loaded2['input_dir'] / 'params.json'
        path.write_text(json.dumps({'min_year': 2018, 'max_year': 2024}), encoding='utf-8')

    st3 = _submit(app2, wf2, loaded2['input_dir'], on_approval=mutate)
    assert st3['status'] == 'failed'
    assert not (tmp_path / st3['workflow_summary']['output_path']).exists()
    assert '输入已变化' in (st3['workflow_summary'].get('reason') or '')
    assert len(app2.config()['repeatable']) >= before + 1


def test_template_http_routes_and_expected_answer_not_mixed_into_inputs(tmp_path):
    ws = tmp_path / 'ws'
    ws.mkdir()
    app = Workbench(ws, harness_profile='workbench', shell_backend='host', workflow_offline=False)
    server = make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    import http.cookiejar
    import urllib.request
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), urllib.request.ProxyHandler({}))
    try:
        with opener.open(base + '/api/config', timeout=20) as resp:
            cfg = json.loads(resp.read().decode('utf-8'))
        csrf = cfg['csrf']
        assert cfg['task_templates']

        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode('utf-8'),
                                         headers={'Content-Type': 'application/json', 'X-Kernel-Token': csrf},
                                         method='POST')
            with opener.open(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))

        with opener.open(base + '/api/templates', timeout=20) as resp:
            templates = json.loads(resp.read().decode('utf-8'))['templates']
        assert {t['family'] for t in templates} == {'retail_after_sales', 'literature_screening', 'personal_ledger'}
        # load sample + preview via HTTP
        code, loaded = post('/api/templates/load-sample', {'family': 'literature_screening', 'sample_id': 'literature_batch1'})
        assert code == 200 and loaded['input_dir'] == 'templates/literature_screening/literature_batch1'
        code, preview = post('/api/templates/preview', {'family': 'literature_screening',
                                                        'sample_id': 'literature_batch1'})
        assert code == 200 and preview['status'] == 'completed'
        assert preview['output']['decisions'][0]['paper_id'] == 'P1'
        # expected answer file in workspace root must not be collected as batch input
        (ws / 'expected_screening.json').write_text(json.dumps(preview['output']), encoding='utf-8')
        code, config2 = None, None
        with opener.open(base + '/api/config', timeout=20) as resp:
            config2 = json.loads(resp.read().decode('utf-8'))
        wf = next(w for w in config2['workflows'] if w['family'] == 'literature_screening')
        req = urllib.request.Request(base + '/api/workflows/runs', method='POST')
        # submit via /api/tasks
        body = {'prompt': 'http template', 'policy': 'ask', 'workflow': {
            'name': wf['name'], 'version': wf['version'], 'sha256': wf['sha256'],
            'input_dir': loaded['input_dir'], 'auto_delivery': True, 'output_parent': 'deliveries'}}
        code, job = post('/api/tasks', body)
        assert code == 202
        for _ in range(400):
            with opener.open(base + f"/api/tasks/{job['id']}", timeout=20) as resp:
                st = json.loads(resp.read().decode('utf-8'))
            if st.get('approval'):
                post(f"/api/tasks/{job['id']}/approvals/{st['approval']['id']}", {'allowed': True})
            if st.get('status') in {'completed', 'failed', 'stopped'}:
                break
            time.sleep(0.03)
        assert st['status'] == 'completed', st
        run_id = st['workflow_summary']['run_id']
        run_doc = json.loads((ws / '.kernel/repeat' / run_id / 'run.json').read_text(encoding='utf-8'))
        assert sorted(run_doc['inputs']) == ['papers.json', 'params.json', 'protocol.json']
        assert 'expected_screening.json' not in run_doc['inputs']
        out = json.loads((ws / st['workflow_summary']['output_path']).read_text(encoding='utf-8'))
        assert out == preview['output']
    finally:
        server.shutdown()
        server.server_close()
