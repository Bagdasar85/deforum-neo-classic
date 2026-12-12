/*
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

Contact the authors: https://deforum.github.io/
*/

// One contextual action in the Generate button area, driven by the job phase reported by Python (job_lifecycle.py).
// A click switches the button at once; the backend answer then confirms or reverts it.
var deforumAction = (function () {
    const ROUTE = './deforum_ui/job';
    const POLL_MS = 400;
    const VIEWS = {
        generating: {button: 'interrupt', label: 'Interrupt', enabled: true, pause: true},
        stopping: {button: 'interrupting', label: 'Interrupting\u2026'},
        saving: {button: 'interrupting', label: 'Saving frames\u2026'},
        finalizing: {button: 'interrupting', label: 'Finalizing video\u2026'},
        interpolating: {button: 'cancel_interpolation', label: 'Cancel interpolation', enabled: true},
        cancelling: {button: 'interrupting', label: 'Cancelling\u2026'},
    };
    let job = null;

    function render(phase) {
        const view = VIEWS[phase];  // undefined: idle
        const byId = (name) => gradioApp().getElementById('deforum_' + name);
        ['interrupt', 'interrupting', 'cancel_interpolation'].forEach((name) => {
            const button = byId(name);
            if (!button) return;
            const active = !!view && view.button === name;
            button.style.display = active ? 'block' : 'none';
            button.disabled = !(active && view.enabled);
            if (!active) return;
            button.textContent = view.label;
            button.title = view.label;
            button.classList.toggle('neo-action-full', !view.pause);
        });
        const pause = byId('skip');
        if (pause) pause.style.display = view && view.pause ? 'block' : 'none';
        const generate = byId('generate');
        if (generate) generate.disabled = !!view;  // also blocks Ctrl+Enter from queueing an overlapping job
    }

    function http(method, url, body, done) {
        const xhr = new XMLHttpRequest();
        xhr.open(method, url, true);
        xhr.timeout = 10000;
        xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.onloadend = function () {
            let data = null;
            if (xhr.status === 200) {
                try { data = JSON.parse(xhr.responseText); } catch (_) {}
            }
            done(data);
        };
        xhr.send(body ? JSON.stringify(body) : null);
    }

    function finish() {
        clearTimeout(job.timer);
        job = null;
        render('idle');
    }

    function apply(current, data) {
        if (job !== current || data.id !== current.id) return;  // response of an earlier job
        // Forge's progress bar ended and Python knows nothing about the job: it never ran (or the server restarted).
        if (data.phase === 'done' || (data.phase === 'unknown' && current.ended)) { finish(); return; }
        if (data.seq < current.seq) return;  // out of order
        current.seq = data.seq;
        if (data.phase !== 'unknown') current.phase = data.phase;  // unknown: still queued
        // Until the command is answered, a poll that still shows the old phase must not undo the immediate change.
        if (current.pending && current.phase === current.pending.from) return;
        render(current.phase);
    }

    function schedule(current) {
        clearTimeout(current.timer);
        current.timer = setTimeout(() => poll(current), POLL_MS);
    }

    function poll(current) {
        if (job !== current || current.polling) return;
        clearTimeout(current.timer);
        current.polling = true;
        http('GET', ROUTE + '?id=' + encodeURIComponent(current.id), null, (data) => {
            current.polling = false;
            if (job !== current) return;
            if (data) {
                current.failures = 0;
                apply(current, data);
            } else if (++current.failures >= 5 && current.ended) {
                finish();
            }
            if (job === current) schedule(current);
        });
    }

    function command(path, from, optimistic) {
        const current = job;
        if (!current || current.pending || current.phase !== from) return;  // repeated or late click
        current.pending = {from: from};
        render(optimistic);
        http('POST', ROUTE + path, {id: current.id}, (data) => {
            current.pending = null;
            if (job !== current) return;
            if (data) apply(current, data);
            if (job === current) render(current.phase);  // rejected or failed: back to the authoritative state
        });
    }

    return {
        start(id) {
            if (job) clearTimeout(job.timer);
            job = {id: id, phase: 'generating', seq: 0, failures: 0, ended: false, pending: null, polling: false, timer: null};
            render(job.phase);
            poll(job);
        },
        // Forge's progress bar disappeared. That is not proof that the job is over: ask Python.
        progressEnded(id) {
            if (!job || job.id !== id) return;
            job.ended = true;
            poll(job);
        },
        interrupt() { command('/interrupt', 'generating', 'stopping'); },
        cancelInterpolation() { command('/cancel-interpolation', 'interpolating', 'cancelling'); },
    };
})();

