# Copyright (C) 2023 Deforum LLC
#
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

# Contact the authors: https://deforum.github.io/

"""Compact Generation Report: per-job phase timing and the report model/renderers.

No Forge imports: this module is pure Python so it can be unit-tested without a Forge installation.

Timing boundaries (all measured with the monotonic ``time.perf_counter``; one ``JobTiming`` per job, stored on
``root.job_timing``):

``total``       Total Job Time. Wall clock of one job iteration in ``run_deforum``: starts at the top of the iteration
                (right where the job enters the PREPARING phase, before argument processing) and stops immediately
                before the report is built, on every path (completed, interrupted, failed): after the renderer, PNG
                drain and shutdown, partial-video salvage, postprocessing attempts, frame deletion, ``Processed``
                construction, persistent-settings save, ``p.close()`` and removal of an empty output folder. Report
                construction and publication are outside it, as are one-off work before the job loop (model reload,
                creating the base ``p`` object), queue waiting and result delivery to the browser.
``render_loop`` Wall clock around the renderer dispatch in ``run_deforum``: starts at the dispatch block (it includes
                constructing the PNG writer for 2D/3D) and stops when the selected renderer returns (or raises).
                Final PNG drain and FFmpeg are NOT included.
``model_call``  Model Pipeline. Sum of the wall-clock durations of the real ``processing.process_images()``
                calls in ``generate.py`` (both initialisation branches, every retry/reroll). This is the measured
                Forge processing pipeline call (prompt encode, sampling, VAE, scripts), not an isolated GPU kernel
                time. Motion-preview mock generation is never counted. It happens inside the render loop.
``final_drain`` Wall clock of the explicit final ``AsyncPngWriter.drain()`` in ``run_deforum``, before FFmpeg.
``ffmpeg``      Base Video. Wall clock of publishing the base video (``ffmpeg_stitch_video()``, verification and the move into
                place); omitted when video creation is skipped or the stitch was never invoked. Recorded even when it raises.

``interpolation`` Frame Interpolation: the whole attempt (input preparation, model loading, computation, worker, stitch,
                publication, its cleanup). ``upscale`` Upscale: preparation, model/executable setup, upscaling, stitch,
                publication and removal of the upscaled frames. ``gif`` GIF Creation: preparation, encoding, publication.
                Recorded for attempts that succeed, fail or are cancelled; absent for skipped or unrequested operations.
                Their FFmpeg time is not part of ``ffmpeg``.
``paused``      Time the renderer actually waited at pause checkpoints (job_lifecycle.py), present only when > 0, together
                with ``active_render`` = render_loop - paused and ``active_total`` = total - paused. These are wall
                clock excluding the user's pause, not CPU/GPU execution time; PNG workers may keep writing while paused.

Writer metrics come from ``AsyncPngWriter.stats()``:

``writer_worker``  Cumulative execution time of ``_write()`` (encode + disk publish) summed over all worker threads.
                   Workers run concurrently with the render loop and with each other, so this is *worker activity*,
                   not sequential wall time, and may exceed the wall clock.
``producer_wait``  Cumulative time producers spent blocked in ``queue.put()`` on the bounded queue (backpressure).

The overlapping metrics (``model_call`` is contained in ``render_loop``; ``writer_worker`` overlaps the render loop and
itself) are never summed into any aggregate. A metric that was not measured is simply absent (``None``).

JSON (schema 1). ``async_png_writer`` (bool: a writer instance was created) and ``conditioning_cache``
({status: ON|OFF|BYPASSED, hits, misses, bypasses}) keep their historical meaning. Optional additions since 1.038:
``async_png_writer_state`` {status, reason?, writes_completed?, writes_failed?} and ``conditioning_cache_state``
{status, reason?}, with status ON / OFF / Unsupported / Bypassed / Not used / Error (Error: writer only). The HTML and
Copy Report show these. They are absent when the job ended before eligibility was established. Optional timing keys:
``paused``, ``active_render``, ``active_total``, ``interpolation``, ``upscale``, ``gif``.
"""

