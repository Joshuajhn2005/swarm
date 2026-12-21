const crcTable = Uint32Array.from({length:256}, (_, index) => {
    let crc = index;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    return crc >>> 0;
});

function crc32(bytes) {
    let crc = 0xffffffff;
    for (const byte of bytes) crc = (crc >>> 8) ^ crcTable[(crc ^ byte) & 0xff];
    return (crc ^ 0xffffffff) >>> 0;
}

export async function createStoredZip(entries, signal) {
    if (!entries.length || entries.length > 51) throw new Error('Invalid number of archive entries');
    const payload = [];
    const directory = [];
    const names = new Set();
    let offset = 0;
    let directorySize = 0;
    for (const {name, blob} of entries) {
        signal?.throwIfAborted();
        if (!/^[a-z0-9_-][a-z0-9_.-]{0,95}$/i.test(name) || names.has(name.toLowerCase())) {
            throw new Error('Invalid or duplicate archive filename');
        }
        names.add(name.toLowerCase());
        if (offset + blob.size > 130 * 1024 * 1024) throw new Error('Archive exceeds the size limit');
        const filename = new TextEncoder().encode(name);
        const crc = crc32(new Uint8Array(await blob.arrayBuffer()));
        const local = new DataView(new ArrayBuffer(30));
        local.setUint32(0, 0x04034b50, true);
        local.setUint16(4, 20, true);
        local.setUint16(12, 33, true);
        local.setUint32(14, crc, true);
        local.setUint32(18, blob.size, true);
        local.setUint32(22, blob.size, true);
        local.setUint16(26, filename.length, true);
        payload.push(local.buffer, filename, blob);

        const record = new DataView(new ArrayBuffer(46));
        record.setUint32(0, 0x02014b50, true);
        record.setUint16(4, 20, true);
        record.setUint16(6, 20, true);
        record.setUint16(14, 33, true);
        record.setUint32(16, crc, true);
        record.setUint32(20, blob.size, true);
        record.setUint32(24, blob.size, true);
        record.setUint16(28, filename.length, true);
        record.setUint32(42, offset, true);
        directory.push(record.buffer, filename);
        offset += local.byteLength + filename.length + blob.size;
        directorySize += record.byteLength + filename.length;
    }

    signal?.throwIfAborted();
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true);
    end.setUint16(8, entries.length, true);
    end.setUint16(10, entries.length, true);
    end.setUint32(12, directorySize, true);
    end.setUint32(16, offset, true);
    return new Blob([...payload, ...directory, end.buffer], {type:'application/zip'});
}
