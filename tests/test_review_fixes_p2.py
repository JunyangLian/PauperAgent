"""Review fixes: independent verification samples and literature evidence boundaries."""
import copy
import json
from pathlib import Path

import pytest

from kernel.web import RequestError, Workbench


def _app(tmp_path):
    return Workbench(tmp_path, harness_profile='workbench', shell_backend='host', workflow_offline=False)


def _target(app, family, files, params=None):
    res = app.template_preview({'family': family, 'files': files, 'params': params or {}})
    assert res['status'] == 'completed', res
    return res['output']


def _create(app, family, name, files, target, verification_files, verification_target, params=None):
    return app.template_create_workflow({
        'family': family, 'name': name, 'params': params or {},
        'example': {'files': files, 'target': target},
        'verification': {'files': verification_files, 'target': verification_target},
    })


def _lit_files(app):
    return app.template_sample({'family': 'literature_screening',
                                'sample_id': 'literature_batch1'})['files']


def _ledger_files(app):
    return app.template_sample({'family': 'personal_ledger',
                                'sample_id': 'ledger_month_2026_11'})['files']


def test_independence_rejects_identical_and_equivalent_samples(tmp_path):
    app = _app(tmp_path)
    for family, getter in (('literature_screening', _lit_files), ('personal_ledger', _ledger_files)):
        files = getter(app)
        target = _target(app, family, files)
        # completely identical sample
        with pytest.raises(RequestError) as same:
            _create(app, family, family + '-same', files, target, files, target)
        assert '独立验证' in str(same.value)
        assert '相同' in str(same.value)
        assert not [w for w in app.config()['workflows'] if w['name'] == family + '-same']
        # equivalent JSON: whitespace, key order, file name/all files formatted differently
        if family == 'literature_screening':
            papers = json.loads(files['papers.json'])
            equivalent = {
                'protocol.json': json.dumps(json.loads(files['protocol.json']), sort_keys=True, indent=4) + '\n\n',
                'params.json': '  ' + json.dumps(json.loads(files['params.json']), sort_keys=False) + '  ',
                'papers_part1.json': json.dumps(papers, ensure_ascii=False, indent=4),
            }
        else:
            accounts = json.loads(files['accounts.json'])
            txns = json.loads(files['txns.json'])
            bank, wallet = [], []
            for item in txns['transactions']:
                rec = dict(item)
                rec['record_id'] = rec.pop('tx_id')
                if 'memo' in rec:
                    rec['note'] = rec.pop('memo')
                if rec['account_id'] == 'bank-1':
                    bank.append(rec)
                else:
                    wallet.append(rec)
            equivalent = {
                'accounts.json': json.dumps(accounts, sort_keys=True, indent=4),
                'policy.json': json.dumps(json.loads(files['policy.json']), indent=4),
                'params.json': json.dumps(json.loads(files['params.json']), indent=4) + '\n\n',
                'bank_txns.json': json.dumps({'transactions': list(reversed(bank))}, ensure_ascii=False, indent=4),
                'wallet_txns.json': json.dumps({'transactions': list(reversed(wallet))}, ensure_ascii=False, indent=4),
            }
        eq_target = _target(app, family, equivalent)
        with pytest.raises(RequestError) as eq:
            _create(app, family, family + '-eq', equivalent, eq_target, equivalent, eq_target)
        assert '独立验证' in str(eq.value) or '相同' in str(eq.value)


