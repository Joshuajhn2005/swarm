import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {Worker as NodeWorker} from 'node:worker_threads';
import {monteCarloTile} from '../../packages/compute-kernels/monte-carlo.mjs';
import {createMonteCarloGpu} from '../../packages/compute-kernels/webgpu.mjs';
import {calibrate, capabilities, selectWorkerCount} from '../../packages/worker-runtime/calibration.mjs';

test('capability report probes WebGPU conservatively without exposing adapter identity', async () => {
    const available = await capabilities({
        hardwareConcurrency:8,
        gpu:{requestAdapter:async () => ({vendor:'private',architecture:'private'})}
    }, true);
    assert.equal(available.processors, 8);
    assert.equal(available.webgpu_api, true);
    assert.equal(available.webgpu_adapter, 'available');
    assert.equal(available.worker, true);
    assert.equal('vendor' in available, false);
    assert.equal('architecture' in available, false);

    const denied = await capabilities({gpu:{requestAdapter:async () => null}}, false);
    assert.equal(denied.webgpu_adapter, 'unavailable');
    assert.equal(denied.worker, false);
    const failed = await capabilities({gpu:{requestAdapter:async () => { throw new Error('blocked'); }}});
    assert.equal(failed.webgpu_adapter, 'error');
    assert.equal((await capabilities({})).webgpu_adapter, 'unsupported');
    assert.equal((await capabilities({hardwareConcurrency:0})).processors, null);
});

test('calibration chooses a second worker only for a material gain', () => {
    assert.equal(selectWorkerCount([100, 124]), 1);
    assert.equal(selectWorkerCount([100, 125]), 2);
    assert.equal(selectWorkerCount([100]), 1);
});

test('WebGPU initialization degrades cleanly and the worker keeps deterministic CPU fallback', async () => {
    assert.equal(await createMonteCarloGpu({}, null, null), null);
    const source = readFileSync(new URL('../../packages/worker-runtime/worker.mjs', import.meta.url), 'utf8')
        .replaceAll(/'\.\.\/kernels\/([^']+)'/g,
            (_, kernel) => JSON.stringify(new URL('../../packages/compute-kernels/' + kernel, import.meta.url).href));
    const runtime = 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
    const worker = new NodeWorker(`
        import {parentPort} from 'node:worker_threads';
        globalThis.self = {postMessage: (...args) => parentPort.postMessage(...args)};
        await import(${JSON.stringify(runtime)});
        parentPort.on('message', data => self.onmessage({data}));
    `, {eval:true, execArgv:[]});
    const input = {image_width:8, image_height:8, x:0, y:0,
        width:8, height:8, max_iterations:32};
    try {
        const actual = await new Promise((resolve, reject) => {
            worker.once('error', reject);
            worker.once('message', resolve);
            worker.postMessage({kernel:'monte-carlo.v1', input});
        });
        assert.deepEqual([...actual.iterations], [...monteCarloTile(input)]);
        assert.equal(actual.backend, 'cpu');
        assert.ok(actual.compute_ms >= 0);
    } finally {
        await worker.terminate();
    }
});

test('WebGPU adapter path dispatches one tile and returns the CPU-compatible result shape', async () => {
    const stats = {workgroups:0, submitted:0, shader:''};
    const device = {
        createShaderModule({code}) { stats.shader = code; return {code}; },
        async createComputePipelineAsync({compute}) {
            assert.equal(compute.entryPoint, 'main');
            return {getBindGroupLayout:() => ({})};
        },
        createBuffer({size}) {
            const data = new ArrayBuffer(size);
            return {data, async mapAsync(){}, getMappedRange(){return data;}, unmap(){}, destroy(){}};
        },
        createBindGroup({entries}) {
            const values = new Uint32Array(entries[0].resource.buffer.data);
            const actual = monteCarloTile({image_width:values[0], image_height:values[0],
                x:values[1], y:values[2], width:values[3], height:values[4], max_iterations:values[5]});
            new Uint32Array(entries[1].resource.buffer.data).set(actual);
            return {};
        },
        createCommandEncoder() {
            return {
                beginComputePass() {
                    return {setPipeline(){}, setBindGroup(){}, dispatchWorkgroups(n){stats.workgroups=n;}, end(){}};
                },
                copyBufferToBuffer(source, sourceOffset, destination, destinationOffset, size) {
                    new Uint8Array(destination.data, destinationOffset, size)
                        .set(new Uint8Array(source.data, sourceOffset, size));
                },
                finish(){return {};}
            };
        },
        queue:{writeBuffer(buffer, offset, source) {
            new Uint8Array(buffer.data, offset, source.byteLength)
                .set(new Uint8Array(source.buffer, source.byteOffset, source.byteLength));
        }, submit(){stats.submitted++;}},
        destroy(){}
    };
    const backend = await createMonteCarloGpu(
        {gpu:{requestAdapter:async () => ({requestDevice:async () => device})}},
        {STORAGE:1, COPY_DST:2, COPY_SRC:4, MAP_READ:8}, {READ:1}
    );
    assert.ok(backend);
    const input = {image_width:8, image_height:8, x:0, y:0,
        width:8, height:8, max_iterations:32};
    const actual = await backend.compute(input);
    assert.ok(actual instanceof Uint16Array);
    assert.deepEqual([...actual], [...monteCarloTile(input)]);
    assert.equal(stats.workgroups, 1);
    assert.equal(stats.submitted, 1);
    assert.match(stats.shader, /@compute @workgroup_size\(64\)/);
    backend.destroy();
});

test('real kernel calibration measures throughput and releases workers', async () => {
    const workers = [];
    const source = readFileSync(new URL('../../packages/worker-runtime/worker.mjs', import.meta.url), 'utf8')
        .replaceAll(/'\.\.\/kernels\/([^']+)'/g,
            (_, kernel) => JSON.stringify(new URL('../../packages/compute-kernels/' + kernel, import.meta.url).href));
    const runtime = 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
    globalThis.Worker = class {
        constructor() {
            this.worker = new NodeWorker(`
                import {parentPort} from 'node:worker_threads';
                globalThis.self = {postMessage: (...args) => parentPort.postMessage(...args)};
                import(${JSON.stringify(runtime)}).then(() => {
                    parentPort.on('message', data => self.onmessage({data}));
                });
            `, {eval:true, execArgv:[]});
            workers.push(this);
            this.worker.on('message', data => this.onmessage({data}));
            this.worker.on('error', error => this.onerror(error));
        }
        postMessage(data) { this.worker.postMessage(data); }
        terminate() { this.ended = this.worker.terminate(); }
    };
    try {
        const result = await calibrate(2, new AbortController().signal);
        assert.equal(result.samples.length, 2);
        assert.ok(result.samples.every(value => value > 0));
        assert.ok(workers.every(worker => worker.ended));
        await Promise.all(workers.map(worker => worker.ended));
        console.log('Local calibration cells/s', result.samples);
        const controller = new AbortController();
        const pending = calibrate(2, controller.signal);
        controller.abort();
        await assert.rejects(pending, /cancelled/);
        assert.ok(workers.every(worker => worker.ended));
        await Promise.all(workers.map(worker => worker.ended));
    } finally {
        delete globalThis.Worker;
    }
});


