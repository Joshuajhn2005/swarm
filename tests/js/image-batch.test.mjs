import assert from 'node:assert/strict';
import test from 'node:test';
import {convertImage, fitDimensions, imageDimensions, outputName} from '../../packages/image-batch/image-batch.mjs';
import {createStoredZip} from '../../packages/image-batch/stored-zip.mjs';

const jpeg = Uint8Array.of(255,216,255,192,0,8,8,0,48,0,64,1,255,217);
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZioAAAAASUVORK5CYII=', 'base64');

test('image bounds are checked before decode', () => {
    assert.deepEqual(imageDimensions(jpeg), {width:64, height:48});
    assert.deepEqual(imageDimensions(png), {width:1, height:1});
    const huge = Buffer.from(png);
    huge.writeUInt32BE(100_000_000, 16);
    assert.throws(() => imageDimensions(huge), /megapixel/);
    assert.throws(() => imageDimensions(png.subarray(0, 35)), /Unreadable/);
    const end = png.length - 12;
    const animated = Buffer.concat([png.subarray(0, end), Buffer.from('000000006163544c00000000', 'hex'), png.subarray(end)]);
    assert.throws(() => imageDimensions(animated), /Animated PNG/);
});

test('output fits the longest edge and safely names duplicate inputs', () => {
    assert.deepEqual(fitDimensions(6016, 4000, 1600), {width:1600, height:1064});
    assert.deepEqual(fitDimensions(1, 200, 1600), {width:1, height:200});
    assert.equal(outputName('../photo.png', 0, 'image/jpeg'), '01-___photo.jpg');
    assert.equal(outputName('photo.jpeg', 1, 'image/jpeg'), '02-photo.jpg');
});

test('converter rejects silent PNG fallback and releases the image bitmap', async t => {
    const close = t.mock.fn();
    globalThis.createImageBitmap = async () => ({width:64, height:48, close});
    globalThis.document = {createElement: () => ({
        getContext:() => ({drawImage(){}}),
        toBlob:callback => callback(new Blob(['png'], {type:'image/png'}))
    })};
    t.after(() => {
        delete globalThis.createImageBitmap;
        delete globalThis.document;
    });
    await assert.rejects(convertImage(new Blob([jpeg]), {edge:32, type:'image/webp', quality:.85}),
        /could not encode/);
    assert.equal(close.mock.callCount(), 1);
});

test('ZIP stores standard checksums and offsets and rejects unsafe names', async () => {
    const file = {name:'image.png', blob:new Blob(['123456789'])};
    const zipped = new DataView(await (await createStoredZip([file])).arrayBuffer());
    const end = zipped.byteLength - 22;
    const directory = zipped.getUint32(end + 16, true);
    assert.equal(zipped.getUint32(0, true), 0x04034b50);
    assert.equal(zipped.getUint32(14, true), 0xcbf43926);
    assert.equal(zipped.getUint32(directory, true), 0x02014b50);
    assert.equal(zipped.getUint32(directory + 16, true), 0xcbf43926);
    assert.equal(zipped.getUint32(directory + 42, true), 0);
    assert.equal(zipped.getUint16(end + 10, true), 1);
    await assert.rejects(createStoredZip([{...file, name:'../image.png'}]), /filename/);
    await assert.rejects(createStoredZip([file, file]), /duplicate/);
    await assert.rejects(createStoredZip([file], AbortSignal.abort()), {name:'AbortError'});
});
