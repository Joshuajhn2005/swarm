// Reproducible Monte Carlo estimate of pi. Each cell has its own PRNG stream.
export function monteCarloTile(input) {
    const {image_width: W, image_height: H, x, y, width, height, max_iterations: samples} = validateMonteCarloTile(input);
    const hits = new Uint16Array(width * height);
    for (let row = 0; row < height; row++) {
        for (let col = 0; col < width; col++) {
            const cell = (y + row) * W + x + col;
            let state = Math.imul(cell + 1, 0x9e3779b9) >>> 0;
            let count = 0;
            for (let sample = 0; sample < samples; sample++) {
                state = next(state);
                const a = state >>> 16;
                state = next(state);
                const b = state >>> 16;
                if (a * a + b * b < 4294967296) count++;
            }
            hits[row * width + col] = count;
        }
    }
    return hits;
}

export function validateMonteCarloTile(input) {
    if (!input || typeof input !== 'object') throw new RangeError('invalid Monte Carlo tile');
    const {image_width: W, image_height: H, x, y, width, height, max_iterations: samples} = input;
    const values = [W, H, x, y, width, height, samples];
    if (!values.every(Number.isSafeInteger) || W < 1 || W > 8192 || H < 1 || H > 8192 ||
        x < 0 || y < 0 || width < 1 || width > 64 || height < 1 || height > 64 ||
        x + width > W || y + height > H || samples < 1 || samples > 4096) {
        throw new RangeError('invalid Monte Carlo tile');
    }
    return {image_width:W, image_height:H, x, y, width, height, max_iterations:samples};
}

function next(value) {
    value ^= value << 13;
    value ^= value >>> 17;
    return value ^ (value << 5);
}
