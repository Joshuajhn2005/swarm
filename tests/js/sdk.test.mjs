import test from 'node:test';
import assert from 'node:assert/strict';
import {SwarmClient, SwarmJob} from '../../packages/swarm-sdk/index.mjs';

test('SwarmClient JS SDK handles resources, submit, wait, and binary result', async () => {
    const calls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, opts) => {
        calls.push({url, method: opts.method, headers: opts.headers, body: opts.body});
        if (url.endsWith('/api/v1/resources')) {
            return {ok: true, json: async () => ({connected_workers: 2})};
        }
        if (url.endsWith('/api/v1/jobs/idempotent') && opts.method === 'POST') {
            return {ok: true, json: async () => ({job_id: 'job-123', status: 'queued'})};
        }
        if (url.endsWith('/api/v1/jobs/job-123')) {
            return {ok: true, json: async () => ({job: {job_id: 'job-123', status: 'completed'}})};
        }
        if (url.endsWith('/api/v1/jobs/job-123/result')) {
            return {ok: true, arrayBuffer: async () => Uint8Array.from([1, 2, 3, 4]).buffer};
        }
        throw new Error('Unexpected URL: ' + url);
    };
    try {
        const client = new SwarmClient('tok-1', 'http://127.0.0.1:8001');
        const res = await client.resources();
        assert.equal(res.connected_workers, 2);
        const job = await client.submit('monte-carlo.v1', {size: 64, iterations: 64, idempotencyKey: 'job-1'});
        const snap = await job.wait({intervalMs: 1});
        assert.equal(snap.job.status, 'completed');
        const bytes = await job.result();
        assert.deepEqual(Array.from(bytes), [1, 2, 3, 4]);
        assert.equal(calls[1].headers['X-Host-Token'], 'tok-1');
        assert.equal(calls[1].headers['Idempotency-Key'], 'job-1');
        assert.equal(calls[2].headers['Idempotency-Key'], undefined);
    } finally {
        globalThis.fetch = origFetch;
    }
});

test('SwarmClient rejects non-loopback HTTP origins', () => {
    assert.throws(() => new SwarmClient('tok', 'http://example.com:8001'));
    assert.doesNotThrow(() => new SwarmClient('tok', 'https://swarm.example.com'));
});

test('a rejected keyed submission never falls back to the ordinary route', async () => {
    const paths = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url) => {
        paths.push(new URL(url).pathname);
        return {ok: false, status: 404, text: async () => 'Not found'};
    };
    try {
        const client = new SwarmClient('tok', 'http://127.0.0.1:8001');
        await assert.rejects(client.submit('monte-carlo.v1', {idempotencyKey: 'job-1'}), {status: 404});
        assert.deepEqual(paths, ['/api/v1/jobs/idempotent']);
    } finally {
        globalThis.fetch = origFetch;
    }
});

test('job events reconnect after partial output and omit the unchanged snapshot', async () => {
    const running = 'data: {"status":"running","committed_tasks":1,"elapsed_ms":10}\n\n';
    const complete = 'data: {"status":"completed","committed_tasks":2}\n\n';
    const chunks = [
        [running.slice(0, 5), running.slice(5), 'data: {"status":'],
        [': keepalive\r\n\r\n', running.replace('"elapsed_ms":10', '"elapsed_ms":20'), complete],
    ];
    const requests = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, options) => {
        requests.push([new URL(url).pathname, options.method, options.headers.Accept]);
        const encoder = new TextEncoder();
        return new Response(new ReadableStream({
            start(stream) {
                for (const chunk of chunks.shift()) stream.enqueue(encoder.encode(chunk));
                stream.close();
            },
        }), {headers: {'Content-Type': 'text/event-stream'}});
    };
    try {
        const job = new SwarmJob(new SwarmClient('tok'), {job_id: 'job-123'});
        const statuses = [];
        for await (const snapshot of job.events()) statuses.push(snapshot.status);
        assert.deepEqual(statuses, ['running', 'completed']);
        assert.deepEqual(requests, Array(2).fill(['/api/v1/jobs/job-123/events', 'GET', 'text/event-stream']));
    } finally {
        globalThis.fetch = origFetch;
    }
});

test('job events do not retry an authorization error or exceed the reconnect budget', async () => {
    const origFetch = globalThis.fetch;
    const client = new SwarmClient('tok');
    let requests = 0;
    try {
        globalThis.fetch = async () => {
            requests++;
            return new Response('Forbidden', {status: 403});
        };
        await assert.rejects(client.events('job-123').next(), {status: 403});
        assert.equal(requests, 1);
        globalThis.fetch = async () => {
            requests++;
            return new Response('', {headers: {'Content-Type': 'text/event-stream'}});
        };
        await assert.rejects(client.events('job-123', {reconnectAttempts: 1}).next(), /before the job reached/);
        assert.equal(requests, 3);
    } finally {
        globalThis.fetch = origFetch;
    }
});
