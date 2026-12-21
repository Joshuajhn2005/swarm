import { createInterface } from 'node:readline';
import { performance } from 'node:perf_hooks';
import { mandelbrotTile } from '../packages/compute-kernels/mandelbrot.mjs';
import { monteCarloTile } from '../packages/compute-kernels/monte-carlo.mjs';
import { convolutionTile } from '../packages/compute-kernels/convolution.mjs';

const lines = createInterface({
    input: process.stdin,
    crlfDelay: Infinity
});

for await (const line of lines) {
    try {
        const input = JSON.parse(line);

        const start = performance.now();

        const kernel = input.kernel ?? 'mandelbrot.v1';
        const compute = kernel === 'mandelbrot.v1' ? mandelbrotTile :
            kernel === 'monte-carlo.v1' ? monteCarloTile :
            kernel === 'convolution.v1' ? convolutionTile : null;
        if (!compute) throw new RangeError('unsupported kernel');
        const iterations = compute(input);

        const compute_ms = performance.now() - start;

        console.log(JSON.stringify({
            iterations: Array.from(iterations),
            compute_ms
        }));

    } catch (error) {
        console.log(JSON.stringify({
            error: String(error)
        }));
    }
}
