const input = {
    image_width: 256, image_height: 256, x: 128, y: 96,
    width: 64, height: 64, max_iterations: 512
};

export async function capabilities(browser = globalThis.navigator,
    workerAvailable = typeof Worker === 'function', signal) {
    const gpuApi = Boolean(browser?.gpu?.requestAdapter);
    let gpuAdapter = gpuApi ? 'unavailable' : 'unsupported';
    if (gpuApi) {
        let timeout;
        let abort;
        try {
            signal?.throwIfAborted();
            const deadline = new Promise(resolve => {
                timeout = setTimeout(() => resolve(null), 800);
                abort = () => resolve(null);
                signal?.addEventListener('abort', abort, {once:true});
            });
            const adapter = await Promise.race([browser.gpu.requestAdapter(), deadline]);
            gpuAdapter = adapter ? 'available' : 'unavailable';
        } catch {
            gpuAdapter = 'error';
        } finally {
            clearTimeout(timeout);
            signal?.removeEventListener('abort', abort);
        }
    }
    return {
        processors: Number.isSafeInteger(browser?.hardwareConcurrency) && browser.hardwareConcurrency > 0
            ? browser.hardwareConcurrency : null,
        worker: workerAvailable,
        wasm: typeof WebAssembly === 'object',
        webgpu_api: gpuApi,
        webgpu_adapter: gpuAdapter,
        memoryGB: browser?.deviceMemory ?? null,
        connection: browser?.connection?.effectiveType ?? null,
        batteryAPI: typeof browser?.getBattery === 'function'
    };
}

export function selectWorkerCount(samples) {
    const baseline = samples[0];
    return samples[1] >= baseline * 1.25 && baseline > 0 ? 2 : 1;
}

export async function calibrate(limit, signal) {
    const workers = [];
    const samples = [];
    function run(worker) {
        return new Promise((resolve, reject) => {
            worker.onmessage = ({data}) => data.iterations?.length === 4096 ?
                resolve() : reject(new Error('Calibration returned an invalid tile'));
            worker.onerror = () => reject(new Error('Calibration worker failed'));
            worker.postMessage({kernel:'mandelbrot.v1', input});
        });
    }
    let timeout;
    let abort;
    const deadline = new Promise((_, reject) => {
        abort = () => reject(new Error('Calibration cancelled'));
        signal.addEventListener('abort', abort, {once:true});
        timeout = setTimeout(() => reject(new Error('Calibration timed out')), 2400);
    });
    async function measure() {
        for (let count = 1; count <= limit; count++) {
            signal.throwIfAborted();
            const worker = new Worker('/runtime/worker.mjs', {type:'module'});
            workers.push(worker);
            await run(worker);
            const start = performance.now();
            let rounds = 0;
            do {
                await Promise.all(workers.map(run));
                rounds++;
            } while (performance.now() - start < 120);
            samples.push(Math.round(rounds * count * 4096 * 1000 /
                Math.max(1, performance.now() - start)));
        }
        return {workers:selectWorkerCount(samples), samples};
    }
    try {
        return await Promise.race([measure(), deadline]);
    } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort', abort);
        for (const worker of workers) worker.terminate();
    }
}
