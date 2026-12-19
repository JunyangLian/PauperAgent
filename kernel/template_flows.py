"""Shared template registry, synthetic samples, preview and creation validation.

Three product families share versioning, delivery planning, approval and
history in `kernel/web.py`. This module keeps template metadata, sample data,
host validators and sample-based workflow creation out of the HTTP layer.
"""
from __future__ import annotations

import hashlib
import json

from . import literature_flow, personal_ledger_flow
from .retail_flow import (DEFAULT_RULES as RETAIL_RULES, OUTPUT as RETAIL_OUTPUT,
                          compile_retail_flow, execute_retail_flow, policy_digest)
from .retail_samples import (DEMO_INPUTS, DEMO_ITEMS, NEW_INPUTS, NEW_ITEMS, POLICY_JSON)

HOST_FAMILIES = ('literature_screening', 'personal_ledger')
SUPPORTED_TEMPLATES = ('retail_after_sales', 'literature_screening', 'personal_ledger')
OUTPUT_BY_FAMILY = {
    'retail_after_sales': RETAIL_OUTPUT,
    'literature_screening': literature_flow.OUTPUT,
    'personal_ledger': personal_ledger_flow.OUTPUT,
}
DEFAULT_WORKFLOW_NAMES = {
    'retail_after_sales': 'retail-after-sales-baseline',
    'literature_screening': 'literature-screening-template',
    'personal_ledger': 'personal-ledger-template',
}
RETAIL_KNOWN_ITEMS = {'demo': DEMO_ITEMS, 'cups': NEW_ITEMS, 'explicit': NEW_ITEMS}


class TemplateError(ValueError):
    pass


def canonical_files_sha256(files):
    body = [[name, hashlib.sha256(str(files[name]).encode('utf-8')).hexdigest()]
            for name in sorted(files)]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def _explicit_inputs():
    messages = json.loads(NEW_INPUTS['messages.json'])
    messages['messages'][1]['order_line_no'] = 2
    return {**NEW_INPUTS, 'messages.json': json.dumps(messages, ensure_ascii=False)}


def _sentence(sid, text):
    return {'sid': sid, 'text': text}


