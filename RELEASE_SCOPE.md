# Release scope

The public repository is [JunyangLian/PauperAgent](https://github.com/JunyangLian/PauperAgent) and its default branch is `master`.

## Windows release 2026-12-20

The [release](https://github.com/JunyangLian/PauperAgent/releases/tag/release-2026-12-20) ships the tested Windows x64 build from `b12be4b`. The subsequent commit `db4bdba` changes only the smoke test tool and its regression tests. The release documentation and screenshot do not change the application.

| Artifact | SHA-256 |
|---|---|
| `PauperAgent-windows-x64.zip` | `a1175e7401f5cc2c4b32d7b484d542dd967e596f890f0041c369c914c2324dc2` |
| `PauperAgent.exe` | `407807637c69556705321244215d1546ce44e930f722afc3ad9969b8c486ba8c` |

The archive is 15,095,789 bytes. Keep the full extracted directory. The desktop build was tested offline, including three template families, approval recovery and window cleanup. The separate live check used the source Workbench on synthetic retail orders.

## Include in the public package

Code and docs:

- `README.md` — product entry points, offline demos, architecture and desktop repeat tasks.
- `docs/M5_CLOSEOUT.md` — model swap / rollback and historical live-sample scope.
- `docs/case-study-retail-after-sales.md` — output-protocol troubleshooting case study.
- `kernel/*_flow.py`, `kernel/repeatable.py`, `kernel/workflow_schema.py`, `kernel/workflow_routing.py` — executable flows and freeze/reuse runtime.
- `kernel/model_registry.py`, `kernel/model_resolution.py`, `kernel/role_router.py`, `kernel/model_probe.py` — model pool and per-role resolution.
- `kernel/teaching_assets.py`, `kernel/guard_rules.py`, `kernel/retail_admission.py`, `kernel/retail_samples.py`, `kernel/retail_demo_fixture.py` — teaching assets and host-owned admission.
- `pauper_agent/` — CLI, local Workbench entry and desktop launcher (`desktop.py`).
- `scripts/m5_model_swap_demo.py`, `scripts/verify_m5_transfer.py`, `scripts/run_retail_workflow_demo.py` — offline demos and verification.
- `scripts/goaltree_repeat_adapter.py` — benchmark adapter.
- `tests/test_*_flow.py`, `tests/test_repeatable.py`, `tests/test_repeat_hub.py`, `tests/test_m5_model_swap.py`, `tests/test_m5_business_replay.py` — targeted regressions.
- `assets/brand/pauperagent-banner.svg`, `kernel/web_assets/icons/goaltree.*` — original project mark; file names are kept for compatibility.
- `benchmarks/` — public manifests, fixtures and evidence referenced by docs.

## Exclude

- `.env`, `.env.*`, keys and any local provider configuration (already ignored).
- `artifacts/`, `.kernel/`, `.pico/`, `__pycache__/`, `.pytest_cache/`, `release/`, `validation/`, `dist/`, `build/`.
- Local model pools (`models.json`), raw model traces, private workspaces and raw validation runs.
- Personal interview/resume notes matched by `.gitignore`.

## Compatibility names kept on purpose

- `%LOCALAPPDATA%\GoalTree` — user data directory for saved workspaces, model pool and logs.
- `GOALTREE_*` environment variables, `.kernel/goaltree.sqlite3`, and data-file `schema_version` strings.
- Icon file names (`goaltree.svg/.png/.ico`) and script names such as `scripts/run_goaltree_demo.py`.

## Packaging

The Windows portable package is built from a clean checkout with `build_windows.ps1`
(PyInstaller onedir, spec `PauperAgent.spec`); `dist/GoalTree` and old build outputs are
never published from this repository. See `README.md` for download and complete-extraction
instructions.
