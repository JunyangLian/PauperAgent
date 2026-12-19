"""Deterministic literature screening template (synthetic public schema).

Host-owned rule checks read the supported synthetic input contract and emit
`screening.json` with grounded sentence evidence. No model output is trusted or
required for this template; the same freeze/approval/history path is used.
"""
from __future__ import annotations

import json
import re

FAMILY = 'literature_screening'
OUTPUT = 'screening.json'
SUPPORTED_PROTOCOL_VERSIONS = (1,)
FILE_KEYS = ('protocol.json', 'params.json', 'papers.json')
PART_RE = re.compile(r'papers_part(\d+)\.json\Z')
STOP_CONDITIONS = (
    'protocol_version_mismatch',
    'missing_required_input',
    'unexpected_input_file',
    'invalid_input_schema',
    'undeclared_param_change',
)
MUTABLE_FIELDS = ('params.min_year', 'params.max_year')
PAPER_FIELDS = {
    'paper_id', 'title', 'year', 'sentences', 'abstract_sentences',
    'study_type', 'focus', 'triage_scope', 'dataset_type', 'metrics',
    'duplicate_of', 'publication_type',
}
STUDY_TYPES = ('empirical', 'non_empirical')
FOCUSES = ('triage', 'other')
TRIAGE_SCOPES = ('primary', 'background')
DATASET_TYPES = ('real_tickets', 'synthetic_toy', 'other_domain', 'undisclosed')
DECISIONS = ('include', 'exclude', 'uncertain')
REASON_CODES = (
    'meets_criteria', 'background_mention_only', 'off_target_dataset',
    'non_empirical', 'out_of_year_range', 'duplicate_preprint', 'insufficient_evidence',
)


class LiteratureFlowError(ValueError):
    pass


def _issue(code, **extra):
    return {'code': code, **extra}


def _stop(status, reason, issues):
    return {'status': status, 'reason': reason, 'writes': {},
            'trace': [{'stage': 'validate', 'status': status, 'reason': reason, 'issues': issues}],
            'summary': {'issues': issues, 'reason': reason}, 'issues': issues}


