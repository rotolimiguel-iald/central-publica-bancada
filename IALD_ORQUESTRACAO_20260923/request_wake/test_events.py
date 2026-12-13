from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import threading
import tempfile
import uuid
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
import wake_on_request as w

def insert(db, stage="awaiting_dispatch", bound=True):
    job, request = str(uuid.uuid4()), str(uuid.uuid4())
    db.execute("INSERT INTO coordination_jobs VALUES(?,?,?,1,CURRENT_TIMESTAMP)", (job, request, stage))
    if bound:
        db.execute("INSERT INTO queue_activity_bindings VALUES(?,'coord')",(job,))
    return job

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    inbox = root / "inbox"
    kimi_orders = root / "kimi-orders"
    inbox.mkdir()
    kimi_orders.mkdir()
    queue, ledger = inbox / "tasks.sqlite3", root / "wake.sqlite3"
    with closing(sqlite3.connect(queue)) as db:
        db.executescript("CREATE TABLE coordination_jobs(id,request_id,stage,activity_version,created_at);CREATE TABLE queue_activity_bindings(entity_id,kind);")
        with db:
            old = insert(db)
        assert w.initialize(queue, ledger) == 1
        try:
            w.initialize(queue, ledger)
        except ValueError:
            pass
        else:
            raise AssertionError("baseline replaced")
        sent = []
        ready, received = threading.Event(), threading.Event()
        kimi_received = threading.Event()
        kimi_scans = []
        def capture(job):
            sent.append(job)
            received.set()
            return "fixture"
        def scan_kimi():
            kimi_scans.append(len(kimi_scans) + 1)
            if len(kimi_scans) > 1:
                kimi_received.set()
        with ThreadPoolExecutor(1) as pool:
            stop = threading.Event()
            future = pool.submit(
                w.listen,
                queue,
                ledger,
                send=capture,
                kimi_orders=kimi_orders,
                scan_kimi=scan_kimi,
                on_ready=ready.set,
                after_scan=stop.is_set,
            )
            try:
                assert ready.wait(5)
                staged = kimi_orders / ".ORDEM-002.tmp"
                staged.write_text("fixture", encoding="utf-8")
                staged.replace(kimi_orders / "ORDEM-002-fixture.md")
                assert kimi_received.wait(5)
                with db:
                    insert(db, stage="completed")
                    new_job = insert(db, bound=False)
                assert not received.wait(0.3)
                rolled = insert(db)
                db.rollback()
                with db:
                    db.execute("INSERT INTO queue_activity_bindings VALUES(?,'coord')",(new_job,))
                assert received.wait(5) and sent == [new_job]
            finally:
                stop.set()
                (inbox/"stop-fixture").touch()
                future.result(timeout=5)
        with db:
            second=insert(db)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _:w.scan(queue,ledger,capture),range(2)))
        w.scan(queue, ledger, capture)
        assert sent==[new_job,second]
        with db:
            uncertain=insert(db)
        def interrupted(_):
            raise InterruptedError()
        try:
            w.scan(queue,ledger,interrupted)
        except InterruptedError:
            pass
        w.scan(queue,ledger,capture)
        assert uncertain not in sent
    with patch.object(subprocess,"run") as run:
        for rc, stderr, expected in [(0,b"","queued"),(0,b"failed to resume","queued_with_warning"),(3,b"bad","cli_error_3_check_before_retry")]:
            run.return_value=SimpleNamespace(returncode=rc,stderr=stderr)
            assert w.notify(second)==expected
            command=run.call_args.args[0]
            assert command[2:4]==["--thread",w.THREAD] and command[-1]=="--resume" and second in command[-2]
        run.side_effect=subprocess.TimeoutExpired("fixture",45)
        assert w.notify(second)=="delivery_uncertain"

    payload = {
        "protocol": "gestao-kimi-dispatch/v1",
        "dispatch_id": "1" * 64,
        "order_id": "ORDEM-002",
        "revision": 3,
        "order_sha256": "2" * 64,
        "action": "continuar_pedra_91",
        "module": "ACorrecaoDaEscalonadora",
        "action_version": "fixture",
        "preflight_sha256": "3" * 64,
    }
    config = {
        "enabled": True,
        "kimi_autostart_enabled": True,
        "kimi_thread": "00000000-0000-0000-0000-000000000002",
    }
    with patch.object(w, "transport_config", return_value=config), patch.object(subprocess, "run") as run:
        run.return_value = SimpleNamespace(returncode=0, stderr=b"")
        receipt = w.notify_kimi(payload)
        assert receipt == {
            "dispatch_id": payload["dispatch_id"],
            "status": "queued",
            "thread": config["kimi_thread"],
        }
        command = run.call_args.args[0]
        assert command[2:4] == ["--thread", config["kimi_thread"]]
        message = command[-2]
        assert payload["order_id"] in message and payload["order_sha256"] in message
        assert payload["preflight_sha256"] in message and "corpo secreto" not in message

        handler_payload = {
            "protocol": "gestao-kimi-handler-dispatch/v1",
            "dispatch_id": "4" * 64,
            "order_id": "ORDEM-003",
            "revision": 1,
            "order_sha256": "5" * 64,
            "action": "acao_nova",
            "module": "ModuloNovo",
        }
        handler_receipt = w.notify_kimi(handler_payload)
        assert handler_receipt["dispatch_id"] == handler_payload["dispatch_id"]
        handler_message = run.call_args.args[0][-2]
        assert "integração do handler" in handler_message
        assert handler_payload["action"] in handler_message
        assert "Nenhum preflight foi presumido" in handler_message

print("PASS: two Windows sources, atomic rename, baseline, rollback, incomplete admission, one wake, concurrency, restart, interrupted send, Kimi envelope and CLI receipt handling. Mock destination only.")
