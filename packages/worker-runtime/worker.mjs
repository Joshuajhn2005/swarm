import {mandelbrotTile} from '../kernels/mandelbrot.mjs';
import {monteCarloTile} from '../kernels/monte-carlo.mjs';
import {convolutionTile} from '../kernels/convolution.mjs';
import {createConvolutionGpu, createMonteCarloGpu} from '../kernels/webgpu.mjs';

let gpuInitialization;
let convolutionGpuInitialization;

self.onmessage = async ({data}) => {
    try {
        const start = performance.now();
        const input = data.input ?? data;
        const kernel = data.kernel ?? 'mandelbrot.v1';
        let iterations;
        let backend = 'cpu';
        if (kernel === 'mandelbrot.v1') {
            iterations = mandelbrotTile(input);
        } else if (kernel === 'monte-carlo.v1') {
            if (data.backend !== 'cpu') gpuInitialization ??= createMonteCarloGpu();
            const gpuBackend = data.backend === 'cpu' ? null : await gpuInitialization;
            if (gpuBackend) {
                try {
                    iterations = await gpuBackend.compute(input);
                    backend = 'webgpu';
                } catch {
                    gpuInitialization = Promise.resolve(null);
                    gpuBackend.destroy();
                }
            }
            if (!iterations) {
                if (data.requireGpu) throw new Error('Required WebGPU execution unavailable');
                iterations = monteCarloTile(input);
            }
        } else if (kernel === 'convolution.v1') {
            if (data.backend !== 'cpu') convolutionGpuInitialization ??= createConvolutionGpu();
            const gpuBackend = data.backend === 'cpu' ? null : await convolutionGpuInitialization;
            if (gpuBackend) {
                try {
                    iterations = await gpuBackend.compute(input);
                    backend = 'webgpu';
                } catch {
                    convolutionGpuInitialization = Promise.resolve(null);
                    gpuBackend.destroy();
                }
            }
            if (!iterations) {
                if (data.requireGpu) throw new Error('Required WebGPU execution unavailable');
                iterations = convolutionTile(input);
            }
        } else {
            throw new RangeError('unsupported kernel');
        }
        self.postMessage({iterations, compute_ms: performance.now() - start, backend}, [iterations.buffer]);
    } catch (error) {
        self.postMessage({error: String(error)});
    }
};