def test_independence_allows_different_input_with_same_output_and_records_receipt(tmp_path):
    app = _app(tmp_path)
    # literature: two different inputs (different unused titles) yield the same output
    lit = _lit_files(app)
    changed = dict(lit)
    papers = json.loads(changed['papers.json'])
    papers['papers'][0]['title'] = 'Neural ticket triage on support queues (renamed title)'
    changed['papers.json'] = json.dumps(papers, ensure_ascii=False)
    changed2 = dict(lit)
    papers2 = json.loads(changed2['papers.json'])
    papers2['papers'][1]['title'] = 'Warehouse robots queueing (renamed title)'
    changed2['papers.json'] = json.dumps(papers2, ensure_ascii=False)
    target = _target(app, 'literature_screening', changed)
    ver_target = _target(app, 'literature_screening', changed2)
    assert target == ver_target  # same output is not a rejection criterion
    res = _create(app, 'literature_screening', 'lit-different-same-output', changed, target, changed2, ver_target)
    assert res['status'] == 'frozen'
    assert res['checks'] and res['checks'][0]['status'] == 'passed'
    config = app.config()
    wf = next(w for w in config['workflows'] if w['name'] == 'lit-different-same-output')
    from kernel.repeatable import WorkflowStore
    stored = WorkflowStore(tmp_path).load(wf['name'], wf['version'])['workflow']['executable']['config']
    samples = stored['samples']
    assert samples['independent'] is True
    assert samples['verification_status'] == 'independent_verification_passed'
    assert samples['example_sha256'] != samples['verification_sha256']
    # ledger: two different out-of-period edits do not change output, but inputs differ
    ledger = _ledger_files(app)
    changed_l = dict(ledger)
    txns = json.loads(changed_l['txns.json'])
    for item in txns['transactions']:
        if item['tx_id'] == 'T5':
            item['counterparty'] = 'Other Unused Merchant'
    changed_l['txns.json'] = json.dumps(txns, ensure_ascii=False)
    changed_l2 = dict(ledger)
    txns2 = json.loads(changed_l2['txns.json'])
    for item in txns2['transactions']:
        if item['tx_id'] == 'T5':
            item['memo'] = 'unused out of period memo'
    changed_l2['txns.json'] = json.dumps(txns2, ensure_ascii=False)
    ltarget = _target(app, 'personal_ledger', changed_l)
    lver_target = _target(app, 'personal_ledger', changed_l2)
    assert ltarget == lver_target
    res_l = _create(app, 'personal_ledger', 'ledger-different-same-output',
                    changed_l, ltarget, changed_l2, lver_target)
    assert res_l['status'] == 'frozen'
    # old baseline workflow has no forged independence claim
    baseline = next(w for w in config['workflows']
                    if w['family'] == 'literature_screening' and w['name'] == 'literature-screening-template')
    baseline_cfg = baseline.get('template_config') or {}
    assert (baseline_cfg.get('samples') or {}).get('independent') is not True
    # genuinely different verification sample still passes
    existing = _target(app, 'literature_screening', lit)
    ver = app.template_sample({'family': 'literature_screening', 'sample_id': 'literature_batch2'})['files']
    ver_target = _target(app, 'literature_screening', ver)
    assert _create(app, 'literature_screening', 'lit-real-independent', lit, existing, ver, ver_target)['status'] == 'frozen'
    # target mismatch still rejected by path
    bad = copy.deepcopy(existing)
    bad['decisions'][0]['decision'] = 'exclude'
    with pytest.raises(RequestError) as mismatch:
        _create(app, 'literature_screening', 'lit-bad-target', lit, bad, ver, ver_target)
    assert '校验未通过' in str(mismatch.value) or 'target_mismatch' in str(mismatch.value)


def _single_lit_inputs(sentences):
    return {
        'protocol.json': json.dumps({'protocol_version': 1}),
        'params.json': json.dumps({'min_year': 2020, 'max_year': 2023}),
        'papers.json': json.dumps({'papers': [{
            'paper_id': 'X1', 'title': 'Synthetic evidence test', 'year': 2022,
            'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
            'dataset_type': 'real_tickets', 'metrics': ['macro_f1'], 'sentences': sentences,
        }]}, ensure_ascii=False),
    }


def _preview_decision(app, files):
    res = app.template_preview({'family': 'literature_screening', 'files': files})
    assert res['status'] == 'completed'
    return res['output']['decisions'][0], res['summary']


