import { createInterface } from 'node:readline';
import { performance } from 'node:perf_hooks';
import { mandelbrotTile } from '../packages/compute-kernels/mandelbrot.mjs';

const lines = createInterface({
    input: process.stdin,
    crlfDelay: Infinity
});

for await (const line of lines) {
    try {
        const input = JSON.parse(line);

        const start = performance.now();

        const iterations = mandelbrotTile(input);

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
