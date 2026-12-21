import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const page = readFileSync('apps/host-web/index.html', 'utf8');
const script = page.split('<script type="module">')[1].split('</script>')[0];

export function consolePage(addresses = [], launch = null) {
    const noop = () => {};
    const ctx = new Proxy({createLinearGradient: () => ({addColorStop: noop})}, {
        get: (target, key) => target[key] ?? noop
    });
    const nodes = {};
    const location = {hash:launch ? '#launch=test-ticket' : ''};
    const listeners = {};
    function navigate(hash) {
        location.hash = hash;
        listeners.hashchange();
    }
    const get = id => nodes[id] ??= {
        addEventListener(name, handler) { this['on' + name] = handler; },
        style: {},
        classList: {add: noop, remove: noop}, getContext: () => ctx,
        removeAttribute(key) { delete this[key]; },
        replaceChildren() { this.rows = []; },
        insertRow() {
            const cells = [];
            this.rows.push(cells);
            return {insertCell() {
                const cell = {appendChild: noop};
                cells.push(cell);
                return cell;
            }};
        }
    };
    const pending = [];
    let poll;
    const starts = [];
    let archive = [];
    vm.runInNewContext(script, {
        document: {
            createElement: () => ({}),
            getElementById: get,
            querySelectorAll: selector => selector.includes('#launch') ? [get('launch'), get('export')] : []
        },
        location, history:{replaceState(_, title, url) { location.hash = url.slice(url.indexOf('#')); }},
        window: {scrollTo:noop, addEventListener(name, fn) { listeners[name] = fn; }},
        AbortSignal, URLSearchParams, URL, Blob,
        fetch: async (path, options) => {
            if (launch && path === '/benchmark/launch') return launch(path, options, location.hash);
            if (launch && path === '/benchmark/status') return launch(path, options, location.hash);
            if (path === '/benchmark/addresses') return {ok:true, json:async () => ({addresses})};
            if (path === '/benchmark/history') {
                if (archive === null) return {status:404, json:async () => ({detail:'Not Found'})};
                return {ok:true, json:async () => ({runs:archive,persistent:true})};
            }
            if (path.startsWith('/benchmark/start?')) {
                starts.push(new URLSearchParams(path.split('?')[1]));
                return {ok:true, json:async () => ({job_id:'job-' + starts.length})};
            }
            const response = pending.shift();
            if (response instanceof Error) throw response;
            return response;
        },
        setInterval(handler) { poll = handler; }
    });
    const enqueue = data => pending.push({ok: true, json: async () => data});
    async function connect(data) {
        enqueue(data);
        get('token').value = 'temporary';
        get('authenticate').onsubmit({preventDefault: noop});
        await new Promise(resolve => setImmediate(resolve));
    }
    return {get, pending, enqueue, connect, poll, starts, navigate, setArchive(runs) { archive = runs; }};
}

export async function checkSnapshots([running, done]) {
    const {get, connect, enqueue, poll} = consolePage();
    await connect(running);
    if (get('computing').textContent !== 1) throw Error('Missing active worker');
    enqueue(done);
    await poll();
    if (get('tiles').textContent !== '64 / 64' || get('image').disabled ||
        !get('result').textContent.includes('Reference checksum matched')) {
        throw Error('Unexpected dashboard result: ' + get('result').textContent);
    }
}
