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

// Generate area and generation folder button, driven by the job state reported by Python (job_lifecycle.py).
// A click switches the button at once; the backend answer then confirms or reverts it.
var deforumAction = (function () {
    const ROUTE = './deforum_ui/job';
    const POLL_MS = 400;
    const interrupt = {button: 'interrupt', label: 'Interrupt', enabled: true};
    const VIEWS = {
        generating: {...interrupt, pause: {label: 'Pause', enabled: true}},
        pausing: {...interrupt, pause: {label: 'Pausing\u2026'}},
        paused: {...interrupt, pause: {label: 'Resume', enabled: true}},
        resuming: {...interrupt, pause: {label: 'Resuming\u2026'}},
        stopping: {button: 'interrupting', label: 'Interrupting\u2026'},
        saving: {button: 'interrupting', label: 'Saving frames\u2026'},
        finalizing: {button: 'interrupting', label: 'Finalizing video\u2026'},
        interpolating: {button: 'cancel_interpolation', label: 'Cancel interpolation', enabled: true},
        cancelling: {button: 'interrupting', label: 'Cancelling\u2026'},
        finishing: {button: 'interrupting', label: 'Finishing\u2026'},  // job over, Gradio still delivering its result
    };
    let job = null;
    let shownFolder = null;  // id of the job whose folder belongs to the displayed result
    let shownDir = null;     // and that folder's path, as reported by the engine

    const byId = (name) => gradioApp().getElementById('deforum_' + name);
    const folderTarget = () => (job && job.folder ? job.id : shownFolder);

    function render(phase) {
        const view = VIEWS[phase];  // undefined: idle
        // canPause: null until the renderer declares it, false for a renderer without a pause checkpoint.
        const canPause = job ? job.canPause : null;
        const pauseView = view && view.pause && !(phase === 'generating' && canPause === false) ? view.pause : null;
        ['interrupt', 'interrupting', 'cancel_interpolation'].forEach((name) => {
            const button = byId(name);
            if (!button) return;
            const active = !!view && view.button === name;
            button.style.display = active ? 'block' : 'none';
            button.disabled = !(active && view.enabled);
            if (!active) return;
            button.textContent = view.label;
            button.title = view.label;
            button.classList.toggle('neo-action-full', !pauseView);
        });
        const pause = byId('skip');
        if (pause) {
            pause.style.display = pauseView ? 'block' : 'none';
            pause.disabled = !(pauseView && pauseView.enabled && (phase !== 'generating' || canPause === true));
            if (pauseView) {
                pause.textContent = pauseView.label;
                pause.title = pauseView.label;
            }
        }
        const generate = byId('generate');
        if (generate) generate.disabled = !!view;  // also blocks Ctrl+Enter from queueing an overlapping job
        const folder = byId('open_generation_folder');
        if (folder) folder.disabled = !folderTarget();
        showJobDir(job && job.folder ? job.dir : shownDir);
    }

    // The actual folder on Overview follows the same job as the folder button, never the editable settings.
    function showJobDir(dir) {
        const host = byId('overview_job_dir');
        const slot = host && host.querySelector && host.querySelector('.neo-job-dir');
        if (!slot) return;
        slot.hidden = !dir;
        const path = slot.querySelector('code');
        if (path.textContent !== (dir || '')) path.textContent = dir || '';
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

    // ---- live timers: time actually spent paused does not count --------------------------------------------------------
    // Python measures the pause (job_lifecycle.py) and reports ``paused_seconds``. Two clocks are on screen and neither
    // knows about it: Forge's progress bar (ETA from wall time) and Gradio's elapsed timer over this job's outputs.
    // Nothing is touched until this job has really been paused.
    const PAINT_MS = 100;
    const TIMER_TEXT = /(\d+(?:\.\d+)?)(?=(?:\/(\d+(?:\.\d+)?))?s\s*$)/;  // "12.3s" or "12.3/45.0s"

    const pausedNow = (current) => current.pausedBase
        + (current.pausedSince === null ? 0 : (performance.now() - current.pausedSince) / 1000);

    function notePause(current, data) {
        if (typeof data.paused_seconds !== 'number') return;
        const waiting = data.phase === 'paused';
        current.pausedBase = data.paused_seconds;
        current.pausedSince = waiting ? performance.now() : null;
        if (!waiting) current.heldBar = null;
        if ((waiting || data.paused_seconds > 0) && current.painter === null) paint(current);
    }

    function paint(current) {
        current.painter = null;
        if (job !== current) return;
        const root = gradioApp();
        const tab = root.getElementById('tab_deforum_interface');
        const age = (performance.now() - current.startedAt) / 1000;
        const paused = pausedNow(current);
        (tab ? tab.querySelectorAll('.progress-text:not(.neo-held-time)') : []).forEach((native) => {
            const match = native.textContent.match(TIMER_TEXT);
            let entry = current.timers.get(native);
            // A clock younger than this job belongs to some other event of the tab.
            if (!match || (!entry && +match[1] < age - 2)) return;
            if (!entry) {
                const copy = native.cloneNode(false);  // same Gradio classes: same place and look
                copy.classList.add('neo-held-time');
                native.parentNode.appendChild(copy);
                native.classList.add('neo-native-time');
                current.timers.set(native, entry = {copy: copy, wrap: native.parentNode, held: null});
            }
            let shown = Math.max(0, +match[1] - paused);
            if (current.pausedSince === null) entry.held = null;
            else shown = entry.held = entry.held === null ? shown : entry.held;
            entry.copy.textContent = native.textContent.replace(TIMER_TEXT, shown.toFixed(1));
            if (match[2] > 0) {  // Gradio's sweeping ETA background follows the same clock
                entry.wrap.classList.add('neo-eta-held');
                entry.wrap.style.setProperty('--neo-eta', 'translateX(' + (Math.min(shown / match[2], 1) * 100 - 100) + '%)');
            }
        });
        current.timers.forEach((entry, native) => {
            if (native.isConnected === false) { restore(entry, native); current.timers.delete(native); }
        });
        current.painter = setTimeout(() => paint(current), PAINT_MS);
    }

    // The wrapper is remembered: Gradio removes its text node on completion, the wrapper stays for the next event.
    function restore(entry, native) {
        entry.copy.remove();
        native.classList.remove('neo-native-time');
        entry.wrap.classList.remove('neo-eta-held');
    }

    // Gradio's own display comes back as it was; called when the job is over or replaced.
    function releaseTimers(current) {
        clearTimeout(current.painter);
        current.painter = null;
        current.timers.forEach(restore);
        current.timers.clear();
    }

    // onProgress of this job's requestProgress(): runs right after Forge has written its bar text.
    function correctProgress(id, res) {
        const current = job;
        if (!current || current.id !== id || !res || !res.eta || !(res.progress > 0)) return;
        const paused = pausedNow(current);
        if (!(paused > 0) && current.pausedSince === null) return;
        const anchor = byId('gallery_container');
        const holder = anchor && anchor.previousElementSibling;  // Forge inserts .progressDiv right before it
        const bar = holder && holder.firstElementChild;
        if (!bar) return;
        // Forge: eta = elapsed * (1 - p) / p, elapsed = wall time. Take the paused part out of elapsed.
        const eta = Math.max(0, res.eta - paused * (1 - res.progress) / res.progress);
        let text = bar.textContent.replace(/ETA: .*$/, 'ETA: ' + formatTime(eta));
        if (current.pausedSince !== null) text = current.heldBar = current.heldBar || text;
        bar.textContent = text;
        setTitle((res.progress * 100).toFixed(0) + '% ' + text.slice(text.indexOf('ETA: ')));
    }

    function finish() {
        clearTimeout(job.timer);
        releaseTimers(job);
        // A job that ran replaces the displayed result; one that never ran leaves the previous one in place.
        if (job.seen) {
            shownFolder = job.folder ? job.id : null;
            shownDir = job.folder ? job.dir : null;
        }
        job = null;
        render('idle');
    }

    // Generate returns only when the job is over AND Gradio has delivered the callback of its submit.
    function settle(current) {
        if (current.settled) finish();
        else render('finishing');
    }

    function apply(current, data) {
        if (job !== current || data.id !== current.id) return;  // response of an earlier job
        if (data.phase === 'done') {
            if (current.pausedSince !== null) {  // ended while paused: keep what was measured, stop counting
                current.pausedBase = pausedNow(current);
                current.pausedSince = null;
            }
            current.done = current.seen = true;
            current.folder = !!data.folder;
            current.dir = data.output_dir || null;
            showJobDir(current.folder ? current.dir : null);
            settle(current);
            return;
        }
        // Forge's progress bar ended and Python knows nothing about the job: it never ran (or the server restarted).
        if (data.phase === 'unknown' && current.ended) { finish(); return; }
        if (data.seq < current.seq) return;  // out of order
        current.seq = data.seq;
        notePause(current, data);
        if (data.phase !== 'unknown') {  // unknown: still queued
            current.seen = true;
            current.phase = data.phase;
            current.canPause = data.can_pause;
            current.folder = !!data.folder;
            current.dir = data.output_dir || null;
        }
        // Until the command is answered, a poll that still shows the old phase must not undo the immediate change.
        if (current.pending && current.pending.from.includes(current.phase)) return;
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
        if (!current || current.done || !from.includes(current.phase)) return;  // late click
        // One command at a time; Interrupt may overtake a pause / resume that is still unanswered.
        if (current.pending && (path !== '/interrupt' || current.pending.path === path)) return;
        const mine = current.pending = {path: path, from: from};
        render(optimistic);
        http('POST', ROUTE + path, {id: current.id}, (data) => {
            if (job !== current) return;
            const latest = current.pending === mine;
            if (latest) current.pending = null;
            if (data) apply(current, data);
            if (latest && job === current && !current.done) render(current.phase);  // rejected or failed: authoritative state
        });
    }

    return {
        start(id) {
            if (job) {
                clearTimeout(job.timer);
                releaseTimers(job);
                if (job.folder) { shownFolder = job.id; shownDir = job.dir; }
            }
            job = {id: id, phase: 'generating', seq: 0, failures: 0, ended: false, settled: false, done: false, seen: false,
                   canPause: null, folder: false, dir: null, pending: null, polling: false, timer: null,
                   startedAt: performance.now(), pausedBase: 0, pausedSince: null, heldBar: null, painter: null, timers: new Map()};
            render(job.phase);
            poll(job);
        },
        // Forge's progress bar disappeared. That is not proof that the job is over: ask Python.
        progressEnded(id) {
            if (!job || job.id !== id) return;
            job.ended = true;
            poll(job);
        },
        progress: correctProgress,
        // Gradio has delivered (or failed) the Generate callback.
        callbackSettled() {
            if (!job) return;
            job.settled = true;
            if (job.done) finish();
            else poll(job);
        },
        interrupt() { command('/interrupt', ['generating', 'pausing', 'paused'], 'stopping'); },
        togglePause() {
            if (!job) return;
            if (job.phase === 'paused') command('/resume', ['paused'], 'resuming');
            else if (job.canPause) command('/pause', ['generating'], 'pausing');
        },
        cancelInterpolation() { command('/cancel-interpolation', ['interpolating'], 'cancelling'); },
        openFolder() {
            const id = folderTarget();
            if (!id) return;
            http('POST', ROUTE + '/open-folder', {id: id}, (data) => {
                if (!data) alert('The generation folder could not be opened: the server did not answer.');
                else if (!data.opened) alert(data.error);
            });
        },
    };
})();

// Output Root (Output tab) and Output Directory (Overview), see ui_output.py.
var deforumOutput = (function () {
    const input = (id) => gradioApp().querySelector('#' + id + ' textarea, #' + id + ' input');
    let browsing = false;

    // Hand the value to Gradio exactly as typing and leaving the field would.
    function commit(field, value) {
        field.value = value;
        field.dispatchEvent(new Event('input', {bubbles: true}));
        field.dispatchEvent(new FocusEvent('blur'));
    }

    return {
        browse() {
            const field = input('deforum_output_root');
            if (!field || browsing) return;
            browsing = true;
            const button = gradioApp().getElementById('deforum_output_root_browse');
            if (button) button.disabled = true;
            const done = (data) => {
                browsing = false;
                if (button) button.disabled = false;
                if (!data) alert('The folder dialog could not be opened: the server did not answer.');
                else if (data.error) alert(data.error);
                else if (data.path) commit(field, data.path);  // cancelled: the value stays as it was
            };
            const xhr = new XMLHttpRequest();
            xhr.open('POST', './deforum_ui/pick-folder', true);
            xhr.setRequestHeader('Content-Type', 'application/json');
            xhr.onloadend = function () {
                let data = null;
                if (xhr.status === 200) {
                    try { data = JSON.parse(xhr.responseText); } catch (_) {}
                }
                done(data);
            };
            xhr.send(JSON.stringify({initial: field.value}));
        },
        async copy() {
            const field = input('deforum_overview_output_dir');
            const button = gradioApp().getElementById('deforum_overview_copy_output_dir');
            const flash = (state, label) => {
                if (!button) return;
                button.dataset.neoFlash = state;
                button.setAttribute('aria-label', label);
                clearTimeout(button._neoFlash);
                button._neoFlash = setTimeout(() => { delete button.dataset.neoFlash; button.removeAttribute('aria-label'); }, 1400);
            };
            const text = field ? field.value : '';  // the whole value, not the visibly truncated part
            if (!text) { flash('empty', 'No output directory to copy'); return; }
            let ok = false;
            try {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(text);
                    ok = true;
                }
            } catch (_) {}
            if (!ok) {  // non-secure context (e.g. LAN http): legacy copy through a temporary textarea
                const ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
                document.body.appendChild(ta);
                ta.select();
                try { ok = document.execCommand('copy'); } catch (_) {}
                ta.remove();
            }
            ok ? flash('ok', 'Copied') : flash('fail', 'Copy failed');
        },
    };
})();

function submit_deforum(){
    rememberGallerySelection('deforum_gallery')

    var id = randomId()
    deforumAction.start(id)
    requestProgress(id, gradioApp().getElementById('deforum_gallery_container'), gradioApp().getElementById('deforum_gallery'), function(){
        deforumAction.progressEnded(id)
    }, function(res){
        deforumAction.progress(id, res)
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
