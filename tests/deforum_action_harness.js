// Runs the real javascript/deforum.js against a minimal fake DOM / XHR / timers and prints JSON facts.
// Not a browser: it verifies the controller's state transitions and request handling only.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const buttons = {};
for (const name of ['generate', 'interrupt', 'interrupting', 'cancel_interpolation', 'skip', 'open_generation_folder']) {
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
const alerts = [];
// Live timer doubles: Forge's progress bar, Gradio's elapsed text over one output, and a clock the test moves.
let clock = 0;
const classList = () => {
    const set = new Set();
    return {add: (c) => set.add(c), remove: (c) => set.delete(c), contains: (c) => set.has(c)};
};
const bar = {textContent: ''};
buttons.deforum_gallery_container = {previousElementSibling: {firstElementChild: bar}};
let timerNodes = [];
const timerNode = (text) => {
    const vars = {};
    const wrap = {classList: classList(), style: {setProperty: (k, v) => { vars[k] = v; }}, vars,
                  appendChild: (child) => { wrap.copy = child; child.remove = () => { wrap.copy = null; }; }};
    return {textContent: text, isConnected: true, classList: classList(), parentNode: wrap,
            cloneNode: () => ({textContent: '', classList: classList()})};
};
buttons.tab_deforum_interface = {querySelectorAll: () => timerNodes};
let title = '';
const context = {
    performance: {now: () => clock},
    formatTime: (seconds) => Math.floor(seconds) + 's',
    setTitle: (text) => { title = text; },
    alert: (message) => alerts.push(message),
    XMLHttpRequest: XHR,
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: (id) => { if (id) timers[id - 1] = null; },
    onUiUpdate: () => {},
    gradioApp: () => ({getElementById: (id) => buttons[id] || {}}),
    rememberGallerySelection: () => {},
    randomId: () => 'task(' + (++context.ids) + ')',
    requestProgress: (id, a, b, atEnd, onProgress) => { progressEnd = atEnd; context.onProgress = onProgress; },
    create_submit_args: (args) => Array.from(args),
    ids: 0,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'javascript', 'deforum.js'), 'utf8'), context);
const action = context.deforumAction;

const pauseView = () => {
    const b = buttons.deforum_skip;
    return b.style.display === 'block' ? [b.textContent, !b.disabled] : null;
};
const view = () => {
    const shown = ['interrupt', 'interrupting', 'cancel_interpolation'].filter((n) => buttons['deforum_' + n].style.display === 'block');
    if (!shown.length) return {button: null, generate: !buttons.deforum_generate.disabled, pause: pauseView()};
    const b = buttons['deforum_' + shown[0]];
    return {button: shown[0], count: shown.length, label: b.textContent, enabled: !b.disabled, generate: !buttons.deforum_generate.disabled,
            pause: pauseView(), full: b.classList.contains('neo-action-full')};
};
const folderEnabled = () => !buttons.deforum_open_generation_folder.disabled;
const pending = (method, part = '') => requests.filter((r) => !r.done && r.method === method && r.url.includes(part));
const tick = () => { const run = timers; timers = []; run.forEach((fn) => fn && fn()); };
let seq = 0;
const state = (id, phase, extra = {}) => ({id, phase, seq: ++seq, can_pause: true, folder: false, ...extra});
const poll = (id, phase, extra) => { if (!pending('GET').length) tick(); pending('GET').pop().answer(state(id, phase, extra)); };
const answer = (part, data, status) => pending('POST', part)[0].answer(data, status);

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
facts.done_not_settled = view();                 // Gradio has not delivered the callback yet
action.callbackSettled();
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
action.callbackSettled();

// ---- pause / resume ------------------------------------------------------------------------------------------------
const third = context.submit_deforum(null, 'x')[0];
poll(third, 'generating', {can_pause: null});    // model still loading
facts.preparing = view();
action.togglePause();                            // not pausable yet: nothing is sent
facts.posts_preparing = pending('POST').length;
poll(third, 'generating');
facts.running = view();
action.togglePause();
facts.pause_clicked = view();
action.togglePause();
facts.pause_posts = pending('POST', '/pause').length;
poll(third, 'generating');
facts.pause_stale_poll = view();
answer('/pause', state(third, 'pausing', {accepted: true}));
facts.pausing = view();
poll(third, 'paused');
facts.paused = view();
action.togglePause();
facts.resume_clicked = view();
answer('/resume', state(third, 'generating', {accepted: true}));
facts.resumed = view();
action.togglePause();                            // second cycle
answer('/pause', state(third, 'paused', {accepted: true}));
action.togglePause();
answer('/resume', null, 500);                    // failed request: back to the authoritative state
facts.resume_failed = view();
action.togglePause();
answer('/resume', state(third, 'generating', {accepted: true}));
action.togglePause();                            // pause unanswered ...
action.interrupt();                              // ... Interrupt overtakes it
facts.interrupt_over_pause = view();
facts.posts_overtaken = pending('POST').map((r) => r.url.split('/').pop());
answer('/pause', state(third, 'pausing', {accepted: true}));
facts.after_old_pause_answer = view();
answer('/interrupt', state(third, 'stopping', {accepted: true}));
facts.stopping_from_pause = view();
poll(third, 'done');
action.callbackSettled();