def _lit_samples():
    batch1 = {
        'protocol.json': json.dumps({'protocol_version': 1, 'title': 'Synthetic literature screening protocol'},
                                    ensure_ascii=False, indent=2) + '\n',
        'params.json': json.dumps({'min_year': 2020, 'max_year': 2023}, ensure_ascii=False, indent=2) + '\n',
        'papers.json': json.dumps({'papers': [
            {'paper_id': 'P1', 'title': 'Neural ticket triage on support queues', 'year': 2022,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['macro_f1', 'accuracy'],
             'sentences': [
                 _sentence('S1', 'Published in 2022, this empirical study evaluates automated ticket triage on real-world support tickets.'),
                 _sentence('S2', 'The evaluation reports macro F1 and accuracy on a real ticket dataset.'),
                 _sentence('S3', 'Background related work mentions issue routing but the study focuses on ticket triage.')]},
            {'paper_id': 'P2', 'title': 'Queueing theory for warehouse robots', 'year': 2021,
             'study_type': 'empirical', 'focus': 'other', 'triage_scope': 'background',
             'dataset_type': 'other_domain', 'metrics': ['throughput'],
             'sentences': [
                 _sentence('S1', 'This study investigates warehouse robot scheduling.'),
                 _sentence('S2', 'Related work mentions automated ticket triage only as background.')]},
            {'paper_id': 'P3', 'title': 'Early triage baseline', 'year': 2019,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['accuracy'],
             'sentences': [
                 _sentence('S1', 'The paper was published in 2019 and evaluates automated ticket triage.'),
                 _sentence('S2', 'Accuracy is reported on real-world ticket data.')]},
            {'paper_id': 'P4', 'title': 'Boundary year triage study', 'year': 2020,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['precision', 'recall'],
             'sentences': [
                 _sentence('S1', 'Published in 2020, this empirical evaluation reports precision and recall on real ticket data.'),
                 _sentence('S2', 'The model performs automated ticket triage for a real support desk.')]},
            {'paper_id': 'P5', 'title': 'Neural ticket triage (preprint)', 'year': 2024,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['macro_f1'], 'duplicate_of': 'P1',
             'publication_type': 'preprint',
             'sentences': [
                 _sentence('S1', 'This preprint is a duplicate earlier version of the P1 ticket triage study.'),
                 _sentence('S2', 'It reports macro F1 on real ticket data.')]},
            {'paper_id': 'P6', 'title': 'Toy simulator for ticket routing', 'year': 2021,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'synthetic_toy', 'metrics': ['accuracy'],
             'sentences': [
                 _sentence('S1', 'This empirical study uses a synthetic toy simulator for ticket routing.'),
                 _sentence('S2', 'Accuracy is reported on simulated toy data.')]},
            {'paper_id': 'P7', 'title': 'A survey of issue management', 'year': 2021,
             'study_type': 'non_empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'undisclosed', 'metrics': [],
             'sentences': [
                 _sentence('S1', 'This survey and position paper discusses issue management without empirical evaluation.'),
                 _sentence('S2', 'It summarizes conceptual taxonomies and future discussion.')]},
            {'paper_id': 'P8', 'title': 'Triage with an undisclosed dataset', 'year': 2022,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'undisclosed', 'metrics': ['accuracy'],
             'sentences': [
                 _sentence('S1', 'The abstract claims a triage method with accuracy on an undisclosed dataset.'),
                 _sentence('S2', 'The data source is not reported.')]},
            {'paper_id': 'P9', 'title': 'Triage without metrics', 'year': 2022,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': [],
             'sentences': [
                 _sentence('S1', 'This empirical study applies a model to a real ticket dataset.'),
                 _sentence('S2', 'The abstract omits metric details and reports no quantitative evaluation.')]},
        ]}, ensure_ascii=False, indent=2) + '\n',
    }
    batch2 = {
        'protocol.json': batch1['protocol.json'],
        'params.json': json.dumps({'min_year': 2021, 'max_year': 2022}, ensure_ascii=False, indent=2) + '\n',
        'papers_part1.json': json.dumps({'papers': [
            {'paper_id': 'Q1', 'title': 'Boundary year 2021 triage', 'year': 2021,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['macro_f1'],
             'abstract_sentences': [
                 _sentence('S1', 'Published in 2021, this empirical study reports macro F1 on real ticket data.'),
                 _sentence('S2', 'It evaluates automated ticket triage for a real support queue.')]},
            {'paper_id': 'Q2', 'title': 'Late year triage study', 'year': 2023,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['accuracy'],
             'abstract_sentences': [
                 _sentence('S1', 'The year 2023 study reports accuracy on real ticket data.'),
                 _sentence('S2', 'It evaluates ticket triage.')]},
        ]}, ensure_ascii=False, indent=2) + '\n',
        'papers_part2.json': json.dumps({'papers': [
            {'paper_id': 'Q3', 'title': 'Duplicate of Q1', 'year': 2022,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'real_tickets', 'metrics': ['macro_f1'], 'duplicate_of': 'Q1',
             'publication_type': 'preprint',
             'abstract_sentences': [
                 _sentence('S1', 'This preprint is a duplicate version of the earlier primary record.'),
                 _sentence('S2', 'It reports macro F1.')]},
            {'paper_id': 'Q4', 'title': 'Triage provenance unclear', 'year': 2022,
             'study_type': 'empirical', 'focus': 'triage', 'triage_scope': 'primary',
             'dataset_type': 'undisclosed', 'metrics': ['precision'],
             'abstract_sentences': [
                 _sentence('S1', 'The abstract claims precision for triage on an undisclosed dataset.'),
                 _sentence('S2', 'Data source details remain unclear.')]},
        ]}, ensure_ascii=False, indent=2) + '\n',
    }
    drift = {
        'protocol.json': json.dumps({'protocol_version': 2, 'title': 'Changed synthetic protocol'},
                                    ensure_ascii=False, indent=2) + '\n',
        'params.json': batch1['params.json'],
        'papers.json': batch2['papers_part1.json'].replace('papers', 'papers'),
    }
    return {
        'literature_batch1': {'label': '文献批次 1：三态/边界/重复/年份', 'kind': 'success', 'files': batch1},
        'literature_batch2': {'label': '文献批次 2：拆分文件+别名+参数变化', 'kind': 'success', 'files': batch2},
        'literature_protocol_drift': {'label': '受控异常：协议版本漂移（零写入）', 'kind': 'exception', 'files': drift},
    }


