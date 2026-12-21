import test from 'node:test';
import assert from 'node:assert/strict';
import {convolutionTile, encodeBase64Bytes} from '../../packages/compute-kernels/convolution.mjs';
import {createConvolutionGpu} from '../../packages/compute-kernels/webgpu.mjs';

test('convolutionTile computes deterministic grayscale and RGBA tiles with negative weights', () => {
    // 4x4 grayscale with 3x3 patch (6x6 clamped)
    const patchGray = new Uint8Array(6 * 6);
    for (let i = 0; i < patchGray.length; i++) patchGray[i] = (i * 17) & 0xff;
    const grayOut = convolutionTile({
        image_width: 4,
        image_height: 4,
        x: 0,
        y: 0,
        width: 4,
        height: 4,
        channels: 1,
        kernel_size: 3,
        weights: [0, -1, 0, -1, 5, -1, 0, -1, 0],
        divisor: 1,
        bias: 0,
        patch_b64: encodeBase64Bytes(patchGray),
    });
    assert.equal(grayOut.length, 16);
    // Spot-check pixel (0,0): center at (1,1)=7*17=119; top=1*17=17, left=6*17=102, right=8*17=136, bottom=13*17=221
    const expected0 = Math.max(0, Math.min(255, 5 * 119 - 17 - 102 - 136 - 221));
    assert.equal(grayOut[0], expected0);

    // 2x2 RGBA preserves alpha from center pixel and clamps truncation toward zero
    const patchRgba = new Uint8Array(4 * 4 * 4);
    for (let i = 0; i < 16; i++) {
        patchRgba[i * 4 + 0] = 200;
        patchRgba[i * 4 + 1] = 100;
        patchRgba[i * 4 + 2] = 50;
        patchRgba[i * 4 + 3] = 123;
    }
    const rgbaOut = convolutionTile({
        image_width: 2,
        image_height: 2,
        x: 0,
        y: 0,
        width: 2,
        height: 2,
        channels: 4,
        kernel_size: 3,
        weights: [1, 1, 1, 1, 1, 1, 1, 1, 1],
        divisor: 9,
        bias: 0,
        patch_b64: encodeBase64Bytes(patchRgba),
    });
    assert.deepEqual(Array.from(rgbaOut.slice(0, 4)), [200, 100, 50, 123]);
});

test('convolutionTile rejects invalid dimensions and mismatched patch length', () => {
    assert.throws(() => convolutionTile({
        image_width: 4, image_height: 4, x: 0, y: 0, width: 4, height: 4,
        channels: 3, kernel_size: 3, weights: Array(9).fill(1), divisor: 1, bias: 0,
        patch_b64: encodeBase64Bytes(new Uint8Array(36)),
    }), RangeError);
    assert.throws(() => convolutionTile({
        image_width: 4, image_height: 4, x: 0, y: 0, width: 4, height: 4,
        channels: 1, kernel_size: 3, weights: Array(9).fill(1), divisor: 1, bias: 0,
        patch_b64: encodeBase64Bytes(new Uint8Array(10)),
    }), RangeError);
});

test('createConvolutionGpu executes WebGPU mock pipeline and validates output range', async () => {
    const written = [];
    const device = {
        createShaderModule: () => ({}),
        createComputePipelineAsync: async () => ({getBindGroupLayout: () => ({})}),
        createBuffer: ({size}) => ({size, destroy() {}}),
        createBindGroup: () => ({}),
        createCommandEncoder: () => ({
            beginComputePass: () => ({setPipeline() {}, setBindGroup() {}, dispatchWorkgroups() {}, end() {}}),
            copyBufferToBuffer() {},
            finish: () => ({}),
        }),
        queue: {
            writeBuffer(_buf, _off, data) { written.push(data); },
            submit() {},
        },
        destroy() {},
    };
    const fakeReadback = new Uint32Array([10, 20, 30, 40]);
    const originalCreateBuffer = device.createBuffer;
    device.createBuffer = desc => ({
        ...originalCreateBuffer(desc),
        mapAsync: async () => {},
        getMappedRange: () => fakeReadback.buffer,
        unmap() {},
    });
    const gpu = await createConvolutionGpu(
        {gpu: {requestAdapter: async () => ({requestDevice: async () => device})}},
        {STORAGE: 1, COPY_DST: 2, COPY_SRC: 4, MAP_READ: 8},
        {READ: 1},
    );
    assert.ok(gpu);
    const result = await gpu.compute({
        image_width: 2, image_height: 2, x: 0, y: 0, width: 2, height: 2,
        channels: 1, kernel_size: 3, weights: Array(9).fill(1), divisor: 9, bias: 0,
        patch_b64: encodeBase64Bytes(new Uint8Array(16).fill(10)),
    });
    assert.ok(result instanceof Uint8Array);
    assert.deepEqual(Array.from(result), [10, 20, 30, 40]);
    assert.equal(written.length, 2);
});
