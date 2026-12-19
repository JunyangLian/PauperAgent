"""Review fix: runtime.json ownership and window close cleanup."""
import json
import os
import threading
import types
from pathlib import Path

from pauper_agent import desktop


def test_clear_runtime_only_removes_owned_state(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('APPDATA', str(tmp_path))
    path = desktop.runtime_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # another instance owns runtime.json -> must not be removed
    path.write_text(json.dumps({'pid': os.getpid() + 99999, 'port': 9999}), encoding='utf-8')
    desktop.clear_runtime()
    assert path.is_file()
    # this process owns it -> removed
    path.write_text(json.dumps({'pid': os.getpid(), 'port': 9999}), encoding='utf-8')
    desktop.clear_runtime()
    assert not path.exists()
    # corrupt file is left untouched rather than deleting unknown state
    path.write_text('{broken', encoding='utf-8')
    desktop.clear_runtime()
    assert path.is_file()


def test_open_workbench_registers_close_callback_and_min_size(monkeypatch):
    class ClosedEvent:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    window = types.SimpleNamespace(events=types.SimpleNamespace(closed=ClosedEvent()))
    created = {}

    def create_window(*args, **kwargs):
        created['args'] = args
        created['kwargs'] = kwargs
        return window

    def start():
        for handler in window.events.closed.handlers:
            handler()

    monkeypatch.setitem(__import__('sys').modules, 'webview',
                        types.SimpleNamespace(create_window=create_window, start=start))
    called = []
    desktop._open_workbench('http://127.0.0.1:1/', on_closed=lambda: called.append('closed'))
    assert called == ['closed']
    assert created['kwargs']['min_size'] == (960, 640)
    assert created['kwargs']['width'] == 1280 and created['kwargs']['height'] == 840


def test_run_app_window_shutdown_releases_port_and_clears_owned_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localapp'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'localapp'))
    (tmp_path / 'ws').mkdir()

    class FakeServer:
        def __init__(self):
            self.server_port = 8777
            self.shutting = threading.Event()
            self.closed = False
            self.shutdown_called = False

        def serve_forever(self):
            self.shutting.wait(5)

        def shutdown(self):
            self.shutdown_called = True
            self.shutting.set()

        def server_close(self):
            self.closed = True

    server = FakeServer()
    monkeypatch.setattr(desktop, 'build_app', lambda ws: types.SimpleNamespace(root=Path(ws)))
    monkeypatch.setattr(desktop, 'bind_server', lambda app, port: (server, 8777))
    observed = {}

    def fake_open(url, on_closed=None):
        observed['runtime_exists'] = desktop.runtime_path().is_file()
        observed['url'] = url
        on_closed()

    monkeypatch.setattr(desktop, '_open_workbench', fake_open)
    assert desktop._run_app_window(tmp_path / 'ws', 8777) == 0
    assert observed['runtime_exists'] is True
    assert observed['url'] == 'http://127.0.0.1:8777/'
    assert server.shutdown_called and server.closed
    assert not desktop.runtime_path().exists()


def test_window_close_does_not_delete_another_instances_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localapp'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'localapp'))
    (tmp_path / 'ws').mkdir()

    class FakeServer:
        server_port = 8777

        def serve_forever(self):
            pass

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(desktop, 'build_app', lambda ws: types.SimpleNamespace(root=Path(ws)))
    monkeypatch.setattr(desktop, 'bind_server', lambda app, port: (FakeServer(), 8777))

    def fake_open(url, on_closed=None):
        # another instance starts and overwrites runtime.json with its own pid
        desktop.runtime_path().write_text(json.dumps({'pid': os.getpid() + 12345, 'port': 8778}),
                                          encoding='utf-8')
        on_closed()

    monkeypatch.setattr(desktop, '_open_workbench', fake_open)
    desktop._run_app_window(tmp_path / 'ws', 8777)
    runtime = desktop.runtime_path()
    assert runtime.is_file()
    assert json.loads(runtime.read_text(encoding='utf-8'))['pid'] == os.getpid() + 12345