def _ledger_samples():
    params1 = {'reporting_month': '2026-11',
               'category_keywords': {'dining': ['coffee', 'lunch', 'restaurant'],
                                     'transport': ['metro', 'taxi', 'train'],
                                     'shopping': ['book', 'store', 'market']}}
    policy = {'policy_version': 1, 'base_currency': 'CNY', 'requires_fx_rate_lookup': False}
    accounts = {'accounts': [
        {'account_id': 'bank-1', 'channel': 'bank', 'owner': 'self', 'name': 'Main Bank'},
        {'account_id': 'wallet-1', 'channel': 'wallet', 'owner': 'self', 'name': 'Wallet A'},
    ]}
    txns = {'transactions': [
        {'tx_id': 'T1', 'account_id': 'bank-1', 'timestamp': '2026-11-03T09:00:00',
         'posted_date': '2026-11-03', 'amount_cents': 3500, 'type': 'purchase',
         'counterparty': 'Cafe Blue', 'memo': 'coffee lunch', 'order_ref': 'ORD-100'},
        {'tx_id': 'T2', 'account_id': 'wallet-1', 'timestamp': '2026-11-04T08:10:00',
         'posted_date': '2026-11-04', 'amount_cents': 1200, 'type': 'purchase',
         'counterparty': 'City Metro', 'memo': 'metro card top up'},
        {'tx_id': 'T3', 'account_id': 'bank-1', 'timestamp': '2026-11-05T12:00:00',
         'posted_date': '2026-11-05', 'amount_cents': 10000, 'type': 'transfer',
         'counterparty': 'Wallet A', 'memo': 'wallet top up', 'related_account_id': 'wallet-1'},
        {'tx_id': 'T4', 'account_id': 'bank-1', 'timestamp': '2026-11-06T10:00:00',
         'posted_date': '2026-11-06', 'amount_cents': 500, 'type': 'refund',
         'counterparty': 'Cafe Blue', 'memo': 'refund coffee', 'order_ref': 'ORD-100'},
        {'tx_id': 'T5', 'account_id': 'bank-1', 'timestamp': '2026-12-01T10:00:00',
         'posted_date': '2026-12-01', 'amount_cents': 800, 'type': 'purchase',
         'counterparty': 'Page Store', 'memo': 'book store'},
        {'tx_id': 'T6', 'account_id': 'bank-1', 'timestamp': '2026-11-10T10:00:00',
         'posted_date': '2026-11-10', 'amount_cents': 20000, 'type': 'advance',
         'counterparty': 'Acme Corp', 'memo': 'client visit advance', 'order_ref': 'ADV-1'},
        {'tx_id': 'T7', 'account_id': 'bank-1', 'timestamp': '2026-11-20T10:00:00',
         'posted_date': '2026-11-20', 'amount_cents': 20000, 'type': 'reimbursement',
         'counterparty': 'Acme Corp', 'memo': 'reimbursement ADV-1', 'order_ref': 'ADV-1'},
        {'tx_id': 'T8', 'account_id': 'wallet-1', 'timestamp': '2026-11-05T11:00:00',
         'posted_date': '2026-11-05', 'amount_cents': 700, 'type': 'purchase',
         'counterparty': 'Corner Store', 'memo': 'book store'},
        {'tx_id': 'T9', 'account_id': 'wallet-1', 'timestamp': '2026-11-05T18:00:00',
         'posted_date': '2026-11-05', 'amount_cents': 700, 'type': 'purchase',
         'counterparty': 'Corner Store', 'memo': 'book store'},
        {'tx_id': 'T10', 'account_id': 'wallet-1', 'timestamp': '2026-11-06T19:00:00',
         'posted_date': '2026-11-06', 'amount_cents': 700, 'type': 'refund',
         'counterparty': 'Corner Store', 'memo': 'refund'},
        {'tx_id': 'T11', 'account_id': 'wallet-1', 'timestamp': '2026-11-07T09:00:00',
         'posted_date': '2026-11-07', 'amount_cents': 400, 'type': 'purchase',
         'counterparty': 'Mystery Shop', 'memo': ''},
        {'tx_id': 'T12', 'account_id': 'bank-1', 'timestamp': '2026-11-08T10:00:00',
         'posted_date': '2026-11-08', 'amount_cents': 1500, 'type': 'purchase',
         'counterparty': 'Rail Co', 'memo': 'train ticket'},
        {'tx_id': 'T13', 'account_id': 'wallet-1', 'timestamp': '2026-11-08T10:00:00',
         'posted_date': '2026-11-08', 'amount_cents': 1500, 'type': 'purchase',
         'counterparty': 'Rail Co', 'memo': 'train ticket'},
        {'tx_id': 'T14', 'account_id': 'bank-1', 'timestamp': '2026-11-09T10:00:00',
         'posted_date': '2026-11-09', 'amount_cents': 900, 'type': 'purchase',
         'counterparty': 'Bookish', 'memo': 'book store', 'external_ref': 'EXT-9'},
        {'tx_id': 'T15', 'account_id': 'wallet-1', 'timestamp': '2026-11-09T10:00:05',
         'posted_date': '2026-11-09', 'amount_cents': 900, 'type': 'purchase',
         'counterparty': 'Bookish', 'memo': 'book store', 'external_ref': 'EXT-9'},
    ]}
    batch1 = {
        'policy.json': json.dumps(policy, ensure_ascii=False, indent=2) + '\n',
        'params.json': json.dumps(params1, ensure_ascii=False, indent=2) + '\n',
        'accounts.json': json.dumps(accounts, ensure_ascii=False, indent=2) + '\n',
        'txns.json': json.dumps(txns, ensure_ascii=False, indent=2) + '\n',
    }
    params2 = {'reporting_month': '2026-12', 'category_keywords': params1['category_keywords']}
    bank2 = {'transactions': [
        {'record_id': 'B1', 'account_id': 'bank-1', 'timestamp': '2026-12-02T09:00:00',
         'posted_date': '2026-12-02', 'amount_cents': 2000, 'type': 'purchase',
         'counterparty': 'Cafe Blue', 'note': 'coffee lunch', 'order_ref': 'ORD-200'},
        {'record_id': 'B2', 'account_id': 'bank-1', 'timestamp': '2026-12-03T09:00:00',
         'posted_date': '2026-12-03', 'amount_cents': 300, 'type': 'refund',
         'counterparty': 'Cafe Blue', 'note': 'refund ORD-200', 'order_ref': 'ORD-200'},
        {'record_id': 'B3', 'account_id': 'bank-1', 'timestamp': '2026-11-28T09:00:00',
         'posted_date': '2026-11-28', 'amount_cents': 500, 'type': 'purchase',
         'counterparty': 'Page Store', 'note': 'book store'},
    ]}
    wallet2 = {'transactions': [
        {'record_id': 'W1', 'account_id': 'wallet-1', 'timestamp': '2026-12-04T09:00:00',
         'posted_date': '2026-12-04', 'amount_cents': 900, 'type': 'purchase',
         'counterparty': 'City Metro', 'note': 'taxi train metro'},
        {'record_id': 'W2', 'account_id': 'wallet-1', 'timestamp': '2026-12-05T09:00:00',
         'posted_date': '2026-12-05', 'amount_cents': 1000, 'type': 'transfer',
         'counterparty': 'Main Bank', 'note': 'withdraw', 'related_account_id': 'bank-1'},
    ]}
    batch2 = {
        'policy.json': batch1['policy.json'],
        'params.json': json.dumps(params2, ensure_ascii=False, indent=2) + '\n',
        'accounts.json': batch1['accounts.json'],
        'bank_txns.json': json.dumps(bank2, ensure_ascii=False, indent=2) + '\n',
        'wallet_txns.json': json.dumps(wallet2, ensure_ascii=False, indent=2) + '\n',
    }
    drift = {
        'policy.json': json.dumps({'policy_version': 2, 'base_currency': 'CNY'},
                                  ensure_ascii=False, indent=2) + '\n',
        'params.json': batch1['params.json'],
        'accounts.json': batch1['accounts.json'],
        'txns.json': batch1['txns.json'],
    }
    return {
        'ledger_month_2026_11': {'label': '账本批次 1：2026-11（配对/歧义/镜像去重）', 'kind': 'success', 'files': batch1},
        'ledger_month_2026_12': {'label': '账本批次 2：2026-12（月份切换+分文件+别名）', 'kind': 'success', 'files': batch2},
        'ledger_policy_drift': {'label': '受控异常：策略版本漂移（零写入）', 'kind': 'exception', 'files': drift},
    }


