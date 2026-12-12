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

"""Partial-result finalization helpers (interrupted / failed jobs).

No Forge imports: pure Python so it can be unit-tested without a Forge installation.

``find_frame_sequence`` determines the usable contiguous PNG run of one output identity (``<timestring>_<9 digits>.png``);
``publish_video`` / ``stitch_base_video`` move a video into place only after it was verified, so a failed attempt never
leaves behind a half-written video or replaces a valid one.
"""

import os
import re
import shutil
import tempfile
from dataclasses import dataclass


@dataclass(frozen=True)
class FrameSequence:
    start: int = 0          # index of the first frame of the usable run
    count: int = 0          # length of the usable contiguous run starting at ``start``
    total: int = 0          # all finished frame PNGs of this output identity
    contiguous: bool = True  # False when frames exist outside the usable run (gaps)

    @property
    def last(self):
        return self.start + self.count - 1


def _frame_indices(folder, prefix):
    """Indices of the finished ``<prefix><9 digits>.png`` files in ``folder``; raises OSError when it cannot be listed."""
    pattern = re.compile(r"^" + re.escape(prefix) + r"(\d{9})\.png$")
    with os.scandir(folder) as entries:
        return {int(m.group(1)) for entry in entries if (m := pattern.match(entry.name)) and entry.is_file()}


def count_frames_on_disk(outdir, timestring):
    """Frame PNGs of this run that exist now; None when that cannot be established (never read as "none left")."""
    try:
        return len(_frame_indices(outdir, f"{timestring}_"))
    except (OSError, TypeError):
        return None


class FrameCoverageError(RuntimeError):
    """An interpolation frame sequence or its video is incomplete; the message is meant for the report."""


def require_frame_sequence(folder, prefix=""):
    """Number of prepared interpolation frames; they must run 0..N-1, the range the stitch consumes."""
    indices = _frame_indices(folder, prefix)
    if not indices:
        raise FrameCoverageError("no interpolated frames were produced.")
    missing = max(indices) + 1 - len(indices)
    if missing:
        raise FrameCoverageError(f"the interpolated frame sequence is incomplete ({missing} of {max(indices) + 1} frames missing).")
    return len(indices)


def discard_frames(folder, timestring):
    """Delete only the frame PNGs of this run from a folder of this attempt, and the folder once it is empty."""
    for index in _frame_indices(folder, f"{timestring}_"):
        os.remove(os.path.join(folder, f"{timestring}_{index:09d}.png"))
    try:
        os.rmdir(folder)
    except OSError:
        pass  # something else (for example kept interpolated frames) lives there


def find_frame_sequence(outdir, timestring):
    """Usable contiguous run of finished frame PNGs of this run.

    Only ``<timestring>_<9 digits>.png`` of this identity counts: depth maps (``<timestring>_depth_...``), ``.png.part``
    files, other timestrings and unrelated files do not match. The run starts at the lowest existing index and ends at
    the first missing index, so a video is never stitched across missing frames.
    """
    if not outdir or not timestring:
        return FrameSequence()
    try:
        indices = _frame_indices(outdir, f"{timestring}_")
    except OSError:
        return FrameSequence()
    if not indices:
        return FrameSequence()
    start = min(indices)
    end = start
    while (end + 1) in indices:
        end += 1
    count = end - start + 1
    return FrameSequence(start=start, count=count, total=len(indices), contiguous=count == len(indices))


def claim_dir(path):
    """Create a folder owned by this attempt: ``path``, or ``path_1``, ``path_2``... when something already exists there."""
    candidate, n = path, 0
    while True:
        try:
            os.makedirs(candidate)
            return candidate
        except FileExistsError:
            n += 1
            candidate = f"{path}_{n}"


def discard_cancelled_frames(folder, keep):
    """Interpolated frames of a cancelled attempt (``folder`` must come from claim_dir): delete, or keep as ``*_cancelled``."""
    if not folder or not os.path.isdir(folder):
        return
    if not keep:
        shutil.rmtree(folder, ignore_errors=True)
        return
    target, n = f"{folder}_cancelled", 0
    while os.path.exists(target):
        n += 1
        target = f"{folder}_cancelled_{n}"
    try:
        os.rename(folder, target)
    except OSError:
        pass  # the frames simply stay where they are


@dataclass(frozen=True)
class VideoInfo:
    """Metadata read from a video file; None = not reliably available (never guessed)."""
    frames: int = None
    fps: float = None

    @property
    def duration(self):
        return self.frames / self.fps if self.frames and self.fps else None