def test_literature_evidence_support_contradiction_weak_and_missing(tmp_path):
    app = _app(tmp_path)
    # normal support: unrelated first sentence is not cited; supporting S2 is cited
    decision, summary = _preview_decision(app, _single_lit_inputs([
        {'sid': 'S1', 'text': 'This preface contains no study detail.'},
        {'sid': 'S2', 'text': 'We evaluate automated ticket triage on real support tickets and report macro F1.'},
    ]))
    assert decision['decision'] == 'include' and decision['reason_code'] == 'meets_criteria'
    assert decision['evidence_sids'] == ['S2']
    assert summary.get('review_flags') == []
    # negation contradiction variants -> uncertain / insufficient_evidence with flag
    for contradiction_sentence in (
        'This is a survey only. No experiments were conducted.',
        'This paper is purely conceptual and the authors do not conduct experiments.',
        'The work is a review without empirical evaluation.',
    ):
        decision, summary = _preview_decision(app, _single_lit_inputs([
            {'sid': 'S1', 'text': contradiction_sentence},
        ]))
        assert decision['decision'] == 'uncertain', contradiction_sentence
        assert decision['reason_code'] == 'insufficient_evidence'
        assert any(flag['paper_id'] == 'X1' and 'text_field_contradiction' in flag['flags']
                   for flag in summary.get('review_flags', [])), contradiction_sentence
    # weak relevance: no empirical/metric support; cites the weak related sentence, not first fallback
    decision, summary = _preview_decision(app, _single_lit_inputs([
        {'sid': 'S1', 'text': 'Triage is an interesting topic.'},
        {'sid': 'S2', 'text': 'We mention ticket triage in related work.'},
    ]))
    assert decision['decision'] == 'uncertain' and decision['reason_code'] == 'insufficient_evidence'
    assert decision['evidence_sids'] == ['S2']
    assert any('missing_text_support' in flag['flags'] for flag in summary.get('review_flags', []))
    # no evidence at all -> uncertain with explicit flag, never include
    decision, summary = _preview_decision(app, _single_lit_inputs([
        {'sid': 'S1', 'text': 'Hello world.'},
    ]))
    assert decision['decision'] == 'uncertain' and decision['reason_code'] == 'insufficient_evidence'
    assert decision['evidence_sids'] == ['S1']
    assert any('missing_text_support' in flag['flags'] for flag in summary.get('review_flags', []))
    # host validator rejects an include claim that contradicts host classification
    from kernel import literature_flow
    papers = json.loads(_single_lit_inputs([
        {'sid': 'S1', 'text': 'This is a survey only. No experiments were conducted.'},
    ])['papers.json'])['papers']
    normalized = literature_flow._validate_paper(papers[0], 'papers.json', 0, [])
    with pytest.raises(literature_flow.LiteratureFlowError):
        literature_flow.validate_literature_output({
            'decisions': [{'paper_id': 'X1', 'decision': 'include', 'reason_code': 'meets_criteria',
                           'evidence_sids': ['S1']}]}, [normalized], 2020, 2023)


def test_template_metadata_and_readme_list_executor_and_required_fields(tmp_path):
    app = _app(tmp_path)
    templates = {t['family']: t for t in app.config()['task_templates']}
    for family, template in templates.items():
        assert template.get('executor') and template.get('required_fields')
    assert '宿主确定性规则' in templates['literature_screening']['executor']
    assert '按结构化字段筛选' in templates['literature_screening']['executor']
    assert '宿主确定性规则' in templates['personal_ledger']['executor']
    assert 'Teacher/Student' in templates['retail_after_sales']['executor']
    repo = Path(__file__).resolve().parent.parent
    readme = (repo / 'README.md').read_text(encoding='utf-8')
    assert '由谁执行' in readme and '需预填字段' in readme
    assert '按结构化字段筛选' in readme and '从样例创建' in readme
    assert '不训练新模型' in readme
    appjs = (repo / 'kernel' / 'web_assets' / 'app.js').read_text(encoding='utf-8')
    assert '执行者：' in appjs and '需预填字段：' in appjs
