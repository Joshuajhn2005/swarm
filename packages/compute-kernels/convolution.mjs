// Deterministic 2D integer convolution kernel, version 1.

export function decodeBase64Bytes(b64) {
    if (typeof Buffer === 'function') {
        return new Uint8Array(Buffer.from(b64, 'base64'));
    }
    const binary = atob(b64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
}

export function encodeBase64Bytes(bytes) {
    if (typeof Buffer === 'function') {
        return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString('base64');
    }
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
        binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
}

export function validateConvolutionTile(input) {
    if (!input || typeof input !== 'object') throw new RangeError('invalid convolution tile');
    const {
        image_width: W,
        image_height: H,
        x,
        y,
        width: w,
        height: h,
        channels,
        kernel_size: ksize,
        weights,
        divisor,
        bias,
        patch_b64,
    } = input;
    if (
        ![W, H, x, y, w, h, channels, ksize, divisor, bias].every(Number.isSafeInteger)
        || W < 1 || W > 2048 || H < 1 || H > 2048
        || x < 0 || y < 0 || w < 1 || w > 64 || h < 1 || h > 64
        || x + w > W || y + h > H
        || (channels !== 1 && channels !== 4)
        || (ksize !== 3 && ksize !== 5)
        || divisor < 1 || divisor > 65536
        || bias < -1024 || bias > 1024
        || !Array.isArray(weights) || weights.length !== ksize * ksize
        || !weights.every(wt => Number.isSafeInteger(wt) && wt >= -1024 && wt <= 1024)
        || typeof patch_b64 !== 'string' || !patch_b64
    ) {
        throw new RangeError('invalid convolution tile');
    }
    const patch = decodeBase64Bytes(patch_b64);
    const patchW = w + ksize - 1;
    const patchH = h + ksize - 1;
    if (patch.length !== patchW * patchH * channels) {
        throw new RangeError('invalid convolution patch size');
    }
    return {
        image_width: W,
        image_height: H,
        x,
        y,
        width: w,
        height: h,
        channels,
        kernel_size: ksize,
        weights,
        divisor,
        bias,
        patch,
        patchW,
    };
}

export function convolutionTile(rawInput) {
    const {
        width: w,
        height: h,
        channels,
        kernel_size: ksize,
        weights,
        divisor,
        bias,
        patch,
        patchW,
    } = validateConvolutionTile(rawInput);

    const radius = (ksize - 1) >> 1;
    const out = new Uint8Array(w * h * channels);
    for (let row = 0; row < h; row++) {
        for (let col = 0; col < w; col++) {
            const dstBase = (row * w + col) * channels;
            if (channels === 1) {
                let acc = 0;
                for (let ky = 0; ky < ksize; ky++) {
                    const srcRow = (row + ky) * patchW;
                    const wRow = ky * ksize;
                    for (let kx = 0; kx < ksize; kx++) {
                        acc += patch[srcRow + col + kx] * weights[wRow + kx];
                    }
                }
                const val = Math.trunc(acc / divisor) + bias;
                out[dstBase] = val < 0 ? 0 : val > 255 ? 255 : val;
            } else {
                for (let ch = 0; ch < 3; ch++) {
                    let acc = 0;
                    for (let ky = 0; ky < ksize; ky++) {
                        const srcRow = (row + ky) * patchW;
                        const wRow = ky * ksize;
                        for (let kx = 0; kx < ksize; kx++) {
                            const idx = (srcRow + col + kx) * 4 + ch;
                            acc += patch[idx] * weights[wRow + kx];
                        }
                    }
                    const val = Math.trunc(acc / divisor) + bias;
                    out[dstBase + ch] = val < 0 ? 0 : val > 255 ? 255 : val;
                }
                const centerIdx = ((row + radius) * patchW + (col + radius)) * 4 + 3;
                out[dstBase + 3] = patch[centerIdx];
            }
        }
    }
    return out;
}
