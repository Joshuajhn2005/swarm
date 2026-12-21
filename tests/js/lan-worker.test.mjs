import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const page = readFileSync('benchmarks/lan_worker.html', 'utf8');
const script = page.split('<script type="module">')[1].split('</script>')[0];

function browser(hostname = '127.0.0.1', invitation = '') {
    const elements = {};
    const get = id => elements[id] ??= { replaceChildren() {}, appendChild() {} };
    const sockets = [];
    const responses = [];
    const connections = [];
    const inputs = [];
    const runtimes = [];
    const events = {};
    const document = {
        getElementById: get,
        addEventListener(name, handler) { events[name] = handler; },
        createElement: () => ({appendChild() {}})
    };
    vm.runInNewContext(script, {
        URLSearchParams,
        btoa,
        document,
        history: {replaceState() {}},
        location: { hash: invitation ? '#join=' + invitation : '', hostname, host: hostname + ':8001',
            protocol: invitation ? 'https:' : 'http:', pathname:'/', search:'' },
        window: { addEventListener() {} }, navigator: {},
        WebSocket: class {
            static OPEN = 1;
            readyState = 1;
            sent = [];
            constructor(url) { sockets.push(url); connections.push(this); }
            send(value) { this.sent.push(JSON.parse(value)); }
            close() { this.readyState = 3; }
        },
        Worker: class {
            constructor() { runtimes.push(this); }
            postMessage(input) { inputs.push(input); }
        },
        setInterval: () => 1,
        fetch: () => new Promise(resolve => responses.push(state => resolve({
            ok: true, json: async () => state
        }))),
        setTimeout: fn => fn(), clearTimeout, clearInterval
    });
    if (!invitation) get('token').value = 'test-code';
    get('slots').value = '1';
    const hide = () => { document.hidden = true; events.visibilitychange(); };
    return {get, sockets, responses, connections, inputs, runtimes, hide};
}

test('switching tabs keeps the localhost worker connected and stops LAN workers', async () => {
    for (const [hostname, readyState] of [['127.0.0.1', 1], ['192.168.1.39', 3]]) {
        const {get, connections, hide} = browser(hostname);
        await get('join').onclick();
        hide();
        assert.equal(connections[0].readyState, readyState);
    }
});

test('laptop waits for first commit before opening a worker socket', async () => {
    const {get, sockets, responses} = browser();
    const pending = get('lateJoin').onclick();
    responses.shift()('waiting');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(sockets.length, 0);
    responses.shift()('open');
    await pending;
    assert.deepEqual(sockets, ['ws://127.0.0.1:8001/ws/worker']);
});

test('disconnect cancels a pending join even if the signal arrives later', async () => {
    const {get, sockets, responses} = browser();
    const pending = get('lateJoin').onclick();
    get('disconnect').onclick();
    responses.shift()('open');
    await pending;
    assert.equal(sockets.length, 0);
    assert.equal(get('lateJoin').disabled, false);
    await get('join').onclick();
    assert.equal(sockets.length, 1);
});

test('a worker returns one result batch and advances only after acknowledgements', async () => {
    const {get, connections, inputs, runtimes} = browser();
    await get('join').onclick();
    const [socket] = connections;
    const receive = message => socket.onmessage({data: JSON.stringify(message)});
    receive({type: 'worker.accepted', payload: {worker_id: 'w1'}});
    const ids = ['tile-1', 'tile-2'].map(task_id => ({
        job_id: 'job', attempt_id: task_id + '-attempt', task_id
    }));
    receive(ids.map((id, index) => ({
        type: 'task.assign', payload: {...id, input: {x: index * 64}}
    })));
    assert.deepEqual(inputs.map(data => data.input.x), [0]);
    const finishTile = () => runtimes[0].onmessage({
        data: {iterations: new Uint16Array(4096), compute_ms: 1}
    });
    finishTile();
    assert.deepEqual(inputs.map(data => data.input.x), [0, 64]);
    assert.equal(socket.sent.length, 1);
    finishTile();
    assert.equal(socket.sent[1].length, 2);
    assert.equal(get('tasks').textContent, 0);
    receive(ids.map(id => ({type: 'task.ack', payload: {...id, status: 'committed'}})));
    assert.equal(get('tasks').textContent, 2);
    assert.equal(socket.sent[2].type, 'worker.ready');
});

