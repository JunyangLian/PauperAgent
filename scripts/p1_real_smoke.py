"""Optional manual smoke test for P1 with a real configured model pool.

Never run automatically. Real model requests happen only with --confirm-real-calls,
an isolated workspace and an isolated model pool path. Public synthetic orders only.

Scope note: teaching/demo uses order 554495 and independent replay/final batch use
order 700001. Passing means this same-example chain passed independently verified
checks; it is NOT a new-order migration claim.

Budget: hard cap 10 model client requests total (baseline calibration, teaching demo,
rule learning, paired replay, optional one-shot guidance/retry, and execution).
The 11th request is refused before any HTTP call is made.

Security/approval: auto-approval is limited to a public test workspace that is
fresh/empty or contains only app state (`.kernel`) with an existing public baseline.
Any other existing workspace content is refused rather than reused.
"""
import argparse
import contextlib
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kernel.retail_samples import NEW_INPUTS  # noqa: E402
from kernel.web import RequestError, Workbench  # noqa: E402

REQUEST_LIMIT = 10
OUTPUT_NAME = 'after_sales_review.json'
PUBLIC_SCOPE = 'public_order_700001_same_example_chain_only_not_new_order_migration'


class SmokeFailure(RuntimeError):
    def __init__(self, reasons, report=None):
        self.reasons = [str(reason) for reason in (reasons or ['smoke_failed'])]
        self.report = report or {}
        super().__init__('; '.join(self.reasons))


class ModelBudgetExceeded(RuntimeError):
    pass


class ModelBudget:
    def __init__(self, limit=REQUEST_LIMIT):
        self.limit = int(limit)
        self.used = 0
        self.blocked = 0
        self.calls = []
        self.retry_controlled = []
        self.uncontrolled_retry_models = []

    def before_request(self):
        if self.uncontrolled_retry_models:
            self.blocked += 1
            raise ModelBudgetExceeded('client_internal_retry_not_controllable')
        if self.used >= self.limit:
            self.blocked += 1
            raise ModelBudgetExceeded('model_request_budget_exceeded: limit %d reached' % self.limit)
        self.used += 1

    def record_call(self, *, role, registry_id, requested_model, response_model,
                    duration_ms, input_tokens=None, output_tokens=None, error=''):
        self.calls.append({
            'role': str(role or ''),
            'registry_id': str(registry_id or ''),
            'requested_model': str(requested_model or ''),
            'response_model': str(response_model or ''),
            'duration_ms': int(duration_ms or 0),
            'input_tokens': input_tokens if isinstance(input_tokens, int) else None,
            'output_tokens': output_tokens if isinstance(output_tokens, int) else None,
            **({'error': error} if error else {}),
        })

    @property
    def remaining(self):
        return max(0, self.limit - self.used)

    def as_dict(self):
        return {'limit': self.limit, 'used': self.used, 'blocked_attempts': self.blocked,
                'remaining': self.remaining,
                'client_retry_control': {
                    'internal_transport_retries_disabled': bool(self.retry_controlled),
                    'controlled_client_classes': sorted(set(self.retry_controlled)),
                    'uncontrolled_client_classes': sorted(set(self.uncontrolled_retry_models)),
                }}


class BudgetedClient:
    """Count every model client request before delegating to the real client."""

    def __init__(self, inner, budget, role='', registry_id=''):
        object.__setattr__(self, '_inner', inner)
        object.__setattr__(self, '_budget', budget)
        object.__setattr__(self, '_role', str(role or ''))
        object.__setattr__(self, '_registry_id', str(registry_id or ''))

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __setattr__(self, name, value):
        if name in {'_inner', '_budget', '_role', '_registry_id'}:
            object.__setattr__(self, name, value)
        else:
            setattr(self._inner, name, value)

    def _call(self, method, *args, **kwargs):
        self._budget.before_request()
        started = time.monotonic()
        try:
            result = getattr(self._inner, method)(*args, **kwargs)
        except Exception as exc:
            self._budget.record_call(role=self._role, registry_id=self._registry_id,
                                     requested_model=str(getattr(self._inner, 'model', '') or ''),
                                     response_model='', duration_ms=int((time.monotonic() - started) * 1000),
                                     error=type(exc).__name__)
            raise
        metadata = getattr(self._inner, 'last_completion_metadata', None) or {}
        self._budget.record_call(
            role=self._role, registry_id=self._registry_id,
            requested_model=str(getattr(self._inner, 'model', '') or ''),
            response_model=str(metadata.get('response_model') or ''),
            duration_ms=int((time.monotonic() - started) * 1000),
            input_tokens=metadata.get('input_tokens'),
            output_tokens=metadata.get('output_tokens'),
        )
        return result

    def complete(self, *args, **kwargs):
        return self._call('complete', *args, **kwargs)

    def chat_messages(self, *args, **kwargs):
        return self._call('chat_messages', *args, **kwargs)

    def chat(self, *args, **kwargs):
        if hasattr(self._inner, 'chat'):
            return self._call('chat', *args, **kwargs)
        return self._call('complete', *args, **kwargs)


