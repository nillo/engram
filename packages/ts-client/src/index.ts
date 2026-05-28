export type EventKind = "user" | "assistant" | "tool" | "system" | "outcome";
export type MemoryIntent = "skip" | "working_only" | "working_and_errors" | "full";
export type MemoryMutationAction = "pin" | "unpin" | "archive" | "reinforce" | "supersede" | "contradict";
export type MemoryReviewAction = "approve" | "reject" | "archive";
export type MemoryFeedbackSignal = "helpful" | "used" | "ignored" | "harmful";
export type LifecycleState = "raw" | "active" | "reinforced" | "superseded" | "contradicted" | "archived";
export type ProviderProfile = "claude" | "codex" | "cline" | "opencode" | "openai" | "generic";
export type TokenEstimationSource = "provider_reported" | "local_tokenizer" | "profile_estimate" | "char_fallback";
export type SavingsConfidence = "measured" | "estimated" | "unavailable";

export interface MemoryRecord {
  id: string;
  type: string;
  scope: string;
  content: string;
  confidence: number;
  importance: number;
  status: LifecycleState | string;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  evidence_class: string;
  pinned: boolean;
  use_count: number;
  reinforced_count: number;
  utility_score: number;
  embedding_provider: string;
  embedding_model: string;
  embedding_dimensions: number;
}

export interface LessonCard {
  id: string;
  scope: string;
  failure: string;
  trigger: string;
  wrong_approach?: string | null;
  cause?: string | null;
  fix?: string | null;
  proof_tests: string[];
  warning: string;
  files: string[];
  commands: string[];
  source_memory_ids: string[];
  hit_count: number;
  status: string;
  created_at: string;
  updated_at: string;
  last_used_at?: string | null;
  utility_score: number;
  last_feedback_at?: string | null;
}

export interface FragilityItem {
  file: string;
  score: number;
  memories: string[];
  lessons: string[];
  failures: string[];
  tests: string[];
  last_seen_at?: string | null;
}

export interface FragilityReport {
  scope: string;
  file?: string | null;
  items: FragilityItem[];
}

export interface OnboardingPacket {
  scope: string;
  lessons: LessonCard[];
  recurring_failures: MemoryRecord[];
  fragile_files: FragilityItem[];
  useful_commands: string[];
  useful_tests: string[];
  open_loops: MemoryRecord[];
  rejected_approaches: MemoryRecord[];
}

export interface LessonPack {
  schema_version: number;
  product: string;
  source_scope: string;
  created_at: string;
  lessons: LessonCard[];
}

export interface LessonPackImportResult {
  scope: string;
  imported: number;
  status: string;
  lesson_ids: string[];
}

export interface RecallCandidate {
  memory: MemoryRecord;
  score: number;
  reasons: string[];
}

export interface ContextStats {
  provider_profile: ProviderProfile;
  packet_chars: number;
  packet_bytes: number;
  packet_tokens_estimated: number;
  budget_tokens: number;
  baseline_tokens_estimated?: number | null;
  estimated_context_savings_percent?: number | null;
  token_estimation_source: TokenEstimationSource;
  savings_confidence: SavingsConfidence;
  selected_memory_count: number;
  dropped_low_roi_count: number;
  abstained: boolean;
}

export interface Workspace {
  id: string;
  scope: string;
  goal: string;
  budget_tokens: number;
  context_packet: string;
  memories: RecallCandidate[];
  trace_id: string;
  context_stats?: ContextStats | null;
}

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
  provider_profile?: ProviderProfile;
  baseline_text?: string;
  baseline_tokens?: number;
  show_context_stats?: boolean;
}

