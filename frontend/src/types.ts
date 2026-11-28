export interface Agent {
  id: string;
  name: string;
  role: string;
  role_title: string;
  avatar_emoji: string;
  color: string;
  provider: string;
  model: string;
  fallback_provider: string;
  fallback_model: string;
  system_prompt: string;
  daily_token_limit: number;
  daily_request_limit: number;
  is_active: boolean;
  sort_order: number;
  allowed_tools?: string[];
}

export interface Channel {
  id: string;
  name: string;
  type: "group" | "dm";
  agent_id: string | null;
  description: string;
  created_at: string;
  last_message?: string | null;
  last_sender?: string | null;
  last_message_at?: string | null;
}

export interface ArtifactRef {
  filename: string;
  path: string;
  size_bytes: number;
  file_type: string;
  summary?: string;
}

export interface ToolCallLog {
  tool: string;
  args: Record<string, unknown>;
}

export interface ChatMessage {
  id: string;
  channel_id: string;
  sender_type: "user" | "agent" | "system";
  sender_id: string;
  sender_name: string;
  sender_emoji: string;
  sender_color: string;
  content: string;
  artifacts: ArtifactRef[];
  tool_calls: ToolCallLog[];
  model_used: string;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  created_at: string;
}

export interface TypingState {
  channel_id: string;
  agent: {
    id: string;
    name: string;
    role_title: string;
    avatar_emoji: string;
    color: string;
  } | null;
  status_text: string;
}

export type TaskStatus = "todo" | "working" | "needs_you" | "in_review" | "done";

