export interface JobSnapshot {
    job_id: string;
    kernel: string;
    status: "queued" | "running" | "completed" | "cancelled" | "failed";
    paused: boolean;
    total_tasks: number;
    committed_tasks: number;
    backend_policy: "auto" | "cpu" | "webgpu";
    priority?: number;
    queue_position?: number | null;
    verification_status?: string;
}

export interface SubmitOptions {
    inputData?: Record<string, unknown>;
    size?: number;
    iterations?: number;
    scheduling?: "single" | "fixed" | "adaptive";
    backend?: "auto" | "cpu" | "webgpu";
    priority?: number;
    deadlineMs?: number;
    verify?: "none" | "spot_check";
    idempotencyKey?: string;
}

export type JobEvent = Omit<JobSnapshot, "total_tasks"> & {
    total_tasks?: number;
    elapsed_ms?: number;
    data_pruned?: boolean;
};

export interface EventOptions {
    reconnectAttempts?: number;
}

export declare class SwarmJob implements JobSnapshot {
    job_id: string;
    kernel: string;
    status: "queued" | "running" | "completed" | "cancelled" | "failed";
    paused: boolean;
    total_tasks: number;
    committed_tasks: number;
    backend_policy: "auto" | "cpu" | "webgpu";
    wait(options?: { timeoutMs?: number; intervalMs?: number }): Promise<{ job: JobSnapshot; report?: Record<string, unknown> }>;
    events(options?: EventOptions): AsyncGenerator<JobEvent>;
    result(): Promise<Uint8Array>;
    cancel(): Promise<JobSnapshot>;
}

export declare class SwarmClient {
    constructor(token: string, origin?: string);
    health(): Promise<Record<string, unknown>>;
    resources(): Promise<Record<string, unknown>>;
    kernels(): Promise<Record<string, unknown>>;
    jobs(options?: { status?: string; limit?: number }): Promise<{ jobs: JobSnapshot[]; queue_depth: number }>;
    submit(kernel: string, options?: SubmitOptions): Promise<SwarmJob>;
    status(jobId: string): Promise<{ job: JobSnapshot; report?: Record<string, unknown> }>;
    wait(jobId: string, options?: { timeoutMs?: number; intervalMs?: number }): Promise<{ job: JobSnapshot; report?: Record<string, unknown> }>;
    events(jobId: string, options?: EventOptions): AsyncGenerator<JobEvent>;
    result(jobId: string): Promise<Uint8Array>;
    cancel(jobId: string): Promise<JobSnapshot>;
}
