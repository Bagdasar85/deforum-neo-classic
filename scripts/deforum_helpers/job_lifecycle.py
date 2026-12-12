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

"""Job-scoped lifecycle phase of a Deforum run and the two user stop commands.

No Forge imports: pure Python, unit-testable without a Forge installation. ``run_deforum`` reports the phase at its real
execution boundaries, the Deforum frontend reads it (javascript/deforum.js) and sends the two commands:

* interrupt            -> stops diffusion (Forge ``state.interrupt()``), accepted only while the job is generating;
* cancel interpolation -> sets the cancel token of the running interpolation, never touches the Forge flag.

Both are bound to the job id the browser created for its own submit, so a late or repeated request cannot affect another job.
"""

import threading
from collections import deque

UNKNOWN = "unknown"          # not started (queued behind another job) or never seen
GENERATING = "generating"
STOPPING = "stopping"
SAVING = "saving"
FINALIZING = "finalizing"
INTERPOLATING = "interpolating"
CANCELLING = "cancelling"
DONE = "done"

ROUTE = "/deforum_ui/job"


class InterpolationCancelled(Exception):
    """The user cancelled the interpolation: an intentional stop, not an error."""


class Job:
    def __init__(self, job_id):
        self.id = job_id
        self.phase = GENERATING
        self.stop_requested = False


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
    def __init__(self):
        self._lock = threading.Lock()   # guards the fields below; only ever held for a few assignments
        self._run = threading.Lock()    # held while a job runs: two Deforum jobs never overlap (UI or API)
        self._current = None
        self._token = None
        self._finished = deque(maxlen=64)
        self._early_stops = deque(maxlen=64)  # interrupt accepted while the job was still queued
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
            if job_id in self._early_stops:
                self._early_stops.remove(job_id)
                job.stop_requested = True
            self._current, self._token = job, None
            self._set(job, STOPPING if job.stop_requested else GENERATING)
        return job

    def finish(self, job):
        with self._lock:
            self._finished.append(job.id)
            self._current, self._token = None, None
            self._seq += 1
        self._run.release()

    def set_phase(self, job, phase):
        with self._lock:
            if phase == GENERATING:
                self._token = None
                if job.stop_requested:  # a stop also covers the remaining batch items
                    phase = STOPPING
            self._set(job, phase)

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
                if job.phase != GENERATING:
                    return False
                interrupt()  # under the lock: it cannot land after the job has left the generating phase
                job.stop_requested = True
                self._set(job, STOPPING)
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
                if phase == GENERATING and interrupted is not None and interrupted():
                    phase = STOPPING
            elif job_id in self._finished:
                phase = DONE
            elif job_id in self._early_stops:
                phase = STOPPING
            else:
                phase = UNKNOWN
            return {"id": job_id, "phase": phase, "seq": self._seq}


jobs = JobRegistry()


def register_routes(app, state, registry=jobs):
    """Status and command endpoints. Plain routes on the event loop: they never wait in the Gradio / GPU queue.

    The random task id created by the submitting browser is the capability: without it nothing can be read or stopped.
    """
    from fastapi import Body

    if any(getattr(route, "path", None) == ROUTE for route in app.routes):
        return

    def reply(job_id, accepted=None):
        data = registry.status(job_id, lambda: bool(state.interrupted))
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

    app.add_api_route(ROUTE, job_status, methods=["GET"])
    app.add_api_route(ROUTE + "/interrupt", interrupt, methods=["POST"])
    app.add_api_route(ROUTE + "/cancel-interpolation", cancel_interpolation, methods=["POST"])