@contextlib.contextmanager
def _budget_guard(limit):
    import kernel.model_resolution as resolution
    budget = ModelBudget(limit)
    original = resolution.build_client_for_deployment

    def wrapped(*args, **kwargs):
        client = original(*args, **kwargs)
        rid_arg = args[1] if len(args) > 1 else kwargs.get('registry_id_or_view')
        role_arg = args[2] if len(args) > 2 else kwargs.get('role', '')
        if isinstance(rid_arg, dict):
            rid = rid_arg.get('selected') or rid_arg.get('registry_id') or ''
        else:
            rid = rid_arg or ''
        class_name = type(client).__name__
        if hasattr(client, 'max_transport_attempts'):
            client.max_transport_attempts = 1
            budget.retry_controlled.append(class_name)
        elif class_name == 'AnthropicCompatibleModelClient':
            # This client hardcodes three transport attempts and has no switch.
            budget.uncontrolled_retry_models.append(class_name)
        return BudgetedClient(client, budget, role=role_arg, registry_id=rid)

    resolution.build_client_for_deployment = wrapped
    try:
        yield budget
    finally:
        resolution.build_client_for_deployment = original


def expected_reviews():
    """Host-owned expected deliverable for public synthetic order 700001."""
    return {
        'M1#A': {
            'order_id': '700001', 'line_no': 1, 'sku': 'A', 'decision': 'refund',
            'quantity': 2, 'refund_pence': 200, 'policy_version': 'v1',
            'reason': 'within_policy',
            'evidence': ['messages.json:M1', 'orders.json:700001:1', 'policy.json:v1'],
        },
        'M2#B': {
            'order_id': '700001', 'line_no': 0, 'sku': 'B', 'decision': 'hold',
            'quantity': 0, 'refund_pence': 0, 'policy_version': 'v1',
            'reason': 'ambiguous_order_line',
            'evidence': ['messages.json:M2', 'orders.json:700001:2',
                         'orders.json:700001:3', 'policy.json:v1'],
        },
    }


def _review_differences(actual, target):
    if not isinstance(actual, dict):
        return ['reviews_not_object']
    errors = [] if actual.keys() == target.keys() else ['record_ids']
    for key, fields in sorted(target.items()):
        row = actual.get(key)
        if not isinstance(row, dict):
            errors.append(key + ':missing')
            continue
        if row.keys() != fields.keys():
            errors.append(key + '.fields')
        for field, value in fields.items():
            if type(row.get(field)) is not type(value) or row.get(field) != value:
                errors.append('%s.%s' % (key, field))
    for key in sorted(set(actual) - set(target)):
        errors.append('unexpected:' + str(key))
    return errors


def _safe_existing_workspace(workspace):
    """Classify an existing workspace without reading user file content."""
    entries = sorted(path.name for path in workspace.iterdir())
    if not entries:
        return 'fresh', []
    if entries == ['.kernel'] and (workspace / '.kernel').is_dir():
        baseline_dir = workspace / '.kernel' / 'workflows' / 'retail-after-sales-baseline'
        if baseline_dir.is_dir() and any(baseline_dir.glob('v*.json')):
            return 'existing_baseline', []
        return 'refused', ['workspace_has_existing_app_state_without_public_baseline']
    return 'refused', ['workspace_not_empty']