def compile_literature_flow(spec):
    if not isinstance(spec, dict) or set(spec) - {'kind', 'version', 'config'}:
        raise LiteratureFlowError('invalid literature_screening workflow')
    if spec.get('kind') != FAMILY or spec.get('version') != 1:
        raise LiteratureFlowError('unsupported literature_screening kind/version')
    raw = spec.get('config') or {}
    if not isinstance(raw, dict) or set(raw) - {'defaults', 'mutable_fields', 'stop_conditions', 'samples'}:
        raise LiteratureFlowError('literature_screening config has unsupported keys')
    defaults_raw = raw.get('defaults') or {}
    if not isinstance(defaults_raw, dict) or set(defaults_raw) - {'params'}:
        raise LiteratureFlowError('literature_screening defaults has unsupported keys')
    params_raw = defaults_raw.get('params') or {}
    if not isinstance(params_raw, dict) or set(params_raw) - {'min_year', 'max_year'}:
        raise LiteratureFlowError('literature_screening default params must be min_year/max_year integers')
    clean_params = {}
    for key, value in params_raw.items():
        if type(value) is not int or not 1900 <= value <= 2200:
            raise LiteratureFlowError('literature_screening %s must be a four-digit year' % key)
        clean_params[key] = value
    if 'min_year' in clean_params and 'max_year' in clean_params and clean_params['min_year'] > clean_params['max_year']:
        raise LiteratureFlowError('min_year must not exceed max_year')
    mutable = raw.get('mutable_fields', list(MUTABLE_FIELDS))
    if (not isinstance(mutable, list) or not mutable
            or any(field not in MUTABLE_FIELDS for field in mutable)
            or len(set(mutable)) != len(mutable)):
        raise LiteratureFlowError('mutable_fields must list supported literature params fields')
    stops = raw.get('stop_conditions', list(STOP_CONDITIONS))
    if (not isinstance(stops, list) or not stops
            or any(item not in STOP_CONDITIONS for item in stops)
            or len(set(stops)) != len(stops)):
        raise LiteratureFlowError('stop_conditions must list supported stop conditions')
    samples = raw.get('samples') or {}
    if not isinstance(samples, dict) or set(samples) - {
            'example_sha256', 'verification_sha256', 'independent', 'verification_status'}:
        raise LiteratureFlowError('samples supports example_sha256/verification_sha256/independent/verification_status')
    clean_samples = {}
    for key, value in samples.items():
        if key in {'example_sha256', 'verification_sha256'}:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
                raise LiteratureFlowError('samples.%s must be a sha256 digest' % key)
            clean_samples[key] = value
        elif key == 'independent':
            if type(value) is not bool:
                raise LiteratureFlowError('samples.independent must be a boolean')
            clean_samples[key] = value
        else:
            if not isinstance(value, str) or not value.strip() or len(value) > 80:
                raise LiteratureFlowError('samples.verification_status must be a short string')
            clean_samples[key] = value
    return {
        'kind': FAMILY, 'version': 1,
        'config': {
            'defaults': {'params': dict(sorted(clean_params.items()))},
            'mutable_fields': list(MUTABLE_FIELDS) if not mutable else list(mutable),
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


def _allowed_files(names):
    allowed = set()
    unknown = []
    for name in sorted(names):
        if '/' in name or '\\' in name:
            unknown.append(name)
        elif name in FILE_KEYS or PART_RE.match(name):
            allowed.add(name)
        else:
            unknown.append(name)
    return allowed, unknown


_INCLUDE_STRONG = re.compile(
    r'\b(empirical|experiment(?:s|al)?|evaluat\w*|report(?:s|ed|ing)?|metric(?:s)?|'
    r'f1|accuracy|precision|recall|dataset)\b', re.IGNORECASE)
_INCLUDE_CONTRADICTION = re.compile(
    r'(\b(?:is|are|was|were)\s+(?:only\s+|merely\s+|purely\s+|strictly\s+|just\s+)?(?:a\s+|an\s+)?'
    r'(?:survey|review|position(?:\s+paper)?|conceptual(?:\s+paper)?)\b'
    r'|\bsurvey\s+only\b'
    r'|\bno\s+(?:empirical\s+)?experiments?\b'
    r'|\bno\s+(?:empirical|experimental)\s+(?:evaluation|study|experiments?)\b'
    r'|\bwithout\s+(?:any\s+)?(?:empirical\s+)?(?:experiments?|evaluation|experimental)\b'
    r'|\bnot\s+(?:an?\s+)?(?:empirical|experimental)\b'
    r'|\bnon[-\s]?empirical\b'
    r'|\bno\s+(?:quantitative\s+)?(?:evaluation|experiments?)\s+'
    r'(?:was|were|is|are)?\s*(?:conducted|performed|reported)?\b'
    r'|\b(?:we|they|the\s+(?:author|paper|study|work)s?|it)\s+'
    r'(?:did|do|does)\s+not\s+(?:conduct|perform|run|report|evaluate|include)\b'
    r'|\b(?:did|do|does)\s+not\s+(?:conduct|perform|run|report|evaluate)\b'
    r'|\bonly\s+(?:discusses|reviews|surveys|describes)\b)', re.IGNORECASE)


def _evidence_for(reason, sentences):
    """Return grounded supporting sentence IDs; never fabricate a first-sentence fallback."""
    keywords = {
        'meets_criteria': ('real', 'ticket', 'macro', 'f1', 'accuracy', 'precision', 'recall',
                           'dataset', 'evaluat', 'empirical', 'experiment', 'metric', 'report'),
        'duplicate_preprint': ('preprint', 'duplicate', 'earlier', 'extended version', 'same study', 'version'),
        'out_of_year_range': ('published', 'year', '20'),
        'background_mention_only': ('background', 'related work', 'mention', 'review', 'discuss'),
        'off_target_dataset': ('synthetic', 'toy', 'non-ticket', 'other domain', 'simulat', 'not ticket'),
        'non_empirical': ('survey', 'position', 'conceptual', 'review', 'no empirical', 'discussion', 'not evaluat'),
        'insufficient_evidence': ('undisclosed', 'unclear', 'not report', 'metric', 'dataset', 'unknown'),
    }.get(reason, ())
    return [item['sid'] for item in sentences
            if any(word in item['text'].lower() for word in keywords)][:2]


def _classify(paper, min_year, max_year):
    """Combine structured fields with text support; contradictions/weak text go to review."""
    decision, reason = _decide(paper, min_year, max_year)
    sentences = paper['sentences']
    if decision == 'include':
        contradictions = [item['sid'] for item in sentences
                          if _INCLUDE_CONTRADICTION.search(item['text'])]
        if contradictions:
            return 'uncertain', 'insufficient_evidence', contradictions[:2], ['text_field_contradiction']
        strong = [item['sid'] for item in sentences if _INCLUDE_STRONG.search(item['text'])]
        if not strong:
            evidence = _evidence_for(reason, sentences) or [sentences[0]['sid']]
            return 'uncertain', 'insufficient_evidence', evidence[:2], ['missing_text_support']
        evidence = [sid for sid in _evidence_for(reason, sentences) if sid in strong] or strong[:2]
        return decision, reason, evidence[:2], []
    evidence = _evidence_for(reason, sentences)
    if not evidence:
        if decision == 'uncertain':
            return decision, reason, [sentences[0]['sid']], ['evidence_unverified']
        return 'uncertain', 'insufficient_evidence', [sentences[0]['sid']], ['missing_text_support']
    return decision, reason, evidence[:2], []


def _validate_paper(record, file_name, index, issues):
    if not isinstance(record, dict):
        issues.append(_issue('invalid_paper', file=file_name, index=index, message='paper must be an object'))
        return None
    raw_pid = record.get('paper_id') if isinstance(record.get('paper_id'), str) else ''
    unknown = sorted(set(record) - PAPER_FIELDS)
    if unknown:
        issues.append(_issue('unsupported_field', file=file_name, index=index, paper_id=raw_pid,
                             field=unknown[0], message='unsupported paper field: ' + ', '.join(unknown)))
    paper_id = record.get('paper_id')
    if not isinstance(paper_id, str) or not paper_id.strip() or len(paper_id) > 80:
        issues.append(_issue('invalid_field', file=file_name, index=index, field='paper_id',
                             message='paper_id must be a non-empty string'))
        return None
    paper_id = paper_id.strip()
    if not isinstance(record.get('title'), str) or not record['title'].strip():
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field='title',
                             message='title must be a non-empty string'))
    if type(record.get('year')) is not int or not 1900 <= record['year'] <= 2200:
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field='year',
                             message='year must be a four-digit integer'))
    has_sentences = 'sentences' in record
    has_alias = 'abstract_sentences' in record
    if has_sentences and has_alias:
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id,
                             field='sentences', message='use only one of sentences/abstract_sentences'))
    sentences = record.get('sentences') if has_sentences else record.get('abstract_sentences')
    clean_sentences = []
    if not isinstance(sentences, list) or not sentences:
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id,
                             field='sentences', message='sentences must be a non-empty list'))
    else:
        seen_sids = set()
        for pos, sentence in enumerate(sentences):
            if (not isinstance(sentence, dict) or set(sentence) != {'sid', 'text'}
                    or not isinstance(sentence.get('sid'), str) or not sentence['sid'].strip()
                    or not isinstance(sentence.get('text'), str) or not sentence['text'].strip()
                    or sentence['sid'] in seen_sids):
                issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id,
                                     field='sentences', message='sentence %d needs unique sid and text' % pos))
                break
            seen_sids.add(sentence['sid'])
            clean_sentences.append({'sid': sentence['sid'].strip(), 'text': sentence['text'].strip()})
    for key, allowed in (('study_type', STUDY_TYPES), ('focus', FOCUSES),
                         ('triage_scope', TRIAGE_SCOPES), ('dataset_type', DATASET_TYPES)):
        if record.get(key) not in allowed:
            issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field=key,
                                 message='%s must be one of %s' % (key, ', '.join(allowed))))
    metrics = record.get('metrics')
    if (not isinstance(metrics, list)
            or any(not isinstance(item, str) or not item.strip() for item in metrics)
            or len(metrics) > 16):
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field='metrics',
                             message='metrics must be a list of metric names'))
        metrics = []
    duplicate_of = record.get('duplicate_of')
    if duplicate_of is not None and (not isinstance(duplicate_of, str) or not duplicate_of.strip()):
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field='duplicate_of',
                             message='duplicate_of must be a paper_id or null'))
    publication_type = record.get('publication_type', 'peer_reviewed')
    if publication_type not in {'preprint', 'peer_reviewed'}:
        issues.append(_issue('invalid_field', file=file_name, paper_id=paper_id, field='publication_type',
                             message='publication_type must be preprint or peer_reviewed'))
    if issues:
        return None
    return {
        'paper_id': paper_id, 'title': record['title'].strip(), 'year': record['year'],
        'sentences': clean_sentences, 'study_type': record['study_type'],
        'focus': record['focus'], 'triage_scope': record['triage_scope'],
        'dataset_type': record['dataset_type'], 'metrics': [m.strip() for m in metrics],
        'duplicate_of': duplicate_of.strip() if isinstance(duplicate_of, str) else None,
        'publication_type': publication_type,
    }


