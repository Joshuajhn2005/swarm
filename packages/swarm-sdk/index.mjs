/**
 * Lightweight JavaScript SDK for SWARM's local/HTTPS v1 API.
 */
const TERMINAL_STATES = new Set(['completed', 'failed', 'cancelled']);

async function responseError(response) {
    const detail = await response.text().catch(() => 'Response body unavailable');
    const error = new Error(`SWARM API ${response.status}: ${detail}`);
    error.status = response.status;
    return error;
}

export class SwarmJob {
    constructor(client, data) {
        this._client = client;
        Object.assign(this, data);
    }

    async status() {
        return this._client.status(this.job_id);
    }

    async wait(options = {}) {
        return this._client.wait(this.job_id, options);
    }

    events(options = {}) {
        return this._client.events(this.job_id, options);
    }

    async result() {
        return this._client.result(this.job_id);
    }

    async cancel() {
        return this._client.cancel(this.job_id);
    }

    async pause() {
        return this._client.pause(this.job_id);
    }

    async resume() {
        return this._client.resume(this.job_id);
    }
}

export class SwarmClient {
    constructor(token, origin = 'http://127.0.0.1:8001', {timeoutMs = 15_000} = {}) {
        if (!token) throw new Error('SWARM token is required');
        const url = new URL(origin);
        const loopback = ['127.0.0.1', '::1', 'localhost'].includes(url.hostname);
        if (
            ((url.protocol !== 'http:' || !loopback) && url.protocol !== 'https:')
            || url.username || url.password
            || (url.pathname !== '/' && url.pathname !== '')
            || url.search || url.hash
        ) {
            throw new Error('SWARM client requires a loopback HTTP origin or HTTPS origin');
        }
        this.origin = url.origin;
        this.token = token;
        this.timeoutMs = timeoutMs;
    }

    _jobPath(jobId) {
        if (typeof jobId !== 'string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(jobId)) {
            throw new Error('Invalid SWARM job ID');
        }
        return `/api/v1/jobs/${jobId}`;
    }

    async _request(path, {method = 'GET', body = null, binary = false, idempotencyKey = null} = {}) {
        const headers = {'X-Host-Token': this.token};
        let payload;
        if (body !== null) {
            headers['Content-Type'] = 'application/json';
            payload = JSON.stringify(body);
        }
        if (idempotencyKey !== null) headers['Idempotency-Key'] = idempotencyKey;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), this.timeoutMs);
        try {
            const response = await fetch(this.origin + path, {
                method, headers, body: payload, signal: controller.signal,
            });
            if (!response.ok) throw await responseError(response);
            return binary ? new Uint8Array(await response.arrayBuffer()) : response.json();
        } finally {
            clearTimeout(timer);
        }
    }

    health() { return this._request('/api/v1/health'); }
    resources() { return this._request('/api/v1/resources'); }
    kernels() { return this._request('/api/v1/kernels'); }
    jobs({status = null, limit = 100} = {}) {
        const query = new URLSearchParams({limit: String(limit)});
        if (status) query.set('status', status);
        return this._request('/api/v1/jobs?' + query);
    }

    async submit(kernel, {
        inputData = null,
        size = 512,
        iterations = 1024,
        scheduling = 'adaptive',
        backend = 'auto',
        priority = 50,
        deadlineMs = null,
        verify = 'none',
        idempotencyKey = null,
    } = {}) {
        const body = {kernel, scheduling, priority, verify};
        if (inputData !== null) body.input = inputData;
        else { body.size = size; body.iterations = iterations; }
        if (backend !== 'auto') body.backend_policy = backend;
        if (deadlineMs !== null) body.deadline_ms = deadlineMs;
        const path = idempotencyKey === null ? '/api/v1/jobs' : '/api/v1/jobs/idempotent';
        const job = await this._request(path, {method: 'POST', body, idempotencyKey});
        return new SwarmJob(this, job);
    }

    status(jobId) { return this._request(this._jobPath(jobId)); }

    async wait(jobId, {timeoutMs = 120_000, intervalMs = 250} = {}) {
        const deadline = Date.now() + timeoutMs;
        while (true) {
            const snapshot = await this.status(jobId);
            if (TERMINAL_STATES.has(snapshot.job.status)) {
                return snapshot;
            }
            const remaining = deadline - Date.now();
            if (remaining <= 0) throw new Error('SWARM job timed out');
            await new Promise(resolve => setTimeout(resolve, Math.min(intervalMs, remaining)));
        }
    }

    async *events(jobId, {reconnectAttempts = 3} = {}) {
        if (!Number.isInteger(reconnectAttempts) || reconnectAttempts < 0 || reconnectAttempts > 10) {
            throw new RangeError('Reconnect attempts must be an integer from 0 to 10');
        }
        const path = `${this._jobPath(jobId)}/events`;
        let previous;
        for (let attempt = 0; attempt <= reconnectAttempts; attempt++) {
            let failure;
            try {
                for await (const snapshot of this._eventStream(path)) {
                    if (!snapshot || typeof snapshot.status !== 'string') {
                        throw new Error('SWARM returned an invalid progress snapshot');
                    }
                    const {elapsed_ms, ...state} = snapshot;
                    const fingerprint = JSON.stringify(state);
                    if (fingerprint !== previous) {
                        previous = fingerprint;
                        yield snapshot;
                    }
                    if (TERMINAL_STATES.has(snapshot.status)) return;
                }
            } catch (error) {
                if (!(error instanceof TypeError || error.name === 'AbortError'
                      || [502, 503, 504].includes(error.status))) throw error;
                failure = error;
            }
            if (attempt === reconnectAttempts) {
                throw new Error('SWARM event stream ended before the job reached a terminal state', {cause: failure});
            }
            await new Promise(resolve => setTimeout(resolve, Math.min(250 * 2 ** attempt, 2_000)));
        }
    }

    async *_eventStream(path) {
        const controller = new AbortController();
        const startTimer = () => setTimeout(() => controller.abort(), this.timeoutMs);
        let timer = startTimer();
        let reader;
        try {
            const response = await fetch(this.origin + path, {
                method: 'GET', headers: {'X-Host-Token': this.token, Accept: 'text/event-stream'},
                signal: controller.signal,
            });
            if (!response.ok) throw await responseError(response);
            clearTimeout(timer);
            if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
                throw new Error('SWARM did not return an event stream');
            }
            reader = response.body.getReader();
            const decoder = new TextDecoder();
            let pending = '';
            while (true) {
                timer = startTimer();
                const {done, value} = await reader.read();
                clearTimeout(timer);
                if (done) return;
                pending += decoder.decode(value, {stream: true});
                const lines = pending.split('\n');
                pending = lines.pop();
                for (const line of lines) {
                    if (line.startsWith('data: ')) yield JSON.parse(line.slice(6));
                }
            }
        } finally {
            clearTimeout(timer);
            controller.abort();
            reader?.releaseLock();
        }
    }

    result(jobId) { return this._request(`${this._jobPath(jobId)}/result`, {binary: true}); }
    cancel(jobId) { return this._request(`${this._jobPath(jobId)}/cancel`, {method: 'POST'}); }
    pause(jobId) { return this._request(`${this._jobPath(jobId)}/pause`, {method: 'POST'}); }
    resume(jobId) { return this._request(`${this._jobPath(jobId)}/resume`, {method: 'POST'}); }
}