export interface ObserveResponse {
  event_id: string;
  memories: MemoryRecord[];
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

export interface SleepResponse {
  scope: string;
  duplicates_archived: number;
  links_created: number;
  promoted_memories: number;
  raw_archived: number;
  reinforced_memories: number;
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

export interface WorkStartResponse {
  session_id: string;
  event_id: string;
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

export interface WorkEventResponse {
  work_event_id: string;
  event_id: string;
  memories: MemoryRecord[];
}

export interface WorkPrepareRequest {
  goal: string;
  scope?: string;
  session_id?: string;
  files?: string[];
  symbols?: string[];
  budget_tokens?: number;
  intent?: MemoryIntent;
  provider_profile?: ProviderProfile;
  baseline_text?: string;
  baseline_tokens?: number;
  show_context_stats?: boolean;
}

export interface WorkContext {
  workspace: Workspace;
  warnings: MemoryRecord[];
  error_book: MemoryRecord[];
}

export interface WorkFinishRequest {
  session_id: string;
  outcome: string;
  success?: boolean;
  remaining_risk?: string | null;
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

export interface MemoryFeedbackRequest {
  memory_id: string;
  signal: MemoryFeedbackSignal;
  scope?: string;
  actor?: string;
  reason?: string;
  session_id?: string;
  workspace_id?: string;
  trace_id?: string;
}

export interface MemoryFeedbackRecord extends Required<Pick<MemoryFeedbackRequest, "memory_id" | "signal">> {
  id: string;
  scope: string;
  actor: string;
  reason: string;
  delta: number;
  created_at: string;
  session_id?: string | null;
  workspace_id?: string | null;
  trace_id?: string | null;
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

export interface EvalRun {
  id: string;
  scope: string;
  name: string;
  cases: number;
  metrics: Array<{ name: string; value: number }>;
  report_md: string;
  created_at: string;
}

export interface BenchmarkRunRequest {
  scope?: string;
  size?: number;
}

export interface BenchmarkRun {
  scope: string;
  size: number;
  ingest_seconds: number;
  think_seconds: number;
  selected: number;
  packet_chars: number;
}

export interface ProjectReport {
  project_name: string;
  project_root: string;
  project_scope: string;
}

export interface SetupRequest {
  agent?: "all" | "claude" | "codex" | "opencode" | "cline" | string;
  dry_run?: boolean;
  policy_mode?: "off" | "advisory" | "assist" | "enforce";
  target_dir?: string;
}

export interface SetupPlan {
  agent: string;
  dry_run: boolean;
  policy_mode: string;
  commands: string[];
  files: string[];
  target_files: string[];
  applied_files: string[];
  checks: string[];
}

export interface IntegrityReport {
  scope?: string | null;
  status: "ok" | "failed";
  checks: Record<string, number>;
  issues: Record<string, number>;
}

export interface EmbeddingRebuildReport {
  scope?: string | null;
  updated: number;
  embedding: {
    provider: string;
    model: string;
    dimensions: number;
  };
}

export interface ClientOptions {
  token?: string;
}

export class EngramClient {
  constructor(
    private readonly baseUrl = "http://localhost:8000",
    private readonly options: ClientOptions = {}
  ) {}

  observe(event: ObserveEvent): Promise<ObserveResponse> {
    return this.post("/v1/observe", event);
  }

  think(request: ThinkRequest): Promise<Workspace> {
    return this.post("/v1/think", request);
  }

  commit(request: CommitRequest): Promise<ObserveResponse> {
    return this.post("/v1/commit", request);
  }

  sleep(request: SleepRequest = {}): Promise<SleepResponse> {
    return this.post("/v1/sleep", request);
  }

  feedback(request: MemoryFeedbackRequest): Promise<MemoryFeedbackRecord> {
    return this.post("/v1/feedback", request);
  }

  startWork(request: WorkStartRequest): Promise<WorkStartResponse> {
    return this.post("/v1/work/start", request);
  }

  recordWorkEvent(request: WorkEventRequest): Promise<WorkEventResponse> {
    return this.post("/v1/work/event", request);
  }

  prepareWork(request: WorkPrepareRequest): Promise<WorkContext> {
    return this.post("/v1/work/prepare", request);
  }

  finishWork(request: WorkFinishRequest): Promise<WorkEventResponse> {
    return this.post("/v1/work/finish", request);
  }

  errorBook(scope = "global", mode: "flat" | "structured" = "flat"): Promise<MemoryRecord[] | Array<Record<string, unknown>>> {
    return this.get(`/v1/error-book?scope=${encodeURIComponent(scope)}&mode=${encodeURIComponent(mode)}`);
  }

  wiki(scope = "global"): Promise<string[]> {
    return this.get(`/v1/wiki?scope=${encodeURIComponent(scope)}`);
  }

  wikiPage(page: string, scope = "global"): Promise<Record<string, unknown>> {
    return this.get(`/v1/wiki/${encodeURIComponent(page)}?scope=${encodeURIComponent(scope)}`);
  }

  memories(scope = "global", status = "active", type?: string): Promise<MemoryRecord[]> {
    const query = new URLSearchParams({ scope, status });
    if (type) query.set("type", type);
    return this.get(`/v1/memories?${query}`);
  }

  memory(id: string): Promise<MemoryRecord> {
    return this.get(`/v1/memories/${encodeURIComponent(id)}`);
  }