def _decide(paper, min_year, max_year):
    if paper['duplicate_of']:
        return 'exclude', 'duplicate_preprint'
    if not (min_year <= paper['year'] <= max_year):
        return 'exclude', 'out_of_year_range'
    if paper['focus'] == 'other' or paper['triage_scope'] == 'background':
        return 'exclude', 'background_mention_only'
    if paper['dataset_type'] in {'synthetic_toy', 'other_domain'}:
        return 'exclude', 'off_target_dataset'
    if paper['study_type'] != 'empirical':
        return 'exclude', 'non_empirical'
    if paper['dataset_type'] == 'undisclosed' or not paper['metrics']:
        return 'uncertain', 'insufficient_evidence'
    return 'include', 'meets_criteria'


def validate_literature_output(output, papers, min_year, max_year):
    if not isinstance(output, dict) or set(output) != {'decisions'}:
        raise LiteratureFlowError('screening output must contain exactly decisions')
    decisions = output['decisions']
    if not isinstance(decisions, list):
        raise LiteratureFlowError('decisions must be a list')
    by_id = {paper['paper_id']: paper for paper in papers}
    seen = set()
    for item in decisions:
        if (not isinstance(item, dict)
                or set(item) != {'paper_id', 'decision', 'reason_code', 'evidence_sids'}):
            raise LiteratureFlowError('invalid decision item')
        pid = item['paper_id']
        if pid not in by_id or pid in seen:
            raise LiteratureFlowError('unknown or duplicate paper_id: %s' % pid)
        seen.add(pid)
        if item['decision'] not in DECISIONS or item['reason_code'] not in REASON_CODES:
            raise LiteratureFlowError('invalid enum for %s' % pid)
        sids = {s['sid'] for s in by_id[pid]['sentences']}
        if (not isinstance(item['evidence_sids'], list) or not item['evidence_sids']
                or any(not isinstance(sid, str) or sid not in sids for sid in item['evidence_sids'])):
            raise LiteratureFlowError('evidence_sids must cite existing sentences for %s' % pid)
        expected, expected_reason, _expected_evidence, _flags = _classify(
            by_id[pid], min_year, max_year)
        if (item['decision'], item['reason_code']) != (expected, expected_reason):
            raise LiteratureFlowError('decision does not match host rules for %s' % pid)
    if seen != set(by_id):
        raise LiteratureFlowError('decisions must cover every input paper exactly once')


