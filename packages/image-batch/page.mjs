import {convertImage, outputName} from './image-batch.mjs';
import {createStoredZip} from './stored-zip.mjs';

const byId = id => document.getElementById(id);
const form = byId('batch');
const controls = ['files', 'folder', 'sample', 'edge', 'format', 'quality'].map(byId);
const status = byId('status');
const progress = byId('progress');
const errors = byId('errors');
const download = byId('download');
const cap = 128 * 1024 * 1024;
let files = [];
let archiveUrl;
let active;

function clearOutput() {
    if (archiveUrl) URL.revokeObjectURL(archiveUrl);
    archiveUrl = undefined;
    download.removeAttribute('href');
    download.hidden = true;
    errors.replaceChildren();
    progress.hidden = true;
    status.textContent = '';
}

function selectFiles(selection, folder = false) {
    files = folder ? selection.filter(file => /\.(?:jpe?g|png)$/i.test(file.name)) : selection;
    clearOutput();
    const excluded = selection.length - files.length;
    byId('selection').textContent = `${files.length} selected${excluded ? ` · ${excluded} other files skipped` : ''}.`;
    if (files.length > 50 || files.reduce((sum, file) => sum + file.size, 0) > 160 * 1024 * 1024) {
        status.textContent = 'Choose at most 50 images and 160 MiB in total.';
        files = [];
    }
    byId('convert').disabled = !files.length;
}

for (const id of ['files', 'folder']) {
    byId(id).onchange = event => {
        byId(id === 'files' ? 'folder' : 'files').value = '';
        selectFiles([...event.target.files], id === 'folder');
    };
}

byId('sample').onclick = async () => {
    if (active) return;
    for (const control of controls) control.disabled = true;
    byId('convert').disabled = true;
    try {
        const canvas = document.createElement('canvas');
        canvas.width = 2400;
        canvas.height = 1600;
        const ctx = canvas.getContext('2d');
        if (!ctx) throw new Error('Sample generation is unavailable in this browser');
        const gradient = ctx.createLinearGradient(0, 0, canvas.width, canvas.height);
        gradient.addColorStop(0, '#121b29');
        gradient.addColorStop(1, '#42bba4');
        ctx.fillStyle = gradient;
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
        if (!blob) throw new Error('Sample image could not be generated');
        byId('files').value = byId('folder').value = '';
        selectFiles([new File([blob], 'swarm-sample.png', {type:'image/png'})]);
    } catch (error) {
        status.textContent = error.message;
    } finally {
        for (const control of controls) control.disabled = false;
        byId('convert').disabled = !files.length;
    }
};

byId('format').onchange = () => {
    byId('qualitySetting').hidden = byId('format').value === 'image/png';
};
byId('cancel').onclick = () => active?.abort();
window.addEventListener('pagehide', () => {
    active?.abort();
    if (archiveUrl) URL.revokeObjectURL(archiveUrl);
});

form.onsubmit = async event => {
    event.preventDefault();
    if (active || !files.length) return;
    const options = {edge:Number(byId('edge').value), type:byId('format').value,
        quality:byId('format').value === 'image/png' ? 1 : Number(byId('quality').value) / 100};
    clearOutput();
    const controller = new AbortController();
    active = controller;
    const {signal} = controller;
    for (const control of controls) control.disabled = true;
    byId('convert').disabled = true;
    byId('cancel').disabled = false;
    progress.max = files.length;
    progress.value = 0;
    progress.hidden = false;
    const started = performance.now();
    const results = [];
    const entries = [];
    let outputBytes = 0;
    try {
        for (const [index, file] of files.entries()) {
            signal.throwIfAborted();
            status.textContent = `Converting image ${index + 1} of ${files.length}…`;
            try {
                const {blob, width, height} = await convertImage(file, options);
                signal.throwIfAborted();
                if (outputBytes + blob.size > cap) throw new Error('Output would exceed the 128 MiB batch limit');
                const name = outputName(file.name, index, options.type);
                outputBytes += blob.size;
                entries.push({name, blob});
                results.push({input:file.name, output:name, width, height, bytes:blob.size});
            } catch (error) {
                signal.throwIfAborted();
                results.push({input:file.name, error:error.message});
                const item = document.createElement('li');
                item.textContent = `${file.name} · ${error.message}`;
                errors.append(item);
            }
            progress.value = index + 1;
        }
        if (!entries.length) throw new Error('No images could be converted.');
        const converted = entries.length;
        const seconds = ((performance.now() - started) / 1000).toFixed(2);
        const report = {execution:'local-browser', options, conversion_seconds:Number(seconds), results};
        entries.push({name:'swarm-report.json', blob:new Blob([JSON.stringify(report, null, 2)])});
        status.textContent = 'Preparing the ZIP…';
        const archive = await createStoredZip(entries, signal);
        signal.throwIfAborted();
        archiveUrl = URL.createObjectURL(archive);
        download.href = archiveUrl;
        download.hidden = false;
        status.textContent = `${converted} of ${files.length} images converted in ${seconds} seconds. ZIP ready.`;
    } catch (error) {
        status.textContent = signal.aborted ? 'Batch cancelled.' : error.message;
    } finally {
        active = undefined;
        for (const control of controls) control.disabled = false;
        byId('convert').disabled = false;
        byId('cancel').disabled = true;
    }
};