export interface TaskItem {
  id: string;
  title: string;
  description: string;
  status: TaskStatus;
  assigned_agent_id: string | null;
  priority: "low" | "medium" | "high";
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceFile {
  name: string;
  path: string;
  size_bytes: number;
  file_type: string;
  updated_at: number;
}

export interface ModelCatalogItem {
  provider: string;
  model: string;
  label: string;
  tier: "free" | "paid" | "local";
  input_cost_per_1m: number;
  output_cost_per_1m: number;
  rpm_limit: number;
  rpd_limit: number;
}

export interface ProviderStatus {
  gemini: { configured: boolean; preview: string };
  groq: { configured: boolean; preview: string };
  openrouter: { configured: boolean; preview: string };
  ollama: { configured: boolean; base_url: string };
}

export interface AppSettings {
  paused: boolean;
  max_chain_turns: number;
  auto_fallback: boolean;
  daily_token_limit: number;
  daily_request_limit: number;
  daily_cost_limit: number;
  user_name: string;
  demo_mode: boolean;
  offline_mode?: boolean;
  offline_model?: string;
  workspace_dir?: string;
  recent_workspaces?: string[];
  terminal_unrestricted?: boolean;
}

export interface WorkspaceInfo {
  current: string;
  current_name: string;
  default_workspace: string;
  desktop_dir: string;
  documents_dir: string;
  home_dir: string;
  drives: string[];
  recent: string[];
  terminal_unrestricted: boolean;
  is_git?: boolean;
  git_branch?: string;
}

export interface DirEntry {
  name: string;
  path: string;
  is_git: boolean;
}

export type WorkflowType = "general" | "bugfix" | "feature" | "review" | "research" | "campaign";

export interface JobStep {
  id: string;
  job_id: string;
  step_index: number;
  agent_id: string;
  agent_name: string;
  step_type: string;
  title: string;
  detail: string;
  status: string;
  created_at: string;
}

export type ToolRiskLevel = "LOW" | "MEDIUM" | "HIGH";

export interface ToolCatalogItem {
  name: string;
  risk_level: ToolRiskLevel;
  category: string;
  label: string;
  description: string;
}

export interface TaskContractItem {
  task_id: string;
  agent_id: string;
  agent_name: string;
  objective: string;
  dependencies: string[];
  owned_paths: string[];
  allowed_tools: string[];
  acceptance_criteria: string[];
  max_tool_calls: number;
  max_tokens: number;
  status: string;
}

export interface AuditLogItem {
  id: string;
  run_id: string;
  task_id: string;
  agent_id: string;
  agent_name: string;
  tool_name: string;
  risk_level: ToolRiskLevel;
  decision: "allow" | "require_approval" | "deny";
  args_redacted: string;
  result_status: string;
  detail: string;
  duration_ms: number;
  created_at: string;
}

export interface TestCommandInfo {
  id: string;
  label: string;
  stack: string;
  display_cmd: string;
}

export interface TestRunResult {
  ok: boolean;
  detected: boolean;
  command_id?: string;
  label?: string;
  display_cmd?: string;
  exit_code?: number;
  duration_ms?: number;
  passed?: number;
  failed?: number;
  summary?: string;
  output?: string;
  error?: string;
  available_commands?: Array<{ id: string; label: string; stack: string }>;
}

export interface BackgroundJobItem {
  id: string;
  job_type: string;
  title: string;
  workspace_path: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "interrupted";
  progress: number;
  progress_message: string;
  result: Record<string, unknown>;
  error_message: string;
  run_id: string;
  created_at: string;
  updated_at: string;
}

export interface ProjectMemoryItem {
  id: string;
  workspace_path: string;
  category: string;
  mem_key: string;
  title: string;
  content: string;
  source_ref: string;
  source_sha256: string;
  status: "draft" | "verified" | "stale";
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface SecurityStatus {
  secret_storage: {
    isolated_path: string;
    isolated_active: boolean;
    legacy_env_exists: boolean;
    keys_in_isolated: string[];
  };
  permission_tiers: Record<ToolRiskLevel, string>;
}

export interface PendingAction {
  type: "question" | "shell" | "tool_approval" | "worktree_fallback";
  question?: string;
  options?: string[];
  command?: string;
  reason?: string;
  tool_name?: string;
  approval_key?: string;
  arguments?: Record<string, unknown>;
}

export interface VerificationTestEntry {
  command: string;
  exit_code: number;
  ok: boolean;
  passed?: number;
  failed?: number;
  summary?: string;
  output_excerpt?: string;
}

export interface VerificationEvidence {
  verified: boolean;
  workflow_type?: string;
  files_changed?: string[];
  tests_run?: VerificationTestEntry[];
  sources_cited?: string[];
  pending_agents?: string[];
  missing_requirements?: string[];
  warnings?: string[];
  last_verified_step?: string;
  next_step?: string;
  next_agent_id?: string | null;
  fix_attempts?: number;
  max_fix_retries?: number;
}

export interface JobItem {
  id: string;
  channel_id: string;
  title: string;
  status:
    | "running"
    | "waiting_human"
    | "ready_to_merge"
    | "completed"
    | "incomplete"
    | "needs_attention"
    | "cancelled"
    | "interrupted"
    | "failed";
  stage:
    | "planning"
    | "executing"
    | "waiting_approval"
    | "verifying"
    | "needs_attention"
    | "completed"
    | "cancelled"
    | "interrupted"
    | "failed";
  workflow_type: WorkflowType;
  current_agent_id: string | null;
  question: string;
  answer: string;
  options: string[];
  pending_action: PendingAction | null;
  worktree_path: string;
  branch_name: string;
  merged: boolean;
  turns_completed: number;
  error_message: string;
  created_at: string;
  updated_at: string;
  steps?: JobStep[];
  changed_files_count?: number;
  has_worktree?: boolean;
  task_graph?: TaskContractItem[];
  snapshot_ref?: string;
  tokens_total?: number;
  cost_total?: number;
  test_summary?: TestRunResult | null;
  verification_evidence?: VerificationEvidence | null;
}

export interface WorktreeDiff {
  exists: boolean;
  branch_name: string;
  worktree_path?: string;
  base_branch?: string;
  base_sha?: string;
  diff_digest?: string;
  files: Array<{ status: string; code: string; path: string }>;
  stat: string;
  diff: string;
  has_changes: boolean;
}

export interface AgentUsageSummary {
  agent_id: string;
  name: string;
  avatar_emoji: string;
  color: string;
  provider: string;
  model: string;
  requests_today: number;
  tokens_in_today: number;
  tokens_out_today: number;
  total_tokens_today: number;
  cost_today: number;
  rate_limit_hits: number;
  daily_token_limit: number;
  daily_request_limit: number;
}

export interface UsageSummary {
  date: string;
  today: {
    requests: number;
    tokens_in: number;
    tokens_out: number;
    total_tokens: number;
    cost_usd: number;
    rate_limit_hits: number;
  };
  limits: {
    daily_token_limit: number;
    daily_request_limit: number;
    daily_cost_limit: number;
    paused: boolean;
    auto_fallback: boolean;
  };
  all_time: {
    requests: number;
    total_tokens: number;
    cost_usd: number;
  };
  per_agent: AgentUsageSummary[];
  by_provider: Array<{
    provider: string;
    model: string;
    requests: number;
    total_tokens: number;
    cost_usd: number;
  }>;
  recent_logs: Array<{
    id: string;
    agent_id: string;
    provider: string;
    model: string;
    tokens_in: number;
    tokens_out: number;
    cost_usd: number;
    status: string;
    error_message: string;
    created_at: string;
  }>;
}

export interface RagStatus {
  workspace: string;
  doc_count: number;
  chunk_count: number;
  embedded_chunks: number;
  embedding_dim: number;
  estimated_ram_mb: number;
  fts5_ready: boolean;
  last_indexed_at: string;
}

export interface RagIndexResult {
  ok: boolean;
  workspace: string;
  indexed_files: number;
  skipped_files: number;
  removed_files: number;
  total_docs: number;
  total_chunks: number;
  embedding_mode: string;
  elapsed_ms: number;
}

export interface RagHitItem {
  rel_path: string;
  locator: string;
  score: number;
  snippet: string;
  chunk_id: number;
}

export interface RagSearchResponse {
  ok: boolean;
  evidence_found: boolean;
  message: string;
  query: string;
  mode: "hybrid" | "fts5";
  latency_ms: {
    total: number;
    bm25: number;
    vector: number;
  };
  hits: RagHitItem[];
  context_block: string;
}

export interface DatasetColumnProfile {
  name: string;
  dtype: string;
  null_count: number;
  null_pct: number;
  unique_count: number;
  min: unknown;
  max: unknown;
  mean?: number | null;
  median?: number | null;
  top_values?: Array<{ value: string; count: number }>;
}

export interface DatasetProfileResult {
  ok: boolean;
  path: string;
  format: string;
  file_size_bytes: number;
  sheets: string[];
  active_sheet: string;
  row_count: number;
  column_count: number;
  columns_truncated: boolean;
  columns: DatasetColumnProfile[];
  sample_rows: Array<Record<string, unknown>>;
}

export interface DatasetSqlResult {
  ok: boolean;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  row_count: number;
  total_matched: number;
  truncated: boolean;
  markdown_table: string;
  excel_engine_used?: string;
  exported_artifact?: ArtifactRef | null;
  elapsed_ms: number;
}

export interface MediaCapabilities {
  pillow_available: boolean;
  pillow_version: string;
  gemini_media_configured: boolean;
  image_model: string;
  tts_model: string;
  ffmpeg_available: boolean;
  ffmpeg_path: string;
  ffprobe_available: boolean;
  ffmpeg_install_hint: string;
  supported_image_actions: string[];
  supported_ffmpeg_ops: string[];
}

export interface WorkflowTemplateItem {
  id: string;
  name: string;
  description: string;
  workflow_type: WorkflowType;
  use_worktree: boolean;
  prompt_template: string;
  steps: string[];
  category: string;
  is_builtin: boolean;
  created_at: string;
  updated_at: string;
}
