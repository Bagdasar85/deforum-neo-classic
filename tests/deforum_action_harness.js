// Runs the real javascript/deforum.js against a minimal fake DOM / XHR / timers and prints JSON facts.
// Not a browser: it verifies the controller's state transitions and request handling only.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const buttons = {};
for (const name of ['generate', 'interrupt', 'interrupting', 'cancel_interpolation', 'skip']) {
    const classes = new Set();
    buttons['deforum_' + name] = {
        style: {}, disabled: false, textContent: name, title: '',
        classList: {toggle: (c, on) => on ? classes.add(c) : classes.delete(c), contains: (c) => classes.has(c)},
    };
}
const requests = [];
class XHR {
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader() {}
    send(body) { this.body = body ? JSON.parse(body) : null; requests.push(this); }
    answer(data, status = 200) { this.done = true; this.status = status; this.responseText = JSON.stringify(data); this.onloadend(); }
}
let timers = [];
let progressEnd = null;
const context = {
    XMLHttpRequest: XHR,
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    onUiUpdate: () => {},
    gradioApp: () => ({getElementById: (id) => buttons[id] || {}}),
    rememberGallerySelection: () => {},
    randomId: () => 'task(' + (++context.ids) + ')',
    requestProgress: (id, a, b, atEnd) => { progressEnd = atEnd; },
    create_submit_args: (args) => Array.from(args),
    ids: 0,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'javascript', 'deforum.js'), 'utf8'), context);
const action = context.deforumAction;

const view = () => {
    const shown = ['interrupt', 'interrupting', 'cancel_interpolation'].filter((n) => buttons['deforum_' + n].style.display === 'block');
    if (!shown.length) return {button: null, generate: !buttons.deforum_generate.disabled, pause: buttons.deforum_skip.style.display === 'block'};
    const b = buttons['deforum_' + shown[0]];
    return {button: shown[0], count: shown.length, label: b.textContent, enabled: !b.disabled, generate: !buttons.deforum_generate.disabled,
            pause: buttons.deforum_skip.style.display === 'block', full: b.classList.contains('neo-action-full')};
};
const pending = (method, part = '') => requests.filter((r) => !r.done && r.method === method && r.url.includes(part));
const tick = () => { const run = timers; timers = []; run.forEach((fn) => fn && fn()); };
let seq = 0;
const state = (id, phase, extra = {}) => ({id, phase, seq: ++seq, ...extra});
const poll = (id, phase) => { if (!pending('GET').length) tick(); pending('GET').pop().answer(state(id, phase)); };

const facts = {};
const id = context.submit_deforum(null, 'x')[0];
facts.submitted = view();
poll(id, 'unknown');
facts.queued = view();
poll(id, 'generating');
tick();
const stale = pending('GET')[0];                 // a poll already in flight when the user clicks
const staleData = state(id, 'generating');
action.interrupt();
facts.clicked = view();                          // before any answer from Python
action.interrupt();
action.interrupt();
facts.posts_after_repeat = pending('POST').length;
stale.answer(staleData);
facts.after_stale_poll = view();
pending('POST')[0].answer(state(id, 'stopping', {accepted: true}));
facts.confirmed = view();
progressEnd();                                   // Forge's progress bar ends before the job does
facts.after_progress_end_unanswered = view();
poll(id, 'saving');
facts.saving = view();
poll(id, 'finalizing');
facts.finalizing = view();
action.interrupt();                              // late click: nothing is sent
facts.posts_late = pending('POST').length;
poll(id, 'interpolating');
facts.interpolating = view();
action.cancelInterpolation();
facts.cancel_clicked = view();
action.cancelInterpolation();
facts.cancel_posts = pending('POST', 'cancel-interpolation').length;
pending('POST')[0].answer(null, 500);            // failed request: not left disabled
facts.cancel_failed = view();
action.cancelInterpolation();
pending('POST')[0].answer(state(id, 'interpolating', {accepted: false}));
facts.cancel_rejected = view();
action.cancelInterpolation();
pending('POST')[0].answer(state(id, 'cancelling', {accepted: true}));
facts.cancelling = view();
poll(id, 'done');
facts.done = view();

// next job: answers belonging to the previous one are ignored
const second = context.submit_deforum(null, 'x')[0];
const old = pending('GET').find((r) => r.url.includes(encodeURIComponent(second)));
old.answer({id, phase: 'interpolating', seq: 10000});
facts.other_job_answer = view();
poll(second, 'generating');
progressEnd();
facts.second_progress_end = view();
poll(second, 'unknown');                         // never reached Python (or server restarted)
facts.second_unknown_after_end = view();
console.log(JSON.stringify(facts));