def _wait_task(app, task_id, timeout=180.0):
    task = app.task(task_id)
    with task.condition:
        task.condition.wait_for(lambda: task.finished is not None or task.approval is not None, timeout=timeout)
    approved_kind = ''
    if task.approval:
        approval = task.approval
        approved_kind = str(approval.get('name') or '')
        args = approval.get('args') or {}
        path = str(args.get('path') or '') if isinstance(args, dict) else ''
        if approved_kind != 'write_file' or not path or path.startswith(('/', '\\')) or '..' in Path(path).parts:
            app.approve(task_id, approval['id'], False)
        else:
            app.approve(task_id, approval['id'], True)
        with task.condition:
            task.condition.wait_for(lambda: task.finished is not None, timeout=timeout)
    return task.view(), approved_kind


def _requires_budget(budget, needed, stage, report):
    if budget.remaining < needed:
        reasons = ['model_request_budget_insufficient_before_' + stage + ':need=%d,remaining=%d'
                   % (needed, budget.remaining)]
        report['reasons'] = reasons
        raise SmokeFailure(reasons, report)


def _add_issue(issues, code):
    if code not in issues:
        issues.append(code)


def _acceptance_checks(finished, taught, published, workspace, output_parent):
    """Independent business, workflow, deployment and call-source verification."""
    issues = []
    summary = finished.get('workflow_summary') or {}
    workflow = published.get('workflow') or {}
    binding = taught.get('student_binding') or {}
    replay = taught.get('student_replay') or {}
    replay_summary = replay.get('summary') or {}
    details = {'workflow': {}, 'deployment': {}, 'calls': {}, 'deliverable': {}}

    # 1. workflow identity and binding
    if finished.get('status') != 'completed':
        issues.append('task_not_completed:' + str(finished.get('status')))
    if summary.get('status') != 'completed':
        issues.append('summary_not_completed:' + str(summary.get('status')))
    expected_wf = (workflow.get('name'), workflow.get('version'), workflow.get('sha256'))
    actual_wf = (summary.get('name'), summary.get('version'), summary.get('sha256'))
    details['workflow'] = {'expected': expected_wf, 'actual': actual_wf}
    if actual_wf != expected_wf:
        issues.append('workflow_identity_mismatch')
    try:
        from kernel.repeatable import WorkflowStore
        frozen = WorkflowStore(workspace).load(workflow['name'], workflow['version'])
        details['workflow']['frozen_sha256'] = frozen.get('sha256')
        if frozen.get('sha256') != workflow.get('sha256'):
            issues.append('frozen_workflow_hash_changed')
    except Exception:  # noqa: BLE001 - missing frozen artifact is a failed acceptance
        issues.append('frozen_workflow_unavailable')
    if (taught.get('acceptance') or {}).get('passed') is not True:
        issues.append('rules_acceptance_not_passed')
    if replay_summary.get('passed') is not True:
        issues.append('student_replay_not_passed')
    if replay.get('binding') != binding:
        issues.append('replay_binding_mismatch')

    # 2. deployment / call source / takeover status
    if binding.get('model_source') != 'model_pool' or binding.get('simulated') is not False:
        issues.append('student_binding_not_real_model_pool')
    rid = str(binding.get('student_registry_id') or '')
    smodel = str(binding.get('student_model') or '')
    sfp = str(binding.get('student_deployment_fingerprint') or '')
    role_decision = summary.get('role_decision') or {}
    s_dec = ((role_decision.get('decisions') or {}).get('student') or {})
    selected_meta = s_dec.get('selected_meta') or {}
    details['deployment'] = {
        'student_registry_id': rid, 'student_model': smodel,
        'deployment_fingerprint_prefix': sfp[:12],
        'task_selected': s_dec.get('selected'),
        'task_selected_model': selected_meta.get('model_id'),
        'task_fingerprint_prefix': str(selected_meta.get('deployment_fingerprint') or '')[:12],
    }
    if not rid or not smodel or not sfp:
        issues.append('student_binding_incomplete')
    if str(s_dec.get('selected') or '') != rid:
        issues.append('deployment_registry_mismatch')
    if str(selected_meta.get('model_id') or '') != smodel:
        issues.append('deployment_model_mismatch')
    if str(selected_meta.get('deployment_fingerprint') or '') != sfp:
        issues.append('deployment_fingerprint_mismatch')

    counts = summary.get('counts') or {}
    escalation = summary.get('escalation') or {}
    calls = summary.get('calls') or []
    model_calls = [call for call in calls
                   if str(call.get('model') or '') not in {'', 'offline', 'host:guard'}
                   and not str(call.get('model') or '').startswith(('engine:', 'host:', 'scripted'))]
    details['calls'] = {
        'counts': counts, 'escalation': escalation,
        'model_calls': [{key: call.get(key) for key in ('stage', 'role', 'model', 'requested_model', 'response_model')}
                        for call in model_calls],
    }
    if counts.get('simulated_responses', 0) != 0:
        _add_issue(issues, 'simulated_call_recorded')
    if counts.get('model_calls', 0) < 1 or counts.get('student_calls', 0) < 1:
        _add_issue(issues, 'missing_student_model_call')
    if counts.get('teacher_calls', 0) != 0 or counts.get('reviewer_calls', 0) != 0:
        _add_issue(issues, 'unexpected_takeover')
    if escalation.get('used') is True or counts.get('escalations', 0) != 0:
        _add_issue(issues, 'unexpected_takeover')
    if not calls:
        _add_issue(issues, 'missing_call_records')
    if not model_calls:
        _add_issue(issues, 'call_source_not_real_model')
    final_identity = {'expected_model': smodel, 'calls': details['calls']['model_calls'],
                      'missing_response_ids': [], 'mismatches': [], 'verified': False}
    for call in model_calls:
        role = str(call.get('role') or '')
        requested = str(call.get('requested_model') or call.get('model') or '')
        response = str(call.get('response_model') or '')
        stage = str(call.get('stage') or role or 'call')
        if role in {'worker', 'student'}:
            if not requested:
                _add_issue(issues, 'call_request_model_missing')
                final_identity['mismatches'].append(stage)
            elif requested != smodel:
                _add_issue(issues, 'call_request_model_mismatch')
                final_identity['mismatches'].append(stage)
            if not response:
                final_identity['missing_response_ids'].append(stage)
                _add_issue(issues, 'response_model_missing')
            elif response != requested or response != smodel:
                final_identity['mismatches'].append(stage)
                _add_issue(issues, 'response_model_mismatch')
        elif role in {'teacher', 'reviewer'}:
            _add_issue(issues, 'unexpected_takeover')
        else:
            _add_issue(issues, 'call_role_mismatch')
    final_identity['verified'] = bool(
        model_calls and not final_identity['missing_response_ids'] and not final_identity['mismatches']
        and all(str(call.get('role') or '') in {'worker', 'student'} for call in model_calls))

    # teacher three-stage identity from existing teach calls (no extra model calls)
    teacher_calls = taught.get('calls') or []
    teacher_stages = []
    for call in teacher_calls:
        if isinstance(call, dict):
            teacher_stages.append({key: call.get(key) for key in (
                'stage', 'status', 'requested_model', 'response_model',
                'duration_ms', 'input_tokens', 'output_tokens')})
    expected_teacher = ''
    roles_info = taught.get('roles')
    if isinstance(roles_info, dict):
        expected_teacher = str(roles_info.get('teacher') or '')
    if not expected_teacher:
        teacher_dec = (((taught.get('role_decision') or {}).get('decisions') or {}).get('teacher') or {})
        expected_teacher = str((teacher_dec.get('selected_meta') or {}).get('model_id') or '')
    teacher_identity = {
        'expected_model': expected_teacher, 'stages': teacher_stages,
        'missing_stages': [], 'missing_response_ids': [], 'mismatches': [], 'verified': False,
    }
    by_stage = {str(item.get('stage') or ''): item for item in teacher_stages}
    for stage in ('retail_demo', 'learn', 'retail_replay'):
        record = by_stage.get(stage)
        if record is None:
            teacher_identity['missing_stages'].append(stage)
            _add_issue(issues, 'teacher_stage_missing:' + stage)
            continue
        requested = str(record.get('requested_model') or '')
        response = str(record.get('response_model') or '')
        if not requested:
            teacher_identity['mismatches'].append(stage)
            _add_issue(issues, 'teacher_request_model_missing:' + stage)
        elif expected_teacher and requested != expected_teacher:
            teacher_identity['mismatches'].append(stage)
            _add_issue(issues, 'teacher_request_model_mismatch:' + stage)
        if not response:
            teacher_identity['missing_response_ids'].append(stage)
            _add_issue(issues, 'teacher_response_model_missing:' + stage)
        elif (requested and response != requested) or (expected_teacher and response != expected_teacher):
            teacher_identity['mismatches'].append(stage)
            _add_issue(issues, 'teacher_response_model_mismatch:' + stage)
    teacher_identity['verified'] = bool(
        not teacher_identity['missing_stages'] and not teacher_identity['missing_response_ids']
        and not teacher_identity['mismatches'])
    details['identity'] = {'teacher': teacher_identity, 'final_business': final_identity}

    # 3. write delivery and actual on-disk deliverable
    delivery = summary.get('delivery') or {}
    out_rel = str(summary.get('output_path') or '')
    details['deliverable'] = {'output_path': out_rel, 'delivery': delivery, 'output_valid': False}
    if delivery.get('written') != 1 or delivery.get('conflicts', 0) != 0 or \
            delivery.get('rejected', 0) != 0 or delivery.get('failed', 0) != 0:
        _add_issue(issues, 'write_delivery_failed')
    if not out_rel:
        _add_issue(issues, 'missing_output_path')
    else:
        rel_path = Path(out_rel)
        if rel_path.is_absolute() or '..' in rel_path.parts or rel_path.parts[:1] != (output_parent,):
            _add_issue(issues, 'output_path_outside_expected_parent')
        target = workspace / rel_path
        if target.is_symlink() or not target.is_file():
            _add_issue(issues, 'output_file_missing')
        else:
            try:
                raw = target.read_bytes()
            except OSError:
                raw = None
                _add_issue(issues, 'output_file_unreadable')
            if raw is not None:
                details['deliverable']['sha256'] = hashlib.sha256(raw).hexdigest()
                parsed_ok = False
                try:
                    parsed = json.loads(raw.decode('utf-8'))
                    parsed_ok = True
                except (ValueError, UnicodeError):
                    _add_issue(issues, 'output_invalid_json')
                    parsed = None
                if parsed_ok:
                    if not isinstance(parsed, dict):
                        _add_issue(issues, 'output_not_object')
                    elif 'reviews' not in parsed:
                        _add_issue(issues, 'output_missing_reviews')
                    else:
                        actual = parsed.get('reviews')
                        if not isinstance(actual, dict):
                            _add_issue(issues, 'output_invalid_reviews_type')
                        else:
                            differences = _review_differences(actual, expected_reviews())
                            details['deliverable']['differences'] = differences
                            for item in differences:
                                _add_issue(issues, 'business_mismatch:' + item)
                            details['deliverable']['output_valid'] = not differences
    return issues, details