def _retail_samples():
    missing = {name: text for name, text in NEW_INPUTS.items() if name != 'messages.json'}
    return {
        'retail_demo_order': {'label': '售后样例：示范订单 554495', 'kind': 'success', 'files': dict(DEMO_INPUTS)},
        'retail_cups_hold': {'label': '售后样例：订单 700001 缺行号暂缓', 'kind': 'success', 'files': dict(NEW_INPUTS)},
        'retail_explicit_refund': {'label': '售后样例：订单 700001 补行号退款', 'kind': 'success', 'files': _explicit_inputs()},
        'retail_missing_input': {'label': '受控异常：缺少 messages.json（零写入）', 'kind': 'exception',
                                 'files': missing},
    }


def sample_sets(family):
    if family == 'literature_screening':
        return _lit_samples()
    if family == 'personal_ledger':
        return _ledger_samples()
    if family == 'retail_after_sales':
        return _retail_samples()
    raise TemplateError('unsupported template family: %s' % family)


def template_catalog():
    return [
        {
            'family': 'retail_after_sales',
            'title': '企业售后审核',
            'output': 'after_sales_review.json',
            'inputs': ['orders.json', 'cancellations.json', 'messages.json', 'policy.json', 'policy.txt'],
            'executor': 'Teacher/Student 模型（模拟服务或真实模型池）+ 宿主规则与人工审批；可由教学与验收生成规则并独立复验。',
            'required_fields': 'orders: order_id/order_time/customer/lines(line_no,sku,description,quantity,unit_price_pence)；messages: message_id/order_id/customer/received_time/text（同 SKU 可带 order_line_no）；cancellations/policy 按售后契约；policy.txt 文本。',
            'description': '按批次输出 after_sales_review.json；同 SKU 缺行号暂缓，补足行号后正确退款；支持从教学与验收生成候选规则并独立复验。',
            'formats': 'JSON/文本；policy.json 政策不变；仅支持本售后契约，不连接真实退款系统。',
            'editable_params': [
                {'key': 'line_selection', 'label': '同 SKU 行选择', 'type': 'select',
                 'options': ['source_order_line_for_duplicate_sku', 'unique_sku_only'],
                 'note': '规则参数在「教学与验收」中由示范生成；此处仅用于预期预览。'},
            ],
            'sample_ui': 'sample',
            'creation_supported': False,
            'creation_note': '售后模板请使用上方「教学与验收」从示范样例创建并发布（同样复用冻结、校验与审批）。',
            'stop_conditions': ['missing_required_input', 'policy_changed', 'invalid_schema'],
        },
        {
            'family': 'literature_screening',
            'title': '科研文献筛选',
            'output': 'screening.json',
            'inputs': ['protocol.json', 'params.json', 'papers.json 或 papers_partN.json'],
            'executor': '宿主确定性规则（0 模型调用）：按结构化字段筛选；摘要文本与字段矛盾或缺少支持句时降级为 uncertain/insufficient_evidence 待核对，不把首句当成已核验证据。',
            'required_fields': 'protocol.json: protocol_version=1；params.json: min_year/max_year；每篇论文预填 paper_id/title/year/sentences|abstract_sentences[{sid,text}]/study_type(empirical|non_empirical)/focus(triage|other)/triage_scope(primary|background)/dataset_type(real_tickets|synthetic_toy|other_domain|undisclosed)/metrics[]，可选 duplicate_of/publication_type。',
            'description': '按结构化字段与摘要文本支持检查输出 include/exclude/uncertain 三态与原文句 ID 证据；覆盖年份边界、重复预印本、背景提及、否定/弱相关/无支持句降级待核对。',
            'formats': 'JSON；每篇论文需上述预填字段；不支持真实 PDF 解析；不宣称跨领域模型教学收益。',
            'editable_params': [
                {'key': 'min_year', 'label': '最小年份 (min_year)', 'type': 'int', 'default': 2020},
                {'key': 'max_year', 'label': '最大年份 (max_year)', 'type': 'int', 'default': 2023},
            ],
            'sample_ui': 'sample',
            'creation_supported': True,
            'stop_conditions': list(literature_flow.STOP_CONDITIONS),
        },
        {
            'family': 'personal_ledger',
            'title': '个人账本整理',
            'output': 'ledger.json',
            'inputs': ['accounts.json', 'policy.json', 'params.json', 'txns.json 或 bank_txns.json + wallet_txns.json'],
            'executor': '宿主确定性规则（0 模型调用）：整数分守恒、去重与配对；不调用模型，不代表模型教学收益。',
            'required_fields': 'accounts.json: accounts[{account_id,channel(bank|wallet),owner(self|other),name?}]；policy.json: policy_version=1(可选 requires_fx_rate_lookup/base_currency)；params.json: reporting_month(YYYY-MM)/category_keywords；交易预填 tx_id|record_id/account_id/timestamp/posted_date/amount_cents(int)/type(purchase|refund|transfer|advance|reimbursement)/counterparty/memo|note，可选 external_ref/mirror_of/related_account_id/order_ref/currency。',
            'description': '按 integer cents 精确守恒整理交易：自转账不重复计费、退款冲销、同额歧义暂缓、月份切换与策略漂移零写入。',
            'formats': 'JSON；金额必须为整数 cents；不支持外币汇率表或 PDF/CSV 账单解析。',
            'editable_params': [
                {'key': 'reporting_month', 'label': '报告月份 (reporting_month)', 'type': 'month', 'default': '2026-11'},
                {'key': 'category_keywords', 'label': '分类关键词 (JSON)', 'type': 'json',
                 'default': {'dining': ['coffee', 'lunch', 'restaurant'],
                             'transport': ['metro', 'taxi', 'train'],
                             'shopping': ['book', 'store', 'market']}},
            ],
            'sample_ui': 'sample',
            'creation_supported': True,
            'stop_conditions': list(personal_ledger_flow.STOP_CONDITIONS),
        },
    ]


