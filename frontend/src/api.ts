import type {
  Agent,
  AppSettings,
  ArtifactRef,
  AuditLogItem,
  BackgroundJobItem,
  Channel,
  ChatMessage,
  DatasetProfileResult,
  DatasetSqlResult,
  DirEntry,
  JobItem,
  MediaCapabilities,
  ModelCatalogItem,
  ProjectMemoryItem,
  ProviderStatus,
  RagIndexResult,
  RagSearchResponse,
  RagStatus,
  SecurityStatus,
  TaskItem,
  TestCommandInfo,
  TestRunResult,
  ToolCatalogItem,
  UsageSummary,
  WorkflowTemplateItem,
  WorkflowType,
  WorkspaceFile,
  WorkspaceInfo,
  WorktreeDiff,
} from "./types";

let _sessionToken = "";
let _tokenPromise: Promise<string> | null = null;

export async function ensureSessionToken(forceRefresh = false): Promise<string> {
  if (_sessionToken && !forceRefresh) return _sessionToken;
  if (forceRefresh) {
    _sessionToken = "";
  }
  if (!_tokenPromise || forceRefresh) {
    const promise = fetch("/api/auth/session", { credentials: "same-origin" })
      .then(async (r) => {
        if (!r.ok) {
          _sessionToken = "";
          return "";
        }
        const data = (await r.json()) as { token?: string };
        _sessionToken = data.token || "";
        return _sessionToken;
      })
      .catch(() => {
        _sessionToken = "";
        return "";
      })
      .finally(() => {
        if (_tokenPromise === promise) {
          _tokenPromise = null;
        }
      });
    _tokenPromise = promise;
  }
  return _tokenPromise;
}

export function getCachedSessionToken(): string {
  return _sessionToken;
}

function parseApiErrorMessage(errText: string, status: number): string {
  const fallback =
    status >= 500
      ? `Lỗi máy chủ (HTTP ${status})`
      : `Yêu cầu thất bại (HTTP ${status})`;
  if (!errText) return fallback;
  try {
    const parsed = JSON.parse(errText) as {
      detail?: string | Array<{ msg?: string }>;
      message?: string;
    };
    if (typeof parsed?.detail === "string" && parsed.detail.trim()) {
      return parsed.detail.trim();
    }
    if (Array.isArray(parsed?.detail) && parsed.detail.length > 0) {
      const msgs = parsed.detail
        .map((item) => item?.msg?.trim())
        .filter((m): m is string => Boolean(m));
      if (msgs.length > 0) {
        return `Dữ liệu không hợp lệ: ${msgs.join("; ")}`;
      }
    }
    if (typeof parsed?.message === "string" && parsed.message.trim()) {
      return parsed.message.trim();
    }
  } catch {
    // non-JSON body
  }
  return errText;
}

async function req<T>(url: string, options?: RequestInit, retryAuth = true): Promise<T> {
  const token = await ensureSessionToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options?.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers["X-Session-Token"] = token;
  }

  const res = await fetch(url, {
    credentials: "same-origin",
    ...options,
    headers,
  });

  if (res.status === 401 && retryAuth) {
    await ensureSessionToken(true);
    return req<T>(url, options, false);
  }

  if (!res.ok) {
    const errText = await res.text();
    throw new Error(parseApiErrorMessage(errText, res.status));
  }
  return res.json() as Promise<T>;
}

