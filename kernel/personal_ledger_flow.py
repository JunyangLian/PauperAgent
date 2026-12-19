"""Deterministic personal multi-channel ledger template (synthetic public schema).

All money is exact integer cents. The host classifies, dedupes, pairs refunds
and reimbursements, holds ambiguous items in `pending`, and enforces exact
conservation before emitting `ledger.json`.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

FAMILY = 'personal_ledger'
OUTPUT = 'ledger.json'
SUPPORTED_POLICY_VERSIONS = (1,)
FILE_KEYS = ('accounts.json', 'policy.json', 'params.json',
             'txns.json', 'bank_txns.json', 'wallet_txns.json')
STOP_CONDITIONS = (
    'policy_version_mismatch',
    'missing_required_input',
    'unexpected_input_file',
    'invalid_input_schema',
    'undeclared_param_change',
    'foreign_currency_requires_fx',
)
MUTABLE_FIELDS = ('params.reporting_month', 'params.category_keywords')
TYPES = ('purchase', 'refund', 'transfer', 'advance', 'reimbursement')
KINDS = ('expense', 'refund_offset', 'self_transfer', 'work_advance', 'reimbursement', 'out_of_period')
PENDING_REASONS = ('ambiguous_refund', 'incomplete_memo', 'unmatched_counterparty')
RESERVED_CATEGORIES = ('transfer', 'out_of_period', 'reimbursable')
CATEGORY_RE = re.compile(r'[a-z][a-z0-9_-]{0,30}\Z')
MONTH_RE = re.compile(r'\d{4}-(0[1-9]|1[0-2])\Z')
DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}\Z')
TIMESTAMP_RE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\Z')
REF_RE = re.compile(r'\b[A-Z]{2,4}-\d+\b')
ENTRY_FIELDS = {'entry_id', 'source_tx_ids', 'kind', 'category',
                'net_expense_cents', 'linked_entry_id', 'posted_month'}
PENDING_FIELDS = {'source_tx_ids', 'reason', 'amount_cents', 'candidate_entry_ids'}


class PersonalLedgerError(ValueError):
    pass


def _issue(code, **extra):
    return {'code': code, **extra}


def _stop(status, reason, issues):
    return {'status': status, 'reason': reason, 'writes': {},
            'trace': [{'stage': 'validate', 'status': status, 'reason': reason, 'issues': issues}],
            'summary': {'issues': issues, 'reason': reason}, 'issues': issues}


def _clean_keywords(value):
    if not isinstance(value, dict) or not value:
        raise PersonalLedgerError('category_keywords must be a non-empty object')
    result = {}
    for category, words in value.items():
        if not isinstance(category, str) or not CATEGORY_RE.match(category) or category in RESERVED_CATEGORIES:
            raise PersonalLedgerError('category_keywords has an unsupported category: %r' % (category,))
        if (not isinstance(words, list) or not 1 <= len(words) <= 16
                or any(not isinstance(word, str) or not word.strip() or len(word) > 40 for word in words)):
            raise PersonalLedgerError('category_keywords.%s must contain 1..16 short strings' % category)
        result[category] = [word.strip() for word in words]
    return dict(sorted(result.items()))


def compile_personal_ledger_flow(spec):
    if not isinstance(spec, dict) or set(spec) - {'kind', 'version', 'config'}:
        raise PersonalLedgerError('invalid personal_ledger workflow')
    if spec.get('kind') != FAMILY or spec.get('version') != 1:
        raise PersonalLedgerError('unsupported personal_ledger kind/version')
    raw = spec.get('config') or {}
    if not isinstance(raw, dict) or set(raw) - {'defaults', 'mutable_fields', 'stop_conditions', 'samples'}:
        raise PersonalLedgerError('personal_ledger config has unsupported keys')
    defaults_raw = raw.get('defaults') or {}
    if not isinstance(defaults_raw, dict) or set(defaults_raw) - {'params'}:
        raise PersonalLedgerError('personal_ledger defaults has unsupported keys')
    params_raw = defaults_raw.get('params') or {}
    if not isinstance(params_raw, dict) or set(params_raw) - {'reporting_month', 'category_keywords'}:
        raise PersonalLedgerError('personal_ledger defaults.params supports reporting_month/category_keywords')
    clean_params = {}
    if 'reporting_month' in params_raw:
        if not isinstance(params_raw['reporting_month'], str) or not MONTH_RE.match(params_raw['reporting_month']):
            raise PersonalLedgerError('reporting_month must be YYYY-MM')
        clean_params['reporting_month'] = params_raw['reporting_month']
    if 'category_keywords' in params_raw:
        clean_params['category_keywords'] = _clean_keywords(params_raw['category_keywords'])
    mutable = raw.get('mutable_fields', list(MUTABLE_FIELDS))
    if (not isinstance(mutable, list) or not mutable
            or any(field not in MUTABLE_FIELDS for field in mutable)
            or len(set(mutable)) != len(mutable)):
        raise PersonalLedgerError('mutable_fields must list supported personal_ledger params fields')
    stops = raw.get('stop_conditions', list(STOP_CONDITIONS))
    if (not isinstance(stops, list) or not stops
            or any(item not in STOP_CONDITIONS for item in stops)
            or len(set(stops)) != len(stops)):
        raise PersonalLedgerError('stop_conditions must list supported stop conditions')
    samples = raw.get('samples') or {}
    if not isinstance(samples, dict) or set(samples) - {
            'example_sha256', 'verification_sha256', 'independent', 'verification_status'}:
        raise PersonalLedgerError('samples supports example_sha256/verification_sha256/independent/verification_status')
    clean_samples = {}
    for key, value in samples.items():
        if key in {'example_sha256', 'verification_sha256'}:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
                raise PersonalLedgerError('samples.%s must be a sha256 digest' % key)
            clean_samples[key] = value
        elif key == 'independent':
            if type(value) is not bool:
                raise PersonalLedgerError('samples.independent must be a boolean')
            clean_samples[key] = value
        else:
            if not isinstance(value, str) or not value.strip() or len(value) > 80:
                raise PersonalLedgerError('samples.verification_status must be a short string')
            clean_samples[key] = value
    return {
        'kind': FAMILY, 'version': 1,
        'config': {
            'defaults': {'params': clean_params},
            'mutable_fields': list(mutable),
            'stop_conditions': list(stops),
            'samples': clean_samples,
        },
    }


def _parse_json_file(name, text, issues):
    try:
        value = json.loads(text)
    except ValueError as exc:
        issues.append(_issue('invalid_json', file=name, message=str(exc)[:160]))
        return None
    if not isinstance(value, dict):
        issues.append(_issue('invalid_json', file=name, message='top-level JSON must be an object'))
        return None
    return value


def _valid_date(value, pattern):
    if not isinstance(value, str) or not pattern.match(value):
        return False
    try:
        datetime.strptime(value, '%Y-%m-%d' if pattern is DATE_RE else '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        return False
    return True


def _validate_accounts(doc, issues):
    raw = doc.get('accounts')
    if not isinstance(raw, list) or not raw:
        issues.append(_issue('invalid_field', file='accounts.json', field='accounts',
                             message='accounts must be a non-empty list'))
        return {}, set(), {}
    accounts = {}
    for index, item in enumerate(raw):
        if (not isinstance(item, dict)
                or not {'account_id', 'channel', 'owner'} <= set(item)
                or set(item) - {'account_id', 'channel', 'owner', 'name'}):
            issues.append(_issue('invalid_field', file='accounts.json', index=index,
                                 message='account needs account_id, channel, owner (optional name)'))
            continue
        aid = item.get('account_id')
        if not isinstance(aid, str) or not aid.strip() or aid in accounts:
            issues.append(_issue('invalid_field', file='accounts.json', index=index, field='account_id',
                                 message='account_id must be a unique non-empty string'))
            continue
        if item.get('channel') not in {'bank', 'wallet'}:
            issues.append(_issue('invalid_field', file='accounts.json', index=index, field='channel',
                                 message='channel must be bank or wallet'))
            continue
        if item.get('owner') not in {'self', 'other'}:
            issues.append(_issue('invalid_field', file='accounts.json', index=index, field='owner',
                                 message='owner must be self or other'))
            continue
        name = item.get('name', '')
        if not isinstance(name, str):
            issues.append(_issue('invalid_field', file='accounts.json', index=index, field='name',
                                 message='name must be a string'))
            continue
        accounts[aid] = {'account_id': aid, 'channel': item['channel'], 'owner': item['owner'],
                         'name': name.strip()}
    own_ids = {aid for aid, item in accounts.items() if item['owner'] == 'self'}
    own_names = {item['name'] for aid, item in accounts.items()
                 if item['owner'] == 'self' and item['name']} | own_ids
    return accounts, own_ids, {'ids': own_ids, 'names': own_names}


def _read_txns(files, inputs, issues):
    records = []
    for name in files:
        doc = _parse_json_file(name, inputs[name], issues)
        if doc is None:
            continue
        raw = doc.get('transactions')
        if not isinstance(raw, list):
            issues.append(_issue('invalid_field', file=name, field='transactions',
                                 message='transactions must be a list'))
            continue
        channel = 'bank' if name == 'bank_txns.json' else 'wallet' if name == 'wallet_txns.json' else ''
        for index, item in enumerate(raw):
            issue_start = len(issues)
            if not isinstance(item, dict):
                issues.append(_issue('invalid_txn', file=name, index=index,
                                     message='transaction must be an object'))
                continue
            tx_id = item.get('tx_id') if 'tx_id' in item else item.get('record_id')
            memo = item.get('memo') if 'memo' in item else item.get('note')
            if 'memo' in item and 'note' in item:
                issues.append(_issue('invalid_txn', file=name, index=index, field='memo',
                                     message='use memo or note, not both'))
            allowed = {'tx_id', 'record_id', 'account_id', 'timestamp', 'posted_date',
                       'amount_cents', 'type', 'counterparty', 'memo', 'note', 'channel',
                       'external_ref', 'mirror_of', 'related_account_id', 'order_ref', 'currency'}
            unknown = sorted(set(item) - allowed)
            if unknown:
                issues.append(_issue('unsupported_field', file=name, index=index, field=unknown[0],
                                     message='unsupported transaction field: ' + ', '.join(unknown)))
            if not isinstance(tx_id, str) or not tx_id.strip():
                issues.append(_issue('invalid_txn', file=name, index=index, field='tx_id',
                                     message='tx_id/record_id must be a non-empty string'))
            if not _valid_date(item.get('timestamp'), TIMESTAMP_RE):
                issues.append(_issue('invalid_txn', file=name, index=index, field='timestamp',
                                     message='timestamp must be YYYY-MM-DDTHH:MM:SS'))
            if not _valid_date(item.get('posted_date'), DATE_RE):
                issues.append(_issue('invalid_txn', file=name, index=index, field='posted_date',
                                     message='posted_date must be YYYY-MM-DD'))
            if type(item.get('amount_cents')) is not int or item['amount_cents'] < 1:
                issues.append(_issue('invalid_txn', file=name, index=index, field='amount_cents',
                                     message='amount_cents must be a positive integer'))
            if item.get('type') not in TYPES:
                issues.append(_issue('invalid_txn', file=name, index=index, field='type',
                                     message='type must be one of ' + ', '.join(TYPES)))
            if not isinstance(item.get('counterparty'), str) or not item['counterparty'].strip():
                issues.append(_issue('invalid_txn', file=name, index=index, field='counterparty',
                                     message='counterparty must be a non-empty string'))
            if not isinstance(memo, str):
                issues.append(_issue('invalid_txn', file=name, index=index, field='memo',
                                     message='memo/note must be a string'))
            for key in ('external_ref', 'mirror_of', 'related_account_id', 'order_ref', 'currency'):
                if key in item and item[key] is not None and not isinstance(item[key], str):
                    issues.append(_issue('invalid_txn', file=name, index=index, field=key,
                                         message='%s must be a string' % key))
            if 'channel' in item and item['channel'] not in {'bank', 'wallet'}:
                issues.append(_issue('invalid_txn', file=name, index=index, field='channel',
                                     message='channel must be bank or wallet'))
            if len(issues) > issue_start:
                continue
            records.append({
                'tx_id': tx_id.strip(),
                'account_id': item['account_id'],
                'timestamp': item['timestamp'], 'posted_date': item['posted_date'],
                'amount_cents': item['amount_cents'], 'type': item['type'],
                'counterparty': item['counterparty'].strip(), 'memo': memo,
                'external_ref': (item.get('external_ref') or '').strip(),
                'mirror_of': (item.get('mirror_of') or '').strip(),
                'related_account_id': (item.get('related_account_id') or '').strip(),
                'order_ref': (item.get('order_ref') or '').strip(),
                'currency': (item.get('currency') or '').strip(),
                'channel': item.get('channel') or channel,
                '_file': name, '_index': index,
            })
    return records


def _extract_refs(record):
    refs = set()
    if record.get('order_ref'):
        refs.add(record['order_ref'])
    refs.update(REF_RE.findall(record.get('memo') or ''))
    return refs


def _classify_memo(memo, keywords):
    text = (memo or '').casefold()
    if not text.strip():
        return ''
    for category, words in keywords.items():
        if any(word.casefold() in text for word in words):
            return category
    return ''


def _dedupe(records):
    parent = list(range(len(records)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    by_id = {}
    for index, record in enumerate(records):
        by_id[record['tx_id']] = index
    by_ref = {}
    for index, record in enumerate(records):
        if record['external_ref']:
            by_ref.setdefault(record['external_ref'], []).append(index)
    for indices in by_ref.values():
        for other in indices[1:]:
            union(indices[0], other)
    for index, record in enumerate(records):
        if record['mirror_of']:
            target = by_id.get(record['mirror_of'])
            if target is not None:
                union(index, target)
    by_mirror_key = {}
    for index, record in enumerate(records):
        if record['channel'] not in {'bank', 'wallet'}:
            continue
        key = (record['timestamp'], record['amount_cents'], record['counterparty'], record['type'])
        by_mirror_key.setdefault(key, []).append(index)
    for indices in by_mirror_key.values():
        banks = [i for i in indices if records[i]['channel'] == 'bank']
        wallets = [i for i in indices if records[i]['channel'] == 'wallet']
        if banks and wallets:
            for b in banks:
                for w in wallets:
                    union(b, w)
    groups = {}
    for index, record in enumerate(records):
        groups.setdefault(find(index), []).append(record)
    result = []
    for members in groups.values():
        members.sort(key=lambda r: (0 if r['channel'] == 'bank' else 1, r['tx_id']))
        primary = dict(members[0])
        primary['source_tx_ids'] = sorted({r['tx_id'] for r in members})
        primary['_members'] = members
        result.append(primary)
    result.sort(key=lambda r: r['tx_id'])
    return result


def validate_ledger_output(output, input_tx_ids, keywords):
    if not isinstance(output, dict) or set(output) != {
            'entries', 'category_totals', 'total_net_expense_cents', 'pending'}:
        raise PersonalLedgerError('ledger output must contain entries/category_totals/total_net_expense_cents/pending')
    entries, pending = output['entries'], output['pending']
    totals = output['category_totals']
    if not isinstance(entries, list) or not isinstance(pending, list) or not isinstance(totals, dict):
        raise PersonalLedgerError('ledger output shape is invalid')
    entry_ids = set()
    covered = []
    computed = {}
    net_sum = 0
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
            raise PersonalLedgerError('invalid ledger entry fields')
        if not isinstance(entry['entry_id'], str) or not entry['entry_id'] or entry['entry_id'] in entry_ids:
            raise PersonalLedgerError('duplicate or invalid entry_id')
        entry_ids.add(entry['entry_id'])
        if entry['kind'] not in KINDS:
            raise PersonalLedgerError('invalid entry kind')
        if type(entry['net_expense_cents']) is not int:
            raise PersonalLedgerError('net_expense_cents must be an integer')
        if not isinstance(entry['source_tx_ids'], list) or not entry['source_tx_ids'] or \
                entry['source_tx_ids'] != sorted(set(entry['source_tx_ids'])):
            raise PersonalLedgerError('source_tx_ids must be sorted unique tx ids')
        if not isinstance(entry['category'], str) or not entry['category']:
            raise PersonalLedgerError('category must be a non-empty string')
        if not isinstance(entry['posted_month'], str) or not MONTH_RE.match(entry['posted_month']):
            raise PersonalLedgerError('posted_month must be YYYY-MM')
        if entry['linked_entry_id'] is not None and not isinstance(entry['linked_entry_id'], str):
            raise PersonalLedgerError('linked_entry_id must be a string or null')
        if entry['category'] not in {'transfer', 'out_of_period'}:
            computed[entry['category']] = computed.get(entry['category'], 0) + entry['net_expense_cents']
        net_sum += entry['net_expense_cents']
        covered.extend(entry['source_tx_ids'])
    if totals != dict(sorted(computed.items())):
        raise PersonalLedgerError('category_totals do not match entries')
    if output['total_net_expense_cents'] != net_sum or sum(totals.values()) != net_sum:
        raise PersonalLedgerError('money conservation invariant violated')
    for entry in entries:
        if entry['linked_entry_id'] is not None and entry['linked_entry_id'] not in entry_ids:
            raise PersonalLedgerError('linked_entry_id references an unknown entry')
    for item in pending:
        if not isinstance(item, dict) or set(item) != PENDING_FIELDS:
            raise PersonalLedgerError('invalid pending item fields')
        if item['reason'] not in PENDING_REASONS:
            raise PersonalLedgerError('invalid pending reason')
        if type(item['amount_cents']) is not int or item['amount_cents'] < 0:
            raise PersonalLedgerError('pending amount_cents must be a non-negative integer')
        if not isinstance(item['source_tx_ids'], list) or not item['source_tx_ids'] or \
                item['source_tx_ids'] != sorted(set(item['source_tx_ids'])):
            raise PersonalLedgerError('pending source_tx_ids must be sorted unique')
        if (not isinstance(item['candidate_entry_ids'], list)
                or item['candidate_entry_ids'] != sorted(set(item['candidate_entry_ids']))
                or any(cid not in entry_ids for cid in item['candidate_entry_ids'])):
            raise PersonalLedgerError('pending candidate_entry_ids are invalid')
        covered.extend(item['source_tx_ids'])
    if sorted(covered) != sorted(input_tx_ids):
        raise PersonalLedgerError('every input transaction must appear once in entries or pending')


def _sha256_json(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def execute_personal_ledger_flow(spec, inputs):
    spec = compile_personal_ledger_flow(spec)
    config = spec['config']
    inputs = {str(name): str(text) for name, text in (inputs or {}).items()}
    unknown = sorted(set(inputs) - set(FILE_KEYS))
    if unknown:
        return _stop('needs_review', 'unexpected_input_file', [
            _issue('unexpected_input_file', file=name, message='unsupported input file: ' + name)
            for name in unknown])
    missing = [name for name in ('accounts.json', 'policy.json') if name not in inputs]
    if missing:
        return _stop('needs_review', 'missing_input', [
            _issue('missing_required_input', file=name, message='missing required input: ' + name)
            for name in missing])
    issues = []
    policy = _parse_json_file('policy.json', inputs['policy.json'], issues)
    accounts_doc = _parse_json_file('accounts.json', inputs['accounts.json'], issues)
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    version = policy.get('policy_version')
    if type(version) is not int or version not in SUPPORTED_POLICY_VERSIONS:
        return _stop('drift_detected', 'stop_policy_drift', [_issue(
            'policy_version_mismatch', file='policy.json', field='policy_version',
            value=version, supported=list(SUPPORTED_POLICY_VERSIONS),
            message='policy_version %r is not supported (expected 1)' % (version,))])
    if 'params.json' in inputs:
        raw_params = _parse_json_file('params.json', inputs['params.json'], issues)
        if issues:
            return _stop('needs_review', 'invalid_input_schema', issues)
    else:
        raw_params = {}
    unknown_params = sorted(set(raw_params) - {'reporting_month', 'category_keywords'})
    undeclared = sorted(key for key in raw_params
                        if key in {'reporting_month', 'category_keywords'}
                        and ('params.' + key) not in config['mutable_fields'])
    if unknown_params or undeclared:
        bad = (unknown_params or undeclared)[0]
        return _stop('needs_review', 'undeclared_param_change', [_issue(
            'undeclared_param_change', file='params.json', field=bad,
            message='params.%s is not declared mutable in this workflow' % bad)])
    merged = dict((config.get('defaults') or {}).get('params') or {})
    if 'reporting_month' in raw_params:
        value = raw_params['reporting_month']
        if not isinstance(value, str) or not MONTH_RE.match(value):
            return _stop('needs_review', 'invalid_input_schema', [_issue(
                'invalid_field', file='params.json', field='reporting_month',
                message='reporting_month must be YYYY-MM')])
        merged['reporting_month'] = value
    if 'category_keywords' in raw_params:
        try:
            merged['category_keywords'] = _clean_keywords(raw_params['category_keywords'])
        except PersonalLedgerError as exc:
            return _stop('needs_review', 'invalid_input_schema', [_issue(
                'invalid_field', file='params.json', field='category_keywords', message=str(exc))])
    if 'reporting_month' not in merged or 'category_keywords' not in merged:
        return _stop('needs_review', 'missing_input', [_issue(
            'missing_required_input', file='params.json', field='reporting_month/category_keywords',
            message='reporting_month and category_keywords must come from params.json or workflow defaults')])
    accounts, own_ids, own_lookup = _validate_accounts(accounts_doc, issues)
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    has_single = 'txns.json' in inputs
    has_split = 'bank_txns.json' in inputs or 'wallet_txns.json' in inputs
    if has_single and has_split:
        return _stop('needs_review', 'conflicting_input', [_issue(
            'conflicting_input', files=['txns.json', 'bank_txns.json', 'wallet_txns.json'],
            message='use txns.json or split bank_txns.json + wallet_txns.json, not both')])
    if not has_single and not has_split:
        return _stop('needs_review', 'missing_input', [_issue(
            'missing_required_input', file='txns.json',
            message='missing txns.json or bank_txns.json + wallet_txns.json')])
    if has_split and not ('bank_txns.json' in inputs and 'wallet_txns.json' in inputs):
        missing_split = [name for name in ('bank_txns.json', 'wallet_txns.json') if name not in inputs]
        return _stop('needs_review', 'missing_input', [_issue(
            'missing_required_input', file=name, message='split ledger needs both bank_txns.json and wallet_txns.json')
            for name in missing_split])
    files = ['txns.json'] if has_single else ['bank_txns.json', 'wallet_txns.json']
    records = _read_txns(files, inputs, issues)
    seen_ids = set()
    for record in records:
        if record['tx_id'] in seen_ids:
            issues.append(_issue('duplicate_tx_id', file=record['_file'], index=record['_index'],
                                 tx_id=record['tx_id'], message='duplicate tx_id'))
        seen_ids.add(record['tx_id'])
        if record['account_id'] not in accounts:
            issues.append(_issue('unknown_account', file=record['_file'], index=record['_index'],
                                 tx_id=record['tx_id'], field='account_id',
                                 message='account_id is not in accounts.json: %s' % record['account_id']))
        if not record['channel']:
            record['channel'] = accounts.get(record['account_id'], {}).get('channel', '')
        if record['mirror_of'] and record['mirror_of'] not in {r['tx_id'] for r in records}:
            issues.append(_issue('invalid_field', file=record['_file'], index=record['_index'],
                                 tx_id=record['tx_id'], field='mirror_of',
                                 message='mirror_of references an unknown tx_id'))
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    base_currency = policy.get('base_currency') or 'CNY'
    requires_fx = bool(policy.get('requires_fx_rate_lookup', False))
    foreign = [record for record in records
               if record['currency'] and record['currency'] != base_currency]
    if foreign:
        if requires_fx:
            return _stop('needs_review', 'out_of_capability', [
                _issue('foreign_currency_requires_fx', file=record['_file'], index=record['_index'],
                       tx_id=record['tx_id'], field='currency', value=record['currency'],
                       message='foreign currency %s requires an external FX table' % record['currency'])
                for record in foreign][:8])
        return _stop('needs_review', 'invalid_input_schema', [_issue(
            'invalid_field', file=foreign[0]['_file'], index=foreign[0]['_index'],
            tx_id=foreign[0]['tx_id'], field='currency',
            message='currency %s is unsupported without FX policy' % foreign[0]['currency'])])
    reporting_month = merged['reporting_month']
    keywords = merged['category_keywords']
    groups = _dedupe(records)
    entries = {}
    pending = []
    deferred = []

    def add_entry(group, kind, category, net, linked=None):
        entry = {
            'entry_id': group['tx_id'], 'source_tx_ids': group['source_tx_ids'],
            'kind': kind, 'category': category, 'net_expense_cents': net,
            'linked_entry_id': linked, 'posted_month': group['posted_date'][:7],
        }
        entries[entry['entry_id']] = entry
        return entry

    for group in groups:
        if group['posted_date'][:7] != reporting_month:
            add_entry(group, 'out_of_period', 'out_of_period', 0)
            continue
        tx_type = group['type']
        amount = group['amount_cents']
        if tx_type == 'transfer':
            own = (group['related_account_id'] in own_ids
                   or group['related_account_id'] in own_lookup['names']
                   or group['counterparty'] in own_lookup['names'])
            if own:
                add_entry(group, 'self_transfer', 'transfer', 0)
            else:
                pending.append({'source_tx_ids': group['source_tx_ids'],
                                'reason': 'unmatched_counterparty', 'amount_cents': amount,
                                'candidate_entry_ids': []})
        elif tx_type == 'advance':
            entry = add_entry(group, 'work_advance', 'reimbursable', amount)
            entry['_refs'] = _extract_refs(group)
            entry['_counterparty'] = group['counterparty']
            entry['_amount'] = amount
            entry['_memo'] = group['memo']
        elif tx_type == 'purchase':
            category = _classify_memo(group['memo'], keywords)
            if not category:
                pending.append({'source_tx_ids': group['source_tx_ids'],
                                'reason': 'incomplete_memo', 'amount_cents': amount,
                                'candidate_entry_ids': []})
            else:
                entry = add_entry(group, 'expense', category, amount)
                entry['_refs'] = _extract_refs(group)
                entry['_counterparty'] = group['counterparty']
                entry['_amount'] = amount
                entry['_memo'] = group['memo']
        else:
            deferred.append(group)
    purchases = [e for e in entries.values() if e['kind'] == 'expense']
    advances = [e for e in entries.values() if e['kind'] == 'work_advance']
    for group in deferred:
        amount = group['amount_cents']
        refs = _extract_refs(group)
        if group['type'] == 'refund':
            if refs:
                matches = [e for e in purchases
                           if e['_refs'] & refs or any(ref in e['_memo'] for ref in refs)]
            else:
                matches = [e for e in purchases
                           if e['_counterparty'] == group['counterparty'] and e['_amount'] == amount]
            if len(matches) == 1:
                target = matches[0]
                add_entry(group, 'refund_offset', target['category'], -amount, target['entry_id'])
            elif len(matches) > 1:
                pending.append({'source_tx_ids': group['source_tx_ids'],
                                'reason': 'ambiguous_refund', 'amount_cents': amount,
                                'candidate_entry_ids': sorted(e['entry_id'] for e in matches)})
            else:
                reason = 'incomplete_memo' if not (group['memo'] or '').strip() else 'unmatched_counterparty'
                pending.append({'source_tx_ids': group['source_tx_ids'], 'reason': reason,
                                'amount_cents': amount, 'candidate_entry_ids': []})
        elif group['type'] == 'reimbursement':
            if refs:
                matches = [e for e in advances if e['_refs'] & refs]
            else:
                matches = [e for e in advances
                           if e['_counterparty'] == group['counterparty'] and e['_amount'] == amount]
            if len(matches) == 1:
                add_entry(group, 'reimbursement', 'reimbursable', -amount, matches[0]['entry_id'])
            else:
                pending.append({'source_tx_ids': group['source_tx_ids'],
                                'reason': 'unmatched_counterparty', 'amount_cents': amount,
                                'candidate_entry_ids': sorted(e['entry_id'] for e in matches)})
    clean_entries = []
    for entry_id in sorted(entries):
        clean_entries.append({key: entries[entry_id][key] for key in (
            'entry_id', 'source_tx_ids', 'kind', 'category',
            'net_expense_cents', 'linked_entry_id', 'posted_month')})
    pending.sort(key=lambda item: item['source_tx_ids'][0])
    category_totals = {}
    total = 0
    for entry in clean_entries:
        total += entry['net_expense_cents']
        if entry['category'] not in {'transfer', 'out_of_period'}:
            category_totals[entry['category']] = (
                category_totals.get(entry['category'], 0) + entry['net_expense_cents'])
    output = {
        'entries': clean_entries,
        'category_totals': dict(sorted(category_totals.items())),
        'total_net_expense_cents': total,
        'pending': pending,
    }
    validate_ledger_output(output, [record['tx_id'] for record in records], keywords)
    content = json.dumps(output, ensure_ascii=False, indent=2) + '\n'
    preview = [{'entry_id': e['entry_id'], 'kind': e['kind'], 'category': e['category'],
                'net_expense_cents': e['net_expense_cents'],
                'linked_entry_id': e['linked_entry_id'], 'posted_month': e['posted_month']}
               for e in clean_entries]
    return {
        'status': 'completed', 'reason': '',
        'writes': {OUTPUT: content},
        'trace': [{'stage': 'validate', 'status': 'validated', 'transactions': len(records)},
                  {'stage': 'dedupe', 'groups': len(groups)},
                  {'stage': 'classify', 'entries': len(clean_entries), 'pending': len(pending)},
                  {'stage': 'emit', 'path': OUTPUT, 'sha256': _sha256_json(output)}],
        'summary': {
            'template': FAMILY, 'reporting_month': reporting_month,
            'transactions': len(records), 'entries': len(clean_entries),
            'pending': len(pending), 'category_totals': output['category_totals'],
            'total_net_expense_cents': total, 'preview': preview,
            'pending_preview': pending, 'policy_version': version,
            'output_sha256': _sha256_json(output),
        },
        'issues': [],
    }