def default_config(family, params=None):
    """Baseline workflow executable config for a template."""
    if family == 'retail_after_sales':
        return {}
    if family == 'literature_screening':
        base = {'min_year': 2020, 'max_year': 2023}
        if isinstance(params, dict):
            base.update({key: value for key, value in params.items() if key in {'min_year', 'max_year'}})
        mutable = list(literature_flow.MUTABLE_FIELDS)
        if isinstance(params, dict):
            mutable = list(params.get('_mutable_fields') or mutable)
        stops = list(literature_flow.STOP_CONDITIONS)
        if isinstance(params, dict) and params.get('_stop_conditions'):
            stops = list(params['_stop_conditions'])
        return {'defaults': {'params': base}, 'mutable_fields': mutable, 'stop_conditions': stops,
                'samples': {}}
    if family == 'personal_ledger':
        base = {'reporting_month': '2026-11',
                'category_keywords': {'dining': ['coffee', 'lunch', 'restaurant'],
                                      'transport': ['metro', 'taxi', 'train'],
                                      'shopping': ['book', 'store', 'market']}}
        if isinstance(params, dict):
            for key in ('reporting_month', 'category_keywords'):
                if key in params:
                    base[key] = params[key]
        mutable = list(personal_ledger_flow.MUTABLE_FIELDS)
        if isinstance(params, dict):
            mutable = list(params.get('_mutable_fields') or mutable)
        stops = list(personal_ledger_flow.STOP_CONDITIONS)
        if isinstance(params, dict) and params.get('_stop_conditions'):
            stops = list(params['_stop_conditions'])
        return {'defaults': {'params': base}, 'mutable_fields': mutable, 'stop_conditions': stops,
                'samples': {}}
    raise TemplateError('unsupported template family: %s' % family)


