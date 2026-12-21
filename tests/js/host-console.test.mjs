import test from 'node:test';
import assert from 'node:assert/strict';
import {consolePage} from './host-harness.mjs';

function snapshot(n, kernel = 'mandelbrot.v1') {
    return {
        connected_workers: 1,
        workers: [{worker_id: 'abc123', peer: 'host', status: 'computing'}],
        job: {job_id: kernel, kernel, elapsed_ms: n * 1000, committed_tasks: n, total_tasks: 16, status: 'running'},
        report: {size: 256, scheduling: 'single', committed_pixels: n * 4096, iterations: 64}
    };
}

test('throughput follows committed intervals and resets when switching kernels', async () => {
    const {get, connect, enqueue, poll} = consolePage();
    await connect(snapshot(1));
    assert.equal(get('computing').textContent, 1);
    enqueue(snapshot(2));
    await poll();
    assert.ok(get('range').textContent.includes((4096).toLocaleString() + ' pixels/s'));
    enqueue(snapshot(1, 'monte-carlo.v1'));
    await poll();
    assert.equal(get('range').textContent, 'Waiting for job samples');
    assert.equal(get('units').textContent, 'samples/s');
    assert.equal(get('rate').textContent, (4096 * 64).toLocaleString());
});

for (const failure of [{status: 403}, new Error('unreachable')]) {
    test('clears metrics, controls and pairing on ' + (failure.status || failure.message), async () => {
        const {get, connect, pending, poll} = consolePage();
        await connect(snapshot(1));
        assert.equal(get('export').disabled, false);
        assert.equal(get('workers').rows.length, 1);
        get('qr').hidden = get('pairLink').hidden = false;
        get('pairLink').href = 'temporary';
        pending.push(failure);
        await poll();
        assert.equal(get('connection').textContent, 'Console offline');
        assert.equal(get('access').hidden, false);
        assert.equal(get('workers').rows.length, 0);
        assert.equal(get('progress').value, 0);
        assert.equal(get('qr').hidden, true);
        assert.equal(get('pairLink').href, undefined);
        assert.equal(get('export').disabled, true);
        pending.push(failure);
        await poll();
        assert.equal(pending.length, 1);
        pending.pop();
        await connect({job: null, report: null, workers: [], connected_workers: 0});
        assert.equal(get('launch').disabled, false);
    });
}

function sample(index, seconds, count = 1) {
    const data = snapshot(256);
    Object.assign(data.job, {job_id:'job-' + index, status:'completed', total_tasks:256});
    data.elapsed_seconds = seconds;
    if (count === 2) data.workers.push({peer:'remote-1', worker_id:'phone'});
    data.connected_workers = count;
    for (const w of data.workers) Object.assign(w, {status:'connected', committed_pixels:1048576/count});
    Object.assign(data.report, {size:1024, iterations:4096, matches_reference:true,
        initial_workers:data.workers.map(w => w.worker_id)});
    return data;
}

test('comparison uses latest five eligible times, including even medians', async () => {
    const {get, setArchive, connect} = consolePage();
    const paused = sample(10, 1);
    paused.report.was_paused = true;
    const recovered = sample(11, 2);
    recovered.job.recovered = true;
    const changed = sample(12, 3);
    changed.report.initial_workers = ['different'];
    setArchive([paused,recovered,changed,...[6,8,10,12,14,100].map((s,i)=>sample(i,s)),sample(7,4,2),sample(8,6,2)]);
    await connect(sample(0,6));
    assert.equal(get('runs').rows.length, 11);
    const row = get('comparison').rows[0];
    assert.match(row[1].textContent, /10.000 s · n=5/);
    assert.match(row[2].textContent, /5.000 s · n=2/);
    assert.equal(row[3].textContent,'2.00×');
});

test('lab rotates modes and stops scheduling after user stop', async () => {
    const {get, connect, poll, enqueue, starts} = consolePage();
    await connect(sample(0, 7));
    get('setup').value = '1';
    get('rounds').value = '5';
    get('runLab').onclick();
    for (let i=1; i<=4; i++) {
        await new Promise(resolve => setImmediate(resolve));
        if (i === 4) get('stopLab').onclick();
        enqueue(sample(i, 5));
        await poll();
    }
    assert.deepEqual(starts.map(q=>q.get('scheduling')), ['single','fixed','adaptive','fixed']);
    assert.equal(get('runLab').disabled, false);
});

test('lab refuses two local workers as a phone and halts after checksum mismatch', async () => {
    const {get, connect, poll, enqueue, starts} = consolePage();
    const local = sample(0,7,2);
    local.workers[1].peer = 'host';
    await connect(local);
    get('setup').value = '2';
    get('rounds').value = '1';
    get('runLab').onclick();
    assert.equal(starts.length,0);
    enqueue(sample(0,7,2));
    await poll();
    get('runLab').onclick();
    await new Promise(resolve => setImmediate(resolve));
    const bad = sample(1,5,2);
    bad.report.matches_reference = false;
    enqueue(bad);
    await poll();
    assert.equal(starts.length,1);
    assert.match(get('labStatus').textContent,/Unverified/);
});

