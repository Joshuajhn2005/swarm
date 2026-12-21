import {validateMonteCarloTile} from './monte-carlo.mjs';
import {validateConvolutionTile} from './convolution.mjs';

const shaderSource = /* wgsl */ `
@group(0) @binding(0) var<storage, read> params: array<u32>;
@group(0) @binding(1) var<storage, read_write> output: array<u32>;

fn step(value: u32) -> u32 {
    var state = value ^ (value << 13u);
    state = state ^ (state >> 17u);
    return state ^ (state << 5u);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) invocation: vec3<u32>) {
    let index = invocation.x;
    let width = params[3];
    let height = params[4];
    if (index >= width * height) { return; }

    let cell = (params[2] + index / width) * params[0] + params[1] + index % width;
    var state = (cell + 1u) * 0x9e3779b9u;
    var hits = 0u;
    for (var sample = 0u; sample < params[5]; sample = sample + 1u) {
        state = step(state);
        let a = state >> 16u;
        state = step(state);
        let b = state >> 16u;
        // a and b are 16-bit values, so each square fits in u32.
        // This comparison is exactly equivalent to a*a + b*b < 2^32.
        if (a * a <= 0xffffffffu - b * b) { hits = hits + 1u; }
    }
    output[index] = hits;
}
`;

export async function createMonteCarloGpu(navigatorLike = globalThis.navigator,
    usage = globalThis.GPUBufferUsage, mapMode = globalThis.GPUMapMode) {
    if (!navigatorLike?.gpu?.requestAdapter || !usage || !mapMode) return null;

    let device;
    try {
        const adapter = await navigatorLike.gpu.requestAdapter();
        if (!adapter) return null;
        device = await adapter.requestDevice();
        const module = device.createShaderModule({code:shaderSource});
        const pipeline = await device.createComputePipelineAsync({
            layout:'auto', compute:{module, entryPoint:'main'}
        });

        return {
            async compute(rawInput) {
                const input = validateMonteCarloTile(rawInput);
                const cells = input.width * input.height;
                const byteLength = cells * Uint32Array.BYTES_PER_ELEMENT;
                let params, output, readback;
                let mapped = false;
                try {
                    params = device.createBuffer({size:24, usage:usage.STORAGE | usage.COPY_DST});
                    output = device.createBuffer({size:byteLength, usage:usage.STORAGE | usage.COPY_SRC});
                    readback = device.createBuffer({size:byteLength, usage:usage.MAP_READ | usage.COPY_DST});
                    device.queue.writeBuffer(params, 0, new Uint32Array([
                        input.image_width, input.x, input.y, input.width, input.height,
                        input.max_iterations
                    ]));
                    const bindGroup = device.createBindGroup({
                        layout:pipeline.getBindGroupLayout(0),
                        entries:[
                            {binding:0, resource:{buffer:params}},
                            {binding:1, resource:{buffer:output}}
                        ]
                    });
                    const encoder = device.createCommandEncoder();
                    const pass = encoder.beginComputePass();
                    pass.setPipeline(pipeline);
                    pass.setBindGroup(0, bindGroup);
                    pass.dispatchWorkgroups(Math.ceil(cells / 64));
                    pass.end();
                    encoder.copyBufferToBuffer(output, 0, readback, 0, byteLength);
                    device.queue.submit([encoder.finish()]);
                    await readback.mapAsync(mapMode.READ);
                    mapped = true;
                    const words = new Uint32Array(readback.getMappedRange()).slice();
                    if (words.some(value => value > input.max_iterations)) {
                        throw new Error('WebGPU returned out-of-range Monte Carlo counts');
                    }
                    return new Uint16Array(words);
                } finally {
                    if (mapped) readback.unmap();
                    params?.destroy();
                    output?.destroy();
                    readback?.destroy();
                }
            },
            destroy() { device.destroy(); }
        };
    } catch {
        device?.destroy();
        return null;
    }
}