@dataclass
class StitchStatus:
    """Optional muxing steps of one stitch; an error of None on a requested step means it succeeded."""
    audio_requested: bool = False
    audio_error: str = None
    subtitles_requested: bool = False
    subtitles_error: str = None
    encoded_frames: int = None   # of the video before muxing (audio may legitimately shorten it); None = unknown


@dataclass
class PublishedVideo:
    info: VideoInfo
    stitch: StitchStatus = None


def probe_video(path):
    """VideoInfo of a nonempty file with a readable video stream, else None. Reads the header and one frame only."""
    import cv2
    if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
        return None
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened() or not capture.read()[0]:
            return None
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        fps = capture.get(cv2.CAP_PROP_FPS)
    finally:
        capture.release()
    return VideoInfo(frames=int(round(frames)) if 0 < frames < 1e9 else None, fps=float(fps) if 0 < fps < 1e6 else None)


def verify_video(path):
    """VideoInfo of a freshly written video; raises when FFmpeg produced nothing usable."""
    if not os.path.isfile(path) or os.path.getsize(path) <= 0:
        raise RuntimeError("FFmpeg reported success but produced no video file.")
    info = probe_video(path)
    if info is None:
        raise RuntimeError("FFmpeg reported success but the produced file has no readable video stream.")
    return info


def publish_video(stitch_fn, outmp4_path, expected_frames=None, **stitch_kwargs):
    """``stitch_fn`` into a private folder next to the target, verify, then move into place: a failed attempt never
    replaces or leaves behind a half-written video."""
    work = tempfile.mkdtemp(prefix=".deforum_video_", dir=os.path.dirname(os.path.abspath(outmp4_path)))
    try:
        tmp_path = os.path.join(work, os.path.basename(outmp4_path))
        status = stitch_fn(outmp4_path=tmp_path, **stitch_kwargs)
        info = verify_video(tmp_path)
        if expected_frames is not None:  # an encode that lost frames never replaces an existing video
            muxed = status is not None and (status.audio_requested or status.subtitles_requested)
            encoded = status.encoded_frames if muxed else info.frames
            if encoded is not None and encoded != expected_frames:
                raise FrameCoverageError(f"the encoded video contains {encoded} of {expected_frames} interpolated frames.")
        os.replace(tmp_path, outmp4_path)
        return PublishedVideo(info, status)
    finally:
        shutil.rmtree(work, ignore_errors=True)


@dataclass
class StitchResult:
    created: bool = False
    frames: int = 0           # frames in the stitched video (0 when none was created)
    error: Exception = None   # FFmpeg / finalization error, None when no attempt failed
    attempted: bool = False
    sequence: FrameSequence = None
    info: VideoInfo = None        # of the created video
    stitch: StitchStatus = None
    path: str = None              # of the created video


def stitch_base_video(stitch_fn, outdir, timestring, mp4_path, **stitch_kwargs):
    """Stitch the actual frame sequence into ``mp4_path`` without risking an existing valid MP4.

    The video is first written to a temporary file next to the target and moved into place only after FFmpeg finished
    and produced a non-empty file; on any failure the temporary file is removed and PNGs and an existing MP4 stay
    untouched. ``stitch_kwargs`` are passed to ``stitch_fn`` (``ffmpeg_stitch_video``) except the frame range / output path,
    which come from the detected sequence. With no usable frame FFmpeg is not invoked.
    """
    sequence = find_frame_sequence(outdir, timestring)
    result = StitchResult(sequence=sequence)
    if sequence.count < 1:
        return result
    result.attempted = True
    tmp_path = None
    try:
        # Unique, exclusively created file owned by this attempt, in the destination folder (same filesystem -> atomic
        # os.replace). The .mp4 suffix keeps FFmpeg's muxer detection; its ".temp.mp4" audio/subtitle sidecars derive from it.
        fd, tmp_path = tempfile.mkstemp(prefix=f".{timestring}_partial_", suffix=".mp4", dir=outdir)
        os.close(fd)  # Windows: FFmpeg must be able to open the path itself
        # -frames:v is a frame *count*, not an ending index; -start_number is the actual first index.
        result.stitch = stitch_fn(outmp4_path=tmp_path, stitch_from_frame=sequence.start, stitch_to_frame=sequence.count, **stitch_kwargs)
        result.info = verify_video(tmp_path)
        os.replace(tmp_path, mp4_path)
        result.created, result.path = True, mp4_path
        result.frames = sequence.count
    except Exception as exc:
        result.error = exc
    finally:
        for leftover in ((tmp_path, tmp_path + ".temp.mp4") if tmp_path else ()):  # only files of this attempt
            try:
                if os.path.isfile(leftover):
                    os.remove(leftover)
            except OSError:
                pass
    return result
