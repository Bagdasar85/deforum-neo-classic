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

"""Results of the postprocessing operations of one job, kept apart from the generation status. Pure Python.

An operation that was not requested has no entry. The generation status (Completed / Interrupted / Failed) is never
derived from these results; they only drive the Generation Report and the cleanup of recoverable source files.
"""

from dataclasses import dataclass

CREATED = "created"
FAILED = "failed"
CANCELLED = "cancelled"
SKIPPED = "skipped"      # requested, but a prerequisite was unavailable

_DEFAULT_TEXT = {CREATED: "Created", FAILED: "Failed", CANCELLED: "Cancelled", SKIPPED: "Skipped"}


@dataclass
class OutputResult:
    id: str
    label: str
    result: str
    text: str = None        # display override, e.g. "Embedded" or "Not created"
    warning: str = None     # user-facing sentence
    detail: str = None      # technical diagnostic (bounded and path-free in the report)

    @property
    def display(self):
        return self.text or _DEFAULT_TEXT[self.result]


class PostResults:
    def __init__(self):
        self.items = []
        self.extra_warnings = []    # warnings that belong to no single operation
        self.source_frames = None   # "preserved" / "deleted"; None = unknown or no frames
        self.input_frames = None

    def add(self, id, label, result, text=None, warning=None, detail=None):
        self.items.append(OutputResult(id, label, result, text, warning, None if detail is None else str(detail)))

    def warn(self, message):
        self.extra_warnings.append(message)

    @property
    def warnings(self):
        return [item.warning for item in self.items if item.warning] + self.extra_warnings

    @property
    def cancelled(self):
        return any(item.result == CANCELLED for item in self.items)

    @property
    def clean(self):
        """Every requested operation succeeded and nothing is unresolved: source files are no longer needed for a retry."""
        return not self.extra_warnings and all(item.result == CREATED and not item.warning for item in self.items)

    def add_mux(self, status, video, id_prefix=""):
        """Audio / subtitle results of one stitched video (``status`` is a StitchStatus or None)."""
        if status is None:
            return
        for kind, label, requested, error in (("audio", "Audio", status.audio_requested, status.audio_error),
                                              ("subtitles", "Subtitles", status.subtitles_requested, status.subtitles_error)):
            if not requested:
                continue
            label = label if not id_prefix else f"{label} ({video})"
            if error is None:
                self.add(id_prefix + kind, label, CREATED, text="Embedded")
            else:
                noun = "Audio" if kind == "audio" else "Subtitle"
                self.add(id_prefix + kind, label, FAILED,
                         warning=f"{noun} embedding failed for the {video}. The video without it was preserved.", detail=error)