test('older coordinator keeps Compute Studio available while lab waits for history', async () => {
    const {get, connect, setArchive} = consolePage();
    setArchive(null);
    await connect(sample(0,7));
    assert.equal(get('launch').disabled,false);
    assert.equal(get('runLab').disabled,true);
    assert.match(get('labStatus').textContent,/restart/);
    setArchive([]);
    await get('reloadHistory').onclick();
    assert.equal(get('runLab').disabled,false);
    assert.equal(get('labStatus').textContent,'');
});

test('activity tracks worker changes once and lock clears session data', async () => {
    const {get,connect,enqueue,poll} = consolePage();
    const run = sample(0,7,2);
    await connect(run);
    enqueue(run);
    await poll();
    assert.equal(get('entries').textContent.match(/checksum matched/g).length,1);
    const next = structuredClone(run);
    next.workers[1].status = 'disconnected';
    enqueue(next);
    await poll();
    assert.match(get('entries').textContent,/remote-1.*disconnected/);
    get('lock').onclick();
    assert.equal(get('saveLog').disabled,true);
    assert.doesNotMatch(get('entries').textContent,/remote-1/);
    assert.equal(get('access').hidden,false);
});

test('scheduler preference updates the studio without launching jobs', async () => {
    const {get,starts} = consolePage();
    get('preferred').value = 'adaptive';
    get('preferred').onchange();
    assert.equal(get('scheduling').value,'adaptive');
    assert.equal(starts.length,0);
});

test('workspace navigation retains active progress and resets unknown routes', async () => {
    const {get,connect,navigate} = consolePage();
    await connect(snapshot(2));
    assert.equal(get('summaryProgress').value,2);
    navigate('#execution');
    assert.equal(get('running').hidden,true);
    assert.equal(get('overview').hidden,true);
    navigate('#pairing');
    assert.equal(get('pairing').hidden,false);
    assert.equal(get('execution').hidden,true);
    assert.equal(get('running').hidden,false);
    assert.equal(get('runProgress').value,2);
    navigate('#invalid');
    assert.equal(get('overview').hidden,false);
    assert.equal(get('pageTitle').textContent,'Overview');
});

test('source shares include restored cells and disappear on lock', async () => {
    const {get,connect} = consolePage();
    const run = sample(1,6,2);
    run.workers[0].committed_pixels = 262144;
    run.report.restored_pixels = 262144;
    await connect(run);
    assert.equal(get('localBar').style.width,'25%');
    assert.equal(get('remoteBar').style.width,'50%');
    assert.equal(get('restoredBar').style.width,'25%');
    get('lock').onclick();
    assert.equal(get('remoteBar').style.width,'0%');
    assert.equal(get('summaryProgress').value,0);
});

test('relay countdown clears on join and internet work remains separate from LAN', async () => {
    const {get,connect,enqueue,poll} = consolePage();
    const run = sample(1,5,2);
    Object.assign(run,{remote_available:true,remote_active:true,remote_join_seconds:605});
    await connect(run);
    assert.match(get('inviteTime').textContent,/10:05/);
    get('inviteLink').value = 'temporary';
    get('inviteBox').hidden = false;
    const joined = structuredClone(run);
    joined.workers[1].committed_pixels = 262144;
    joined.workers.push({worker_id:'relay',peer:'internet-1',status:'connected',committed_pixels:262144});
    enqueue(joined);
    await poll();
    assert.equal(get('inviteTime').textContent,'');
    assert.equal(get('inviteLink').value,'');
    assert.equal(get('internetBar').style.width,'25%');
    assert.equal(get('remoteBar').style.width,'25%');
    get('lock').onclick();
    assert.equal(get('internetBar').style.width,'0%');
});

test('single address is suggested and manual changes survive refresh', async () => {
    const {get,connect} = consolePage(['192.168.1.2']);
    await connect(sample(1,3));
    assert.equal(get('address').value,'192.168.1.2');
    get('address').value = '10.0.0.3';
    get('address').oninput();
    await get('detect').onclick();
    assert.equal(get('address').value,'10.0.0.3');
    get('lock').onclick();
    assert.equal(get('address').value,'');
});

test('multiple adapters require a choice and a rotated code clears the QR', async () => {
    const {get,connect,enqueue,pending,poll} = consolePage(['192.168.1.4','10.0.0.2']);
    await connect(sample(1,3));
    assert.equal(get('address').value,'');
    get('address').value = '192.168.1.4';
    enqueue({url:'http://192.168.1.4:8001/#join=test',version:'first',expires_in:601});
    pending.push({ok:true,blob:async () => new Blob(['svg'])});
    get('pair').onsubmit({preventDefault(){}});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(get('qr').hidden,false);
    assert.match(get('pairTime').textContent,/10:01/);
    enqueue({...sample(1,3), pairing_version:'second', pairing_seconds:899});
    await poll();
    assert.equal(get('qr').hidden,true);
    assert.equal(get('pairLink').href,undefined);
    assert.match(get('pairTime').textContent,/expired or changed/);
});