function submit_deforum(){
    rememberGallerySelection('deforum_gallery')

    var id = randomId()
    deforumAction.start(id)
    requestProgress(id, gradioApp().getElementById('deforum_gallery_container'), gradioApp().getElementById('deforum_gallery'), function(){
        deforumAction.progressEnded(id)
    })

    var res = create_submit_args(arguments)

    res[0] = id

    return res
}

// Deforum-only modal. Gradio updates the HTML; the browser owns focus, Escape and modal behavior.
onUiUpdate(function () {
    const root = gradioApp();
    const dialog = root.querySelector('#deforum_error_dialog dialog[data-neo-error]');
    if (!dialog || dialog.dataset.neoBound) return;
    dialog.dataset.neoBound = '1';
    dialog.querySelector('[data-neo-error-close]').addEventListener('click', () => dialog.close());
    const copy = dialog.querySelector('[data-neo-error-copy]');
    copy.addEventListener('click', async () => {
        const text = Array.from(dialog.querySelectorAll('h2, p, pre')).map(el => el.textContent).join('\n');
        let ok = false;
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(text);
                ok = true;
            }
        } catch (_) {}
        if (!ok) {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.cssText = 'position:absolute;left:-9999px;top:0;';
            dialog.appendChild(ta);
            ta.select();
            try { ok = document.execCommand('copy'); } catch (_) {}
            ta.remove();
        }
        copy.textContent = ok ? 'Copied' : 'Copy failed';
    });
    if (!dialog.open) {
        dialog.showModal();
        document.documentElement.classList.add('neo-error-modal-open');
        const locked = [];
        // Forge may scroll an ancestor rather than the document itself.
        for (let node = dialog.parentElement; node; node = node.parentElement || node.getRootNode().host) {
            if (node === document.body || node === document.documentElement) continue;
            if (/auto|scroll/.test(getComputedStyle(node).overflowY)) {
                locked.push([node, node.style.getPropertyValue('overflow-y'), node.style.getPropertyPriority('overflow-y')]);
                node.style.setProperty('overflow-y', 'hidden', 'important');
            }
        }
        const unlock = () => {
            observer.disconnect();
            locked.forEach(([node, value, priority]) => {
                if (value) node.style.setProperty('overflow-y', value, priority);
                else node.style.removeProperty('overflow-y');
            });
            if (!root.querySelector('#deforum_error_dialog dialog[open]'))
                document.documentElement.classList.remove('neo-error-modal-open');
        };
        const observer = new MutationObserver(() => {
            if (!dialog.isConnected || !dialog.open) unlock();
        });
        observer.observe(root, {childList: true, subtree: true, attributes: true, attributeFilter: ['open']});
        dialog.addEventListener('close', unlock, {once: true});
    }
});

// A new Generation Report starts at the top. A new report is a new .neo-report node (Gradio re-renders the HTML), so an identical
// repeated error is detected too; opening <details> or resizing keeps the node, so it never resets the scroll position.
onUiUpdate(function () {
    const host = gradioApp().querySelector('#html_log_deforum');
    if (!host) return;
    const report = host.querySelector('.neo-report');
    const text = host.textContent;
    if (host._neoReportText === undefined) { host._neoReportText = text; host._neoReportNode = report; return; }
    if (host._neoReportNode !== report || host._neoReportText !== text) {
        host._neoReportNode = report;
        host._neoReportText = text;
        host.scrollTop = 0;
    }
});