const fourth = context.submit_deforum(null, 'x')[0];
poll(fourth, 'paused');
facts.next_paused = view();
action.interrupt();
facts.interrupt_while_paused = view();
answer('/interrupt', state(fourth, 'stopping', {accepted: true}));
poll(fourth, 'done');
action.callbackSettled();
facts.after_interrupted_pause = view();

const unsupported = context.submit_deforum(null, 'x')[0];
facts.fresh_job = view();
poll(unsupported, 'generating', {can_pause: false});
facts.unsupported = view();
action.togglePause();
facts.posts_unsupported = pending('POST').length;
action.callbackSettled();                        // callback delivered before the status said done
facts.settled_first = view();
poll(unsupported, 'done');
facts.settled_then_done = view();

// ---- generation folder ---------------------------------------------------------------------------------------------
action.openFolder();                             // nothing established so far
facts.folder_none = [folderEnabled(), pending('POST').length];
const a = context.submit_deforum(null, 'x')[0];
facts.folder_new_job = folderEnabled();
poll(a, 'generating', {folder: true});
facts.folder_running = folderEnabled();
action.openFolder();
facts.folder_request = pending('POST', '/open-folder')[0].body;
answer('/open-folder', {opened: true});
poll(a, 'done', {folder: true});
action.callbackSettled();
const b = context.submit_deforum(null, 'x')[0];  // next job: the displayed result stays until it has its own folder
action.openFolder();
facts.folder_previous = [folderEnabled(), pending('POST', '/open-folder')[0].body.id === a];
answer('/open-folder', {opened: false, error: 'gone'});
facts.folder_alerts = alerts.slice();
poll(b, 'done');                                 // ran, established nothing: no fallback to the older folder
action.callbackSettled();
facts.folder_after_empty_job = [folderEnabled(), b !== a];
facts.ids = {a, b};

// ---- live timers: paused time is not counted ------------------------------------------------------------------------
// The server's ETA is elapsed * (1 - p) / p from wall time; ``elapsed`` below is that wall time.
const at = (seconds) => { clock = seconds * 1000; };
const forge = (elapsed, p) => {
    const eta = elapsed * (1 - p) / p;
    bar.textContent = Math.round(p * 100) + '% ETA: ' + Math.floor(eta) + 's';   // what Forge writes before calling back
    context.onProgress({progress: p, eta: eta});
    return bar.textContent;
};
const gradio = (node, elapsed) => {
    node.textContent = 'processing | ' + elapsed.toFixed(1) + '/100.0s';
    tick();
    return node.parentNode.copy ? node.parentNode.copy.textContent : node.textContent;
};
const marks = (node) => [node.classList.contains('neo-native-time'), node.parentNode.classList.contains('neo-eta-held'),
                         !!node.parentNode.copy];

at(0);
const t = context.submit_deforum(null, 'x')[0];
const node = timerNode('processing | 0.0s');
const other = timerNode('processing | 1.0s');                 // another event of the tab, much younger than this job
timerNodes = [node];
const live = facts.live = {};
at(38);
poll(t, 'generating', {paused_seconds: 0});
live.running = [gradio(node, 38), forge(38, 0.25), marks(node)];
poll(t, 'pausing', {paused_seconds: 0});
at(40);
live.pausing = [gradio(node, 40), forge(40, 0.25)];
at(40);
poll(t, 'paused', {paused_seconds: 0});
live.paused = [gradio(node, 40), forge(40, 0.25), marks(node)];
timerNodes = [node, other];
at(100);
poll(t, 'paused', {paused_seconds: 60});
at(160);
live.paused_later = [gradio(node, 160), forge(160, 0.25), title, node.parentNode.vars['--neo-eta'], marks(other)];
timerNodes = [node];
at(160);
poll(t, 'generating', {paused_seconds: 120});
at(170);
live.resumed = [gradio(node, 170), forge(170, 0.5)];
poll(t, 'paused', {paused_seconds: 120});
at(200);
live.second_pause = [gradio(node, 200), forge(200, 0.5)];
action.interrupt();
answer('/interrupt', state(t, 'stopping', {paused_seconds: 150}));
at(204);
live.interrupted = [gradio(node, 204), forge(204, 0.5)];
poll(t, 'done', {paused_seconds: null});
live.done_unsettled = gradio(node, 206);
action.callbackSettled();
live.released = marks(node);

// a poll of the finished job arrives late: it must not pause the next one
at(300);
const n = context.submit_deforum(null, 'x')[0];
const fresh = timerNode('processing | 0.0s');
timerNodes = [fresh];
poll(n, 'generating', {paused_seconds: 0});
action.togglePause();
answer('/pause', {id: t, phase: 'paused', seq: 100000, paused_seconds: 999, can_pause: true, folder: false});
at(310);
live.next_job = [gradio(fresh, 10), forge(10, 0.5), marks(fresh)];

// paused when the job ends without any further state: counting stops at the last known value
poll(n, 'paused', {paused_seconds: 0});
at(330);
gradio(fresh, 30);
poll(n, 'done', {paused_seconds: null});
at(350);
live.ended_while_paused = gradio(fresh, 50);
fresh.isConnected = false;                                    // Gradio removed its tracker text
tick();
live.removed_by_gradio = marks(fresh);
action.callbackSettled();
console.log(JSON.stringify(facts));
