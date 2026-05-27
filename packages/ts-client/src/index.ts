export type EventKind = "user" | "assistant" | "tool" | "system" | "outcome";
export type MemoryIntent = "skip" | "working_only" | "working_and_errors" | "full";
export type MemoryMutationAction = "pin" | "unpin" | "archive" | "reinforce" | "supersede" | "contradict";
export type MemoryReviewAction = "approve" | "reject" | "archive";

export interface ObserveEvent {
  content: string;
  scope?: string;
  kind?: EventKind;
  actor?: string;
  metadata?: Record<string, unknown>;
}

export interface ThinkRequest {
  goal: string;
  scope?: string;
  budget_tokens?: number;
  task_state?: Record<string, unknown>;
  intent?: MemoryIntent;
}

export interface CommitRequest {
  goal: string;
  outcome: string;
  scope?: string;
  success?: boolean;
  metadata?: Record<string, unknown>;
}

export interface SleepRequest {
  scope?: string;
  aggressive?: boolean;
}

export type WorkEventKind =
  | "task_started"
  | "plan_proposed"
  | "decision_made"
  | "approach_rejected"
  | "file_referenced"
  | "command_run"
  | "test_failed"
  | "test_passed"
  | "user_correction"
  | "task_completed"
  | "note";

export interface WorkStartRequest {
  goal: string;
  scope?: string;
  agent?: string;
  metadata?: Record<string, unknown>;
}

export interface WorkEventRequest {
  session_id: string;
  kind: WorkEventKind;
  content: string;
  files?: string[];
  symbols?: string[];
  commands?: string[];
  tests?: string[];
  metadata?: Record<string, unknown>;
}

export interface WorkPrepareRequest {
  goal: string;
  scope?: string;
  files?: string[];
  symbols?: string[];
  budget_tokens?: number;
  intent?: MemoryIntent;
}

export interface WorkFinishRequest {
  session_id: string;
  outcome: string;
  success?: boolean;
  remaining_risk?: string;
  files?: string[];
  tests?: string[];
  metadata?: Record<string, unknown>;
}

export interface MemoryUpdateRequest {
  action: MemoryMutationAction;
  actor?: string;
  reason?: string;
  target_memory_id?: string;
}

export interface MemoryReviewUpdateRequest {
  action: MemoryReviewAction;
  actor?: string;
  reason?: string;
}

export interface EvalRunRequest {
  scope?: string;
  name?: string;
}

export interface SetupRequest {
  agent?: "all" | "claude" | "codex" | "opencode" | "cline" | string;
  dry_run?: boolean;
}

export class MemClient {
  constructor(private readonly baseUrl = "http://localhost:8000") {}

  observe(event: ObserveEvent): Promise<unknown> {
    return this.post("/v1/observe", event);
  }

  think(request: ThinkRequest): Promise<unknown> {
    return this.post("/v1/think", request);
  }

  commit(request: CommitRequest): Promise<unknown> {
    return this.post("/v1/commit", request);
  }

  sleep(request: SleepRequest = {}): Promise<unknown> {
    return this.post("/v1/sleep", request);
  }

  startWork(request: WorkStartRequest): Promise<unknown> {
    return this.post("/v1/work/start", request);
  }

  recordWorkEvent(request: WorkEventRequest): Promise<unknown> {
    return this.post("/v1/work/event", request);
  }

  prepareWork(request: WorkPrepareRequest): Promise<unknown> {
    return this.post("/v1/work/prepare", request);
  }

  finishWork(request: WorkFinishRequest): Promise<unknown> {
    return this.post("/v1/work/finish", request);
  }

  errorBook(scope = "global", mode: "flat" | "structured" = "flat"): Promise<unknown> {
    return this.get(`/v1/error-book?scope=${encodeURIComponent(scope)}&mode=${encodeURIComponent(mode)}`);
  }

  wiki(scope = "global"): Promise<unknown> {
    return this.get(`/v1/wiki?scope=${encodeURIComponent(scope)}`);
  }

  wikiPage(page: string, scope = "global"): Promise<unknown> {
    return this.get(`/v1/wiki/${encodeURIComponent(page)}?scope=${encodeURIComponent(scope)}`);
  }

  memories(scope = "global", status = "active"): Promise<unknown> {
    return this.get(`/v1/memories?scope=${encodeURIComponent(scope)}&status=${encodeURIComponent(status)}`);
  }

  memory(id: string): Promise<unknown> {
    return this.get(`/v1/memories/${encodeURIComponent(id)}`);
  }

  updateMemory(id: string, request: MemoryUpdateRequest): Promise<unknown> {
    return this.patch(`/v1/memories/${encodeURIComponent(id)}`, request);
  }

  audit(params: { scope?: string; memory_id?: string } = {}): Promise<unknown> {
    const query = new URLSearchParams();
    if (params.scope) query.set("scope", params.scope);
    if (params.memory_id) query.set("memory_id", params.memory_id);
    const suffix = query.toString();
    return this.get(`/v1/audit${suffix ? `?${suffix}` : ""}`);
  }

  lessons(scope = "global", status = "active"): Promise<unknown> {
    return this.get(`/v1/lessons?scope=${encodeURIComponent(scope)}&status=${encodeURIComponent(status)}`);
  }

  lesson(id: string): Promise<unknown> {
    return this.get(`/v1/lessons/${encodeURIComponent(id)}`);
  }

  inbox(scope = "global", status = "pending"): Promise<unknown> {
    return this.get(`/v1/inbox?scope=${encodeURIComponent(scope)}&status=${encodeURIComponent(status)}`);
  }

  updateInbox(id: string, request: MemoryReviewUpdateRequest): Promise<unknown> {
    return this.patch(`/v1/inbox/${encodeURIComponent(id)}`, request);
  }

  runEval(request: EvalRunRequest = {}): Promise<unknown> {
    return this.post("/v1/evals/run", request);
  }

  setup(request: SetupRequest = {}): Promise<unknown> {
    return this.post("/v1/setup", request);
  }

  doctor(): Promise<unknown> {
    return this.get("/v1/doctor");
  }

  exportReplay(scope = "global"): Promise<unknown> {
    return this.get(`/v1/replay/export?scope=${encodeURIComponent(scope)}`);
  }

  runReplay(replay: Record<string, unknown>): Promise<unknown> {
    return this.post("/v1/replay/run", replay);
  }

  trace(id: string): Promise<unknown> {
    return this.get(`/v1/trace/${encodeURIComponent(id)}`);
  }

  workspace(id: string): Promise<unknown> {
    return this.get(`/v1/workspace/${encodeURIComponent(id)}`);
  }

  private async post(path: string, body: unknown): Promise<unknown> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    });
    return this.parse(response);
  }

  private async get(path: string): Promise<unknown> {
    const response = await fetch(`${this.baseUrl}${path}`);
    return this.parse(response);
  }

  private async patch(path: string, body: unknown): Promise<unknown> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    });
    return this.parse(response);
  }

  private async parse(response: Response): Promise<unknown> {
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(`Mem request failed: ${response.status} ${JSON.stringify(payload)}`);
    }
    return payload;
  }
}
