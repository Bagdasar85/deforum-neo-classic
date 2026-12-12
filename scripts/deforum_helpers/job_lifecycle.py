# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Job-scoped lifecycle phase of a Deforum run, the user commands of that run and the folder it writes to.

No Forge imports: pure Python, unit-testable without a Forge installation. ``run_deforum`` reports the phase at its real
execution boundaries, the Deforum frontend reads it (javascript/deforum.js) and sends the commands:

* interrupt            -> stops diffusion (Forge ``state.interrupt()``), accepted while the job is generating or paused;
* pause / resume       -> the renderer waits at its next safe boundary (``pause_point``), never touches a Forge flag;
* cancel interpolation -> sets the cancel token of the running interpolation, never touches the Forge flag;
* open folder          -> opens the output folder the job established (the browser never sends a path; the status
                          reports that folder for display unless directories are hidden).

All are bound to the job id the browser created for its own submit, so a late or repeated request cannot affect another job.

Paused time is measured here and only here: from the moment a renderer is actually waiting in ``pause_point`` until it
stops waiting (monotonic clock, accumulated per job). Clicking Pause starts nothing. The same value feeds the Generation
Report (``paused_seconds``) and the live progress timer (``status()["paused_seconds"]``).
"""

import os
import threading
import time
from collections import OrderedDict, deque

UNKNOWN = "unknown"          # not started (queued behind another job) or never seen
GENERATING = "generating"
PAUSING = "pausing"          # pause accepted, the renderer is still finishing its current render unit
PAUSED = "paused"            # acknowledged by the renderer: nothing new is scheduled
STOPPING = "stopping"
SAVING = "saving"
FINALIZING = "finalizing"
INTERPOLATING = "interpolating"
CANCELLING = "cancelling"
DONE = "done"

ROUTE = "/deforum_ui/job"
PAUSE_POLL_SECONDS = 0.25    # only so a Forge interrupt from outside the registry also ends a pause
_ACTIVE = (GENERATING, PAUSING, PAUSED)


class InterpolationCancelled(Exception):
    """The user cancelled the interpolation: an intentional stop, not an error."""


class Job:
    def __init__(self, job_id):
        self.id = job_id
        self.phase = GENERATING
        self.stop_requested = False
        self.pause_requested = False
        self.pausable = None            # None: renderer not started yet, True / False: what it declared
        self.wake = threading.Event()   # ends the pause wait on resume / interrupt
        self.paused_total = 0.0         # closed waits in pause_point
        self.paused_since = None        # clock value while the renderer is waiting, else None


class CancelToken:
    """Cancel signal of one interpolation attempt. The engines only call these methods (they import nothing from here)."""

    def __init__(self, registry, job):
        self._registry = registry
        self._job = job
        self._event = threading.Event()

    def cancelled(self):
        return self._event.is_set()

    def raise_if_cancelled(self):
        if self._event.is_set():
            raise InterpolationCancelled("Interpolation was cancelled.")

    def commit(self):
        """Point of no return before the video is stitched: raises if cancelled, else closes the cancel window."""
        with self._registry._lock:
            self.raise_if_cancelled()
            self._registry._set(self._job, FINALIZING)


class JobRegistry:
    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self._lock = threading.Lock()   # guards the fields below; only ever held for a few assignments
        self._run = threading.Lock()    # held while a job runs: two Deforum jobs never overlap (UI or API)
        self._current = None
        self._token = None
        self._finished = deque(maxlen=64)
        self._early_stops = deque(maxlen=64)  # interrupt accepted while the job was still queued
        self._outputs = OrderedDict()   # job id -> output folders it established, latest last (kept after the job ends)
        self._seq = 0

    def _set(self, job, phase):
        job.phase = phase
        self._seq += 1

    def start(self, job_id):
        self._run.acquire()
        with self._lock:
            job = Job(job_id)
            if job_id in self._finished:
                self._finished.remove(job_id)
            self._outputs.pop(job_id, None)
            if job_id in self._early_stops:
                self._early_stops.remove(job_id)
                job.stop_requested = True
            self._current, self._token = job, None
            self._set(job, STOPPING if job.stop_requested else GENERATING)
        return job

    def _paused(self, job):
        running = 0.0 if job.paused_since is None else self._clock() - job.paused_since
        return job.paused_total + max(0.0, running)

    def _close_pause(self, job):
        job.paused_total, job.paused_since = self._paused(job), None

    def paused_seconds(self, job):
        """Seconds the renderer of this job has actually spent waiting at pause checkpoints so far."""
        with self._lock:
            return self._paused(job)

    def finish(self, job):
        with self._lock:
            self._close_pause(job)
            self._finished.append(job.id)
            self._current, self._token = None, None
            self._seq += 1
        self._run.release()

    def set_phase(self, job, phase):
        with self._lock:
            if phase == GENERATING:
                self._token = None
                job.pausable = None     # each batch item declares it again
                if job.stop_requested:  # a stop also covers the remaining batch items
                    phase = STOPPING
                elif job.pause_requested:  # so does a pause that no boundary has honoured yet
                    phase = PAUSING
            self._set(job, phase)

    def allow_pause(self, job, supported):
        """Declare whether the renderer about to run has a pause checkpoint."""
        with self._lock:
            job.pausable = bool(supported)
            if not supported:
                job.pause_requested = False
            self._set(job, GENERATING if job.phase == PAUSING and not supported else job.phase)

    def request_pause(self, job_id):
        with self._lock:
            job = self._current
            if job is None or job.id != job_id:
                return False
            if job.phase in (PAUSING, PAUSED):
                return True
            if job.phase != GENERATING or not job.pausable:
                return False
            job.pause_requested = True
            self._set(job, PAUSING)
            return True

    def request_resume(self, job_id):
        with self._lock:
            job = self._current
            if job is None or job.id != job_id:
                return False
            if job.phase in (PAUSING, PAUSED):
                job.pause_requested = False
                self._set(job, GENERATING)
                job.wake.set()
            return job.phase == GENERATING

    def pause_point(self, interrupted):
        """Safe checkpoint of a renderer, between render units: waits here while the running job is paused.

        Returns True when the job was stopped while it was paused (the renderer must not start another unit).
        """
        with self._lock:
            job = self._current
            if job is None or not job.pause_requested:
                return False
        waited = False
        try:
            while True:
                with self._lock:  # state, not the event, decides: resume + pause in quick succession must stay acknowledged
                    stopped = job.stop_requested or bool(interrupted())
                    if not job.pause_requested or stopped:
                        # Decided and applied in one critical section: a new pause that arrives after this is kept.
                        self._close_pause(job)
                        job.pause_requested = False
                        if job.phase in (PAUSING, PAUSED):
                            self._set(job, STOPPING if stopped else GENERATING)
                        break
                    if job.phase != PAUSED:
                        self._set(job, PAUSED)
                    if job.paused_since is None:
                        job.paused_since = self._clock()
                    job.wake.clear()
                if not waited:
                    waited = True
                    print("\n** PAUSED **")
                job.wake.wait(PAUSE_POLL_SECONDS)
        finally:  # a failure or termination while paused must not leave the interval open
            with self._lock:
                self._close_pause(job)
        if waited:
            print("** STOP REQUESTED **" if stopped else "** RESUMING **")
        return waited and stopped

    # ---- output folder of a job -----------------------------------------------------------------------------------

    def set_output_dir(self, job, path):
        with self._lock:
            paths = self._outputs.setdefault(job.id, [])
            paths.append(path)
            self._outputs.move_to_end(job.id)
            while len(self._outputs) > 64:
                self._outputs.popitem(last=False)
            self._seq += 1

    def forget_output_dir(self, path):
        """The running job removed this (empty) folder again."""
        with self._lock:
            job = self._current
            paths = self._outputs.get(job.id) if job is not None else None
            if paths and path in paths:
                paths.remove(path)
                self._seq += 1

    def output_dir(self, job_id):
        with self._lock:
            paths = self._outputs.get(job_id)
            return paths[-1] if paths else None

    def begin_interpolation(self, job):
        """Enter the interpolation phase with a fresh token (a cancel never leaks into a later interpolation or job)."""
        with self._lock:
            self._token = CancelToken(self, job)
            self._set(job, INTERPOLATING)
            return self._token

    def request_interrupt(self, job_id, interrupt):
        with self._lock:
            job = self._current
            if job is not None and job.id == job_id:
                if job.phase == STOPPING:
                    return True
                if job.phase not in _ACTIVE:
                    return False
                interrupt()  # under the lock: it cannot land after the job has left the generating phase
                job.stop_requested = True
                job.pause_requested = False
                self._set(job, STOPPING)
                job.wake.set()
                return True
            if job_id in self._finished:
                return False
            if job_id not in self._early_stops:
                self._early_stops.append(job_id)
                self._seq += 1
            return True

    def request_cancel_interpolation(self, job_id):
        with self._lock:
            job = self._current
            if job is None or job.id != job_id:
                return False
            if job.phase == CANCELLING:
                return True
            if job.phase != INTERPOLATING or self._token is None:
                return False
            self._token._event.set()
            self._set(job, CANCELLING)
            return True

    def status(self, job_id, interrupted=None):
        with self._lock:
            job = self._current
            if job is not None and job.id == job_id:
                phase = job.phase
                # Stopped by something else (Forge API, hotkey of another tab): show it truthfully.
                if phase in _ACTIVE and interrupted is not None and interrupted():
                    phase = STOPPING
            elif job_id in self._finished:
                phase = DONE
            elif job_id in self._early_stops:
                phase = STOPPING
            else:
                phase = UNKNOWN
            return {"id": job_id, "phase": phase, "seq": self._seq,
                    "can_pause": job.pausable if job is not None and job.id == job_id else None,
                    "paused_seconds": self._paused(job) if job is not None and job.id == job_id else None,
                    "folder": bool(self._outputs.get(job_id))}


jobs = JobRegistry()


def register_routes(app, state, registry=jobs, open_folder=None, folder_hidden=lambda: False):
    """Status and command endpoints. Plain routes outside the Gradio / GPU queue: they answer while a job is rendering.

    The random task id created by the submitting browser is the capability: without it nothing can be read or done.
    ``open_folder`` is the platform's folder opener; ``folder_hidden`` mirrors Forge's ``--hide-ui-dir-config``.
    """
    from fastapi import Body

    if any(getattr(route, "path", None) == ROUTE for route in app.routes):
        return

    def reply(job_id, accepted=None):
        data = registry.status(job_id, lambda: bool(state.interrupted))
        # The folder the engine established, shown read-only on Overview; withheld when directories are hidden.
        data["output_dir"] = None if folder_hidden() else registry.output_dir(job_id)
        if accepted is not None:
            data["accepted"] = accepted
        return data

    async def job_status(id: str = ""):
        return reply(id)

    async def interrupt(body: dict = Body(...)):
        job_id = str(body.get("id") or "")
        accepted = job_id.startswith("task(") and registry.request_interrupt(job_id, state.interrupt)
        return reply(job_id, accepted)

    async def cancel_interpolation(body: dict = Body(...)):
        job_id = str(body.get("id") or "")
        accepted = job_id.startswith("task(") and registry.request_cancel_interpolation(job_id)
        return reply(job_id, accepted)

    async def pause(body: dict = Body(...)):
        job_id = str(body.get("id") or "")
        accepted = job_id.startswith("task(") and registry.request_pause(job_id)
        return reply(job_id, accepted)

    async def resume(body: dict = Body(...)):
        job_id = str(body.get("id") or "")
        accepted = job_id.startswith("task(") and registry.request_resume(job_id)
        return reply(job_id, accepted)

    def open_job_folder(body: dict = Body(...)):  # sync: the file manager call runs in the thread pool
        job_id = str(body.get("id") or "")
        path = registry.output_dir(job_id) if job_id.startswith("task(") else None
        if folder_hidden() or open_folder is None:
            error = "Opening folders is disabled on this server."
        elif path is None:
            error = "No generation folder is known for this result (for example after a server restart)."
        elif not os.path.isdir(path):
            error = "The generation folder no longer exists; it was moved, renamed or deleted."
        else:
            try:
                open_folder(path)
                return {"opened": True}
            except Exception as exc:
                print(f"Deforum: could not open the generation folder {path}: {exc}")
                error = "The folder could not be opened; see the server console."
        return {"opened": False, "error": error}

    app.add_api_route(ROUTE, job_status, methods=["GET"])
    app.add_api_route(ROUTE + "/interrupt", interrupt, methods=["POST"])
    app.add_api_route(ROUTE + "/cancel-interpolation", cancel_interpolation, methods=["POST"])
    app.add_api_route(ROUTE + "/pause", pause, methods=["POST"])
    app.add_api_route(ROUTE + "/resume", resume, methods=["POST"])
    app.add_api_route(ROUTE + "/open-folder", open_job_folder, methods=["POST"])