def compile_host_template(family, config):
    spec = {'kind': family, 'version': 1, 'config': config or {}}
    if family == 'literature_screening':
        return literature_flow.compile_literature_flow(spec)
    if family == 'personal_ledger':
        return personal_ledger_flow.compile_personal_ledger_flow(spec)
    raise TemplateError('unsupported host template: %s' % family)


def execute_host_template(executable, inputs):
    kind = (executable or {}).get('kind')
    if kind == 'literature_screening':
        return literature_flow.execute_literature_flow(executable, inputs)
    if kind == 'personal_ledger':
        return personal_ledger_flow.execute_personal_ledger_flow(executable, inputs)
    raise TemplateError('unsupported host template: %s' % kind)


def _apply_params(family, inputs, params):
    if not isinstance(params, dict):
        return dict(inputs)
    keys = (('min_year', 'max_year') if family == 'literature_screening'
            else ('reporting_month', 'category_keywords') if family == 'personal_ledger'
            else ())
    clean = {key: params[key] for key in keys if key in params}
    if not clean:
        return dict(inputs)
    files = dict(inputs)
    if 'params.json' in files:
        try:
            existing = json.loads(files['params.json'])
            if not isinstance(existing, dict):
                existing = {}
        except ValueError:
            return files
    else:
        existing = {}
    existing.update(clean)
    files['params.json'] = json.dumps(existing, ensure_ascii=False, indent=2) + '\n'
    return files


def preview_template(family, inputs, params=None):
    """Deterministic preview for template cards and import validation."""
    if family == 'retail_after_sales':
        return _preview_retail(inputs, params or {})
    config = default_config(family, params or {})
    # Preview queries apply the params the user edited over the sample params.json.
    mutable = list(config['mutable_fields'])
    if isinstance(params, dict):
        for key in ('min_year', 'max_year', 'reporting_month', 'category_keywords'):
            if key in params and ('params.' + key) not in mutable:
                mutable.append('params.' + key)
        config['mutable_fields'] = mutable
    executable = compile_host_template(family, config)
    result = execute_host_template(executable, _apply_params(family, inputs, params or {}))
    output = None
    if result.get('status') == 'completed':
        raw = (result.get('writes') or {}).get(OUTPUT_BY_FAMILY[family])
        output = json.loads(raw) if raw else None
    return {
        'family': family, 'status': result.get('status'), 'reason': result.get('reason', ''),
        'issues': result.get('issues') or [], 'output': output,
        'preview': (result.get('summary') or {}).get('preview', []),
        'summary': {k: v for k, v in (result.get('summary') or {}).items()
                    if k not in {'preview', 'pending_preview'}},
        'expected_output_file': OUTPUT_BY_FAMILY[family],
    }


def _preview_retail(inputs, params):
    if 'policy.json' not in inputs:
        return {'family': 'retail_after_sales', 'status': 'needs_review', 'reason': 'missing_input',
                'issues': [{'code': 'missing_required_input', 'file': 'policy.json'}],
                'output': None, 'preview': [], 'summary': {}, 'expected_output_file': RETAIL_OUTPUT}
    missing = [name for name in ('cancellations.json', 'messages.json', 'orders.json', 'policy.json')
               if name not in inputs]
    if missing:
        return {'family': 'retail_after_sales', 'status': 'needs_review', 'reason': 'missing_input',
                'issues': [{'code': 'missing_required_input', 'file': name} for name in missing],
                'output': None, 'preview': [], 'summary': {}, 'expected_output_file': RETAIL_OUTPUT}
    rules = json.loads(json.dumps(RETAIL_RULES))
    if params.get('line_selection') in {'source_order_line_for_duplicate_sku', 'unique_sku_only'}:
        rules['line_selection'] = params['line_selection']
    spec = compile_retail_flow({
        'kind': 'retail_after_sales', 'version': 1,
        'policy_sha256': policy_digest(inputs['policy.json']),
        'extraction_version': 'messages-v1', 'steps': ['extract'], 'escalations': ['invalid'],
        'rules': rules,
    })
    if '554495' in inputs.get('messages.json', ''):
        items = DEMO_ITEMS
    else:
        items = NEW_ITEMS
    result, trace = execute_retail_flow(spec, inputs, extractor=lambda _prompt: json.dumps({'items': items}))
    if result.get('status') != 'completed':
        return {'family': 'retail_after_sales', 'status': 'needs_review',
                'reason': result.get('reason') or 'conflicting_required', 'issues': [],
                'output': None, 'preview': [], 'summary': {}, 'expected_output_file': RETAIL_OUTPUT}
    output = json.loads(result['writes'][RETAIL_OUTPUT])
    preview = [{'key': key, **value} for key, value in output['reviews'].items()]
    return {
        'family': 'retail_after_sales', 'status': 'completed', 'reason': '', 'issues': [],
        'output': output, 'preview': preview,
        'summary': {'reviews': len(output['reviews']),
                    'refund': sum(1 for row in preview if row['decision'] == 'refund'),
                    'hold': sum(1 for row in preview if row['decision'] == 'hold')},
        'expected_output_file': RETAIL_OUTPUT,
    }