def _write_report(path, report):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError:
        pass


def run(workspace: Path, models_path: Path, output_parent: str = 'deliveries', *,
        report_path: Path = None, request_limit: int = REQUEST_LIMIT):
    workspace = Path(workspace).resolve()
    report_file = Path(report_path) if report_path else workspace / 'p1_smoke_report.json'
    report = {
        'ok': False, 'scope': PUBLIC_SCOPE, 'workspace': str(workspace),
        'request_budget': {'limit': int(request_limit), 'used': 0, 'blocked_attempts': 0},
        'stages': {}, 'acceptance': {}, 'reasons': [],
    }
    if workspace.exists():
        if not workspace.is_dir():
            report['reasons'] = ['workspace_not_directory']
            raise SmokeFailure(report['reasons'], report)
        mode, problems = _safe_existing_workspace(workspace)
        if problems:
            report['reasons'] = problems + ['existing workspace reuse refused; use a fresh empty folder']
            raise SmokeFailure(report['reasons'], report)
        report['workspace_mode'] = mode
    else:
        workspace.mkdir(parents=True, exist_ok=True)
        report['workspace_mode'] = 'fresh'
    inputs_dir = workspace / 'public_order_700001'
    if inputs_dir.exists():
        report['reasons'] = ['input_folder_exists_reuse_refused']
        raise SmokeFailure(report['reasons'], report)
    report['stages']['workspace'] = {
        'mode': report['workspace_mode'],
        'auto_approval_scope': 'public_synthetic_test_workspace_only',
    }
    replay_budget_calls = []
    with _budget_guard(request_limit) as budget:
        try:
            inputs_dir.mkdir(parents=True)
            for name, text in NEW_INPUTS.items():
                (inputs_dir / name).write_text(text, encoding='utf-8')
            app = Workbench(workspace, harness_profile='workbench', shell_backend='host',
                            workflow_offline=False, models_path=models_path)

            # baseline calibration (only when a baseline exists)
            baseline_exists = (workspace / '.kernel' / 'workflows' /
                               'retail-after-sales-baseline').is_dir()
            if baseline_exists:
                _requires_budget(budget, 2, 'baseline_check', report)
            baseline_check = app.student_check_baseline({})
            report['stages']['baseline_check'] = {
                'has_baseline': baseline_check.get('has_baseline'),
                'recommended': baseline_check.get('recommended'),
                'passed': baseline_check.get('passed'),
                'replay_summary': ((baseline_check.get('student_replay') or {}).get('summary') or {}),
            }
            if budget.blocked:
                raise ModelBudgetExceeded('model_request_budget_exceeded during baseline check')

            _requires_budget(budget, 6, 'teach', report)
            taught = app.teach_workflow({'family': 'retail_after_sales',
                                         'case_id': 'retail_teach_refund'})
            replay_summary = (taught.get('student_replay') or {}).get('summary') or {}
            report['stages']['teach'] = {
                'rules_acceptance_passed': (taught.get('acceptance') or {}).get('passed'),
                'student_replay': {key: replay_summary.get(key) for key in (
                    'passed', 'candidate_passed_cases', 'total', 'fixes', 'regressions',
                    'severe_false_approvals', 'omissions', 'improvement_text',
                    'development_replay', 'insufficient_evidence', 'verdict_text')},
                'student_binding': taught.get('student_binding'),
                'candidate_id': (taught.get('candidate') or {}).get('id'),
                'teacher_calls': [{key: call.get(key) for key in (
                    'stage', 'status', 'requested_model', 'response_model',
                    'duration_ms', 'input_tokens', 'output_tokens')}
                    for call in (taught.get('calls') or []) if isinstance(call, dict)],
            }
            if budget.blocked:
                raise ModelBudgetExceeded('model_request_budget_exceeded during teach')
            if (taught.get('acceptance') or {}).get('passed') is not True:
                raise SmokeFailure(['rules_acceptance_not_passed'], report)
            if replay_summary.get('passed') is not True:
                raise SmokeFailure(['student_replay_not_passed'], report)
            candidate = taught['candidate']
            published = app.publish_candidate(candidate['id'], {
                'candidate_sha256': candidate['candidate_sha256'],
                'acceptance_sha256': candidate['acceptance_sha256'],
            })
            workflow = published['workflow']
            report['stages']['publish'] = {
                'workflow': {'name': workflow['name'], 'version': workflow['version'],
                             'sha256': workflow['sha256']}}
            replay_budget_calls = [dict(call) for call in budget.calls
                                   if call.get('role') == 'student']
            _requires_budget(budget, 1, 'execute', report)
            request_id = 'p1-smoke-%d' % int(time.time() * 1000)
            view = app.submit({
                'prompt': 'P1 public smoke: process synthetic order 700001',
                'policy': 'ask',
                'workflow': {'name': workflow['name'], 'version': workflow['version'],
                             'sha256': workflow['sha256'], 'input_dir': 'public_order_700001',
                             'auto_delivery': True, 'output_parent': output_parent,
                             'request_id': request_id},
                'adaptive_routing': False,
            })
            finished, approved = _wait_task(app, view['id'])
            report['stages']['execute'] = {
                'task_id': finished.get('id'), 'status': finished.get('status'),
                'approved_operation': approved,
                'workflow_summary_status': (finished.get('workflow_summary') or {}).get('status'),
                'error': finished.get('error') or '',
            }
            if budget.blocked:
                raise ModelBudgetExceeded('model_request_budget_exceeded during execute')
        except ModelBudgetExceeded:
            report['request_budget'] = budget.as_dict()
            report['reasons'] = ['model_request_budget_exceeded']
            _write_report(report_file, report)
            raise SmokeFailure(report['reasons'], report)
        except RequestError as exc:
            text = str(exc)
            report['request_budget'] = budget.as_dict()
            if 'model_request_budget_exceeded' in text or budget.blocked:
                report['reasons'] = ['model_request_budget_exceeded']
                report['stages']['product_gate'] = {'error': text[:300]}
            else:
                report['reasons'] = ['product_gate_blocked']
                report['stages']['product_gate'] = {'error': text[:300]}
            _write_report(report_file, report)
            raise SmokeFailure(report['reasons'], report) from exc
        finally:
            report['request_budget'] = budget.as_dict()
    issues, details = _acceptance_checks(finished, taught, published, workspace, output_parent)
    summary_out = finished.get('workflow_summary') or {}
    binding = taught.get('student_binding') or {}
    smodel = str(binding.get('student_model') or '')
    replay_info = {'expected_model': smodel, 'calls': list(replay_budget_calls),
                   'missing_response_ids': [], 'mismatches': [], 'verified': False}
    for index, call in enumerate(replay_budget_calls):
        requested = str(call.get('requested_model') or '')
        response = str(call.get('response_model') or '')
        if requested != smodel:
            replay_info['mismatches'].append('call_%d_request' % (index + 1))
            _add_issue(issues, 'student_replay_request_model_mismatch')
        if not response:
            replay_info['missing_response_ids'].append('call_%d' % (index + 1))
            _add_issue(issues, 'student_replay_response_model_missing')
        elif response != smodel or response != requested:
            replay_info['mismatches'].append('call_%d_response' % (index + 1))
            _add_issue(issues, 'student_replay_response_model_mismatch')
    replay_info['verified'] = bool(replay_budget_calls and not replay_info['missing_response_ids']
                                   and not replay_info['mismatches'])
    if not replay_budget_calls:
        _add_issue(issues, 'student_replay_calls_missing')
    identity = details.setdefault('identity', {})
    identity['student_replay'] = replay_info
    identity['identity_verified'] = bool(
        (identity.get('teacher') or {}).get('verified')
        and (identity.get('final_business') or {}).get('verified')
        and replay_info['verified'])
    identity['verification_note'] = (
        'verified: recorded requested and response model IDs matched expected deployments'
        if identity['identity_verified'] else
        'not_verified: missing or mismatched response IDs; see components')
    report['identity'] = identity
    report.update({
        'task_id': finished.get('id'),
        'task_status': finished.get('status'),
        'output_path': summary_out.get('output_path'),
        'delivery': summary_out.get('delivery'),
        'counts': summary_out.get('counts'),
        'escalation': summary_out.get('escalation'),
        'model_source': binding,
    })
    report['acceptance'] = {'passed': not issues, 'details': details}
    if issues:
        report['reasons'] = issues
        report['ok'] = False
        _write_report(report_file, report)
        raise SmokeFailure(issues, report)
    report['ok'] = True
    report['reasons'] = []
    _write_report(report_file, report)
    report['report_path'] = str(report_file)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='P1 optional real-model smoke test (hard cap 10 requests)')
    parser.add_argument('--workspace', required=True, type=Path,
                        help='Isolated new/empty workspace; only app-state .kernel baseline may be reused')
    parser.add_argument('--models', required=True, type=Path,
                        help='Isolated models.json (do not point at real user data)')
    parser.add_argument('--output-parent', default='deliveries')
    parser.add_argument('--report', type=Path, help='Optional sanitized report path (default: <workspace>/p1_smoke_report.json)')
    parser.add_argument('--confirm-real-calls', action='store_true',
                        help='Required acknowledgement that this sends real model requests (hard cap <=10)')
    args = parser.parse_args(argv)
    if not args.confirm_real_calls:
        print('Refused: pass --confirm-real-calls to allow real model requests (hard cap <= 10 HTTP calls).')
        return 2
    if not args.models.is_file():
        print('Missing isolated models file: ' + str(args.models))
        return 2
    try:
        result = run(args.workspace, args.models, args.output_parent, report_path=args.report)
    except SmokeFailure as exc:
        payload = dict(exc.report or {})
        payload['ok'] = False
        payload['reasons'] = exc.reasons
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
