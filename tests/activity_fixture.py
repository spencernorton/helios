"""A separate Helios backend using real admission and offline transports."""

import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import helios
from helios.backend.process import child_registry
from helios.backend.process.message_queue import (
    ExecutionDispatchEvidence,
    UserMessageQueueMixin,
    _observed_signal,
)
from helios.backend.projects import Project, Session
from helios.backend.work_coordinator import WorkCoordinator, tag_driver

VERSIONS = {
    "anthropic": "1.2.3",
    "openai": "helios-codex",
    "google": "helios-gemini",
    "kimi": "helios-kimi",
    "muse": "helios-muse",
    "openrouter": "helios-openrouter",
}


def histories(root, ids):
    # The default sidebar hides temporary working directories. Keep the
    # fictional project distinct from pytest's temporary transcript storage.
    project = Project("-fictional", "/fictional", root)
    sessions = []
    for provider, sid in ids.items():
        path = root / f"{sid}.jsonl"
        role = "assistant" if provider == "anthropic" else "user"
        path.write_text(
            json.dumps(
                dict(
                    sessionId=sid,
                    version=VERSIONS[provider],
                    type=role,
                    message={"role": role, "content": "Fixture"},
                )
            )
            + "\n"
        )
        sessions.append(Session(project, sid, path, path.stat().st_mtime, path.stat().st_size))
    return sessions


class Transport(UserMessageQueueMixin):
    is_busy = is_running = _helios_identity_confirmed = True

    def __init__(self, coord, provider, sid):
        self._init_user_queue()
        self.provider, self.session_id = provider, sid
        self.coord = coord
        work = coord.resolve_native_work(provider, sid, cwd=os.environ["HOME"])
        part = coord.participant(work.work_id, provider)
        tag_driver(self, part)
        if provider == "openrouter":
            self.exit = threading.Event()
            self._worker = threading.Thread(target=self.exit.wait, daemon=True)
            self._worker.start()
        else:
            self.process = subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"],
                stdin=subprocess.PIPE,
            )
            identity = child_registry.register_child(
                self.process.pid, provider=provider, require_live=True
            )
            if provider == "openai":
                self._hub = SimpleNamespace(transport_identity=identity)
            else:
                self._child_identity = identity

        def admit(driver):
            attempt = coord.start_execution_attempt(
                work_id=work.work_id,
                participant_id=part.participant_id,
                participant_generation=part.generation,
                provider=provider,
            )
            return attempt.attempt_id, ""

        def dispatch(driver, aid, evidence):
            coord.record_execution_dispatch(
                aid, wire_prompt_text=evidence.wire_prompt_text, provider_request_key=aid
            )

        self.set_execution_attempt_controller(admit, None, record_dispatch=dispatch)
        assert not self._begin_execution_attempt()
        assert self._record_execution_dispatch(
            ExecutionDispatchEvidence("Fixture input", native_binding_id=sid)
        )
        aid = self.execution_attempt_id
        coord.record_execution_acceptance(aid, accepted_turn_id=aid, provider_request_key=aid)

    def action(self, action):
        if action == "progress":
            self._pending_questions = {}
            _observed_signal(self, "Fixture output", "assistant-streaming")
        elif action == "question":
            self._pending_questions = {"fixture": True}
        elif action == "quiet":
            _observed_signal(self, {"category": "stalled"}, "activity-updated")
        elif action == "abandon":
            self.is_busy = False
        elif action == "pid":
            self._child_identity = SimpleNamespace(
                pid=self.process.pid, start_ticks=self._child_identity.start_ticks + 1
            )
        elif action == "generation":
            self._helios_participant_generation += 1
        elif action == "crash":
            self.close()
        else:
            assert action in ("completed", "failed")
            aid = self.execution_attempt_id
            self.coord.finish_execution_attempt(
                aid,
                status=action,
                terminal_receipt=dict(
                    evidence_type="provider_terminal",
                    request_id=aid,
                    turn_id=aid,
                    native_id=self.session_id,
                    provider_status=action,
                ),
                usage={"input_tokens": 3},
                cost_micro_usd=0,
            )
            self._execution_attempt_id = ""

    def close(self):
        if self.provider == "openrouter":
            self.exit.set()
            self._worker.join(3)
        elif self.process.poll() is None:
            self.process.stdin.close()
            self.process.wait(timeout=3)


def run():
    coord = WorkCoordinator()
    drivers = {}
    try:
        for provider, sid in json.loads(sys.argv[1]).items():
            drivers[provider] = Transport(coord, provider, sid)
        print("ready", flush=True)
        for line in sys.stdin:
            provider, action = line.split()
            drivers[provider].action(action)
            print("ok", flush=True)
    finally:
        for driver in drivers.values():
            driver.close()
        coord.store.close()


@contextmanager
def backend(ids):
    env = dict(os.environ, PYTHONPATH=str(Path(helios.__file__).resolve().parents[1]))
    with subprocess.Popen(
        [sys.executable, __file__, json.dumps(ids)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:

        def send(provider, action):
            print(provider, action, file=child.stdin, flush=True)
            assert child.stdout.readline().strip() == "ok"

        try:
            assert child.stdout.readline().strip() == "ready"
            yield send
        finally:
            child.stdin.close()
            assert child.wait(timeout=8) == 0


def eventually(check, step=lambda: time.sleep(0.04), timeout=10):
    limit = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < limit, "activity did not converge"
        step()


if __name__ == "__main__":
    run()