import html
import json
import os
import tempfile
import re
import threading
import time
from contextlib import contextmanager, nullcontext

STATUS_COMPLETED = "Completed"
STATUS_INTERRUPTED = "Interrupted"
STATUS_FAILED = "Failed"

MAX_NOTE_CHARS = 120
MAX_WARNINGS = 10
MAX_DETAIL_CHARS = 400
_SOURCE_LABELS = (("source_frames", "Source PNG frames"), ("input_frames", "Input frames"))


class JobTiming:
    """Thread-safe accumulator of named durations for one job."""

    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self._lock = threading.Lock()
        self._totals = {}
        self._open = {}
        self.pause_source = None    # callable: seconds this job has been paused (see finish())

    def finish(self):
        """Close the job's measurements: the render loop (if a failure left it open), Total Job Time and pause figures."""
        self.stop("render_loop")
        self.stop("total")
        paused = self.pause_source() if self.pause_source is not None else 0.0
        if paused <= 0:
            return
        with self._lock:
            self._totals["paused"] = paused
            for source, target in (("render_loop", "active_render"), ("total", "active_total")):
                if source in self._totals:
                    self._totals[target] = max(0.0, self._totals[source] - paused)

    def start(self, name):
        with self._lock:
            self._open[name] = self._clock()

    def stop(self, name):
        """Close an open interval and add it to the total. Idempotent: a second stop (or a stop without start) is a no-op."""
        with self._lock:
            started = self._open.pop(name, None)
            if started is None:
                return
            self._totals[name] = self._totals.get(name, 0.0) + (self._clock() - started)

    def add(self, name, seconds):
        with self._lock:
            self._totals[name] = self._totals.get(name, 0.0) + max(0.0, float(seconds))

    @contextmanager
    def measure(self, name):
        started = self._clock()
        try:
            yield
        finally:  # failed calls still consumed the time
            self.add(name, self._clock() - started)

    def get(self, name):
        """Accumulated seconds, or None when the metric was never measured."""
        with self._lock:
            return self._totals.get(name)


def measure(root, name):
    """Context manager timing a block into ``root.job_timing``; a no-op when the job has no timing object."""
    timing = getattr(root, "job_timing", None)
    return timing.measure(name) if timing is not None else nullcontext()


def count_produced_frames(outdir, timestring):
    """Number of finished frame PNGs of this run (``<timestring>_<9 digits>.png``) in ``outdir``; None when there are none.

    Counts the files actually on disk, so asynchronous writes must be drained first (``.png.part`` files never match).
    Depth maps (``<timestring>_depth_...``) and other artefacts do not match. Frames from an earlier run that is being
    resumed under the same timestring are part of that output and are counted too.
    """
    if not outdir or not timestring:
        return None
    pattern = re.compile(r"^" + re.escape(str(timestring)) + r"_\d{9}\.png$")
    try:
        with os.scandir(outdir) as entries:
            count = sum(1 for e in entries if pattern.match(e.name) and e.is_file())
    except OSError:
        return None
    return count or None