  updateMemory(id: string, request: MemoryUpdateRequest): Promise<MemoryRecord> {
    return this.patch(`/v1/memories/${encodeURIComponent(id)}`, request);
  }

  audit(params: { scope?: string; memory_id?: string } = {}): Promise<Array<Record<string, unknown>>> {
    const query = new URLSearchParams();
    if (params.scope) query.set("scope", params.scope);
    if (params.memory_id) query.set("memory_id", params.memory_id);
    const suffix = query.toString();
    return this.get(`/v1/audit${suffix ? `?${suffix}` : ""}`);
  }

  lessons(scope = "global", status = "active"): Promise<LessonCard[]> {
    return this.get(`/v1/lessons?scope=${encodeURIComponent(scope)}&status=${encodeURIComponent(status)}`);
  }

  exportLessons(scope = "global"): Promise<LessonPack> {
    return this.post("/v1/lessons/export", { scope });
  }

  importLessons(path: string, scope = "global", trusted = false): Promise<LessonPackImportResult> {
    return this.post("/v1/lessons/import", { path, scope, trusted });
  }

  onboard(scope = "global", format: "json" | "markdown" = "json", limit = 8): Promise<OnboardingPacket | Record<string, unknown>> {
    const query = new URLSearchParams({ scope, format, limit: String(limit) });
    return this.get(`/v1/onboard?${query}`);
  }

  fragility(scope = "global", file?: string, limit = 10): Promise<FragilityReport> {
    const query = new URLSearchParams({ scope, limit: String(limit) });
    if (file) query.set("file", file);
    return this.get(`/v1/fragility?${query}`);
  }

  inbox(scope = "global", status = "pending"): Promise<Array<Record<string, unknown>>> {
    return this.get(`/v1/inbox?scope=${encodeURIComponent(scope)}&status=${encodeURIComponent(status)}`);
  }

  updateInbox(id: string, request: MemoryReviewUpdateRequest): Promise<Record<string, unknown>> {
    return this.patch(`/v1/inbox/${encodeURIComponent(id)}`, request);
  }

  runEval(request: EvalRunRequest = {}): Promise<EvalRun> {
    return this.post("/v1/evals/run", request);
  }

  runBenchmark(request: BenchmarkRunRequest = {}): Promise<BenchmarkRun> {
    return this.post("/v1/benchmarks/run", request);
  }

  currentProject(): Promise<ProjectReport> {
    return this.get("/v1/projects/current");
  }

  setup(request: SetupRequest = {}): Promise<SetupPlan> {
    return this.post("/v1/setup", request);
  }

  doctor(): Promise<Record<string, unknown>> {
    return this.get("/v1/doctor");
  }

  rebuildFts(scope?: string): Promise<Record<string, unknown>> {
    return this.post(`/v1/fts/rebuild${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`, {});
  }

  rebuildEmbeddings(scope?: string): Promise<EmbeddingRebuildReport> {
    return this.post(`/v1/embeddings/rebuild${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`, {});
  }

  verifyIntegrity(scope?: string): Promise<IntegrityReport> {
    return this.get(`/v1/integrity/verify${scope ? `?scope=${encodeURIComponent(scope)}` : ""}`);
  }

  exportReplay(scope = "global"): Promise<Record<string, unknown>> {
    return this.get(`/v1/replay/export?scope=${encodeURIComponent(scope)}`);
  }

  runReplay(replay: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.post("/v1/replay/run", replay);
  }

  trace(id: string): Promise<Record<string, unknown>> {
    return this.get(`/v1/trace/${encodeURIComponent(id)}`);
  }

  workspace(id: string): Promise<Record<string, unknown>> {
    return this.get(`/v1/workspace/${encodeURIComponent(id)}`);
  }

  private async post<T>(path: string, body: unknown): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify(body)
    });
    return this.parse<T>(response);
  }

  private async get<T>(path: string): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, { headers: this.headers(false) });
    return this.parse<T>(response);
  }

  private async patch<T>(path: string, body: unknown): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "PATCH",
      headers: this.headers(),
      body: JSON.stringify(body)
    });
    return this.parse<T>(response);
  }

  private headers(json = true): Record<string, string> {
    const headers: Record<string, string> = json ? { "content-type": "application/json" } : {};
    if (this.options.token) headers.authorization = `Bearer ${this.options.token}`;
    return headers;
  }

  private async parse<T>(response: Response): Promise<T> {
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(`Engram request failed: ${response.status} ${JSON.stringify(payload)}`);
    }
    return payload as T;
  }
}

export const MemClient = EngramClient;
