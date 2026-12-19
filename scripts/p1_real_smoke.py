"""Optional manual smoke test for P1 with a real configured model pool.

This script is never run automatically by tests or builds. It makes real model
requests only when --confirm-real-calls is given, uses an isolated workspace and
model pool path, and keeps public synthetic orders only.

Data sent to the model:
- teaching demonstration order 554495 (built-in public fixture);
- independent replay cases and one batch on public-structure order 700001.

Expected request cap: <= 10 model HTTP calls per run
(teach <= 8: demo 1, rules 1, paired replay 4, optional teacher guidance 1 and
one guided retry 1; one batch run <= 2: Student + optional Teacher escalation).
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kernel.retail_samples import NEW_INPUTS  # noqa: E402
from kernel.web import RequestError, Workbench  # noqa: E402


def _wait_task(app, task_id, timeout=180.0):
    task = app.task(task_id)
    with task.condition:
        task.condition.wait_for(lambda: task.finished is not None or task.approval is not None, timeout=timeout)
    if task.approval:
        app.approve(task_id, task.approval['id'], True)
        with task.condition:
            task.condition.wait_for(lambda: task.finished is not None, timeout=timeout)
    return task.view()


def run(workspace: Path, models_path: Path, output_parent: str = 'deliveries'):
    workspace.mkdir(parents=True, exist_ok=True)
    inputs_dir = workspace / 'public_order_700001'
    if inputs_dir.exists():
        raise SystemExit('Refusing to overwrite existing input folder: ' + str(inputs_dir))
    inputs_dir.mkdir(parents=True)
    for name, text in NEW_INPUTS.items():
        (inputs_dir / name).write_text(text, encoding='utf-8')
    app = Workbench(workspace, harness_profile='workbench', shell_backend='host',
                    workflow_offline=False, models_path=models_path)
    baseline_check = app.student_check_baseline({})
    taught = app.teach_workflow({'family': 'retail_after_sales', 'case_id': 'retail_teach_refund'})
    candidate = taught['candidate']
    published = app.publish_candidate(candidate['id'], {
        'candidate_sha256': candidate['candidate_sha256'],
        'acceptance_sha256': candidate['acceptance_sha256'],
    })
    workflow = published['workflow']
    request_id = 'p1-real-smoke-' + str(int(time.time()))
    view = app.submit({
        'prompt': 'P1 real smoke: process public synthetic order 700001',
        'policy': 'ask',
        'workflow': {'name': workflow['name'], 'version': workflow['version'],
                     'sha256': workflow['sha256'], 'input_dir': 'public_order_700001',
                     'auto_delivery': True, 'output_parent': output_parent,
                     'request_id': request_id},
        'adaptive_routing': False,
    })
    finished = _wait_task(app, view['id'])
    summary = finished.get('workflow_summary') or {}
    return {
        'workspace': str(workspace),
        'student_check': {'has_baseline': baseline_check.get('has_baseline'),
                          'recommended': baseline_check.get('recommended'),
                          'passed': baseline_check.get('passed')},
        'rules_acceptance_passed': (taught.get('acceptance') or {}).get('passed'),
        'student_replay_passed': ((taught.get('student_replay') or {}).get('summary') or {}).get('passed'),
        'student_replay_summary': (taught.get('student_replay') or {}).get('summary'),
        'candidate_id': candidate['id'],
        'published_workflow': workflow,
        'task_id': finished.get('id'),
        'task_status': finished.get('status'),
        'output_path': summary.get('output_path'),
        'delivery': summary.get('delivery'),
        'escalation': summary.get('escalation'),
        'counts': summary.get('counts'),
        'model_calls': summary.get('model_calls'),
        'model_source': ((taught.get('student_binding') or {})),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='P1 optional real-model smoke test')
    parser.add_argument('--workspace', required=True, type=Path, help='New or empty isolated workspace folder')
    parser.add_argument('--models', required=True, type=Path, help='Isolated models.json (do not point at real user data)')
    parser.add_argument('--output-parent', default='deliveries')
    parser.add_argument('--confirm-real-calls', action='store_true',
                        help='Required acknowledgement that this sends real model requests (<=10 calls)')
    args = parser.parse_args(argv)
    if not args.confirm_real_calls:
        print('Refused: pass --confirm-real-calls to allow real model requests (cap <= 10 HTTP calls).')
        return 2
    if not args.models.is_file():
        print('Missing isolated models file: ' + str(args.models))
        return 2
    try:
        result = run(args.workspace, args.models, args.output_parent)
    except RequestError as exc:
        print('Blocked by product gate: ' + str(exc))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
