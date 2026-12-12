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

"""Where a generation writes its files: the rules shared by generation (args.process_args) and the Overview preview.

No Forge imports and no file system writes: nothing here creates, reserves or probes a directory. Creating the custom
root and checking write access stays in ``settings.resolve_shifter_output_root``, which only generation calls.
"""

import os
import re

# Settings JSON key and component name of the optional custom output root (historical name, kept for compatibility).
OUTPUT_ROOT_KEY = "shifter_output_root"

_PLACEHOLDER = re.compile(r"{(\w+)}")


class OutputRootError(ValueError):
    """The custom output root cannot be used. Never answered by falling back to the default root."""


def strip_output_root(value):
    """Raw setting value -> text without surrounding blanks and one pair of double quotes ('' = default root)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise OutputRootError(f"{OUTPUT_ROOT_KEY} must be a string path, got {type(value).__name__}")
    raw = value.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1].strip()
    return raw


def normalize_output_root(value):
    """None for the default root, else the normalized absolute custom root. String checks only."""
    raw = strip_output_root(value)
    if not raw:
        return None
    if os.name == 'nt' and not os.path.splitdrive(raw)[0]:
        raise OutputRootError(f"{OUTPUT_ROOT_KEY} must be an absolute path with a drive letter or UNC share: '{value}'")
    if not os.path.isabs(raw):
        raise OutputRootError(f"{OUTPUT_ROOT_KEY} must be an absolute path: '{value}'")
    return os.path.normpath(raw)


def default_output_root(opts):
    """The standard Forge output root of a Deforum generation (same precedence for generation and preview)."""
    return opts.outdir_samples or opts.outdir_img2img_samples


def destination_path(output_root, batch_dir_name):
    """The job directory: relative Forge roots are relative to the working directory of WebUI."""
    return os.path.realpath(os.path.join(os.getcwd(), output_root, str(batch_dir_name)))


def custom_placeholder_format(value_dict, placeholder_match):
    key = placeholder_match.group(1).lower()
    value = value_dict.get(key, key) or "_"
    if isinstance(value, dict) and value:
        first_key = list(value.keys())[0]
        value = str(value[first_key][0]) if isinstance(value[first_key], list) and value[first_key] else str(
            value[first_key])
    return str(value)[:50]


def format_batch_name(template, values, pending=()):
    """Batch name -> directory name. Placeholders listed in ``pending`` (lower case) stay as written, because their
    value does not exist yet; everything else is formatted exactly as for a generation."""
    held = []

    def replace(match):
        if match.group(1).lower() in pending:
            held.append(match.group(0))
            return f"\x00{len(held) - 1}\x00"
        return custom_placeholder_format(values, match)

    text = _PLACEHOLDER.sub(replace, str(template))
    text = re.sub(r'[{}]+', '', text)  # leftover braces
    text = re.sub(r'[<>:"/\\|?*\s,]', '_', text)
    text = text.rstrip('_')
    return re.sub("\x00(\\d+)\x00", lambda m: held[int(m.group(1))], text)


def placeholder_names(template):
    return [name.lower() for name in _PLACEHOLDER.findall(str(template))]


def plan_destination(root_value, batch_name, values, generation_names, default_root):
    """Prospective destination of the next generation, without touching the file system beyond path resolution.

    ``values``: lower-case placeholder values already known now. ``generation_names``: every name a generation could
    substitute; one of those without a known value is reported as pending instead of being guessed.
    Raises OutputRootError for an unusable custom root.
    """
    custom = normalize_output_root(root_value)
    root = custom or default_root
    names = placeholder_names(batch_name)
    pending = sorted({n for n in names if n in generation_names and n not in values})
    name = format_batch_name(batch_name or "", values, pending)
    full = os.path.join(os.getcwd(), root, name)
    # A UNC share is not resolved here: realpath would reach out to the network just to draw a preview.
    path = os.path.normpath(full) if full.startswith(('\\\\', '//')) else destination_path(root, name)
    return {"path": os.path.normpath(path), "custom": custom is not None, "pending": pending}
