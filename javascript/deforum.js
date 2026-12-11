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

function submit_deforum(){
    rememberGallerySelection('deforum_gallery')
    showSubmitButtons('deforum', false)

    var id = randomId()
    requestProgress(id, gradioApp().getElementById('deforum_gallery_container'), gradioApp().getElementById('deforum_gallery'), function(){
        showSubmitButtons('deforum', true)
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