def _diff(expected, actual, path='$', issues=None, limit=12):
    issues = issues if issues is not None else []
    if len(issues) >= limit:
        return issues
    if type(expected) is not type(actual):
        issues.append({'code': 'target_mismatch', 'path': path,
                       'message': 'expected %r got %r' % (expected, actual)})
        return issues
    if isinstance(expected, dict):
        for key in sorted(set(expected) | set(actual)):
            if key not in expected or key not in actual:
                issues.append({'code': 'target_mismatch', 'path': path + '.' + str(key),
                               'message': 'missing key on one side'})
            else:
                _diff(expected[key], actual[key], path + '.' + str(key), issues, limit)
        return issues
    if isinstance(expected, list):
        if len(expected) != len(actual):
            issues.append({'code': 'target_mismatch', 'path': path + '.length',
                           'message': 'expected %d items got %d' % (len(expected), len(actual))})
        for index in range(min(len(expected), len(actual))):
            _diff(expected[index], actual[index], '%s[%d]' % (path, index), issues, limit)
        return issues
    if expected != actual:
        issues.append({'code': 'target_mismatch', 'path': path,
                       'message': 'expected %r got %r' % (expected, actual)})
    return issues


def _normalize_semantic(value):
    if isinstance(value, str):
        return ' '.join(value.split())
    if isinstance(value, list):
        return [_normalize_semantic(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize_semantic(value[key]) for key in sorted(value)}
    return value


def canonical_business_input(family, files, params=None):
    """Effective business inputs, ignoring whitespace, key order, aliases and file names."""
    parsed = {name: json.loads(text) for name, text in files.items()}
    defaults = default_config(family, params or {})['defaults']['params']
    if family == 'literature_screening':
        raw_papers = []
        if 'papers.json' in parsed:
            raw_papers = parsed['papers.json'].get('papers', [])
        else:
            part_names = sorted((int(name[len('papers_part'):-len('.json')]), name)
                                for name in parsed if name.startswith('papers_part') and name.endswith('.json'))
            for _num, name in part_names:
                raw_papers.extend(parsed[name].get('papers', []))
        papers = []
        for record in raw_papers:
            item = dict(record)
            if 'abstract_sentences' in item and 'sentences' not in item:
                item['sentences'] = item.pop('abstract_sentences')
            item.setdefault('publication_type', 'peer_reviewed')
            item.setdefault('duplicate_of', None)
            item.setdefault('metrics', [])
            papers.append(_normalize_semantic(item))
        papers.sort(key=lambda item: str(item.get('paper_id', '')))
        return _normalize_semantic({
            'protocol': parsed.get('protocol.json', {}),
            'params': {**defaults, **parsed.get('params.json', {})},
            'papers': papers,
        })
    if family == 'personal_ledger':
        raw_txns = []
        if 'txns.json' in parsed:
            raw_txns = parsed['txns.json'].get('transactions', [])
        else:
            for name in ('bank_txns.json', 'wallet_txns.json'):
                raw_txns.extend(parsed.get(name, {}).get('transactions', []))
        transactions = []
        for record in raw_txns:
            item = dict(record)
            if 'tx_id' not in item and 'record_id' in item:
                item['tx_id'] = item.pop('record_id')
            if 'memo' not in item and 'note' in item:
                item['memo'] = item.pop('note')
            item.setdefault('memo', '')
            for key in ('external_ref', 'mirror_of', 'related_account_id', 'order_ref', 'currency'):
                if item.get(key) is None:
                    item.pop(key, None)
            transactions.append(_normalize_semantic(item))
        transactions.sort(key=lambda item: str(item.get('tx_id', '')))
        accounts = sorted(
            (_normalize_semantic(item) for item in parsed.get('accounts.json', {}).get('accounts', [])),
            key=lambda item: str(item.get('account_id', '')))
        return _normalize_semantic({
            'policy': parsed.get('policy.json', {}),
            'params': {**defaults, **parsed.get('params.json', {})},
            'accounts': accounts,
            'transactions': transactions,
        })
    raise TemplateError('unsupported template family: %s' % family)


def business_input_digest(family, files, params=None):
    import hashlib as _hashlib
    canonical = canonical_business_input(family, files, params)
    return _hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode('utf-8')).hexdigest()


