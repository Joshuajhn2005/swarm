export const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
const MAX_PIXELS = 24_000_000;
const pngSignature = [137, 80, 78, 71, 13, 10, 26, 10];
const jpegFrames = new Set([0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf]);

export function imageDimensions(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (pngSignature.every((value, index) => bytes[index] === value)) {
        let animated = false;
        let ended = false;
        for (let index = 8; index + 12 <= bytes.length;) {
            const length = view.getUint32(index);
            if (length > bytes.length - index - 12) break;
            const type = view.getUint32(index + 4);
            if (type === 0x6163544c) animated = true;
            if (type === 0x49454e44 && length === 0) { ended = true; break; }
            index += 12 + length;
        }
        if (animated) throw new Error('Animated PNG is unsupported');
        if (ended && view.getUint32(8) === 13 && view.getUint32(12) === 0x49484452) {
            return checkedSize(view.getUint32(16), view.getUint32(20));
        }
    } else if (bytes[0] === 0xff && bytes[1] === 0xd8) {
        for (let index = 2; index + 4 <= bytes.length;) {
            if (bytes[index++] !== 0xff) break;
            while (bytes[index] === 0xff) index++;
            if (index + 3 > bytes.length) break;
            const marker = bytes[index++];
            if (marker === 0xda || marker === 0xd9) break;
            const length = view.getUint16(index);
            if (length < 2 || index + length > bytes.length) break;
            if (jpegFrames.has(marker) && length >= 8) {
                return checkedSize(view.getUint16(index + 5), view.getUint16(index + 3));
            }
            index += length;
        }
    }
    throw new Error('Unreadable image. Use a still PNG or JPEG');
}

function checkedSize(width, height) {
    if (!width || !height || width * height > MAX_PIXELS) {
        throw new Error('Image exceeds the 24 megapixel limit or has invalid dimensions');
    }
    return {width, height};
}

export function fitDimensions(width, height, edge) {
    const scale = Math.min(1, edge / Math.max(width, height));
    return {width:Math.max(1, Math.round(width * scale)), height:Math.max(1, Math.round(height * scale))};
}

export async function convertImage(file, {edge, type, quality}) {
    if (!file.size || file.size > MAX_IMAGE_BYTES) throw new Error('Input must be between 1 byte and 20 MiB');
    if (!Number.isInteger(edge) || edge < 1 || edge > 4096 ||
        !['image/jpeg', 'image/png', 'image/webp'].includes(type) ||
        !Number.isFinite(quality) || quality < 0 || quality > 1) {
        throw new Error('Invalid output settings');
    }
    imageDimensions(new Uint8Array(await file.arrayBuffer()));
    const bitmap = await createImageBitmap(file, {imageOrientation:'from-image'});
    try {
        checkedSize(bitmap.width, bitmap.height);
        const dimensions = fitDimensions(bitmap.width, bitmap.height, edge);
        const canvas = document.createElement('canvas');
        canvas.width = dimensions.width;
        canvas.height = dimensions.height;
        const ctx = canvas.getContext('2d', {alpha:type !== 'image/jpeg'});
        if (!ctx) throw new Error('Image processing is unavailable in this browser');
        if (type === 'image/jpeg') {
            ctx.fillStyle = '#fff';
            ctx.fillRect(0, 0, canvas.width, canvas.height);
        }
        ctx.imageSmoothingQuality = 'high';
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        try {
            const blob = await new Promise(resolve => canvas.toBlob(resolve, type, quality));
            if (blob?.type !== type) throw new Error('This browser could not encode the selected format');
            return {blob, ...dimensions};
        } finally {
            canvas.width = canvas.height = 1;
        }
    } finally {
        bitmap.close();
    }
}

export function outputName(original, index, type) {
    const stem = original.replace(/\.[^.]*$/, '').replace(/[^a-z0-9_-]/gi, '_').slice(0, 80) || 'image';
    const extension = {'image/jpeg':'jpg', 'image/png':'png', 'image/webp':'webp'}[type];
    return `${String(index + 1).padStart(2, '0')}-${stem}.${extension}`;
}