def _sha256_json(value):
    import hashlib
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def execute_literature_flow(spec, inputs):
    spec = compile_literature_flow(spec)
    config = spec['config']
    inputs = {str(name): str(text) for name, text in (inputs or {}).items()}
    allowed, unknown = _allowed_files(inputs.keys())
    if unknown:
        return _stop('needs_review', 'unexpected_input_file', [
            _issue('unexpected_input_file', file=name, message='unsupported input file: ' + name)
            for name in unknown])
    needed = ['protocol.json']
    missing = [name for name in needed if name not in inputs]
    if missing:
        return _stop('needs_review', 'missing_input', [
            _issue('missing_required_input', file=name, message='missing required input: ' + name)
            for name in missing])
    issues = []
    protocol = _parse_json_file('protocol.json', inputs['protocol.json'], issues)
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    version = protocol.get('protocol_version')
    if type(version) is not int or version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _stop('drift_detected', 'unsupported_policy_version', [_issue(
            'protocol_version_mismatch', file='protocol.json', field='protocol_version',
            value=version, supported=list(SUPPORTED_PROTOCOL_VERSIONS),
            message='protocol_version %r is not supported (expected 1)' % (version,))])
    if 'params.json' in inputs:
        raw_params = _parse_json_file('params.json', inputs['params.json'], issues)
        if issues:
            return _stop('needs_review', 'invalid_input_schema', issues)
    else:
        raw_params = {}
    if not isinstance(raw_params, dict):
        return _stop('needs_review', 'invalid_input_schema', [
            _issue('invalid_json', file='params.json', message='params must be an object')])
    unknown_params = sorted(set(raw_params) - {'min_year', 'max_year'})
    undeclared = sorted(key for key in raw_params
                        if key in {'min_year', 'max_year'}
                        and ('params.' + key) not in config['mutable_fields'])
    if unknown_params or undeclared:
        bad = (unknown_params or undeclared)[0]
        return _stop('needs_review', 'undeclared_param_change', [_issue(
            'undeclared_param_change', file='params.json', field=bad,
            message='params.%s is not declared mutable in this workflow' % bad)])
    merged = dict((config.get('defaults') or {}).get('params') or {})
    for key, value in raw_params.items():
        if type(value) is not int or not 1900 <= value <= 2200:
            return _stop('needs_review', 'invalid_input_schema', [_issue(
                'invalid_field', file='params.json', field=key,
                message='%s must be a four-digit integer year' % key)])
        merged[key] = value
    if 'min_year' not in merged or 'max_year' not in merged or merged['min_year'] > merged['max_year']:
        return _stop('needs_review', 'missing_input', [_issue(
            'missing_required_input', file='params.json', field='min_year/max_year',
            message='min_year and max_year must be provided by params.json or workflow defaults')])
    papers_files = [name for name in inputs if PART_RE.match(name)]
    if 'papers.json' in inputs and papers_files:
        return _stop('needs_review', 'conflicting_input', [_issue(
            'conflicting_input', files=['papers.json'] + sorted(papers_files),
            message='use papers.json or split papers_partN.json files, not both')])
    if 'papers.json' in inputs:
        ordered_files = ['papers.json']
    elif papers_files:
        numbered = sorted((int(PART_RE.match(name).group(1)), name) for name in papers_files)
        expected_numbers = list(range(1, len(numbered) + 1))
        if [num for num, _ in numbered] != expected_numbers:
            missing_parts = sorted(set(expected_numbers) - {num for num, _ in numbered})
            return _stop('needs_review', 'missing_input', [_issue(
                'missing_required_input', file='papers_part%d.json' % num,
                message='split paper files must be contiguous from part 1') for num in missing_parts])
        ordered_files = [name for _, name in numbered]
    else:
        return _stop('needs_review', 'missing_input', [_issue(
            'missing_required_input', file='papers.json',
            message='missing papers.json or papers_part1.json')])
    papers = []
    seen_ids = set()
    for file_name in ordered_files:
        doc = _parse_json_file(file_name, inputs[file_name], issues)
        if doc is None:
            continue
        raw_papers = doc.get('papers')
        if not isinstance(raw_papers, list):
            issues.append(_issue('invalid_paper_list', file=file_name,
                                 message='papers must be a list'))
            continue
        for index, record in enumerate(raw_papers):
            paper = _validate_paper(record, file_name, index, issues)
            if paper is None:
                continue
            if paper['paper_id'] in seen_ids:
                issues.append(_issue('duplicate_paper_id', file=file_name,
                                     paper_id=paper['paper_id'],
                                     message='duplicate paper_id across input files'))
                continue
            seen_ids.add(paper['paper_id'])
            papers.append(paper)
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    for paper in papers:
        if paper['duplicate_of'] and paper['duplicate_of'] not in seen_ids:
            issues.append(_issue('invalid_field', paper_id=paper['paper_id'], field='duplicate_of',
                                 message='duplicate_of references unknown paper_id: ' + paper['duplicate_of']))
        if paper['duplicate_of'] == paper['paper_id']:
            issues.append(_issue('invalid_field', paper_id=paper['paper_id'], field='duplicate_of',
                                 message='a paper cannot be a duplicate of itself'))
    if issues:
        return _stop('needs_review', 'invalid_input_schema', issues)
    decisions = []
    preview = []
    review_flags = []
    counts = {}
    for paper in papers:
        decision, reason, evidence, flags = _classify(paper, merged['min_year'], merged['max_year'])
        row = {'paper_id': paper['paper_id'], 'decision': decision,
               'reason_code': reason, 'evidence_sids': evidence}
        decisions.append(row)
        preview_row = {**row, 'title': paper['title']}
        if flags:
            preview_row['evidence_status'] = flags[0]
            review_flags.append({'paper_id': paper['paper_id'], 'flags': flags,
                                 'decision': decision, 'reason_code': reason})
        preview.append(preview_row)
        counts[decision] = counts.get(decision, 0) + 1
    output = {'decisions': decisions}
    validate_literature_output(output, papers, merged['min_year'], merged['max_year'])
    content = json.dumps(output, ensure_ascii=False, indent=2) + '\n'
    return {
        'status': 'completed', 'reason': '',
        'writes': {OUTPUT: content},
        'trace': [{'stage': 'validate', 'status': 'validated'},
                  {'stage': 'decide', 'papers': len(papers), 'by_decision': counts,
                   'review_flags': len(review_flags)},
                  {'stage': 'emit', 'path': OUTPUT, 'sha256': _sha256_json(output)}],
        'summary': {
            'template': FAMILY, 'papers': len(papers), 'by_decision': counts,
            'params': {'min_year': merged['min_year'], 'max_year': merged['max_year']},
            'protocol_version': version, 'preview': preview,
            'review_flags': review_flags,
            'executor': 'host_structured_fields',
            'output_sha256': _sha256_json(output),
        },
        'issues': [],
    }
