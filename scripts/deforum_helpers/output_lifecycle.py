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

"""Output directory ownership and conservative cleanup of failed jobs.

No Forge imports: pure Python so it can be unit-tested without a Forge installation.

A job *owns* its output directory only when ``os.mkdir`` of the leaf folder itself succeeded in this job (an
atomic create-or-fail, so a folder that appears between a check and the creation is never claimed). Everything else
(existing folder, Resume, unresolved doubt) is protected and never touched.

A failed job may remove its folder only through ``discard_failed_output``, which deletes nothing but service files
(``<timestring>_settings.txt`` / ``<timestring>_report.json``) that this job proved it wrote, then calls ``os.rmdir``.
There is no recursive deletion: any unknown file, sub-folder, link or temporary file keeps the folder.
"""

import os
import stat


def _is_link_or_reparse(path):
    """True for a symlink or a Windows junction / other reparse point (never follows the link)."""
    try:
        st = os.lstat(path)
    except OSError:
        return True  # cannot tell -> treat as protected
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class OutputOwnership:
    """Job-scoped record of the output directory and what this job proved to have created in it."""

    def __init__(self, path, created=False, identity=None, resume=False, output_root=None):
        self.path = path
        self.created = bool(created)
        self.identity = identity            # (st_dev, st_ino) of the leaf folder at creation
        self.resume = bool(resume)
        self.output_root = output_root
        self._owned_files = {}              # file name -> (size, mtime_ns) right after this job wrote it
        self.removed = False                # the folder was removed by this job

    def record_file(self, filename):
        """Register a service file this job just wrote itself (call only when it did not exist before)."""
        if not self.created or self.resume:
            return False
        try:
            full = os.path.join(self.path, os.path.basename(filename))
            if not _same_path(os.path.dirname(full), self.path) or _is_link_or_reparse(full):
                return False
            st = os.stat(full)
            self._owned_files[os.path.basename(full)] = (st.st_size, st.st_mtime_ns)
            return True
        except OSError:
            return False

    def owned_files(self):
        return dict(self._owned_files)


def claim_output_dir(outdir, resume=False, output_root=None):
    """Create the output directory and record whether this call created it. Raises like ``os.makedirs`` would."""
    path = os.path.realpath(outdir)
    root_real = os.path.realpath(output_root) if output_root else None
    if resume:
        os.makedirs(path, exist_ok=True)
        return OutputOwnership(path, created=False, resume=True, output_root=root_real)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    created = False
    try:
        os.mkdir(path)  # atomic: fails if the folder appeared meanwhile, so it is then not ours
        created = True
    except FileExistsError:
        os.makedirs(path, exist_ok=True)  # still raises when the existing entry is a file
    identity = None
    if created:
        try:
            st = os.lstat(path)
            identity = (st.st_dev, st.st_ino)
        except OSError:
            created = False  # cannot establish identity -> protected
    return OutputOwnership(path, created=created, identity=identity, resume=False, output_root=root_real)


def _removable_files(ownership):
    """Names of the files that may be deleted so the folder becomes empty, or None when the folder must stay."""
    path = ownership.path
    owned = ownership.owned_files()
    names = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or _is_link_or_reparse(entry.path):
                return None  # sub-folder, link or anything unusual
            signature = owned.get(entry.name)
            if signature is None:
                return None  # unknown file (frame, depth map, video, SRT, .part, user file, ...)
            st = entry.stat(follow_symlinks=False)
            if (st.st_size, st.st_mtime_ns) != signature:
                return None  # changed after this job wrote it
            names.append(entry.name)
    return names


def discard_failed_output(ownership, writer_confirmed, ram_frames_present=False):
    """Remove the output folder of a failed job when that is provably safe; True only if it is gone.

    Never raises. Every doubt, error or unconfirmed condition keeps the folder.
    """
    try:
        if ownership is None or ownership.removed:
            return bool(ownership is not None and ownership.removed)
        if not ownership.created or ownership.resume or not writer_confirmed or ram_frames_present:
            return False
        path = ownership.path
        if not path or ownership.identity is None:
            return False
        if ownership.output_root and _same_path(path, ownership.output_root):
            return False
        if _is_link_or_reparse(path) or not os.path.isdir(path):
            return False
        st = os.lstat(path)
        if (st.st_dev, st.st_ino) != ownership.identity:
            return False  # the folder was replaced
        names = _removable_files(ownership)
        if names is None:
            return False
        for name in names:
            os.unlink(os.path.join(path, name))
        os.rmdir(path)  # fails (and keeps the folder) if anything appeared meanwhile
        ownership.removed = True
        return True
    except Exception as exc:
        print(f"WARNING: Deforum kept the output folder (cleanup not possible): {exc}")
        return False