_PATH_RE = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|\\\\|/)[^\s'\"]+")


def short_note(message, limit=MAX_NOTE_CHARS):
    """One short single-line reason for a failure: no traceback, no paths, bounded length."""
    text = " ".join(str(message).split())
    if text.startswith("Error: ScheduleError: Invalid schedule:"):
        # Preserve parameter, frame and a bounded expression in the existing note field.
        limit = max(limit, 640)
    else:
        text = _PATH_RE.sub("<path>", text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def bounded_detail(message, limit=MAX_DETAIL_CHARS):
    """One path-free line keeping both ends of a long diagnostic: tools such as FFmpeg print the actual cause last."""
    text = _PATH_RE.sub("<path>", " ".join(str(message).split()))
    if len(text) <= limit:
        return text
    head = limit // 3
    return text[:head].rstrip() + " … " + text[-(limit - head - 3):].lstrip()


def format_seconds(seconds):
    if seconds >= 60:
        minutes, rest = divmod(int(round(seconds)), 60)
        return f"{seconds:.2f} s ({minutes}m {rest:02d}s)"
    return f"{seconds:.2f} s"


# (attribute, label, wall_clock) in display order. wall_clock=False -> cumulative / overlapping.
WALL_ROWS = (
    ("render_loop", "Render Loop"),
    ("paused", "Paused Time"),
    ("active_render", "Active Render Time"),
    ("final_drain", "Final PNG Drain"),
    ("ffmpeg", "Base Video"),
    ("interpolation", "Frame Interpolation"),
    ("upscale", "Upscale"),
    ("gif", "GIF Creation"),
    ("total", "Total Job Time"),
    ("active_total", "Active Job Time"),
)
CUMULATIVE_ROWS = (
    ("model_call", "Model Pipeline"),
    ("writer_worker", "PNG Writer Activity"),
    ("producer_wait", "Producer Wait"),
)
TEXT_LABELS = dict(WALL_ROWS + CUMULATIVE_ROWS)
TEXT_LABELS.update(model_call="Model Pipeline (cumulative, inside Render Loop)",
                   writer_worker="PNG Writer Activity (cumulative, overlaps)",
                   producer_wait="Producer Wait (cumulative)")
TEXT_ORDER = ("render_loop", "paused", "active_render", "model_call", "writer_worker", "producer_wait", "final_drain",
              "ffmpeg", "interpolation", "upscale", "gif", "total", "active_total")


def conditioning_cache_snapshot(enabled, cache):
    """Actual per-job usage, not the current UI preference. None means the job never reached the decision."""
    if enabled is None:
        return None
    hits = cache.hits if cache is not None else 0
    misses = cache.misses if cache is not None else 0
    bypasses = cache.bypassed if cache is not None else 0
    status = "OFF" if not enabled else ("ON" if hits or misses else "BYPASSED")
    return {"status": status, "hits": hits, "misses": misses, "bypasses": bypasses}


def failure_diagnostic(error):
    """Presentation-only fields; the JSON schema and legacy note stay unchanged."""
    if error is None:
        return None
    def bounded(value, limit=640):
        return str(value)[:limit]
    if type(error).__name__ == "ScheduleError" and hasattr(error, "parameter"):
        rows = [("Parameter", bounded(error.label))]
        if error.keyframe is not None:
            rows.append(("Keyframe", str(error.keyframe)))
        if error.evaluation_frame is not None and error.evaluation_frame != error.keyframe:
            rows.append(("Evaluation frame", str(error.evaluation_frame)))
        if error.expression is not None:
            entry = bounded(error.expression, 320)
            if error.keyframe is not None and error.stage == "evaluation":
                entry = f"{error.keyframe}: {entry}"
            rows.append(("Invalid entry", entry))
        cause = bounded(error.original_error)
        hint = ("Check the expression for invalid characters."
                if "forbidden control characters" in cause.lower()
                else "Check this schedule and its expression.")
        return ("Invalid schedule", rows, hint,
                [("Parameter ID", bounded(error.parameter)), ("Stage", bounded(error.stage)),
                 ("Original error", cause)])
    return ("Generation error", [], "See the technical details and Forge console.",
            [("Original error", short_note(f"{type(error).__name__}: {error}", 640))])


class GenerationReport:
    """Latest-job report. Every field except ``status`` is optional and shown only when it was actually measured."""

    def __init__(self, status, frames=None, output_seconds=None, note=None, async_writer=None, conditioning_cache=None, outputs=None,
                 async_writer_state=None, conditioning_state=None, **timings):
        self.status = status
        self.outputs = outputs  # PostResults (postprocess_results.py); never changes ``status``
        self.async_writer = async_writer  # actual per-job state (True/False); None when unknown
        self.conditioning_cache = dict(conditioning_cache) if conditioning_cache is not None else None
        # What is displayed; None when the job ended before it could be established (nothing is shown then).
        self.async_writer_state = dict(async_writer_state) if async_writer_state is not None else None
        self.conditioning_state = dict(conditioning_state) if conditioning_state is not None else None
        self.frames = frames
        self.output_seconds = output_seconds
        self.note = note
        self.diagnostic = None
        unknown = set(timings) - set(TEXT_LABELS)
        if unknown:
            raise TypeError(f"unknown timing field(s): {sorted(unknown)}")
        self.timings = {k: v for k, v in timings.items() if v is not None}

    @property
    def warnings(self):
        if self.outputs is None:
            return []
        warnings = [short_note(message, 300) for message in self.outputs.warnings]
        if len(warnings) > MAX_WARNINGS:
            warnings[MAX_WARNINGS - 1:] = [f"{len(warnings) - MAX_WARNINGS + 1} more warnings; see the console."]
        return warnings

    @property
    def headline(self):
        """Presentation of the status; the machine-readable ``status`` value stays unchanged."""
        if self.status != STATUS_FAILED and self.outputs is not None:
            if self.outputs.warnings:
                return f"{self.status} · Warning"
            if self.outputs.cancelled:
                return f"{self.status} · Interpolation cancelled"
        return self.status

    def _cache_counts(self):
        """The observed hit / miss / bypass counters, or None when nothing was observed."""
        cache = self.conditioning_cache
        if cache is None or not (cache["hits"] or cache["misses"] or cache["bypasses"]):
            return None
        return cache["hits"], cache["misses"], cache["bypasses"]

    def _optimizations(self):
        return [(label, state["status"], state.get("reason"))
                for label, state in (("Async PNG Writer", self.async_writer_state),
                                     ("Conditioning Cache", self.conditioning_state)) if state is not None]

    def _output_rows(self):
        if self.outputs is None:
            return []
        rows = [(item.label, item.display) for item in self.outputs.items]
        rows += [(label, getattr(self.outputs, key).capitalize()) for key, label in _SOURCE_LABELS if getattr(self.outputs, key)]
        return rows

    def _warning_details(self):
        if self.outputs is None:
            return []
        return [(item.label, bounded_detail(item.detail)) for item in self.outputs.items if item.detail][:MAX_WARNINGS]

    def to_dict(self):
        """Machine-readable version of the same report; all timings are unrounded seconds."""
        result = {"schema_version": 1, "status": self.status, "timings": dict(self.timings)}
        for key, value in (("frames", self.frames), ("output_duration_seconds", self.output_seconds),
                           ("async_png_writer", self.async_writer), ("conditioning_cache", self.conditioning_cache), ("note", self.note)):
            if value is not None:
                result[key] = value
        for key, value in (("async_png_writer_state", self.async_writer_state),
                           ("conditioning_cache_state", self.conditioning_state)):
            if value is not None:
                result[key] = dict(value)
        # Optional additions of schema 1 (1.036), present only when there is something to say.
        if self.outputs is not None:
            if self.outputs.items:
                result["outputs"] = [{"id": item.id, "label": item.label, "result": item.result} for item in self.outputs.items]
            for key, _ in _SOURCE_LABELS:
                if getattr(self.outputs, key):
                    result[key] = getattr(self.outputs, key)
            if self.warnings:
                result["warnings"] = self.warnings
        return result

    def to_text(self):
        """Stable plain-text block used by the Copy action. Fixed line order; absent values are omitted."""
        lines = ["Deforum Generation Report", f"Status: {self.headline}"]
        if self.diagnostic:
            heading, rows, hint, details = self.diagnostic
            lines.append(f"Error: {heading}")
            lines.extend(f"{label}: {value}" for label, value in rows)
            lines.append(hint)
            lines.append("Technical details:")
            lines.extend(f"{label}: {value}" for label, value in details)
            if not rows and self.note:
                lines.append(f"Note: {self.note}")
        elif self.note:
            lines.append(f"Note: {self.note}")
        if self.frames is not None:
            lines.append(f"Frames: {self.frames}")
        if self.output_seconds is not None:
            lines.append(f"Output Duration: {format_seconds(self.output_seconds)}")
        rows = self._output_rows()
        if rows:
            lines.append("Outputs:")
            lines.extend(f"{label}: {value}" for label, value in rows)
        lines.extend(f"Warning: {message}" for message in self.warnings)
        details = self._warning_details()
        if details:
            lines.append("Warning details:")
            lines.extend(f"{label}: {value}" for label, value in details)
        for label, status, reason in self._optimizations():
            lines.append(f"{label}: {status}" + (f" ({reason})" if reason else ""))
        counts = self._cache_counts()
        if counts:
            lines.extend(f"Cache {name}: {count}" for name, count in zip(("Hits", "Misses", "Bypasses"), counts))
        for key in TEXT_ORDER:
            if key in self.timings:
                lines.append(f"{TEXT_LABELS[key]}: {format_seconds(self.timings[key])}")
        return "\n".join(lines)

    def to_html(self):
        """Markup for the fixed-size ``#html_log_deforum`` slot; carries the copy text in a hidden element."""
        esc = html.escape
        status_class = {STATUS_COMPLETED: "ok", STATUS_INTERRUPTED: "warn"}.get(self.status, "bad")
        if self.status != STATUS_FAILED and self.warnings:
            status_class = "alert"
        head = [f'<span class="neo-report-status neo-report-{status_class}">{esc(self.headline)}</span>']
        if self.frames is not None:
            head.append(f'<span class="neo-report-fact"><b>{self.frames}</b> frames</span>')
        if self.output_seconds is not None:
            head.append(f'<span class="neo-report-fact"><b>{esc(format_seconds(self.output_seconds))}</b> video</span>')
        for label, status, reason in self._optimizations():
            suffix = f" ({esc(reason)})" if reason else ""
            head.append(f'<span class="neo-report-fact">{label} <b>{esc(status)}</b>{suffix}</span>')
        counts = self._cache_counts()
        if counts:
            head.append('<span class="neo-report-fact">Hits <b>{}</b> · Misses <b>{}</b> · Bypasses <b>{}</b></span>'.format(*counts))
        parts = ['<div class="neo-report">', '<div class="neo-report-head">' + "".join(head) + "</div>"]
        if self.diagnostic:
            heading, rows, hint, details = self.diagnostic
            parts.append(f'<section class="neo-report-error"><div class="neo-report-error-title">{esc(heading)}</div>')
            for label, value in rows:
                parts.append(f'<div class="neo-report-error-row"><span>{esc(label)}:</span> <b>{esc(value)}</b></div>')
            parts.append(f'<div class="neo-report-note">{esc(hint)}</div>')
            parts.append('<details class="neo-report-error-details"><summary>Technical details</summary>')
            for label, value in details:
                parts.append(f'<div>{esc(label)}: {esc(value)}</div>')
            parts.append('</details></section>')
        elif self.note:
            parts.append(f'<div class="neo-report-note">{esc(self.note)}</div>')
        for message in self.warnings:
            parts.append(f'<div class="neo-report-warning">Warning: {esc(message)}</div>')
        rows = self._output_rows()
        if rows:
            parts.append('<div class="neo-report-outputs"><div class="neo-report-sub">Outputs</div>')
            parts.extend(f'<div class="neo-report-row"><span class="neo-report-k">{esc(label)}</span>'
                         f'<span class="neo-report-v">{esc(value)}</span></div>' for label, value in rows)
            parts.append('</div>')
        details = self._warning_details()
        if details:
            parts.append('<details class="neo-report-error-details"><summary>Warning details</summary>')
            parts.extend(f'<div>{esc(label)}: {esc(value)}</div>' for label, value in details)
            parts.append('</details>')

        def column(title, rows):
            cells = [f'<div class="neo-report-sub">{esc(title)}</div>']
            for key, label in rows:
                if key in self.timings:
                    cells.append(f'<div class="neo-report-row"><span class="neo-report-k">{esc(label)}</span>'
                                 f'<span class="neo-report-v">{esc(format_seconds(self.timings[key]))}</span></div>')
            return '<div class="neo-report-col">' + "".join(cells) + "</div>"

        parts.append('<div class="neo-report-grid">' + column("Wall-clock", WALL_ROWS)
                     + column("Cumulative · overlaps", CUMULATIVE_ROWS) + "</div>")
        parts.append(f'<pre class="neo-report-copytext" hidden>{esc(self.to_text())}</pre>')
        parts.append("</div>")
        return "".join(parts)


def save_report_json(report, outdir, timestring):
    """Publish the latest report for this output series atomically; never fail the generation."""
    if not outdir or not timestring:
        return False
    temporary = None
    try:
        path = os.path.join(outdir, f"{timestring}_report.json")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=outdir,
                                         prefix=f"{timestring}_report_", suffix=".part", delete=False) as stream:
            temporary = stream.name
            json.dump(report.to_dict(), stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, path)
        return True
    except Exception as exc:
        print(f"WARNING: Deforum could not save Generation Report JSON: {exc}")
        return False
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def build_report(status, timing, writer_stats=None, frames=None, output_seconds=None, note=None, async_writer=None, conditioning_cache=None, outputs=None,
                 async_writer_state=None, conditioning_state=None):
    """Assemble a report from a ``JobTiming`` and optional ``AsyncPngWriter.stats()``.

    ``output_seconds`` is the measured duration of the base video (never derived from the requested FPS); None when
    there is no verified video or its metadata is unavailable.
    """
    timings = {name: timing.get(name) for name in TEXT_LABELS if name not in ("writer_worker", "producer_wait")}
    if writer_stats:
        timings["writer_worker"] = writer_stats.get("worker_seconds")
        timings["producer_wait"] = writer_stats.get("producer_wait_seconds")
    return GenerationReport(status, frames=frames, output_seconds=output_seconds,
                            note=short_note(note) if note else None, async_writer=async_writer,
                            conditioning_cache=conditioning_cache, outputs=outputs, async_writer_state=async_writer_state,
                            conditioning_state=conditioning_state, **timings)


def api_failure_message(error, limit=400):
    """Bounded single-line reason for the headless/API job status (no traceback, settings, prompts or full paths)."""
    if error is None:
        return "Generation error."
    if type(error).__name__ == "ScheduleError" and hasattr(error, "parameter"):
        parts = [f"Invalid schedule: {error.label}"]
        if getattr(error, "keyframe", None) is not None:
            parts.append(f"keyframe {error.keyframe}")
        if getattr(error, "expression", None) is not None:
            parts.append(f"entry '{str(error.expression)[:120]}'")
        parts.append(f"parameter ID {error.parameter}")
        text = ", ".join(parts)
        cause = getattr(error, "original_error", None)
        if cause is not None:
            text += f" ({str(cause)[:120]})"
        return short_note(text, limit)
    return "Generation error: " + short_note(f"{type(error).__name__}: {error}", limit - 18)


def failure_report(note, timing=None, writer_stats=None, frames=None, async_writer=None, conditioning_cache=None, error=None,
                   output_seconds=None, outputs=None, async_writer_state=None, conditioning_state=None):
    """Report for a job that failed. The note is a short reason (no traceback); details stay in the console."""
    note = "Error: " + str(note)  # "Error" keeps the legacy failure check in ui_elements.generate_wan_video working
    if timing is None:
        report = GenerationReport(STATUS_FAILED, frames=frames, note=short_note(note), async_writer=async_writer, conditioning_cache=conditioning_cache,
                                  output_seconds=output_seconds, outputs=outputs, async_writer_state=async_writer_state,
                                  conditioning_state=conditioning_state)
    else:
        report = build_report(STATUS_FAILED, timing, writer_stats=writer_stats, frames=frames, note=note, async_writer=async_writer, conditioning_cache=conditioning_cache,
                              output_seconds=output_seconds, outputs=outputs, async_writer_state=async_writer_state,
                              conditioning_state=conditioning_state)
    report.diagnostic = failure_diagnostic(error)
    return report