export const api = {
  getAgents: () => req<{ agents: Agent[] }>("/api/agents"),
  createAgent: (body: Partial<Agent>) =>
    req<{ agent: Agent }>("/api/agents", { method: "POST", body: JSON.stringify(body) }),
  updateAgent: (id: string, body: Partial<Agent>) =>
    req<{ agent: Agent }>(`/api/agents/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteAgent: (id: string) => req<{ ok: boolean }>(`/api/agents/${id}`, { method: "DELETE" }),

  getChannels: () => req<{ channels: Channel[] }>("/api/channels"),
  getJobs: (channelId?: string) =>
    req<{ jobs: JobItem[] }>(`/api/jobs${channelId ? `?channel_id=${encodeURIComponent(channelId)}` : ""}`),
  getRuns: (channelId?: string) =>
    req<{ runs: JobItem[] }>(`/api/runs${channelId ? `?channel_id=${encodeURIComponent(channelId)}` : ""}`),
  getRunDetail: (runId: string) =>
    req<{ run: JobItem; diff: WorktreeDiff | null; audit_logs?: AuditLogItem[] }>(`/api/runs/${runId}`),
  approveRun: (runId: string, decision: "approve" | "reject", answer?: string) =>
    req<{ run: JobItem }>(`/api/runs/${runId}/approve`, {
      method: "POST",
      body: JSON.stringify({ decision, answer }),
    }),
  resumeRun: (runId: string, instruction?: string) =>
    req<{ run: JobItem }>(`/api/runs/${runId}/resume`, {
      method: "POST",
      body: JSON.stringify({ instruction }),
    }),
  cancelRun: (runId: string) =>
    req<{ run: JobItem }>(`/api/runs/${runId}/cancel`, { method: "POST" }),
  mergeRun: (
    runId: string,
    commitMessage?: string,
    options?: { expected_base_sha?: string; expected_diff_digest?: string }
  ) =>
    req<{ result: { ok: boolean; merged_into: string; message: string }; run: JobItem }>(
      `/api/runs/${runId}/merge`,
      {
        method: "POST",
        body: JSON.stringify({
          commit_message: commitMessage,
          ...(options?.expected_base_sha ? { expected_base_sha: options.expected_base_sha } : {}),
          ...(options?.expected_diff_digest ? { expected_diff_digest: options.expected_diff_digest } : {}),
        }),
      }
    ),
  discardRun: (runId: string) =>
    req<{ run: JobItem }>(`/api/runs/${runId}/discard`, { method: "POST" }),
  getMessages: (channelId: string) =>
    req<{ channel: Channel; messages: ChatMessage[]; jobs: JobItem[] }>(
      `/api/channels/${channelId}/messages`
    ),
  sendMessage: (
    channelId: string,
    content: string,
    userName?: string,
    workflowType: WorkflowType = "general",
    useWorktree = false,
    attachments?: ArtifactRef[]
  ) =>
    req<{ message: ChatMessage }>(`/api/channels/${channelId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        content,
        user_name: userName,
        workflow_type: workflowType,
        use_worktree: useWorktree,
        attachments: attachments || [],
      }),
    }),
  stopChannel: (channelId: string) =>
    req<{ ok: boolean }>(`/api/channels/${channelId}/stop`, { method: "POST" }),
  clearMessages: (channelId: string) =>
    req<{ ok: boolean }>(`/api/channels/${channelId}/messages`, { method: "DELETE" }),

  getTasks: () => req<{ tasks: TaskItem[] }>("/api/tasks"),
  createTask: (body: Partial<TaskItem>) =>
    req<{ task: TaskItem }>("/api/tasks", { method: "POST", body: JSON.stringify(body) }),
  updateTask: (id: string, body: Partial<TaskItem>) =>
    req<{ task: TaskItem }>(`/api/tasks/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteTask: (id: string) => req<{ ok: boolean }>(`/api/tasks/${id}`, { method: "DELETE" }),

  getWorkspace: () => req<WorkspaceInfo>("/api/workspace"),
  gitInitWorkspace: () => req<WorkspaceInfo>("/api/workspace/git-init", { method: "POST" }),
  selectWorkspace: (path: string, createIfMissing = false) =>
    req<WorkspaceInfo>("/api/workspace", {
      method: "POST",
      body: JSON.stringify({ path, create_if_missing: createIfMissing }),
    }),
  listDirs: (path?: string) =>
    req<{ path: string; parent: string; dirs: DirEntry[] }>(
      `/api/workspace/dirs${path ? `?path=${encodeURIComponent(path)}` : ""}`
    ),
  mkdirWorkspace: (parent: string, name: string) =>
    req<{ path: string; name: string }>("/api/workspace/mkdir", {
      method: "POST",
      body: JSON.stringify({ parent, name }),
    }),

  getFiles: () => req<{ workspace: string; files: WorkspaceFile[] }>("/api/files"),
  readFile: (path: string) =>
    req<{ path: string; content: string; updated_at?: number }>(
      `/api/files/content?path=${encodeURIComponent(path)}`
    ),
  writeFile: (
    path: string,
    content: string,
    options?: { create_only?: boolean; expected_mtime?: number | null }
  ) =>
    req<{ file: WorkspaceFile }>("/api/files", {
      method: "POST",
      body: JSON.stringify({
        path,
        content,
        ...(options?.create_only ? { create_only: true } : {}),
        ...(options?.expected_mtime != null ? { expected_mtime: options.expected_mtime } : {}),
      }),
    }),
  deleteFile: (path: string) =>
    req<{ ok: boolean }>(`/api/files?path=${encodeURIComponent(path)}`, { method: "DELETE" }),

  getUsage: () => req<UsageSummary>("/api/usage"),
  getModels: () => req<{ models: ModelCatalogItem[]; providers: ProviderStatus }>("/api/models"),
  getSettings: () =>
    req<{ settings: AppSettings; providers: ProviderStatus; workspace: string }>("/api/settings"),
  updateSettings: (body: Partial<AppSettings>) =>
    req<{ settings: AppSettings }>("/api/settings", {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  updateKeys: (body: {
    gemini_api_key?: string;
    groq_api_key?: string;
    openrouter_api_key?: string;
    ollama_base_url?: string;
  }) =>
    req<{ providers: ProviderStatus; settings: AppSettings }>("/api/keys", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getTools: () =>
    req<{ tools: ToolCatalogItem[]; default_role_tools: Record<string, string[]> }>("/api/tools"),
  getSecurityStatus: () => req<SecurityStatus>("/api/security/status"),
  migrateSecrets: () =>
    req<{
      ok: boolean;
      migrated_keys: string[];
      isolated_path: string;
      secret_storage: SecurityStatus["secret_storage"];
    }>("/api/security/migrate-secrets", { method: "POST" }),
  getAuditLogs: (runId?: string, limit = 100) =>
    req<{ logs: AuditLogItem[] }>(
      `/api/audit?${runId ? `run_id=${encodeURIComponent(runId)}&` : ""}limit=${limit}`
    ),
  rollbackRun: (runId: string, reason?: string) =>
    req<{
      result: { ok: boolean; snapshot_ref: string; removed_new_files: string[]; message: string };
      run: JobItem;
    }>(`/api/runs/${runId}/rollback`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  getWorkspaceTests: () => req<{ commands: TestCommandInfo[] }>("/api/workspace/tests"),
  runWorkspaceTests: (body?: { command_id?: string; custom_target?: string; async_queue?: boolean }) =>
    req<{ test_result?: TestRunResult; bg_job?: BackgroundJobItem }>("/api/workspace/tests", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  runRunTests: (runId: string, body?: { command_id?: string; custom_target?: string; async_queue?: boolean }) =>
    req<{ test_result?: TestRunResult; bg_job?: BackgroundJobItem; run?: JobItem }>(
      `/api/runs/${runId}/tests`,
      {
        method: "POST",
        body: JSON.stringify(body || {}),
      }
    ),
  getBgJobs: (limit = 30) => req<{ jobs: BackgroundJobItem[] }>(`/api/bg-jobs?limit=${limit}`),
  retryBgJob: (bgId: string) =>
    req<{ job: BackgroundJobItem }>(`/api/bg-jobs/${bgId}/retry`, { method: "POST" }),
  cancelBgJob: (bgId: string) =>
    req<{ job: BackgroundJobItem }>(`/api/bg-jobs/${bgId}/cancel`, { method: "POST" }),
  getMemory: () => req<{ workspace: string; items: ProjectMemoryItem[] }>("/api/memory"),
  createMemory: (body: {
    category: string;
    mem_key: string;
    title: string;
    content: string;
    source_ref?: string;
    status?: string;
  }) => req<{ item: ProjectMemoryItem }>("/api/memory", { method: "POST", body: JSON.stringify(body) }),
  updateMemory: (id: string, body: Partial<ProjectMemoryItem>) =>
    req<{ item: ProjectMemoryItem }>(`/api/memory/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteMemory: (id: string) => req<{ ok: boolean }>(`/api/memory/${id}`, { method: "DELETE" }),
  verifyMemory: () =>
    req<{ checked: number; marked_stale: number; items: ProjectMemoryItem[] }>("/api/memory/verify", {
      method: "POST",
    }),
  getRagStatus: () => req<RagStatus>("/api/rag/status"),
  indexRag: (body?: { use_embeddings?: boolean; async_queue?: boolean }) =>
    req<{ result?: RagIndexResult; status?: RagStatus; bg_job?: BackgroundJobItem }>("/api/rag/index", {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  searchRag: (body: { query: string; top_k?: number; file_filter?: string; use_embeddings?: boolean }) =>
    req<RagSearchResponse>("/api/rag/search", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  profileDataset: (body: { path: string; sample_rows?: number; sheet_name?: string }) =>
    req<DatasetProfileResult>("/api/data/profile", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  queryDatasetSql: (body: {
    sql_query: string;
    dataset_path?: string;
    sheet_name?: string;
    export_rel_path?: string;
    max_rows?: number;
  }) =>
    req<DatasetSqlResult>("/api/data/sql", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getMediaStatus: () => req<MediaCapabilities>("/api/media/status"),
  transformImage: (body: {
    input_path: string;
    output_path: string;
    action: "resize" | "crop" | "convert" | "thumbnail" | "watermark" | "grid";
    params?: Record<string, unknown>;
  }) =>
    req<{ ok: boolean; action: string; dimensions: [number, number]; artifact: ArtifactRef }>(
      "/api/media/transform",
      { method: "POST", body: JSON.stringify(body) }
    ),
  generateImage: (body: {
    prompt: string;
    output_path?: string;
    aspect_ratio?: "1:1" | "16:9" | "9:16" | "4:3" | "3:4";
    reference_image_path?: string;
  }) =>
    req<{ ok: boolean; model: string; artifact: ArtifactRef }>("/api/media/generate-image", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  generateTts: (body: { text: string; output_path?: string; voice?: string; style?: string }) =>
    req<{ ok: boolean; model: string; voice: string; artifact: ArtifactRef }>("/api/media/tts", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  runFfmpeg: (body: {
    operation: "trim" | "compress" | "extract_audio" | "burn_subtitles" | "slideshow";
    input_files: string[];
    output_path: string;
    options?: Record<string, unknown>;
    async_queue?: boolean;
  }) =>
    req<{
      bg_job?: BackgroundJobItem;
      result?: {
        ok: boolean;
        ffmpeg_missing?: boolean;
        error?: string;
        install_hint?: string;
        artifact?: ArtifactRef;
      };
    }>("/api/media/ffmpeg", { method: "POST", body: JSON.stringify(body) }),
  getTemplates: () => req<{ templates: WorkflowTemplateItem[] }>("/api/templates"),
  createTemplate: (body: {
    name: string;
    description?: string;
    workflow_type?: WorkflowType;
    use_worktree?: boolean;
    prompt_template: string;
    steps?: string[];
    category?: string;
  }) =>
    req<{ template: WorkflowTemplateItem }>("/api/templates", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteTemplate: (id: string) =>
    req<{ ok: boolean }>(`/api/templates/${id}`, { method: "DELETE" }),
  runTemplate: (
    id: string,
    body: {
      channel_id?: string;
      goal: string;
      context_note?: string;
      attachments?: ArtifactRef[];
    }
  ) =>
    req<{ message: ChatMessage; template: WorkflowTemplateItem }>(`/api/templates/${id}/run`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  uploadFile: async (
    file: File,
    retryAuth = true
  ): Promise<{
    upload: {
      id: string;
      original_name: string;
      path: string;
      mime_type: string;
      size_bytes: number;
      sha256: string;
    };
    artifact: ArtifactRef;
  }> => {
    const token = await ensureSessionToken();
    const formData = new FormData();
    formData.append("file", file);
    const headers: Record<string, string> = {};
    if (token) {
      headers["X-Session-Token"] = token;
    }
    const res = await fetch("/api/files/upload", {
      method: "POST",
      credentials: "same-origin",
      headers,
      body: formData,
    });
    if (res.status === 401 && retryAuth) {
      await ensureSessionToken(true);
      return api.uploadFile(file, false);
    }
    if (!res.ok) {
      const errText = await res.text();
      throw new Error(parseApiErrorMessage(errText, res.status));
    }
    return res.json();
  },
};

export function rawFileUrl(path: string): string {
  return `/api/files/raw?path=${encodeURIComponent(path)}`;
}

export function previewFileUrl(path: string): string {
  return `/api/files/preview?path=${encodeURIComponent(path)}`;
}

export function wsUrl(path: string, token?: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const t = token ?? _sessionToken;
  const sep = path.includes("?") ? "&" : "?";
  return `${proto}//${window.location.host}${path}${t ? `${sep}token=${encodeURIComponent(t)}` : ""}`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(2)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatTime(iso?: string | null): string {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    if (sameDay) {
      return d.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
    }
    return d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit" });
  } catch {
    return "";
  }
}