test('stale acknowledgments keep the worker ready and count only committed cells', async () => {
    for (const batched of [false, true]) {
        const {get, connections, runtimes} = browser();
        await get('join').onclick();
        const [socket] = connections;
        const receive = message => socket.onmessage({data: JSON.stringify(message)});
        receive({type: 'worker.accepted', payload: {worker_id: 'w1'}});
        const tasks = Array.from({length: batched ? 2 : 1}, (_, index) => ({
            type: 'task.assign',
            payload: {
                job_id: 'old', task_id: `tile-${index}`, attempt_id: `attempt-${index}`,
                kernel: batched ? 'convolution.v1' : 'monte-carlo.v1', input: {}
            }
        }));
        receive(batched ? tasks : tasks[0]);
        const replies = tasks.map(({payload}, index) => {
            const iterations = batched ? new Uint8Array(4) : new Uint16Array(4);
            runtimes[0].onmessage({data: {iterations, compute_ms: 1}});
            return {
                type: 'task.ack',
                payload: {...payload, status: batched && index === 0 ? 'committed' : 'stale'}
            };
        });
        receive(batched ? replies : replies[0]);

        assert.equal(socket.readyState, 1);
        assert.equal(socket.sent.at(-1).type, 'worker.ready');
        assert.equal(get('tasks').textContent, batched ? 1 : 0);
        assert.equal(get('pixels').textContent, batched ? '4' : '0');

        const next = {job_id: 'next', task_id: 'tile-next', attempt_id: 'attempt-next'};
        receive({type: 'task.assign', payload: {...next, input: {}}});
        runtimes[0].onmessage({data: {iterations: new Uint16Array(8), compute_ms: 1}});
        receive({type: 'task.ack', payload: {...next, status: 'committed'}});
        assert.equal(get('tasks').textContent, batched ? 2 : 1);
        assert.equal(get('pixels').textContent, batched ? '12' : '8');
    }
});


test('a declined join restores the form without an automatic retry', async () => {
    const {get,connections} = browser('192.168.1.39');
    await get('join').onclick();
    assert.equal(get('setup').hidden,true);
    connections[0].onclose({code:1008});
    assert.equal(get('setup').hidden,false);
    assert.equal(get('connection').textContent,'Offline');
    assert.match(get('notice').textContent,/fresh QR/);
    assert.equal(connections.length,1);
    await get('join').onclick();
    assert.equal(connections.length,2);
    assert.equal(get('notice').textContent,'');
});

test('phone hiding and host cancellation explain how to rejoin', async () => {
    for (const hidden of [true,false]) {
        const {get,connections,hide,runtimes} = browser('192.168.1.39');
        await get('join').onclick();
        connections[0].onmessage({data:JSON.stringify({
            type:'worker.accepted',payload:{worker_id:'phone',heartbeat_interval_ms:1000}
        })});
        assert.equal(get('connection').textContent,'Connected');
        let terminated = false;
        runtimes[0].terminate = () => { terminated = true; };
        if (hidden) hide();
        else connections[0].onclose({code:1000,reason:'Job cancelled'});
        assert.equal(terminated,true);
        assert.equal(get('active').textContent,0);
        assert.match(get('notice').textContent,hidden ? /hidden/ : /cancelled/);
        assert.equal(connections.length,1);
    }
});

test('HTTPS invitation needs consent and a used link is cleared on disconnect', async () => {
    const code = 'a'.repeat(64);
    const {get, sockets, connections, runtimes, hide} = browser('relay.example.org',code);
    assert.equal(sockets.length,0);
    assert.equal(get('token').value,code);
    assert.equal(get('slots').disabled,true);
    await get('join').onclick();
    assert.deepEqual(sockets,['wss://relay.example.org:8001/ws/worker']);
    connections[0].onmessage({data:JSON.stringify({
        type:'worker.accepted',payload:{worker_id:'remote',heartbeat_interval_ms:3000}
    })});
    runtimes[0].terminate = () => {};
    hide();
    assert.equal(get('token').value,'');
    assert.match(get('notice').textContent,/new one-use invitation/);
});