const convolutionShaderSource = /* wgsl */ `
@group(0) @binding(0) var<storage, read> params: array<i32>;
@group(0) @binding(1) var<storage, read> patch: array<u32>;
@group(0) @binding(2) var<storage, read_write> output: array<u32>;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) invocation: vec3<u32>) {
    let idx = invocation.x;
    let width = u32(params[0]);
    let height = u32(params[1]);
    if (idx >= width * height) { return; }

    let channels = u32(params[2]);
    let ksize = u32(params[3]);
    let divisor = params[4];
    let bias = params[5];
    let patch_w = u32(params[6]);
    let row = idx / width;
    let col = idx % width;

    if (channels == 1u) {
        var acc: i32 = 0;
        for (var ky: u32 = 0u; ky < ksize; ky = ky + 1u) {
            let src_row = (row + ky) * patch_w;
            let w_row = ky * ksize;
            for (var kx: u32 = 0u; kx < ksize; kx = kx + 1u) {
                acc = acc + i32(patch[src_row + col + kx]) * params[7u + w_row + kx];
            }
        }
        let val = clamp(acc / divisor + bias, 0, 255);
        output[idx] = u32(val);
    } else {
        for (var ch: u32 = 0u; ch < 3u; ch = ch + 1u) {
            var acc: i32 = 0;
            for (var ky: u32 = 0u; ky < ksize; ky = ky + 1u) {
                let src_row = (row + ky) * patch_w;
                let w_row = ky * ksize;
                for (var kx: u32 = 0u; kx < ksize; kx = kx + 1u) {
                    let p_idx = (src_row + col + kx) * 4u + ch;
                    acc = acc + i32(patch[p_idx]) * params[7u + w_row + kx];
                }
            }
            let val = clamp(acc / divisor + bias, 0, 255);
            output[idx * 4u + ch] = u32(val);
        }
        let radius = (ksize - 1u) / 2u;
        let center_idx = ((row + radius) * patch_w + (col + radius)) * 4u + 3u;
        output[idx * 4u + 3u] = patch[center_idx];
    }
}
`;

export async function createConvolutionGpu(navigatorLike = globalThis.navigator,
    usage = globalThis.GPUBufferUsage, mapMode = globalThis.GPUMapMode) {
    if (!navigatorLike?.gpu?.requestAdapter || !usage || !mapMode) return null;

    let device;
    try {
        const adapter = await navigatorLike.gpu.requestAdapter();
        if (!adapter) return null;
        device = await adapter.requestDevice();
        const module = device.createShaderModule({code: convolutionShaderSource});
        const pipeline = await device.createComputePipelineAsync({
            layout: 'auto', compute: {module, entryPoint: 'main'}
        });

        return {
            async compute(rawInput) {
                const input = validateConvolutionTile(rawInput);
                const totalPixels = input.width * input.height;
                const outLen = totalPixels * input.channels;
                const outByteLen = outLen * Uint32Array.BYTES_PER_ELEMENT;
                const patchWords = Uint32Array.from(input.patch);
                const paramWords = new Int32Array(7 + 25);
                paramWords[0] = input.width;
                paramWords[1] = input.height;
                paramWords[2] = input.channels;
                paramWords[3] = input.kernel_size;
                paramWords[4] = input.divisor;
                paramWords[5] = input.bias;
                paramWords[6] = input.patchW;
                for (let i = 0; i < input.weights.length; i++) paramWords[7 + i] = input.weights[i];

                let params, patchBuf, output, readback;
                let mapped = false;
                try {
                    params = device.createBuffer({size: paramWords.byteLength, usage: usage.STORAGE | usage.COPY_DST});
                    patchBuf = device.createBuffer({size: patchWords.byteLength, usage: usage.STORAGE | usage.COPY_DST});
                    output = device.createBuffer({size: outByteLen, usage: usage.STORAGE | usage.COPY_SRC});
                    readback = device.createBuffer({size: outByteLen, usage: usage.MAP_READ | usage.COPY_DST});
                    device.queue.writeBuffer(params, 0, paramWords);
                    device.queue.writeBuffer(patchBuf, 0, patchWords);
                    const bindGroup = device.createBindGroup({
                        layout: pipeline.getBindGroupLayout(0),
                        entries: [
                            {binding: 0, resource: {buffer: params}},
                            {binding: 1, resource: {buffer: patchBuf}},
                            {binding: 2, resource: {buffer: output}},
                        ]
                    });
                    const encoder = device.createCommandEncoder();
                    const pass = encoder.beginComputePass();
                    pass.setPipeline(pipeline);
                    pass.setBindGroup(0, bindGroup);
                    pass.dispatchWorkgroups(Math.ceil(totalPixels / 64));
                    pass.end();
                    encoder.copyBufferToBuffer(output, 0, readback, 0, outByteLen);
                    device.queue.submit([encoder.finish()]);
                    await readback.mapAsync(mapMode.READ);
                    mapped = true;
                    const words = new Uint32Array(readback.getMappedRange()).slice();
                    if (words.some(value => value > 255)) {
                        throw new Error('WebGPU returned out-of-range convolution bytes');
                    }
                    return new Uint8Array(words);
                } finally {
                    if (mapped) readback.unmap();
                    params?.destroy();
                    patchBuf?.destroy();
                    output?.destroy();
                    readback?.destroy();
                }
            },
            destroy() { device.destroy(); }
        };
    } catch {
        device?.destroy();
        return null;
    }
}

export {shaderSource as monteCarloWgsl, convolutionShaderSource as convolutionWgsl};
