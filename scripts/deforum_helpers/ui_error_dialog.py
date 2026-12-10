"""Deforum-only settings-load error dialog. No Forge or Gradio imports."""
import html
import os
import uuid


def settings_path_error(value, operation):
    if not isinstance(value, str) or not value.strip():
        return ("Settings path required", "Enter a settings file path or use Copy JSON Path in Deforum Shifter.", "")
    path = value.strip()
    if path.lstrip("\ufeff").startswith(("{", "[")):
        return ("Settings path required", "The supplied text is JSON, not a file path. Use Copy JSON Path in Deforum Shifter, then Paste & Load.", "JSON content omitted.")
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1]
    if not path or "\n" in path or "\r" in path or "\x00" in path:
        return ("Invalid settings path", "Enter a single file path. Settings were not loaded.", "")
    try:
        exists = os.path.isfile(os.path.realpath(path))
    except (OSError, ValueError):
        exists = False
    if not exists:
        return ("Settings file not found", "Check the path or export the settings again. Settings were not loaded.", "No file exists at the supplied path.")
    return None


def error_dialog_html(title, message, details=""):
    # Unique token ensures the same error can be reopened on successive attempts.
    esc = html.escape
    detail = str(details or "")[:4096]
    detail_html = (f'<details><summary>Technical details</summary><pre class="neo-error-details">{esc(detail)}</pre></details>'
                   if detail.strip() else "")
    return (
        f'<dialog class="neo-error-dialog" data-neo-error="{uuid.uuid4().hex}" aria-labelledby="neo-error-title">'
        f'<h2 id="neo-error-title">{esc(title)}</h2><p>{esc(message)}</p>' +
        detail_html +
        '<div class="neo-error-actions"><button type="button" data-neo-error-copy>Copy details</button>'
        '<button type="button" data-neo-error-close autofocus>Close</button></div></dialog>'
    )