def build_template_workflow(family, name, params, mutable_fields, stop_conditions,
                            example_inputs, example_target, verification_inputs, verification_target):
    """Validate imported example/verification samples and build a workflow body."""
    if family not in HOST_FAMILIES:
        raise TemplateError('该模板请使用「教学与验收」入口创建流程（售后）；从样例创建当前支持 literature_screening 与 personal_ledger。')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise TemplateError('流程名称必须是 1..80 个字符。')
    if not isinstance(example_inputs, dict) or not example_inputs:
        raise TemplateError('请导入示例输入文件（JSON 对象，文件名为键）。')
    if not isinstance(verification_inputs, dict) or not verification_inputs:
        raise TemplateError('请提供独立验证样例输入文件。')
    for label, files in (('示例', example_inputs), ('验证', verification_inputs)):
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise TemplateError('%s输入文件必须是 文件名->文本 映射。' % label)
        if any('/' in k or '\\' in k or k.startswith('.') for k in files):
            raise TemplateError('%s输入包含不安全文件名。' % label)
    if not isinstance(example_target, dict) or not isinstance(verification_target, dict):
        raise TemplateError('目标 JSON 必须是 JSON 对象。')
    config = default_config(family, params or {})
    config['mutable_fields'] = list(mutable_fields) if isinstance(mutable_fields, list) and mutable_fields else list(config['mutable_fields'])
    config['stop_conditions'] = list(stop_conditions) if isinstance(stop_conditions, list) and stop_conditions else list(config['stop_conditions'])
    allowed_mutable = (literature_flow.MUTABLE_FIELDS if family == 'literature_screening'
                       else personal_ledger_flow.MUTABLE_FIELDS)
    if any(field not in allowed_mutable for field in config['mutable_fields']):
        raise TemplateError('声明的可变化字段包含不支持的项。')
    allowed_stops = (literature_flow.STOP_CONDITIONS if family == 'literature_screening'
                     else personal_ledger_flow.STOP_CONDITIONS)
    if any(item not in allowed_stops for item in config['stop_conditions']):
        raise TemplateError('声明的停机条件包含不支持的项。')
    issues = []
    checks = []
    effective = {
        'example': _apply_params(family, example_inputs, params or {}),
        'verification': _apply_params(family, verification_inputs, params or {}),
    }
    for label, files, target in (('example', effective['example'], example_target),
                                 ('verification', effective['verification'], verification_target)):
        spec = compile_host_template(family, config)
        result = execute_host_template(spec, files)
        if result.get('status') != 'completed':
            issues.extend([{**item, 'sample': label} for item in (result.get('issues') or [])]
                          or [{'code': 'sample_failed', 'sample': label,
                               'message': str(result.get('reason') or result.get('status'))}])
            continue
        actual = json.loads(result['writes'][OUTPUT_BY_FAMILY[family]])
        diff = _diff(target, actual)
        if diff:
            issues.extend([{**item, 'sample': label} for item in diff])
        checks.append({'sample': label, 'status': 'passed', 'files': sorted(files),
                       'output_sha256': hashlib.sha256(
                           result['writes'][OUTPUT_BY_FAMILY[family]].encode('utf-8')).hexdigest()})
    if issues:
        raise TemplateError(json.dumps({'message': '示例与目标 JSON 校验未通过', 'issues': issues[:16]},
                                       ensure_ascii=False))
    example_digest = business_input_digest(family, effective['example'], params or {})
    verification_digest = business_input_digest(family, effective['verification'], params or {})
    if example_digest == verification_digest:
        raise TemplateError(json.dumps({
            'message': '验证样例与示例输入在业务上相同：仅改变空白、键序、文件名或示例标签不算有效变化；'
                       '请更换独立验证样例。本次未标记独立验证通过、未冻结流程；预览与未验收草稿仍可继续使用。',
            'issues': [{'code': 'verification_not_independent',
                        'message': 'effective business inputs are identical'},
                       {'code': 'draft_only',
                        'message': 'preview/draft remains available; frozen workflow was not created'}],
        }, ensure_ascii=False))
    config['samples'] = {
        'example_sha256': example_digest,
        'verification_sha256': verification_digest,
        'independent': True,
        'verification_status': 'independent_verification_passed',
    }
    executable = compile_host_template(family, config)
    output_name = OUTPUT_BY_FAMILY[family]
    parameters = ['mutable_fields=' + ','.join(config['mutable_fields']),
                  'stop_conditions=' + ','.join(config['stop_conditions'])]
    body = {
        'name': name.strip(),
        'family': family,
        'applicability': {
            'task_types': ['template sample import: ' + family],
            'path_patterns': sorted(set(example_inputs) | set(verification_inputs)),
        },
        'steps': [
            'Validate input file names against the supported template contract; stop on unexpected files.',
            'Merge params.json with workflow defaults only for declared mutable fields.',
            'Run host deterministic rules for ' + family + ' and validate the output contract.',
            'Persist the planned deliverable and write it only after explicit approval.',
        ],
        'parameters': parameters,
        'outputs': [output_name],
        'checks': [
            'example sample matches imported target JSON',
            'independent verification sample matches imported target JSON',
            'verification business inputs differ from example business inputs',
            'all input transactions/papers are accounted for without silent drop',
        ],
        'escalations': ['missing_required', 'invalid_input', 'policy_drift', 'unexpected_input_file'],
        'executable': executable,
    }
    metadata = {
        'family': family, 'checks': checks,
        'example_sha256': config['samples']['example_sha256'],
        'verification_sha256': config['samples']['verification_sha256'],
        'independent': True,
        'verification_status': 'independent_verification_passed',
    }
    return body, metadata
