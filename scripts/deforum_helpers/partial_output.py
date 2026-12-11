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
``stitch_base_video`` stitches exactly that run and never leaves a half-written or replaced MP4 behind on failure.
"""

import os
import re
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


def find_frame_sequence(outdir, timestring):
    """Usable contiguous run of finished frame PNGs of this run.

    Only ``<timestring>_<9 digits>.png`` of this identity counts: depth maps (``<timestring>_depth_...``), ``.png.part``
    files, other timestrings and unrelated files do not match. The run starts at the lowest existing index and ends at
    the first missing index, so a video is never stitched across missing frames.
    """
    if not outdir or not timestring:
        return FrameSequence()
    pattern = re.compile(r"^" + re.escape(str(timestring)) + r"_(\d{9})\.png$")
    indices = set()
    try:
        with os.scandir(outdir) as entries:
            for entry in entries:
                match = pattern.match(entry.name)
                if match and entry.is_file():
                    indices.add(int(match.group(1)))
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


@dataclass
class StitchResult:
    created: bool = False
    frames: int = 0           # frames in the stitched video (0 when none was created)
    error: Exception = None   # FFmpeg / finalization error, None when no attempt failed
    attempted: bool = False
    sequence: FrameSequence = None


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
        stitch_fn(outmp4_path=tmp_path, stitch_from_frame=sequence.start, stitch_to_frame=sequence.count, **stitch_kwargs)
        if not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) <= 0:
            raise RuntimeError("FFmpeg reported success but produced no video file.")
        os.replace(tmp_path, mp4_path)
        result.created = True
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