test('launcher removes the fragment before exchange and lock stops polling', async () => {
    const calls = [];
    const {get,poll} = consolePage([], async (path, options, hash) => {
        calls.push({path,options,hash});
        if (path.endsWith('/launch')) return {ok:true,text:async () => 'a'.repeat(32)};
        return {ok:true,json:async () => sample(0,5)};
    });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls[0].hash,'#overview');
    assert.equal(calls[0].options.headers['x-launch-code'],'test-ticket');
    assert.equal(calls[1].options.headers['x-host-token'],'a'.repeat(32));
    assert.equal(get('access').hidden,true);
    get('lock').onclick();
    await poll();
    assert.equal(calls.length,2);
    assert.equal(get('access').hidden,false);
});

test('expired automatic login keeps manual access available', async () => {
    const {get} = consolePage([], async () => ({ok:false,status:403}));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(get('access').hidden,false);
    assert.match(get('message').textContent,/Enter the host token/);
});

test('recovered dashboard shows verified output and switches back to live timing', async () => {
    const {get,connect,enqueue,poll} = consolePage();
    const saved = sample(1, null);
    saved.job.recovered = true;
    saved.report.restored_pixels = 1048576;
    await connect(saved);
    assert.equal(get('throughput').hidden,true);
    assert.equal(get('preview').hidden,false);
    assert.equal(get('verification').textContent,'Reference checksum matched');
    assert.equal(get('elapsed').textContent,(1048576).toLocaleString());
    enqueue(snapshot(1));
    await poll();
    assert.equal(get('throughput').hidden,false);
    assert.equal(get('preview').hidden,true);
    assert.equal(get('elapsed').textContent,'1.00 s');
});

test('recovered Monte Carlo distinguishes unknown verification from mismatch and clears on lock', async () => {
    const {get,connect,enqueue,poll} = consolePage();
    const saved = sample(1,null);
    saved.job.recovered = true;
    saved.job.kernel = 'monte-carlo.v1';
    saved.report.estimate_pi = 3.141251;
    saved.report.matches_reference = null;
    await connect(saved);
    assert.equal(get('verification').hidden,true);
    assert.equal(get('preview').hidden,true);
    assert.match(get('headline').textContent,/3.141251/);
    enqueue({...saved,report:{...saved.report,matches_reference:false}});
    await poll();
    assert.equal(get('verification').textContent,'Checksum mismatch');
    get('lock').onclick();
    assert.equal(get('headline').textContent,'Console offline');
    assert.equal(get('saveResult').hidden,true);
});

test('two-device demo loads reference settings without starting a job', () => {
    const {get,starts} = consolePage();
    get('demoPreset').onclick();
    assert.deepEqual(['kernel','size','iterations','scheduling','expected_workers'].map(id => get(id).value),
        ['mandelbrot.v1','512','1024','single','0']);
    assert.equal(starts.length,0);
});

test('studio readiness updates for joins and incompatible kernels', async () => {
    const {get,connect,enqueue,poll} = consolePage();
    const solo = sample(1,5);
    await connect(solo);
    get('demoPreset').onclick();
    get('expected_workers').value = '2';
    get('expected_workers').oninput();
    assert.match(get('workerReadiness').textContent,/1 connected \/ 2 expected/);
    const both = sample(1,5,2);
    both.workers[1].kernels = ['monte-carlo.v1'];
    enqueue(both);
    await poll();
    assert.match(get('workerReadiness').textContent,/does not support/);
    get('kernel').value = 'monte-carlo.v1';
    get('kernel').oninput();
    assert.equal(get('workerReadiness').textContent,'2 of 2 workers connected.');
});

test('execution totals combine reconnects and keep restored work separate', async () => {
    const {get,connect} = consolePage();
    const run = sample(1,5,2);
    run.workers[1].completed_tasks = 2;
    run.workers.push({...run.workers[1],worker_id:'rejoined',completed_tasks:3});
    run.report.restored_pixels = 4096;
    await connect(run);
    const rows = get('contributionRows').rows.map(row => row.map(cell => cell.textContent));
    assert.ok(rows.some(row => row[0] === 'LAN peer 1' && row[1] === '5'));
    assert.deepEqual(rows.at(-1),['Restored from SQLite','—',(4096).toLocaleString()]);
    get('lock').onclick();
    assert.equal(get('jobContributions').hidden,true);
    assert.equal(get('contributionRows').rows.length,0);
});
