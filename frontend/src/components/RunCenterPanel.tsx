import {
  AlertCircle,
  ArrowUpRight,
  BookOpen,
  Check,
  CheckCircle2,
  Clock,
  Coins,
  Copy,
  Cpu,
  Database,
  FileDiff,
  FileText,
  Film,
  FlaskConical,
  GitBranch,
  GitMerge,
  Image as ImageIcon,
  LayoutTemplate,
  ListChecks,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Volume2,
  Wand2,
  X,
  Zap,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, formatTime, rawFileUrl } from "../api";
import { useResizablePane } from "../hooks/useResizablePane";
import type {
  Agent,
  ArtifactRef,
  AuditLogItem,
  BackgroundJobItem,
  JobItem,
  MediaCapabilities,
  ProjectMemoryItem,
  RagIndexResult,
  RagSearchResponse,
  RagStatus,
  TestRunResult,
  ToolRiskLevel,
  WorkflowTemplateItem,
  WorkflowType,
  WorkspaceInfo,
  WorktreeDiff,
} from "../types";
import { AgentAvatar } from "./BrandMark";

interface RunCenterPanelProps {
  runs: JobItem[];
  agents: Agent[];
  workspaceInfo: WorkspaceInfo | null;
  selectedRunId: string | null;
  activeChannelId?: string;
  bgJobs?: BackgroundJobItem[];
  onSelectRun: (id: string) => void;
  onSwitchToChat?: () => void;
  onRefreshRuns: () => void;
  onRefreshBgJobs?: () => void;
  onRefreshFiles?: () => void;
  onWorkspaceUpdated: (info: WorkspaceInfo) => void;
  onOpenArtifact?: (art: ArtifactRef) => void;
}

const STAGES = [
  { key: "planning", label: "Lập kế hoạch" },
  { key: "executing", label: "Đang thực hiện" },
  { key: "waiting_approval", label: "Phê duyệt" },
  { key: "verifying", label: "Duyệt Diff" },
  { key: "completed", label: "Hoàn tất" },
];

const WORKFLOW_LABELS: Record<string, string> = {
  general: "Tự do",
  bugfix: "Sửa bug",
  feature: "Tính năng",
  review: "Review",
  research: "Nghiên cứu",
  campaign: "Chiến dịch",
};

const TEMPLATE_CATEGORIES: Array<{ value: string; label: string }> = [
  { value: "engineering", label: "Kỹ thuật (engineering)" },
  { value: "research", label: "Nghiên cứu (research)" },
  { value: "data", label: "Dữ liệu (data)" },
  { value: "media", label: "Đa phương tiện (media)" },
  { value: "custom", label: "Tùy chỉnh (custom)" },
];

type RagIndexResultView = RagIndexResult & {
  failed_files?: Array<{ path: string; error: string }>;
  failed_count?: number;
  partial?: boolean;
};

function statusBadge(status: JobItem["status"]) {
  switch (status) {
    case "running":
      return { text: "Đang chạy", cls: "bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30" };
    case "waiting_human":
      return { text: "Chờ bạn duyệt", cls: "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30" };
    case "ready_to_merge":
      return { text: "Chờ duyệt Merge", cls: "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30" };
    case "completed":
      return { text: "Hoàn tất", cls: "bg-zinc-100 dark:bg-white/[0.08] text-zinc-700 dark:text-zinc-200 border-zinc-200 dark:border-white/[0.1]" };
    case "incomplete":
      return { text: "Chưa hoàn tất", cls: "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30" };
    case "needs_attention":
      return { text: "Cần xử lý", cls: "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30" };
    case "interrupted":
      return { text: "Bị gián đoạn", cls: "bg-amber-50 dark:bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/25" };
    case "cancelled":
      return { text: "Đã dừng", cls: "bg-zinc-100 dark:bg-white/[0.05] text-zinc-500 border-zinc-200 dark:border-white/[0.08]" };
    default:
      return { text: "Lỗi", cls: "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30" };
  }
}

function riskBadgeCls(level: ToolRiskLevel) {
  if (level === "HIGH") {
    return "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30";
  }
  if (level === "MEDIUM") {
    return "bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30";
  }
  return "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30";
}

function bgJobBadge(status: BackgroundJobItem["status"]) {
  switch (status) {
    case "running":
      return { text: "Đang chạy", cls: "bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30" };
    case "queued":
      return { text: "Hàng đợi", cls: "bg-zinc-100 dark:bg-white/[0.08] text-zinc-600 dark:text-zinc-300 border-zinc-200 dark:border-white/[0.1]" };
    case "completed":
      return { text: "Xong", cls: "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30" };
    case "interrupted":
      return { text: "Gián đoạn", cls: "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30" };
    case "cancelled":
      return { text: "Đã hủy", cls: "bg-zinc-100 dark:bg-white/[0.05] text-zinc-500 border-zinc-200 dark:border-white/[0.08]" };
    default:
      return { text: "Lỗi", cls: "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30" };
  }
}

function memoryStatusBadge(status: ProjectMemoryItem["status"]) {
  if (status === "verified") {
    return { text: "Verified", cls: "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30" };
  }
  if (status === "stale") {
    return { text: "Cần rà lại (Stale)", cls: "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30" };
  }
  return { text: "Nháp (Draft)", cls: "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30" };
}

export function RunCenterPanel({
  runs,
  agents,
  workspaceInfo,
  selectedRunId,
  activeChannelId,
  bgJobs = [],
  onSelectRun,
  onSwitchToChat,
  onRefreshRuns,
  onRefreshBgJobs,
  onRefreshFiles,
  onWorkspaceUpdated,
  onOpenArtifact,
}: RunCenterPanelProps) {
  const [detailRun, setDetailRun] = useState<JobItem | null>(null);
  const [diff, setDiff] = useState<WorktreeDiff | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [memoryItems, setMemoryItems] = useState<ProjectMemoryItem[]>([]);
  const [memoryLoaded, setMemoryLoaded] = useState(false);
  const [memFormOpen, setMemFormOpen] = useState(false);
  const [memCategory, setMemCategory] = useState("architecture");
  const [memKey, setMemKey] = useState("");
  const [memTitle, setMemTitle] = useState("");
  const [memContent, setMemContent] = useState("");
  const [memSourceRef, setMemSourceRef] = useState("");
  const [latestTestResult, setLatestTestResult] = useState<TestRunResult | null>(null);
  const [customAnswer, setCustomAnswer] = useState("");
  const [commitMsg, setCommitMsg] = useState("");
  const [busyAction, setBusyAction] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");
  const [activeSubTab, setActiveSubTab] = useState<
    "timeline" | "diff" | "audit" | "tests" | "memory" | "rag" | "studio"
  >("timeline");

  const {
    size: runListWidth,
    minSize: runListMinWidth,
    maxSize: runListMaxWidth,
    isDragging: isRunListDragging,
    startResize: startRunListResize,
    resetSize: resetRunListSize,
    handleKeyDown: handleRunListKeyDown,
  } = useResizablePane({
    storageKey: "crew_studio_run_list_width",
    defaultSize: 310,
    minSize: 240,
    maxSize: 500,
    direction: "horizontal",
  });

  const [ragStatus, setRagStatus] = useState<RagStatus | null>(null);
  const [ragStatusLoaded, setRagStatusLoaded] = useState(false);
  const [ragLoadingStatus, setRagLoadingStatus] = useState(false);
  const [ragIndexResult, setRagIndexResult] = useState<RagIndexResult | null>(null);
  const [ragQuery, setRagQuery] = useState("");
  const [ragFileFilter, setRagFileFilter] = useState("");
  const [ragSearching, setRagSearching] = useState(false);
  const [ragSearchResult, setRagSearchResult] = useState<RagSearchResponse | null>(null);

  // Studio: Media Capabilities + Quick Image/TTS + Workflow Templates
  const [mediaStatus, setMediaStatus] = useState<MediaCapabilities | null>(null);
  const [mediaLoaded, setMediaLoaded] = useState(false);
  const [mediaLoading, setMediaLoading] = useState(false);
  const [ffmpegCopied, setFfmpegCopied] = useState(false);

  const [imgPrompt, setImgPrompt] = useState("");
  const [imgAspectRatio, setImgAspectRatio] = useState<"1:1" | "16:9" | "9:16" | "4:3" | "3:4">("1:1");
  const [imgOutputPath, setImgOutputPath] = useState("");
  const [imgGenerating, setImgGenerating] = useState(false);
  const [imgResult, setImgResult] = useState<{ model: string; artifact: ArtifactRef } | null>(null);

  const [ttsText, setTtsText] = useState("");
  const [ttsVoice, setTtsVoice] = useState("");
  const [ttsStyle, setTtsStyle] = useState("");
  const [ttsOutputPath, setTtsOutputPath] = useState("");
  const [ttsGenerating, setTtsGenerating] = useState(false);
  const [ttsResult, setTtsResult] = useState<{ model: string; voice: string; artifact: ArtifactRef } | null>(null);

  const [templates, setTemplates] = useState<WorkflowTemplateItem[]>([]);
  const [templatesLoaded, setTemplatesLoaded] = useState(false);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [tplFormOpen, setTplFormOpen] = useState(false);
  const [tplName, setTplName] = useState("");
  const [tplDesc, setTplDesc] = useState("");
  const [tplCategory, setTplCategory] = useState("engineering");
  const [tplWorkflowType, setTplWorkflowType] = useState<WorkflowType>("feature");
  const [tplUseWorktree, setTplUseWorktree] = useState(false);
  const [tplPrompt, setTplPrompt] = useState("");
  const [tplStepsText, setTplStepsText] = useState("");
  const [tplCreating, setTplCreating] = useState(false);
  const [tplGoals, setTplGoals] = useState<Record<string, string>>({});
  const [runningTplId, setRunningTplId] = useState<string | null>(null);
  const [deletingTplId, setDeletingTplId] = useState<string | null>(null);

  const agentMap = new Map(agents.map((a) => [a.id, a]));
  const currentId = selectedRunId || runs[0]?.id || null;
  const currentSummary = runs.find((r) => r.id === currentId) || null;
  const currentUpdatedAt = currentSummary?.updated_at ?? "";
  const currentStatus = currentSummary?.status ?? "";

  const detailReqRef = useRef(0);
  const mediaReqRef = useRef(0);
  const templatesReqRef = useRef(0);
  const ffmpegCopyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentIdRef = useRef<string | null>(currentId);
  currentIdRef.current = currentId;
  const autoSwitchedDiffRef = useRef<Set<string>>(new Set());
  const lastSyncedRagBgKeyRef = useRef<string | null>(null);
  const pendingRagBgJobIdRef = useRef<string | null>(null);

  const loadDetail = useCallback(async (id: string) => {
    const reqId = ++detailReqRef.current;
    try {
      const res = await api.getRunDetail(id);
      if (reqId !== detailReqRef.current || currentIdRef.current !== id) {
        return;
      }
      setDetailRun(res.run);
      setDiff(res.diff);
      if (Array.isArray(res.audit_logs)) {
        setAuditLogs(res.audit_logs);
      } else {
        api
          .getAuditLogs(id)
          .then((aRes) => {
            if (currentIdRef.current === id) setAuditLogs(aRes.logs);
          })
          .catch(() => {});
      }
      if (res.run.test_summary && typeof res.run.test_summary.ok === "boolean") {
        setLatestTestResult(res.run.test_summary);
      }
      if (
        res.run.status === "ready_to_merge" &&
        res.diff?.has_changes &&
        !autoSwitchedDiffRef.current.has(res.run.id)
      ) {
        autoSwitchedDiffRef.current.add(res.run.id);
        setActiveSubTab("diff");
      }
    } catch {
      // ignore
    }
  }, []);

  const loadMemory = useCallback(async () => {
    try {
      const res = await api.getMemory();
      setMemoryItems(res.items);
      setMemoryLoaded(true);
    } catch {
      // ignore
    }
  }, []);

  const loadRagStatus = useCallback(async () => {
    setRagLoadingStatus(true);
    try {
      const status = await api.getRagStatus();
      setRagStatus(status);
      setRagStatusLoaded(true);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setRagLoadingStatus(false);
    }
  }, []);

  const loadMediaStatus = useCallback(async () => {
    const reqId = ++mediaReqRef.current;
    setMediaLoading(true);
    try {
      const status = await api.getMediaStatus();
      if (reqId === mediaReqRef.current) {
        setMediaStatus(status);
        setMediaLoaded(true);
      }
    } catch (err) {
      if (reqId === mediaReqRef.current) {
        setActionError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (reqId === mediaReqRef.current) {
        setMediaLoading(false);
      }
    }
  }, []);

  const loadTemplates = useCallback(async () => {
    const reqId = ++templatesReqRef.current;
    setTemplatesLoading(true);
    try {
      const res = await api.getTemplates();
      if (reqId === templatesReqRef.current) {
        setTemplates(Array.isArray(res.templates) ? res.templates : []);
        setTemplatesLoaded(true);
      }
    } catch (err) {
      if (reqId === templatesReqRef.current) {
        setActionError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (reqId === templatesReqRef.current) {
        setTemplatesLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    return () => {
      if (ffmpegCopyTimerRef.current) clearTimeout(ffmpegCopyTimerRef.current);
    };
  }, []);

  useEffect(() => {
    setDetailRun(null);
    setDiff(null);
    setAuditLogs([]);
    setLatestTestResult(null);
    setActionError("");
    setActionSuccess("");
  }, [currentId]);

  useEffect(() => {
    if (activeSubTab === "memory" && !memoryLoaded) {
      loadMemory();
    }
    if (activeSubTab === "rag" && !ragStatusLoaded) {
      loadRagStatus();
    }
    if (activeSubTab === "studio") {
      if (!mediaLoaded) loadMediaStatus();
      if (!templatesLoaded) loadTemplates();
    }
  }, [
    activeSubTab,
    memoryLoaded,
    ragStatusLoaded,
    mediaLoaded,
    templatesLoaded,
    loadMemory,
    loadRagStatus,
    loadMediaStatus,
    loadTemplates,
  ]);

  useEffect(() => {
    setMemoryLoaded(false);
    setRagStatusLoaded(false);
    setRagStatus(null);
    setRagIndexResult(null);
    setRagSearchResult(null);
    lastSyncedRagBgKeyRef.current = null;
    pendingRagBgJobIdRef.current = null;
    setMediaLoaded(false);
    setTemplatesLoaded(false);
    setImgResult(null);
    setTtsResult(null);
  }, [workspaceInfo?.current]);

  useEffect(() => {
    const completedRagJobs = bgJobs
      .filter(
        (bj) =>
          bj.job_type === "rag_index" &&
          (bj.status === "completed" || (bj.status === "failed" && Boolean(bj.result?.partial))) &&
          bj.result &&
          typeof bj.result === "object" &&
          "total_docs" in bj.result &&
          (!workspaceInfo?.current || !bj.workspace_path || bj.workspace_path === workspaceInfo.current)
      )
      .sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));

    const latest = completedRagJobs[0];
    if (!latest) return;

    const syncKey = `${latest.id}:${latest.updated_at}`;
    if (syncKey === lastSyncedRagBgKeyRef.current) return;

    const isExpectedCompletion =
      lastSyncedRagBgKeyRef.current !== null || pendingRagBgJobIdRef.current === latest.id;
    lastSyncedRagBgKeyRef.current = syncKey;

    const idxResult = latest.result as unknown as RagIndexResultView;
    const failedCount = idxResult.failed_count ?? idxResult.failed_files?.length ?? 0;

    if (isExpectedCompletion) {
      pendingRagBgJobIdRef.current = null;
      setRagIndexResult(idxResult);
      setActionSuccess(
        failedCount > 0
          ? `Đã lập chỉ mục ${idxResult.total_docs} tài liệu (${idxResult.total_chunks} chunks, mode ${idxResult.embedding_mode}) trong ${idxResult.elapsed_ms} ms — ${failedCount} tệp lỗi.`
          : `Đã lập chỉ mục ${idxResult.total_docs} tài liệu (${idxResult.total_chunks} chunks, mode ${idxResult.embedding_mode}) trong ${idxResult.elapsed_ms} ms.`
      );
      if (activeSubTab === "rag" || ragStatusLoaded) {
        loadRagStatus();
      }
    } else {
      setRagIndexResult((prev) => prev ?? idxResult);
    }
  }, [bgJobs, workspaceInfo?.current, activeSubTab, ragStatusLoaded, loadRagStatus]);

  useEffect(() => {
    if (currentId) {
      loadDetail(currentId);
    }
  }, [currentId, currentUpdatedAt, currentStatus, loadDetail]);

  const activeRun = (detailRun?.id === currentId ? detailRun : null) || currentSummary;

  const handleGitInit = async () => {
    setBusyAction("git-init");
    setActionError("");
    try {
      const info = await api.gitInitWorkspace();
      onWorkspaceUpdated(info);
      setActionSuccess("Đã khởi tạo Git cho Workspace. Giờ bạn có thể bật Worktree & Diff Review!");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleApprove = async (decision: "approve" | "reject", answer?: string) => {
    if (!activeRun) return;
    setBusyAction("approve");
    setActionError("");
    setActionSuccess("");
    try {
      await api.approveRun(activeRun.id, decision, answer);
      setCustomAnswer("");
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleResume = async () => {
    if (!activeRun) return;
    setBusyAction("resume");
    setActionError("");
    try {
      await api.resumeRun(activeRun.id);
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleCancel = async () => {
    if (!activeRun) return;
    setBusyAction("cancel");
    setActionError("");
    setActionSuccess("");
    try {
      await api.cancelRun(activeRun.id);
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleMerge = async () => {
    if (!activeRun) return;
    setBusyAction("merge");
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.mergeRun(activeRun.id, commitMsg.trim() || undefined, {
        expected_base_sha: diff?.base_sha,
        expected_diff_digest: diff?.diff_digest,
      });
      setCommitMsg("");
      setActionSuccess(res.result.message);
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleDiscard = async () => {
    if (!activeRun || !window.confirm("Hủy bỏ toàn bộ thay đổi trên nhánh Worktree này?")) return;
    setBusyAction("discard");
    setActionError("");
    try {
      await api.discardRun(activeRun.id);
      setActionSuccess("Đã hủy bỏ nhánh Worktree an toàn, nhánh chính không bị ảnh hưởng.");
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleRollback = async () => {
    if (
      !activeRun ||
      !window.confirm("Hoàn tác toàn bộ thay đổi của Run này về snapshot trước khi thực thi?")
    ) {
      return;
    }
    setBusyAction("rollback");
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.rollbackRun(activeRun.id, "Hoàn tác từ Run Center");
      setActionSuccess(res.result.message || "Đã hoàn tác về snapshot an toàn.");
      onRefreshRuns();
      onRefreshFiles?.();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleRunTests = async (asyncQueue = false) => {
    if (!activeRun) return;
    setBusyAction(asyncQueue ? "queue-tests" : "run-tests");
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.runRunTests(activeRun.id, { async_queue: asyncQueue });
      if (res.test_result) {
        setLatestTestResult(res.test_result);
        setActionSuccess(
          res.test_result.ok
            ? `Test Pass: ${res.test_result.summary || res.test_result.label || "OK"}`
            : `Test hoàn tất (exit ${res.test_result.exit_code ?? "?"})`
        );
      } else if (res.bg_job) {
        setActionSuccess(`Đã đưa kiểm thử "${res.bg_job.title}" vào hàng đợi chạy nền.`);
        onRefreshBgJobs?.();
      }
      setActiveSubTab("tests");
      onRefreshRuns();
      await loadDetail(activeRun.id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleVerifyMemory = async () => {
    setBusyAction("verify-memory");
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.verifyMemory();
      setMemoryItems(res.items);
      setMemoryLoaded(true);
      setActionSuccess(
        `Đã kiểm tra ${res.checked} ghi chú bộ nhớ (${res.marked_stale} mục đánh dấu stale).`
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleCreateMemory = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!memTitle.trim() || !memContent.trim()) return;
    setBusyAction("create-memory");
    setActionError("");
    try {
      const key =
        memKey.trim() ||
        memTitle
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "_")
          .slice(0, 40);
      await api.createMemory({
        category: memCategory,
        mem_key: key,
        title: memTitle.trim(),
        content: memContent.trim(),
        source_ref: memSourceRef.trim() || undefined,
        status: "verified",
      });
      setMemKey("");
      setMemTitle("");
      setMemContent("");
      setMemSourceRef("");
      setMemFormOpen(false);
      await loadMemory();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleUpdateMemoryStatus = async (id: string, status: "verified" | "draft" | "stale") => {
    setBusyAction(`mem-${id}`);
    try {
      await api.updateMemory(id, { status });
      await loadMemory();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleDeleteMemory = async (id: string) => {
    if (!window.confirm("Xóa ghi chú bộ nhớ dự án này?")) return;
    setBusyAction(`mem-del-${id}`);
    try {
      await api.deleteMemory(id);
      await loadMemory();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleBgRetry = async (bgId: string) => {
    try {
      await api.retryBgJob(bgId);
      onRefreshBgJobs?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleBgCancel = async (bgId: string) => {
    try {
      await api.cancelBgJob(bgId);
      onRefreshBgJobs?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleIndexRag = async (mode: "hybrid" | "fts5") => {
    const isHybrid = mode === "hybrid";
    setBusyAction(isHybrid ? "rag-index-hybrid" : "rag-index-fts5");
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.indexRag({
        use_embeddings: isHybrid,
        async_queue: isHybrid,
      });
      if (res.status) {
        setRagStatus(res.status);
        setRagStatusLoaded(true);
      } else if (!isHybrid) {
        await loadRagStatus();
      }
      if (res.result) {
        const idxResult = res.result as RagIndexResultView;
        const failedCount = idxResult.failed_count ?? idxResult.failed_files?.length ?? 0;
        setRagIndexResult(idxResult);
        setActionSuccess(
          failedCount > 0
            ? `Đã lập chỉ mục ${idxResult.total_docs} tài liệu (${idxResult.total_chunks} chunks, mode ${idxResult.embedding_mode}) trong ${idxResult.elapsed_ms} ms — ${failedCount} tệp lỗi.`
            : `Đã lập chỉ mục ${idxResult.total_docs} tài liệu (${idxResult.total_chunks} chunks, mode ${idxResult.embedding_mode}) trong ${idxResult.elapsed_ms} ms.`
        );
      } else if (res.bg_job) {
        pendingRagBgJobIdRef.current = res.bg_job.id;
        setActionSuccess(
          `Đã đẩy tác vụ "${res.bg_job.title || "Lập chỉ mục Hybrid RAG"}" vào Hàng đợi nền.`
        );
        onRefreshBgJobs?.();
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction("");
    }
  };

  const handleSearchRag = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = ragQuery.trim();
    if (!q || ragSearching) return;
    setRagSearching(true);
    setActionError("");
    try {
      const res = await api.searchRag({
        query: q,
        top_k: 8,
        file_filter: ragFileFilter.trim() || undefined,
        use_embeddings: true,
      });
      setRagSearchResult(res);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setRagSearching(false);
    }
  };

  const openRagHitArtifact = (relPath: string) => {
    if (!onOpenArtifact) return;
    const filename = relPath.split("/").pop() || relPath;
    const ext = filename.includes(".") ? filename.split(".").pop()?.toLowerCase() || "txt" : "txt";
    onOpenArtifact({
      filename,
      path: relPath,
      size_bytes: 0,
      file_type: ext,
    });
  };

  const handleCopyFfmpegCmd = (cmd: string) => {
    navigator.clipboard.writeText(cmd).catch(() => {});
    setFfmpegCopied(true);
    if (ffmpegCopyTimerRef.current) clearTimeout(ffmpegCopyTimerRef.current);
    ffmpegCopyTimerRef.current = setTimeout(() => setFfmpegCopied(false), 1800);
  };

  const handleGenerateImage = async (e: React.FormEvent) => {
    e.preventDefault();
    const prompt = imgPrompt.trim();
    if (!prompt || imgGenerating) return;
    setImgGenerating(true);
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.generateImage({
        prompt,
        aspect_ratio: imgAspectRatio,
        output_path: imgOutputPath.trim() || undefined,
      });
      setImgResult({ model: res.model, artifact: res.artifact });
      setActionSuccess(`Đã tạo ảnh bằng ${res.model}: ${res.artifact.filename}`);
      onRefreshFiles?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setImgGenerating(false);
    }
  };

  const handleGenerateTts = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = ttsText.trim();
    if (!text || ttsGenerating) return;
    setTtsGenerating(true);
    setActionError("");
    setActionSuccess("");
    try {
      const res = await api.generateTts({
        text,
        voice: ttsVoice.trim() || undefined,
        style: ttsStyle.trim() || undefined,
        output_path: ttsOutputPath.trim() || undefined,
      });
      setTtsResult({ model: res.model, voice: res.voice, artifact: res.artifact });
      setActionSuccess(`Đã tạo giọng đọc TTS (${res.voice}): ${res.artifact.filename}`);
      onRefreshFiles?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setTtsGenerating(false);
    }
  };

  const handleCreateTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tplName.trim() || !tplPrompt.trim() || tplCreating) return;
    setTplCreating(true);
    setActionError("");
    setActionSuccess("");
    try {
      const steps = tplStepsText
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean);
      await api.createTemplate({
        name: tplName.trim(),
        description: tplDesc.trim() || undefined,
        category: tplCategory,
        workflow_type: tplWorkflowType,
        use_worktree: tplUseWorktree,
        prompt_template: tplPrompt.trim(),
        steps: steps.length > 0 ? steps : undefined,
      });
      setTplName("");
      setTplDesc("");
      setTplPrompt("");
      setTplStepsText("");
      setTplUseWorktree(false);
      setTplFormOpen(false);
      setActionSuccess("Đã tạo mẫu quy trình mới.");
      await loadTemplates();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setTplCreating(false);
    }
  };

  const handleDeleteTemplate = async (id: string, name: string) => {
    if (deletingTplId || !window.confirm(`Xóa mẫu quy trình "${name}"?`)) return;
    setDeletingTplId(id);
    setActionError("");
    try {
      await api.deleteTemplate(id);
      setActionSuccess(`Đã xóa mẫu "${name}".`);
      await loadTemplates();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingTplId(null);
    }
  };

  const handleRunTemplate = async (tpl: WorkflowTemplateItem) => {
    const goal = (tplGoals[tpl.id] || "").trim();
    if (!goal || runningTplId) return;
    setRunningTplId(tpl.id);
    setActionError("");
    setActionSuccess("");
    try {
      await api.runTemplate(tpl.id, {
        channel_id: activeChannelId || "team-general",
        goal,
      });
      setTplGoals((prev) => ({ ...prev, [tpl.id]: "" }));
      onRefreshRuns();
      onSwitchToChat?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunningTplId(null);
    }
  };

  const renderStudioTab = () => {
    const ffmpegCmd = mediaStatus?.ffmpeg_install_hint?.trim() || "winget install Gyan.FFmpeg";
    return (
      <div className="space-y-5 max-w-5xl">
        {/* 1. Optional Media Pack Status */}
        <div className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3.5">
          <div className="flex items-start justify-between gap-3 flex-wrap">
            <div>
              <div className="flex items-center gap-2 flex-wrap">
                <Film className="w-4 h-4 text-zinc-700 dark:text-zinc-300" />
                <h4 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100">
                  Trạng thái Media Pack (Optional)
                </h4>
              </div>
              <p className="text-[11.5px] text-zinc-500 mt-0.5">
                Kiểm tra năng lực xử lý ảnh, tạo ảnh/giọng nói Gemini và FFmpeg cho video/audio.
              </p>
            </div>
            <button
              type="button"
              onClick={loadMediaStatus}
              disabled={mediaLoading}
              className="px-2.5 py-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-white dark:bg-[#141418] hover:bg-zinc-50 dark:hover:bg-white/[0.06] text-zinc-700 dark:text-zinc-200 text-[11.5px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${mediaLoading ? "animate-spin" : ""}`} />
              Kiểm tra lại
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {/* Pillow */}
            <div className="p-3.5 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06] space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100">
                  Pillow (Xử lý ảnh)
                </span>
                <span
                  className={`text-[10px] font-semibold px-2 py-0.5 rounded border ${
                    mediaStatus?.pillow_available
                      ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                      : "bg-zinc-100 dark:bg-white/[0.06] text-zinc-500 border-zinc-200 dark:border-white/[0.1]"
                  }`}
                >
                  {mediaStatus?.pillow_available ? "Sẵn sàng" : "Chưa có"}
                </span>
              </div>
              <div className="text-[11px] font-mono text-zinc-500">
                {mediaStatus?.pillow_available
                  ? `v${mediaStatus.pillow_version || "?"}`
                  : "Chưa cài Pillow"}
              </div>
              {Array.isArray(mediaStatus?.supported_image_actions) &&
                mediaStatus.supported_image_actions.length > 0 && (
                  <div className="text-[10.5px] text-zinc-400 truncate">
                    {mediaStatus.supported_image_actions.join(" · ")}
                  </div>
                )}
            </div>

            {/* Gemini Image & TTS */}
            <div className="p-3.5 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06] space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100">
                  Gemini Ảnh & TTS
                </span>
                <span
                  className={`text-[10px] font-semibold px-2 py-0.5 rounded border ${
                    mediaStatus?.gemini_media_configured
                      ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                      : "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30"
                  }`}
                >
                  {mediaStatus?.gemini_media_configured ? "Sẵn sàng" : "Thiếu API Key"}
                </span>
              </div>
              <div className="text-[11px] font-mono text-zinc-500 space-y-0.5">
                <div className="truncate">Ảnh: {mediaStatus?.image_model || "gemini-nano-banana-2.1"}</div>
                <div className="truncate">TTS: {mediaStatus?.tts_model || "gemini-3.8-flash-tts"}</div>
              </div>
            </div>

            {/* FFmpeg */}
            <div className="p-3.5 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06] space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100">
                  FFmpeg (Video/Audio)
                </span>
                <span
                  className={`text-[10px] font-semibold px-2 py-0.5 rounded border ${
                    mediaStatus?.ffmpeg_available
                      ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                      : "bg-zinc-100 dark:bg-white/[0.07] text-zinc-600 dark:text-zinc-400 border-zinc-200 dark:border-white/[0.1]"
                  }`}
                >
                  {mediaStatus?.ffmpeg_available ? "Sẵn sàng" : "Tùy chọn"}
                </span>
              </div>
              {mediaStatus?.ffmpeg_available ? (
                <div className="text-[11px] font-mono text-zinc-500 truncate" title={mediaStatus.ffmpeg_path}>
                  {mediaStatus.ffmpeg_path || "ffmpeg"} ·{" "}
                  {mediaStatus.ffprobe_available ? "ffprobe OK" : "no ffprobe"}
                </div>
              ) : (
                <div className="flex items-center justify-between gap-1.5 bg-zinc-100 dark:bg-white/[0.05] px-2 py-1 rounded-lg">
                  <code className="text-[10.5px] font-mono text-zinc-700 dark:text-zinc-300 truncate">
                    {ffmpegCmd}
                  </code>
                  <button
                    type="button"
                    onClick={() => handleCopyFfmpegCmd(ffmpegCmd)}
                    className="px-1.5 py-0.5 rounded bg-white dark:bg-zinc-800 border border-zinc-200 dark:border-white/[0.1] text-[10px] font-medium text-zinc-700 dark:text-zinc-200 flex items-center gap-1 shrink-0 cursor-pointer"
                    title="Sao chép lệnh cài FFmpeg"
                  >
                    {ffmpegCopied ? <Check className="w-3 h-3 text-emerald-500" /> : <Copy className="w-3 h-3" />}
                    {ffmpegCopied ? "Đã chép" : "Copy"}
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* 2. Quick Image & TTS Tools */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Quick Image Generator */}
          <form
            onSubmit={handleGenerateImage}
            className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3"
          >
            <div className="flex items-center justify-between gap-2">
              <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-2">
                <ImageIcon className="w-4 h-4 text-zinc-600 dark:text-zinc-400" />
                Tạo ảnh nhanh (Gemini)
              </h4>
              <span className="text-[10.5px] font-mono text-zinc-400">
                {mediaStatus?.image_model || "gemini-nano-banana-2.1"}
              </span>
            </div>

            <textarea
              required
              rows={2}
              value={imgPrompt}
              onChange={(e) => setImgPrompt(e.target.value)}
              placeholder="Mô tả ảnh cần tạo (tiếng Việt hoặc tiếng Anh)..."
              className="w-full px-3 py-2 text-[12px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
            />

            <div className="grid grid-cols-2 gap-2">
              <select
                value={imgAspectRatio}
                onChange={(e) =>
                  setImgAspectRatio(e.target.value as "1:1" | "16:9" | "9:16" | "4:3" | "3:4")
                }
                className="px-2.5 py-1.5 text-[12px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              >
                <option value="1:1">Tỉ lệ 1:1 (Vuông)</option>
                <option value="16:9">Tỉ lệ 16:9 (Ngang)</option>
                <option value="9:16">Tỉ lệ 9:16 (Dọc)</option>
                <option value="4:3">Tỉ lệ 4:3</option>
                <option value="3:4">Tỉ lệ 3:4</option>
              </select>
              <input
                type="text"
                value={imgOutputPath}
                onChange={(e) => setImgOutputPath(e.target.value)}
                placeholder="Đường dẫn lưu (tùy chọn)"
                className="px-2.5 py-1.5 text-[11.5px] font-mono rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />
            </div>

            <div className="flex items-center justify-between gap-2">
              <button
                type="submit"
                disabled={!imgPrompt.trim() || imgGenerating}
                className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Wand2 className="w-3.5 h-3.5" />
                {imgGenerating ? "Đang tạo ảnh..." : "Tạo ảnh"}
              </button>
              {imgResult?.artifact && onOpenArtifact && (
                <button
                  type="button"
                  onClick={() => onOpenArtifact(imgResult.artifact)}
                  className="text-[11.5px] font-medium text-emerald-700 dark:text-emerald-300 hover:underline flex items-center gap-1 truncate cursor-pointer"
                >
                  <span>Mở {imgResult.artifact.filename}</span>
                  <ArrowUpRight className="w-3.5 h-3.5 shrink-0" />
                </button>
              )}
            </div>

            {imgResult?.artifact && (
              <button
                type="button"
                onClick={() => onOpenArtifact?.(imgResult.artifact)}
                className="w-full overflow-hidden rounded-lg border border-zinc-200 dark:border-white/[0.08] bg-zinc-50 dark:bg-[#09090B] cursor-pointer block"
              >
                <img
                  src={rawFileUrl(imgResult.artifact.path)}
                  alt={imgResult.artifact.filename}
                  className="max-h-40 mx-auto object-contain"
                />
              </button>
            )}
          </form>

          {/* Quick TTS Generator */}
          <form
            onSubmit={handleGenerateTts}
            className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3"
          >
            <div className="flex items-center justify-between gap-2">
              <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-2">
                <Volume2 className="w-4 h-4 text-zinc-600 dark:text-zinc-400" />
                Tạo giọng đọc TTS (Gemini)
              </h4>
              <span className="text-[10.5px] font-mono text-zinc-400">
                {mediaStatus?.tts_model || "gemini-3.8-flash-tts"}
              </span>
            </div>

            <textarea
              required
              rows={2}
              value={ttsText}
              onChange={(e) => setTtsText(e.target.value)}
              placeholder="Nhập lời thoại cần chuyển thành giọng nói..."
              className="w-full px-3 py-2 text-[12px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
            />

            <div className="grid grid-cols-3 gap-2">
              <input
                type="text"
                value={ttsVoice}
                onChange={(e) => setTtsVoice(e.target.value)}
                placeholder="Giọng (vd: Kore)"
                className="px-2.5 py-1.5 text-[11.5px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />
              <input
                type="text"
                value={ttsStyle}
                onChange={(e) => setTtsStyle(e.target.value)}
                placeholder="Phong cách đọc"
                className="px-2.5 py-1.5 text-[11.5px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />
              <input
                type="text"
                value={ttsOutputPath}
                onChange={(e) => setTtsOutputPath(e.target.value)}
                placeholder="File .wav (tùy chọn)"
                className="px-2.5 py-1.5 text-[11.5px] font-mono rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />
            </div>

            <div className="flex items-center justify-between gap-2">
              <button
                type="submit"
                disabled={!ttsText.trim() || ttsGenerating}
                className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Volume2 className="w-3.5 h-3.5" />
                {ttsGenerating ? "Đang tạo âm thanh..." : "Tạo giọng đọc"}
              </button>
              {ttsResult?.artifact && onOpenArtifact && (
                <button
                  type="button"
                  onClick={() => onOpenArtifact(ttsResult.artifact)}
                  className="text-[11.5px] font-medium text-emerald-700 dark:text-emerald-300 hover:underline flex items-center gap-1 truncate cursor-pointer"
                >
                  <span>Mở {ttsResult.artifact.filename}</span>
                  <ArrowUpRight className="w-3.5 h-3.5 shrink-0" />
                </button>
              )}
            </div>

            {ttsResult?.artifact && (
              <audio controls src={rawFileUrl(ttsResult.artifact.path)} className="w-full h-9" />
            )}
          </form>
        </div>

        {/* 3. Workflow Templates Manager & Runner */}
        <div className="space-y-3.5">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div>
              <h4 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-2">
                <LayoutTemplate className="w-4 h-4 text-zinc-600 dark:text-zinc-400" />
                Mẫu quy trình (Workflow Templates) ({templates.length})
              </h4>
              <p className="text-[11.5px] text-zinc-500">
                Chạy nhanh kịch bản có sẵn trên kênh hiện tại hoặc lưu mẫu quy trình tái sử dụng.
              </p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={loadTemplates}
                disabled={templatesLoading}
                className="px-2.5 py-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-white dark:bg-[#141418] hover:bg-zinc-50 dark:hover:bg-white/[0.06] text-zinc-700 dark:text-zinc-200 text-[11.5px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${templatesLoading ? "animate-spin" : ""}`} />
                Làm mới
              </button>
              <button
                type="button"
                onClick={() => setTplFormOpen((v) => !v)}
                className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5" />
                Tạo mẫu mới
              </button>
            </div>
          </div>

          {tplFormOpen && (
            <form
              onSubmit={handleCreateTemplate}
              className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200 dark:border-white/[0.09] space-y-3"
            >
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                <input
                  required
                  value={tplName}
                  onChange={(e) => setTplName(e.target.value)}
                  placeholder="Tên mẫu quy trình..."
                  className="px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
                />
                <select
                  value={tplCategory}
                  onChange={(e) => setTplCategory(e.target.value)}
                  className="px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
                >
                  {TEMPLATE_CATEGORIES.map((cat) => (
                    <option key={cat.value} value={cat.value}>
                      {cat.label}
                    </option>
                  ))}
                </select>
                <select
                  value={tplWorkflowType}
                  onChange={(e) => setTplWorkflowType(e.target.value as WorkflowType)}
                  className="px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
                >
                  {Object.entries(WORKFLOW_LABELS).map(([val, label]) => (
                    <option key={val} value={val}>
                      Workflow: {label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 items-center">
                <input
                  value={tplDesc}
                  onChange={(e) => setTplDesc(e.target.value)}
                  placeholder="Mô tả ngắn gọn (tùy chọn)"
                  className="md:col-span-2 px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
                />
                <label className="flex items-center gap-2 text-[12px] text-zinc-700 dark:text-zinc-300 cursor-pointer select-none px-1">
                  <input
                    type="checkbox"
                    checked={tplUseWorktree}
                    onChange={(e) => setTplUseWorktree(e.target.checked)}
                    className="rounded border-zinc-300"
                  />
                  <span>Mặc định bật Git Worktree</span>
                </label>
              </div>

              <textarea
                required
                rows={3}
                value={tplPrompt}
                onChange={(e) => setTplPrompt(e.target.value)}
                placeholder="Prompt mẫu (có thể dùng {goal} để chèn mục tiêu khi chạy)..."
                className="w-full px-3 py-2 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />

              <textarea
                rows={2}
                value={tplStepsText}
                onChange={(e) => setTplStepsText(e.target.value)}
                placeholder="Các bước gợi ý (mỗi bước 1 dòng, tùy chọn)..."
                className="w-full px-3 py-1.5 text-[11.5px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
              />

              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setTplFormOpen(false)}
                  className="px-3 py-1.5 rounded-lg text-[12px] text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200 cursor-pointer"
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  disabled={!tplName.trim() || !tplPrompt.trim() || tplCreating}
                  className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold cursor-pointer disabled:opacity-50"
                >
                  {tplCreating ? "Đang lưu..." : "Lưu mẫu quy trình"}
                </button>
              </div>
            </form>
          )}

          {templatesLoading && templates.length === 0 ? (
            <div className="p-6 text-center text-xs text-zinc-400">Đang tải mẫu quy trình...</div>
          ) : templates.length === 0 ? (
            <div className="p-6 rounded-xl border border-dashed border-zinc-200 dark:border-white/[0.1] text-center text-xs text-zinc-400">
              Chưa có mẫu quy trình nào.
            </div>
          ) : (
            <div className="space-y-2.5">
              {templates.map((tpl) => {
                const goalVal = tplGoals[tpl.id] || "";
                const isRunning = runningTplId === tpl.id;
                return (
                  <div
                    key={tpl.id}
                    className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-2.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100">
                            {tpl.name}
                          </span>
                          {tpl.is_builtin && (
                            <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.08] text-zinc-700 dark:text-zinc-200 border border-zinc-200 dark:border-white/[0.1]">
                              Mặc định
                            </span>
                          )}
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-200/70 dark:border-blue-500/25">
                            {tpl.category}
                          </span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.05] text-zinc-600 dark:text-zinc-300">
                            {WORKFLOW_LABELS[tpl.workflow_type] || tpl.workflow_type}
                          </span>
                          {tpl.use_worktree && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200/70 dark:border-emerald-500/25">
                              Worktree
                            </span>
                          )}
                        </div>
                        {tpl.description && (
                          <p className="text-[12px] text-zinc-600 dark:text-zinc-400">
                            {tpl.description}
                          </p>
                        )}
                      </div>

                      {!tpl.is_builtin && (
                        <button
                          type="button"
                          onClick={() => handleDeleteTemplate(tpl.id, tpl.name)}
                          disabled={deletingTplId === tpl.id}
                          title="Xóa mẫu"
                          className="p-1.5 rounded-lg text-zinc-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer shrink-0 disabled:opacity-50"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>

                    {Array.isArray(tpl.steps) && tpl.steps.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {tpl.steps.map((st, idx) => (
                          <span
                            key={idx}
                            className="text-[10.5px] px-2 py-0.5 rounded-md bg-zinc-100/80 dark:bg-white/[0.05] text-zinc-600 dark:text-zinc-300"
                          >
                            {idx + 1}. {st}
                          </span>
                        ))}
                      </div>
                    )}

                    <div className="flex items-center gap-2 pt-1">
                      <input
                        type="text"
                        value={goalVal}
                        onChange={(e) =>
                          setTplGoals((prev) => ({ ...prev, [tpl.id]: e.target.value }))
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && goalVal.trim() && !isRunning) {
                            e.preventDefault();
                            handleRunTemplate(tpl);
                          }
                        }}
                        placeholder="Nhập mục tiêu để chạy mẫu này ngay..."
                        className="flex-1 px-3 py-1.5 text-[12px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
                      />
                      <button
                        type="button"
                        onClick={() => handleRunTemplate(tpl)}
                        disabled={!goalVal.trim() || !!runningTplId}
                        className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[11.5px] font-semibold flex items-center gap-1.5 shrink-0 cursor-pointer disabled:opacity-50"
                      >
                        <Play className="w-3 h-3 fill-current" />
                        {isRunning ? "Đang chạy..." : "Chạy mẫu ngay"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    );
  };

  const renderRagTab = () => (
    <div className="space-y-5 max-w-4xl">
      {/* Status Card */}
      <div className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-4">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <BookOpen className="w-4 h-4 text-zinc-700 dark:text-zinc-300" />
              <h4 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100">
                Trạng thái Kho tri thức Workspace (Hybrid RAG)
              </h4>
              {ragStatus && (
                <span
                  className={`text-[10.5px] font-semibold px-2 py-0.5 rounded border ${
                    ragStatus.fts5_ready
                      ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                      : "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30"
                  }`}
                >
                  {ragStatus.fts5_ready ? "FTS5 Ready" : "Chưa lập chỉ mục"}
                </span>
              )}
            </div>
            <p className="text-[11.5px] text-zinc-500 mt-1">
              Kết hợp tìm kiếm từ khóa SQLite FTS5 BM25 và Vector Embedding ngữ nghĩa cho tài liệu dự án.
            </p>
          </div>
          <button
            onClick={loadRagStatus}
            disabled={ragLoadingStatus}
            className="px-2.5 py-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-white dark:bg-[#141418] hover:bg-zinc-50 dark:hover:bg-white/[0.06] text-zinc-700 dark:text-zinc-200 text-[11.5px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${ragLoadingStatus ? "animate-spin" : ""}`} />
            Làm mới
          </button>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5">
          <div className="p-3 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06]">
            <div className="text-[10.5px] text-zinc-500">Tài liệu đã index</div>
            <div className="text-[16px] font-semibold text-zinc-950 dark:text-zinc-100 tabular-nums mt-0.5">
              {ragStatus ? (ragStatus.doc_count ?? 0).toLocaleString() : "—"}
            </div>
          </div>
          <div className="p-3 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06]">
            <div className="text-[10.5px] text-zinc-500">Tổng chunks</div>
            <div className="text-[16px] font-semibold text-zinc-950 dark:text-zinc-100 tabular-nums mt-0.5">
              {ragStatus ? (ragStatus.chunk_count ?? 0).toLocaleString() : "—"}
            </div>
          </div>
          <div className="p-3 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06]">
            <div className="text-[10.5px] text-zinc-500">
              Vector {ragStatus?.embedding_dim || 768}d & RAM
            </div>
            <div className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 tabular-nums mt-1">
              {ragStatus
                ? `${(ragStatus.embedded_chunks ?? 0).toLocaleString()} vec · ${(ragStatus.estimated_ram_mb ?? 0).toFixed(2)} MB`
                : "—"}
            </div>
          </div>
          <div className="p-3 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/70 dark:border-white/[0.06]">
            <div className="text-[10.5px] text-zinc-500">Cập nhật gần nhất</div>
            <div className="text-[12.5px] font-medium text-zinc-800 dark:text-zinc-200 tabular-nums mt-1 truncate">
              {ragStatus?.last_indexed_at ? formatTime(ragStatus.last_indexed_at) : "Chưa có"}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2.5 flex-wrap pt-1">
          <button
            onClick={() => handleIndexRag("hybrid")}
            disabled={!!busyAction}
            className="px-3.5 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <Sparkles className="w-3.5 h-3.5" />
            {busyAction === "rag-index-hybrid" ? "Đang xếp hàng..." : "Lập chỉ mục Hybrid (Nền)"}
          </button>
          <button
            onClick={() => handleIndexRag("fts5")}
            disabled={!!busyAction}
            className="px-3.5 py-2 rounded-lg border border-zinc-300 dark:border-white/[0.12] bg-white dark:bg-[#141418] hover:bg-zinc-100 dark:hover:bg-white/[0.06] text-zinc-800 dark:text-zinc-200 text-[12px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <Zap className="w-3.5 h-3.5" />
            {busyAction === "rag-index-fts5" ? "Đang index..." : "Index nhanh Offline (FTS5)"}
          </button>
        </div>

        {ragIndexResult && (() => {
          const idxRes = ragIndexResult as RagIndexResultView;
          const failedFiles = idxRes.failed_files ?? [];
          const failedCount = idxRes.failed_count ?? failedFiles.length;
          return (
            <div className="space-y-2">
              <div
                className={`px-3.5 py-2.5 rounded-lg border text-[11.5px] flex items-center flex-wrap gap-x-4 gap-y-1 ${
                  failedCount > 0
                    ? "bg-amber-50/70 dark:bg-amber-500/10 border-amber-200/80 dark:border-amber-500/25 text-amber-900 dark:text-amber-200"
                    : "bg-emerald-50/70 dark:bg-emerald-500/10 border-emerald-200/80 dark:border-emerald-500/25 text-emerald-800 dark:text-emerald-200"
                }`}
              >
                <span>
                  Đã index: <strong>{idxRes.indexed_files}</strong> file
                </span>
                <span>
                  Bỏ qua: <strong>{idxRes.skipped_files}</strong>
                </span>
                <span>
                  Đã gỡ: <strong>{idxRes.removed_files}</strong>
                </span>
                {failedCount > 0 && (
                  <span className="text-rose-700 dark:text-rose-300">
                    Lỗi: <strong>{failedCount}</strong> file
                  </span>
                )}
                <span>
                  Tổng: <strong>{idxRes.total_docs}</strong> docs /{" "}
                  <strong>{idxRes.total_chunks}</strong> chunks
                </span>
                <span className="font-mono tabular-nums">({idxRes.elapsed_ms} ms)</span>
              </div>
              {failedFiles.length > 0 && (
                <div className="px-3.5 py-2 rounded-lg bg-rose-50/70 dark:bg-rose-500/10 border border-rose-200/80 dark:border-rose-500/25 text-[11px] text-rose-800 dark:text-rose-200 space-y-1">
                  <div className="font-semibold">Tệp không đọc được ({failedCount}):</div>
                  <ul className="space-y-0.5 font-mono">
                    {failedFiles.map((f) => (
                      <li key={f.path} className="break-all">
                        <span className="font-semibold">{f.path}</span>: {f.error}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          );
        })()}
      </div>

      {/* Hybrid RAG Search Tester */}
      <div className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3.5">
        <div>
          <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-2">
            <Search className="w-4 h-4 text-zinc-600 dark:text-zinc-400" />
            Tra cứu thử Hybrid RAG
          </h4>
          <p className="text-[11.5px] text-zinc-500 mt-0.5">
            Kiểm tra độ chính xác trích dẫn và tốc độ truy hồi trước khi giao tác vụ cho Agent.
          </p>
        </div>

        <form onSubmit={handleSearchRag} className="flex flex-col sm:flex-row gap-2">
          <input
            type="text"
            value={ragQuery}
            onChange={(e) => setRagQuery(e.target.value)}
            placeholder="Nhập câu hỏi hoặc từ khóa cần tra cứu trong dự án..."
            className="flex-1 px-3 py-2 text-[12.5px] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
          />
          <input
            type="text"
            value={ragFileFilter}
            onChange={(e) => setRagFileFilter(e.target.value)}
            placeholder="Lọc file (tùy chọn, vd: .py, docs/)"
            className="sm:w-52 px-3 py-2 text-[12px] font-mono rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
          />
          <button
            type="submit"
            disabled={!ragQuery.trim() || ragSearching}
            className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
          >
            <Search className="w-3.5 h-3.5" />
            {ragSearching ? "Đang tìm..." : "Tìm kiếm"}
          </button>
        </form>

        {ragSearchResult && (
          <div className="space-y-3 pt-1">
            <div className="flex items-center justify-between gap-2 flex-wrap text-[11.5px]">
              <div className="flex items-center gap-2">
                <span
                  className={`px-2 py-0.5 rounded font-semibold border ${
                    ragSearchResult.mode === "hybrid"
                      ? "bg-violet-50 dark:bg-violet-500/15 text-violet-700 dark:text-violet-300 border-violet-200 dark:border-violet-500/30"
                      : "bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30"
                  }`}
                >
                  {ragSearchResult.mode === "hybrid" ? "Hybrid BM25+Vector" : "FTS5 BM25"}
                </span>
                <span className="text-zinc-500">{ragSearchResult.hits.length} trích dẫn</span>
              </div>
              <div className="font-mono text-[11px] text-zinc-500 tabular-nums flex items-center gap-2">
                <span>Total: {ragSearchResult.latency_ms.total} ms</span>
                <span>· BM25: {ragSearchResult.latency_ms.bm25} ms</span>
                <span>· Vector: {ragSearchResult.latency_ms.vector} ms</span>
              </div>
            </div>

            {!ragSearchResult.evidence_found ? (
              <div className="p-3.5 rounded-xl bg-amber-50/80 dark:bg-amber-500/10 border border-amber-300/80 dark:border-amber-500/30 text-[12px] text-amber-900 dark:text-amber-200 flex items-start gap-2">
                <ShieldAlert className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
                <span>
                  {ragSearchResult.message ||
                    "Không tìm thấy bằng chứng phù hợp trong kho tri thức."}
                </span>
              </div>
            ) : (
              <div className="space-y-2">
                {ragSearchResult.hits.map((hit) => (
                  <button
                    key={`${hit.chunk_id}-${hit.rel_path}`}
                    type="button"
                    onClick={() => openRagHitArtifact(hit.rel_path)}
                    className="w-full text-left p-3.5 rounded-xl bg-[#FAFAFA] dark:bg-[#0D0D11] hover:bg-zinc-100/80 dark:hover:bg-[#15151B] border border-zinc-200/80 dark:border-white/[0.08] hover:border-zinc-300 dark:hover:border-white/[0.18] transition-all space-y-1.5 cursor-pointer group"
                  >
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <span className="inline-flex items-center gap-1.5 text-[11.5px] font-mono font-semibold text-zinc-900 dark:text-zinc-100">
                        <FileText className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                        <span>
                          [{hit.rel_path}
                          {hit.locator ? ` | ${hit.locator}` : ""}]
                        </span>
                        {onOpenArtifact && (
                          <ArrowUpRight className="w-3.5 h-3.5 text-zinc-400 group-hover:text-zinc-900 dark:group-hover:text-white transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                        )}
                      </span>
                      <span className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200/70 dark:border-emerald-500/25 tabular-nums">
                        Score: {hit.score.toFixed(3)}
                      </span>
                    </div>
                    <p className="text-[12px] text-zinc-700 dark:text-zinc-300 whitespace-pre-wrap leading-relaxed line-clamp-4">
                      {hit.snippet}
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );

  const stageIndex = activeRun ? STAGES.findIndex((s) => s.key === activeRun.stage) : -1;

  return (
    <div className="flex-1 flex h-full bg-[#FAFAFA] dark:bg-[#09090B] min-w-0 transition-colors">
      {isRunListDragging && <div className="fixed inset-0 z-[70] cursor-col-resize" />}

      {/* Left Run List */}
      <aside
        style={{ width: runListWidth }}
        className="shrink-0 bg-[#FAFAFA] dark:bg-[#0C0C0E] border-r border-zinc-200/80 dark:border-white/[0.07] flex flex-col"
      >
        <div className="px-4 py-3.5 border-b border-zinc-200/70 dark:border-white/[0.06] flex items-center justify-between">
          <div>
            <h2 className="text-[14px] font-semibold text-zinc-950 dark:text-zinc-100">Run Center</h2>
            <p className="text-[11px] text-zinc-500">{runs.length} phiên thực thi</p>
          </div>
          <button
            onClick={onRefreshRuns}
            title="Làm mới"
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Git Repo Status Banner */}
        {workspaceInfo && !workspaceInfo.is_git && (
          <div className="mx-3 mt-3 p-3 rounded-xl bg-amber-50/80 dark:bg-amber-500/10 border border-amber-200/80 dark:border-amber-500/25 space-y-2">
            <div className="text-[11.5px] font-semibold text-amber-900 dark:text-amber-200 flex items-center gap-1.5">
              <GitBranch className="w-3.5 h-3.5 shrink-0" />
              Workspace chưa bật Git
            </div>
            <p className="text-[11px] text-amber-800/80 dark:text-amber-300/80 leading-relaxed">
              Khởi tạo Git để chạy mỗi nhiệm vụ code trên nhánh Worktree riêng và duyệt Diff trước khi merge.
            </p>
            <button
              onClick={handleGitInit}
              disabled={busyAction === "git-init"}
              className="w-full py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-semibold cursor-pointer disabled:opacity-50"
            >
              {busyAction === "git-init" ? "Đang khởi tạo..." : "Khởi tạo Git ngay"}
            </button>
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {runs.length === 0 ? (
            <div className="p-6 text-center text-xs text-zinc-400">
              Chưa có Run nào. Hãy giao một yêu cầu trong mục Hội thoại.
            </div>
          ) : (
            runs.map((r) => {
              const active = r.id === activeRun?.id;
              const badge = statusBadge(r.status);
              return (
                <button
                  key={r.id}
                  onClick={() => onSelectRun(r.id)}
                  className={`w-full text-left p-3 rounded-xl border transition-all cursor-pointer space-y-1.5 ${
                    active
                      ? "bg-white dark:bg-[#141418] border-zinc-300 dark:border-white/[0.15] shadow-2xs"
                      : "bg-transparent border-transparent hover:bg-zinc-200/40 dark:hover:bg-white/[0.04]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className={`text-[10px] font-medium px-1.5 py-0.5 rounded border ${badge.cls}`}>
                      {badge.text}
                    </span>
                    <span className="text-[10px] text-zinc-400 tabular-nums">{formatTime(r.updated_at)}</span>
                  </div>
                  <div className="text-[12.5px] font-medium text-zinc-900 dark:text-zinc-100 line-clamp-2 leading-snug">
                    {r.title || `Run ${r.id.slice(0, 8)}`}
                  </div>
                  <div className="flex items-center gap-2 text-[10.5px] text-zinc-500">
                    <span className="px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.05]">
                      {WORKFLOW_LABELS[r.workflow_type] || r.workflow_type}
                    </span>
                    {r.branch_name && (
                      <span className="font-mono flex items-center gap-1 truncate text-emerald-600 dark:text-emerald-400">
                        <GitBranch className="w-3 h-3 shrink-0" />
                        {r.branch_name.replace("crew/", "")}
                      </span>
                    )}
                  </div>
                </button>
              );
            })
          )}
        </div>

        {/* Background Jobs Bar */}
        {bgJobs.length > 0 && (
          <div className="border-t border-zinc-200/80 dark:border-white/[0.07] bg-zinc-50/70 dark:bg-[#09090B] p-2.5 max-h-[210px] overflow-y-auto space-y-1.5">
            <div className="flex items-center justify-between px-1">
              <span className="text-[10.5px] font-semibold uppercase tracking-wider text-zinc-500">
                Hàng đợi nền ({bgJobs.length})
              </span>
              {onRefreshBgJobs && (
                <button
                  onClick={onRefreshBgJobs}
                  title="Làm mới hàng đợi"
                  className="text-zinc-400 hover:text-zinc-800 dark:hover:text-zinc-200 cursor-pointer"
                >
                  <RefreshCw className="w-3 h-3" />
                </button>
              )}
            </div>
            {bgJobs.map((bj) => {
              const badge = bgJobBadge(bj.status);
              const canRetry = bj.status === "failed" || bj.status === "interrupted" || bj.status === "cancelled";
              const canCancel = bj.status === "queued" || bj.status === "running";
              const ragBgResult =
                bj.job_type === "rag_index" &&
                (bj.status === "completed" || (bj.status === "failed" && Boolean(bj.result?.partial))) &&
                bj.result
                  ? (bj.result as Partial<RagIndexResultView>)
                  : null;
              const ragFailedFiles = Array.isArray(ragBgResult?.failed_files) ? ragBgResult.failed_files : [];
              const ragFailedCount =
                typeof ragBgResult?.failed_count === "number" ? ragBgResult.failed_count : ragFailedFiles.length;
              return (
                <div
                  key={bj.id}
                  className="p-2 rounded-lg bg-white dark:bg-[#121216] border border-zinc-200/80 dark:border-white/[0.07] space-y-1"
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="text-[11px] font-medium text-zinc-800 dark:text-zinc-200 truncate">
                      {bj.title || bj.job_type}
                    </span>
                    <div className="flex items-center gap-1 shrink-0">
                      {ragFailedCount > 0 && (
                        <span className="text-[9.5px] px-1.5 py-0.2 rounded border bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30 font-medium">
                          {ragFailedCount} tệp lỗi
                        </span>
                      )}
                      <span className={`text-[9.5px] px-1.5 py-0.2 rounded border ${badge.cls}`}>
                        {badge.text}
                      </span>
                    </div>
                  </div>
                  {(bj.status === "running" || bj.status === "queued") && (
                    <div className="space-y-1">
                      <div className="w-full h-1 rounded-full bg-zinc-200 dark:bg-white/[0.08] overflow-hidden">
                        <div
                          className="h-full bg-blue-500 transition-all"
                          style={{ width: `${Math.max(4, Math.min(100, bj.progress || 0))}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-[10px] text-zinc-500">
                        <span className="truncate">{bj.progress_message || "Đang xử lý..."}</span>
                        <span className="tabular-nums shrink-0">{bj.progress ?? 0}%</span>
                      </div>
                    </div>
                  )}
                  {ragFailedCount > 0 && (
                    <div className="px-2 py-1.5 rounded bg-amber-50/80 dark:bg-amber-500/10 border border-amber-200/80 dark:border-amber-500/25 text-[10px] text-amber-900 dark:text-amber-200 space-y-0.5">
                      <div className="font-semibold">Tệp không đọc được ({ragFailedCount}):</div>
                      {ragFailedFiles.length > 0 && (
                        <ul className="space-y-0.5 font-mono max-h-24 overflow-y-auto">
                          {ragFailedFiles.map((f) => (
                            <li key={f.path} className="break-all">
                              <span className="font-semibold">{f.path}</span>: {f.error}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}
                  {bj.error_message && (
                    <p className="text-[10px] text-rose-600 dark:text-rose-400 line-clamp-2">{bj.error_message}</p>
                  )}
                  {(canRetry || canCancel) && (
                    <div className="flex items-center gap-1.5 pt-0.5">
                      {canRetry && (
                        <button
                          onClick={() => handleBgRetry(bj.id)}
                          className="px-2 py-0.5 rounded bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[10px] font-medium cursor-pointer"
                        >
                          Retry
                        </button>
                      )}
                      {canCancel && (
                        <button
                          onClick={() => handleBgCancel(bj.id)}
                          className="px-2 py-0.5 rounded border border-rose-200 dark:border-rose-500/30 text-rose-600 dark:text-rose-400 text-[10px] font-medium cursor-pointer"
                        >
                          Hủy
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </aside>

      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Kéo để thay đổi độ rộng danh sách Run"
        aria-valuenow={runListWidth}
        aria-valuemin={runListMinWidth}
        aria-valuemax={runListMaxWidth}
        tabIndex={0}
        title="Kéo hoặc dùng phím mũi tên để thay đổi độ rộng (nhấp đúp hoặc Enter/0 để đặt lại)"
        onPointerDown={startRunListResize}
        onDoubleClick={resetRunListSize}
        onKeyDown={handleRunListKeyDown}
        className={`w-1.5 -ml-[3px] z-10 shrink-0 cursor-col-resize touch-none transition-colors hover:bg-blue-500/40 active:bg-blue-500/60 focus-visible:outline-none focus-visible:bg-blue-500/60 ${
          isRunListDragging ? "bg-blue-500/60" : ""
        }`}
      />

      {/* Right Detail Pane */}
      <div className="flex-1 flex flex-col min-w-0 bg-white dark:bg-[#09090B]">
        {!activeRun ? (
          <div className="flex-1 flex flex-col min-w-0">
            <header className="px-6 py-3.5 border-b border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between gap-2 shrink-0">
              <div className="flex items-center gap-1.5 flex-wrap">
                <button
                  onClick={() => setActiveSubTab("timeline")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium cursor-pointer ${
                    activeSubTab !== "rag" && activeSubTab !== "studio"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  Tổng quan Run
                </button>
                <button
                  onClick={() => setActiveSubTab("rag")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "rag"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <BookOpen className="w-3.5 h-3.5" />
                  Kho tri thức (RAG)
                </button>
                <button
                  onClick={() => setActiveSubTab("studio")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "studio"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <Film className="w-3.5 h-3.5" />
                  Media & Templates
                </button>
              </div>
            </header>
            {activeSubTab === "rag" || activeSubTab === "studio" ? (
              <div className="flex-1 overflow-y-auto p-6 space-y-5">
                {actionError && (
                  <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-rose-700 dark:text-rose-300 text-[12.5px] flex items-start gap-2">
                    <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
                    <span className="whitespace-pre-wrap">{actionError}</span>
                  </div>
                )}
                {actionSuccess && (
                  <div className="p-3.5 rounded-xl bg-emerald-50 dark:bg-emerald-500/10 border border-emerald-200 dark:border-emerald-500/25 text-emerald-700 dark:text-emerald-300 text-[12.5px] flex items-center gap-2">
                    <CheckCircle2 className="w-4 h-4 shrink-0" />
                    <span>{actionSuccess}</span>
                  </div>
                )}
                {activeSubTab === "rag" ? renderRagTab() : renderStudioTab()}
              </div>
            ) : (
              <div className="flex-1 flex flex-col items-center justify-center text-zinc-400 text-xs gap-3 p-6">
                <span>Chọn một Run bên trái để xem tiến độ, duyệt yêu cầu hoặc kiểm tra Diff.</span>
                <div className="flex items-center gap-2 flex-wrap justify-center">
                  <button
                    onClick={() => setActiveSubTab("rag")}
                    className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                  >
                    <BookOpen className="w-3.5 h-3.5" />
                    Mở Kho tri thức (RAG)
                  </button>
                  <button
                    onClick={() => setActiveSubTab("studio")}
                    className="px-3 py-1.5 rounded-lg border border-zinc-300 dark:border-white/[0.12] bg-white dark:bg-[#141418] text-zinc-800 dark:text-zinc-200 text-[11.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                  >
                    <Film className="w-3.5 h-3.5" />
                    Mở Media & Templates
                  </button>
                </div>
              </div>
            )}
          </div>
        ) : (
          <>
            {/* Header */}
            <header className="px-6 py-4 border-b border-zinc-200/80 dark:border-white/[0.07] space-y-3 shrink-0">
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className={`text-[11px] font-medium px-2 py-0.5 rounded border ${statusBadge(activeRun.status).cls}`}>
                      {statusBadge(activeRun.status).text}
                    </span>
                    <span className="text-[11px] px-2 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-600 dark:text-zinc-300">
                      {WORKFLOW_LABELS[activeRun.workflow_type] || activeRun.workflow_type}
                    </span>
                    {activeRun.branch_name && (
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-200/70 dark:border-emerald-500/25 flex items-center gap-1">
                        <GitBranch className="w-3 h-3" /> {activeRun.branch_name}
                      </span>
                    )}
                    {(activeRun.tokens_total ?? 0) > 0 && (
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-600 dark:text-zinc-300 flex items-center gap-1 tabular-nums">
                        <Cpu className="w-3 h-3 text-zinc-400" />
                        {(activeRun.tokens_total || 0).toLocaleString()} tok
                      </span>
                    )}
                    {(activeRun.cost_total ?? 0) > 0 && (
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-600 dark:text-zinc-300 flex items-center gap-1 tabular-nums">
                        <Coins className="w-3 h-3 text-zinc-400" />
                        ${(activeRun.cost_total || 0).toFixed(4)}
                      </span>
                    )}
                  </div>
                  <h3 className="text-[15px] font-semibold text-zinc-950 dark:text-zinc-100 mt-1.5">
                    {activeRun.title || `Run #${activeRun.id.slice(0, 8)}`}
                  </h3>
                </div>

                <div className="flex items-center gap-2 shrink-0 flex-wrap justify-end">
                  <button
                    onClick={() => handleRunTests(false)}
                    disabled={!!busyAction}
                    className="px-3 py-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-white dark:bg-[#141418] hover:bg-zinc-50 dark:hover:bg-white/[0.06] text-zinc-800 dark:text-zinc-200 text-[12px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <FlaskConical className="w-3.5 h-3.5" />
                    {busyAction === "run-tests" ? "Đang test..." : "Chạy Test"}
                  </button>
                  {activeRun.snapshot_ref && (
                    <button
                      onClick={handleRollback}
                      disabled={!!busyAction}
                      title={`Hoàn tác về snapshot ${activeRun.snapshot_ref}`}
                      className="px-3 py-1.5 rounded-lg border border-amber-200 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-500/10 hover:bg-amber-100 dark:hover:bg-amber-500/20 text-amber-800 dark:text-amber-300 text-[12px] font-medium flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                    >
                      <RotateCcw className="w-3.5 h-3.5" />
                      {busyAction === "rollback" ? "Đang hoàn tác..." : "Hoàn tác (Rollback)"}
                    </button>
                  )}
                  {activeRun.status === "running" && (
                    <button
                      onClick={handleCancel}
                      disabled={!!busyAction}
                      className="px-3 py-1.5 rounded-lg bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-400 border border-rose-200 dark:border-rose-500/30 text-[12px] font-medium flex items-center gap-1.5 cursor-pointer"
                    >
                      <Square className="w-3 h-3 fill-current" /> Dừng Run
                    </button>
                  )}
                  {(activeRun.status === "interrupted" ||
                    activeRun.status === "cancelled" ||
                    activeRun.status === "failed" ||
                    activeRun.status === "incomplete" ||
                    activeRun.status === "needs_attention") && (
                    <button
                      onClick={handleResume}
                      disabled={!!busyAction}
                      className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                    >
                      <Play className="w-3 h-3 fill-current" /> Tiếp tục Run
                    </button>
                  )}
                </div>
              </div>

              {/* 5-Stage Progress Stepper */}
              <div className="flex items-center gap-1.5 pt-1 overflow-x-auto">
                {STAGES.map((st, idx) => {
                  const done = activeRun.status === "completed" || (stageIndex > idx && stageIndex !== -1);
                  const current = stageIndex === idx;
                  return (
                    <div key={st.key} className="flex items-center gap-1.5 shrink-0">
                      <div
                        className={`px-2.5 py-1 rounded-md text-[11px] font-medium flex items-center gap-1.5 border ${
                          current
                            ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 border-zinc-900 dark:border-zinc-100"
                            : done
                            ? "bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-200/70 dark:border-emerald-500/25"
                            : "bg-zinc-100/70 dark:bg-white/[0.03] text-zinc-400 border-zinc-200/70 dark:border-white/[0.06]"
                        }`}
                      >
                        {done ? <Check className="w-3 h-3" /> : <span className="tabular-nums">{idx + 1}</span>}
                        <span>{st.label}</span>
                      </div>
                      {idx < STAGES.length - 1 && <span className="text-zinc-300 dark:text-zinc-700">→</span>}
                    </div>
                  );
                })}
              </div>

              {/* Sub-tabs */}
              <div className="flex items-center gap-1 pt-1 flex-wrap">
                <button
                  onClick={() => setActiveSubTab("timeline")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium cursor-pointer ${
                    activeSubTab === "timeline"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  Timeline ({activeRun.steps?.length || 0})
                </button>
                <button
                  onClick={() => setActiveSubTab("diff")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "diff"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <FileDiff className="w-3.5 h-3.5" />
                  Diff
                  {diff?.files?.length ? (
                    <span className="px-1.5 py-0.2 rounded-full text-[10px] font-mono bg-emerald-500/20 text-emerald-700 dark:text-emerald-300">
                      {diff.files.length}
                    </span>
                  ) : null}
                </button>
                <button
                  onClick={() => setActiveSubTab("audit")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "audit"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <ShieldCheck className="w-3.5 h-3.5" />
                  Audit Log ({auditLogs.length})
                </button>
                <button
                  onClick={() => setActiveSubTab("tests")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "tests"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <ListChecks className="w-3.5 h-3.5" />
                  Tests & Plan
                </button>
                <button
                  onClick={() => setActiveSubTab("memory")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "memory"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <Database className="w-3.5 h-3.5" />
                  Bộ nhớ dự án (Memory)
                </button>
                <button
                  onClick={() => setActiveSubTab("rag")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "rag"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <BookOpen className="w-3.5 h-3.5" />
                  Kho tri thức (RAG)
                </button>
                <button
                  onClick={() => setActiveSubTab("studio")}
                  className={`px-3 py-1.5 rounded-lg text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                    activeSubTab === "studio"
                      ? "bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200"
                  }`}
                >
                  <Film className="w-3.5 h-3.5" />
                  Media & Templates
                </button>
              </div>
            </header>

            {/* Body */}
            <div className="flex-1 overflow-y-auto p-6 space-y-5">
              {actionError && (
                <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-rose-700 dark:text-rose-300 text-[12.5px] flex items-start gap-2">
                  <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
                  <span className="whitespace-pre-wrap">{actionError}</span>
                </div>
              )}

              {actionSuccess && (
                <div className="p-3.5 rounded-xl bg-emerald-50 dark:bg-emerald-500/10 border border-emerald-200 dark:border-emerald-500/25 text-emerald-700 dark:text-emerald-300 text-[12.5px] flex items-center gap-2">
                  <CheckCircle2 className="w-4 h-4 shrink-0" />
                  <span>{actionSuccess}</span>
                </div>
              )}

              {/* ACTIONABLE APPROVAL CARD */}
              {activeRun.status === "waiting_human" && (
                <div className="p-5 rounded-2xl bg-amber-50/70 dark:bg-amber-500/[0.07] border border-amber-300/80 dark:border-amber-500/30 space-y-3.5">
                  <div className="flex items-center gap-2 text-amber-900 dark:text-amber-200 font-semibold text-[13.5px]">
                    <ShieldAlert className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                    <span>
                      {activeRun.pending_action?.type === "shell"
                        ? "Yêu cầu duyệt chạy lệnh nhạy cảm"
                        : activeRun.pending_action?.type === "tool_approval"
                        ? `Yêu cầu duyệt thao tác công cụ: ${activeRun.pending_action.tool_name || "tool"}`
                        : activeRun.pending_action?.type === "worktree_fallback"
                        ? "Không thể tạo Git Worktree cô lập"
                        : "Agent đang chờ quyết định của bạn"}
                    </span>
                  </div>

                  <p className="text-[13px] text-zinc-800 dark:text-zinc-200">
                    {activeRun.pending_action?.reason || activeRun.question}
                  </p>

                  {activeRun.pending_action?.type === "worktree_fallback" ? (
                    <div className="flex items-center gap-2 flex-wrap">
                      <button
                        onClick={() => handleApprove("approve", "Chạy trực tiếp trên Workspace chính")}
                        disabled={busyAction === "approve"}
                        className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                      >
                        <Check className="w-3.5 h-3.5" /> Chạy trực tiếp trên Workspace chính
                      </button>
                      <button
                        onClick={() => handleApprove("reject", "Dừng Run")}
                        disabled={busyAction === "approve"}
                        className="px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                      >
                        <X className="w-3.5 h-3.5" /> Dừng Run
                      </button>
                    </div>
                  ) : activeRun.pending_action?.type === "shell" ||
                  activeRun.pending_action?.type === "tool_approval" ? (
                    <div className="space-y-3">
                      {activeRun.pending_action?.type === "shell" ? (
                        <div className="px-3.5 py-2.5 rounded-lg bg-[#0A0A0D] text-zinc-100 font-mono text-[12px] flex items-center gap-2">
                          <Terminal className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                          <code className="break-all">{activeRun.pending_action.command}</code>
                        </div>
                      ) : (
                        <div className="rounded-lg bg-[#0A0A0D] text-zinc-100 p-3 font-mono text-[11.5px] space-y-1.5">
                          <div className="flex items-center gap-2 text-amber-400 font-semibold">
                            <ShieldAlert className="w-3.5 h-3.5 shrink-0" />
                            <span>Tool: {activeRun.pending_action.tool_name || "unknown"}</span>
                          </div>
                          {activeRun.pending_action.arguments && (
                            <pre className="text-zinc-300 whitespace-pre-wrap break-words text-[11px]">
                              {JSON.stringify(activeRun.pending_action.arguments, null, 2)}
                            </pre>
                          )}
                        </div>
                      )}
                      <div className="flex items-center gap-2">
                        <button
                          onClick={() => handleApprove("approve")}
                          disabled={busyAction === "approve"}
                          className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                        >
                          <Check className="w-3.5 h-3.5" />{" "}
                          {activeRun.pending_action?.type === "shell" ? "Duyệt & Chạy lệnh" : "Duyệt & Thực thi"}
                        </button>
                        <button
                          onClick={() =>
                            handleApprove(
                              "reject",
                              customAnswer ||
                                (activeRun.pending_action?.type === "shell"
                                  ? "Không cho phép chạy lệnh này"
                                  : "Không cho phép thực thi công cụ này")
                            )
                          }
                          disabled={busyAction === "approve"}
                          className="px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer"
                        >
                          <X className="w-3.5 h-3.5" /> Từ chối
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="space-y-3">
                      {activeRun.options && activeRun.options.length > 0 && (
                        <div className="flex flex-wrap gap-2">
                          {activeRun.options.map((opt, idx) => (
                            <button
                              key={idx}
                              onClick={() => handleApprove("approve", opt)}
                              disabled={busyAction === "approve"}
                              className="px-3.5 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12.5px] font-medium cursor-pointer transition-colors"
                            >
                              {opt}
                            </button>
                          ))}
                        </div>
                      )}
                      <div className="flex items-center gap-2">
                        <input
                          type="text"
                          value={customAnswer}
                          onChange={(e) => setCustomAnswer(e.target.value)}
                          onKeyDown={(e) => e.key === "Enter" && customAnswer.trim() && handleApprove("approve", customAnswer)}
                          placeholder="Hoặc nhập câu trả lời / chỉ đạo cụ thể của bạn..."
                          className="flex-1 px-3 py-2 text-[12.5px] bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-300 dark:border-white/[0.12] rounded-lg outline-none"
                        />
                        <button
                          onClick={() => handleApprove("approve", customAnswer || "Đồng ý tiếp tục")}
                          disabled={busyAction === "approve"}
                          className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12.5px] font-semibold cursor-pointer"
                        >
                          Gửi & Tiếp tục
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* VERIFICATION EVIDENCE CARD */}
              {(() => {
                const ev = activeRun.verification_evidence;
                const hasEvidence = Boolean(
                  ev &&
                    (ev.verified === true ||
                      (ev.files_changed?.length ?? 0) > 0 ||
                      (ev.tests_run?.length ?? 0) > 0 ||
                      (ev.sources_cited?.length ?? 0) > 0 ||
                      (ev.pending_agents?.length ?? 0) > 0 ||
                      (ev.missing_requirements?.length ?? 0) > 0 ||
                      (ev.warnings?.length ?? 0) > 0 ||
                      Boolean(ev.last_verified_step) ||
                      Boolean(ev.next_step) ||
                      (ev.fix_attempts ?? 0) > 0)
                );
                if (!hasEvidence || !ev) return null;

                const fixAttempts = ev.fix_attempts ?? 0;
                const maxFixRetries = ev.max_fix_retries;
                const missingReqs = ev.missing_requirements ?? [];
                const pendingAgents = ev.pending_agents ?? [];
                const testsRun = ev.tests_run ?? [];
                const filesChanged = ev.files_changed ?? [];
                const sourcesCited = ev.sources_cited ?? [];
                const warnings = ev.warnings ?? [];
                const hasResumeContext = Boolean(ev.last_verified_step || ev.next_step);

                return (
                  <div className="p-4 rounded-2xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3">
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <div className="flex items-center gap-2 flex-wrap">
                        {ev.verified ? (
                          <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                        ) : (
                          <ShieldAlert className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" />
                        )}
                        <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100">
                          Bằng chứng xác minh
                        </h4>
                        <span
                          className={`text-[10.5px] font-semibold px-2 py-0.5 rounded border ${
                            ev.verified
                              ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                              : "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30"
                          }`}
                        >
                          {ev.verified ? "Đã xác minh" : "Chưa đạt tiêu chí"}
                        </span>
                        {fixAttempts > 0 && (
                          <span className="text-[10.5px] font-mono px-2 py-0.5 rounded border bg-zinc-100 dark:bg-white/[0.07] text-zinc-700 dark:text-zinc-200 border-zinc-200 dark:border-white/[0.12] tabular-nums">
                            Sửa lại: {fixAttempts}/{maxFixRetries ?? "?"}
                          </span>
                        )}
                      </div>
                      {ev.workflow_type && (
                        <span className="text-[10.5px] px-2 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-500 dark:text-zinc-400">
                          {WORKFLOW_LABELS[ev.workflow_type] || ev.workflow_type}
                        </span>
                      )}
                    </div>

                    {missingReqs.length > 0 && (
                      <div className="p-3 rounded-xl bg-rose-50/70 dark:bg-rose-500/10 border border-rose-200/80 dark:border-rose-500/25 space-y-1">
                        <div className="text-[11px] font-semibold text-rose-800 dark:text-rose-200">
                          Tiêu chí còn thiếu ({missingReqs.length}):
                        </div>
                        <ul className="list-disc pl-4 space-y-0.5 text-[11.5px] text-rose-700 dark:text-rose-300">
                          {missingReqs.map((req, idx) => (
                            <li key={idx}>{req}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {pendingAgents.length > 0 && (
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="text-[11px] font-medium text-zinc-500">Agent đang chờ:</span>
                        {pendingAgents.map((aid) => (
                          <span
                            key={aid}
                            className="text-[10.5px] px-2 py-0.5 rounded-md bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-200/70 dark:border-amber-500/25 font-medium"
                          >
                            {agentMap.get(aid)?.name || aid}
                          </span>
                        ))}
                      </div>
                    )}

                    {testsRun.length > 0 && (
                      <div className="space-y-1.5">
                        <div className="text-[11px] font-semibold text-zinc-600 dark:text-zinc-400">
                          Kiểm thử đã chạy ({testsRun.length}):
                        </div>
                        <div className="space-y-1.5">
                          {testsRun.map((t, idx) => (
                            <div
                              key={idx}
                              className="p-2.5 rounded-lg bg-white dark:bg-[#0B0B0E] border border-zinc-200/75 dark:border-white/[0.07] space-y-1"
                            >
                              <div className="flex items-center justify-between gap-2 flex-wrap">
                                <div className="flex items-center gap-2 min-w-0">
                                  <span
                                    className={`text-[10px] font-semibold px-1.5 py-0.5 rounded border shrink-0 ${
                                      t.ok
                                        ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                                        : "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30"
                                    }`}
                                  >
                                    {t.ok ? "PASS" : "FAIL"}
                                  </span>
                                  <code className="text-[11px] font-mono text-zinc-800 dark:text-zinc-200 truncate">
                                    {t.command}
                                  </code>
                                </div>
                                <div className="flex items-center gap-2 text-[10.5px] font-mono text-zinc-500 tabular-nums shrink-0">
                                  <span>exit {t.exit_code}</span>
                                  {t.passed !== undefined && (
                                    <span className="text-emerald-600 dark:text-emerald-400">
                                      +{t.passed} pass
                                    </span>
                                  )}
                                  {t.failed !== undefined && t.failed > 0 && (
                                    <span className="text-rose-600 dark:text-rose-400">
                                      {t.failed} fail
                                    </span>
                                  )}
                                </div>
                              </div>
                              {t.summary && (
                                <p className="text-[11.5px] text-zinc-600 dark:text-zinc-400">{t.summary}</p>
                              )}
                              {t.output_excerpt && (
                                <pre className="p-2 rounded bg-[#0A0A0D] text-zinc-300 font-mono text-[10.5px] max-h-28 overflow-auto whitespace-pre-wrap">
                                  {t.output_excerpt}
                                </pre>
                              )}
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {(filesChanged.length > 0 || sourcesCited.length > 0) && (
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                        {filesChanged.length > 0 && (
                          <div className="space-y-1">
                            <div className="text-[11px] font-semibold text-zinc-600 dark:text-zinc-400">
                              File đã thay đổi ({filesChanged.length}):
                            </div>
                            <div className="flex flex-wrap gap-1">
                              {filesChanged.map((fp) => (
                                <span
                                  key={fp}
                                  className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-white dark:bg-[#0B0B0E] border border-zinc-200/80 dark:border-white/[0.08] text-zinc-700 dark:text-zinc-300 break-all"
                                >
                                  {fp}
                                </span>
                              ))}
                            </div>
                          </div>
                        )}
                        {sourcesCited.length > 0 && (
                          <div className="space-y-1">
                            <div className="text-[11px] font-semibold text-zinc-600 dark:text-zinc-400">
                              Nguồn trích dẫn ({sourcesCited.length}):
                            </div>
                            <div className="flex flex-wrap gap-1">
                              {sourcesCited.map((src, idx) => (
                                <span
                                  key={idx}
                                  className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-blue-50/70 dark:bg-blue-500/10 border border-blue-200/70 dark:border-blue-500/25 text-blue-700 dark:text-blue-300 break-all"
                                >
                                  {src}
                                </span>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {warnings.length > 0 && (
                      <div className="p-2.5 rounded-xl bg-amber-50/70 dark:bg-amber-500/10 border border-amber-200/80 dark:border-amber-500/25 space-y-1">
                        <div className="text-[11px] font-semibold text-amber-800 dark:text-amber-200">
                          Cảnh báo ({warnings.length}):
                        </div>
                        <ul className="list-disc pl-4 space-y-0.5 text-[11.5px] text-amber-800 dark:text-amber-300">
                          {warnings.map((w, idx) => (
                            <li key={idx}>{w}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {hasResumeContext && (
                      <div className="px-3 py-2 rounded-xl bg-white dark:bg-[#0B0B0E] border border-zinc-200/80 dark:border-white/[0.07] text-[11.5px] space-y-1">
                        {ev.last_verified_step && (
                          <div className="text-zinc-700 dark:text-zinc-300">
                            <strong className="text-zinc-900 dark:text-zinc-100">
                              Bước cuối đã xác minh:
                            </strong>{" "}
                            {ev.last_verified_step}
                          </div>
                        )}
                        {ev.next_step && (
                          <div className="text-zinc-700 dark:text-zinc-300">
                            <strong className="text-zinc-900 dark:text-zinc-100">
                              Bước kế tiếp:
                            </strong>{" "}
                            {ev.next_step}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })()}

              {/* SUB-TAB 1: TIMELINE */}
              {activeSubTab === "timeline" && (
                <div className="space-y-2.5 max-w-3xl">
                  {(activeRun.steps || []).map((st) => {
                    const ag = st.agent_id ? agentMap.get(st.agent_id) : undefined;
                    return (
                      <div
                        key={st.id}
                        className="p-3.5 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/75 dark:border-white/[0.07] flex items-start gap-3"
                      >
                        <div className="mt-0.5 shrink-0">
                          {ag ? (
                            <AgentAvatar name={ag.name} color={ag.color} size="sm" />
                          ) : (
                            <div className="w-7 h-7 rounded-lg bg-zinc-200/80 dark:bg-white/[0.07] flex items-center justify-center text-[10.5px] font-mono text-zinc-600 dark:text-zinc-300">
                              #{st.step_index}
                            </div>
                          )}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100">
                              {st.title}
                            </span>
                            <span className="text-[10.5px] text-zinc-400 tabular-nums shrink-0 flex items-center gap-1">
                              <Clock className="w-3 h-3" /> {formatTime(st.created_at)}
                            </span>
                          </div>
                          {st.detail && (
                            <pre className="mt-1.5 text-[11.5px] text-zinc-600 dark:text-zinc-400 whitespace-pre-wrap break-words font-sans leading-relaxed">
                              {st.detail}
                            </pre>
                          )}
                        </div>
                      </div>
                    );
                  })}
                  {(!activeRun.steps || activeRun.steps.length === 0) && (
                    <div className="text-xs text-zinc-400 py-6 text-center">Chưa có log bước nào.</div>
                  )}
                </div>
              )}

              {/* SUB-TAB 2: GIT WORKTREE DIFF REVIEW */}
              {activeSubTab === "diff" && (
                <div className="space-y-4">
                  {!activeRun.branch_name ? (
                    <div className="p-6 rounded-xl border border-dashed border-zinc-300 dark:border-white/[0.12] text-center space-y-2">
                      <GitBranch className="w-6 h-6 text-zinc-400 mx-auto" />
                      <div className="text-[13px] font-medium text-zinc-700 dark:text-zinc-200">
                        Run này không chạy trong Git Worktree
                      </div>
                      <p className="text-[12px] text-zinc-500 max-w-md mx-auto">
                        Khi giao việc code ở mục Hội thoại, hãy bật nút <strong>Nhánh cô lập (Worktree)</strong> để AI sửa trên nhánh riêng và bạn xem Diff trước khi Merge tại đây.
                      </p>
                    </div>
                  ) : activeRun.merged ? (
                    <div className="p-5 rounded-xl bg-emerald-50/70 dark:bg-emerald-500/10 border border-emerald-200 dark:border-emerald-500/25 flex items-center gap-3 text-emerald-800 dark:text-emerald-200 text-[13px]">
                      <GitMerge className="w-5 h-5 shrink-0" />
                      <span>
                        Nhánh <code className="font-mono font-semibold">{activeRun.branch_name}</code> đã được duyệt và merge thành công vào nhánh chính.
                      </span>
                    </div>
                  ) : !diff?.exists || !diff.has_changes ? (
                    <div className="p-6 rounded-xl border border-zinc-200 dark:border-white/[0.08] text-center text-xs text-zinc-500">
                      Chưa có file nào thay đổi trên nhánh <code className="font-mono">{activeRun.branch_name}</code>.
                    </div>
                  ) : (
                    (() => {
                      const mergeUnverified =
                        activeRun.status === "needs_attention" ||
                        activeRun.status === "incomplete" ||
                        activeRun.verification_evidence?.verified === false;
                      return (
                        <>
                          {mergeUnverified && (
                            <div className="p-3.5 rounded-xl bg-amber-50/90 dark:bg-amber-500/10 border border-amber-300/80 dark:border-amber-500/30 text-amber-900 dark:text-amber-200 text-[12px] flex items-start gap-2.5">
                              <ShieldAlert className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
                              <div className="space-y-0.5">
                                <div className="font-semibold">
                                  Run chưa hoàn tất xác minh hoặc kiểm thử chưa đạt
                                </div>
                                <p className="text-[11.5px] text-amber-800/90 dark:text-amber-200/85">
                                  Khuyến nghị bấm <strong>"Tiếp tục Run"</strong> để hoàn tất kiểm chứng trước khi merge. Nếu bạn đã kiểm tra Diff và chắc chắn muốn gộp ngay, có thể dùng nút Merge thủ công bên dưới.
                                </p>
                              </div>
                            </div>
                          )}

                          {/* Merge Action Bar */}
                          <div className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200 dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
                            <div className="flex-1 min-w-[220px]">
                              <label className="text-[11px] font-medium text-zinc-500 block mb-1">
                                Commit message khi Merge ({diff.files.length} file thay đổi)
                              </label>
                              <input
                                type="text"
                                value={commitMsg}
                                onChange={(e) => setCommitMsg(e.target.value)}
                                placeholder={`feat: ${activeRun.title.slice(0, 50)}`}
                                className="w-full px-3 py-1.5 text-[12px] font-mono bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none"
                              />
                            </div>
                            <div className="flex items-center gap-2 pt-4">
                              <button
                                onClick={handleDiscard}
                                disabled={!!busyAction}
                                className="px-3.5 py-2 rounded-lg border border-rose-200 dark:border-rose-500/30 bg-rose-50 dark:bg-rose-500/10 text-rose-700 dark:text-rose-300 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                              >
                                <Trash2 className="w-3.5 h-3.5" /> Hủy nhánh
                              </button>
                              <button
                                onClick={handleMerge}
                                disabled={!!busyAction}
                                className={`px-4 py-2 rounded-lg text-white text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50 ${
                                  mergeUnverified
                                    ? "bg-amber-600 hover:bg-amber-700"
                                    : "bg-emerald-600 hover:bg-emerald-700"
                                }`}
                              >
                                <GitMerge className="w-3.5 h-3.5" />
                                {busyAction === "merge"
                                  ? "Đang merge..."
                                  : mergeUnverified
                                  ? "Merge thủ công (Chưa xác minh)"
                                  : "Duyệt & Merge vào nhánh chính"}
                              </button>
                            </div>
                          </div>

                      {/* Changed Files Pills */}
                      <div className="flex flex-wrap gap-1.5">
                        {diff.files.map((f, i) => (
                          <span
                            key={i}
                            className="px-2.5 py-1 rounded-lg bg-zinc-100 dark:bg-white/[0.05] border border-zinc-200/80 dark:border-white/[0.08] font-mono text-[11.5px] flex items-center gap-1.5 text-zinc-800 dark:text-zinc-200"
                          >
                            <span
                              className={`text-[10px] font-bold ${
                                f.status === "added"
                                  ? "text-emerald-600 dark:text-emerald-400"
                                  : f.status === "deleted"
                                  ? "text-rose-600 dark:text-rose-400"
                                  : "text-amber-600 dark:text-amber-400"
                              }`}
                            >
                              {f.code}
                            </span>
                            <span>{f.path}</span>
                          </span>
                        ))}
                      </div>

                      {/* Unified Diff Viewer */}
                      <div className="rounded-xl overflow-hidden border border-zinc-200 dark:border-white/[0.08] bg-[#0B0B0F] text-zinc-200">
                        <div className="px-3.5 py-2 bg-[#121217] border-b border-white/[0.07] text-[11px] font-mono text-zinc-400 flex items-center justify-between">
                          <span>Unified Diff — {activeRun.branch_name}</span>
                          <button
                            onClick={() => loadDetail(activeRun.id)}
                            className="hover:text-white flex items-center gap-1 cursor-pointer"
                          >
                            <RefreshCw className="w-3 h-3" /> Tải lại
                          </button>
                        </div>
                        <div className="p-3 font-mono text-[11.5px] leading-relaxed overflow-x-auto max-h-[420px] overflow-y-auto">
                          {diff.diff.split("\n").map((line, i) => {
                            let cls = "text-zinc-300";
                            if (line.startsWith("+") && !line.startsWith("+++")) {
                              cls = "bg-emerald-500/15 text-emerald-300";
                            } else if (line.startsWith("-") && !line.startsWith("---")) {
                              cls = "bg-rose-500/15 text-rose-300";
                            } else if (line.startsWith("@@") || line.startsWith("diff --git")) {
                              cls = "text-cyan-400 font-semibold mt-2";
                            }
                            return (
                              <div key={i} className={`px-2 whitespace-pre ${cls}`}>
                                {line || " "}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    </>
                      );
                    })()
                  )}
                </div>
              )}

              {/* SUB-TAB 3: AUDIT LOG */}
              {activeSubTab === "audit" && (
                <div className="space-y-3">
                  {auditLogs.length === 0 ? (
                    <div className="p-6 rounded-xl border border-dashed border-zinc-200 dark:border-white/[0.1] text-center text-xs text-zinc-400">
                      Chưa có nhật ký gọi tool (Audit Log) cho Run này.
                    </div>
                  ) : (
                    <div className="overflow-x-auto rounded-xl border border-zinc-200/80 dark:border-white/[0.08]">
                      <table className="w-full text-left border-collapse text-[12px]">
                        <thead>
                          <tr className="bg-zinc-50 dark:bg-[#111114] border-b border-zinc-200/80 dark:border-white/[0.07] text-[11px] font-semibold text-zinc-500">
                            <th className="py-2.5 px-3">Thời gian</th>
                            <th className="py-2.5 px-3">Agent</th>
                            <th className="py-2.5 px-3">Tool & Rủi ro</th>
                            <th className="py-2.5 px-3">Quyết định</th>
                            <th className="py-2.5 px-3">Thời lượng</th>
                            <th className="py-2.5 px-3">Tham số (Redacted)</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-zinc-200/70 dark:divide-white/[0.06]">
                          {auditLogs.map((log) => (
                            <tr key={log.id} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02] align-top">
                              <td className="py-2.5 px-3 text-[11px] text-zinc-400 tabular-nums whitespace-nowrap">
                                {formatTime(log.created_at)}
                              </td>
                              <td className="py-2.5 px-3 font-medium text-zinc-800 dark:text-zinc-200 whitespace-nowrap">
                                {log.agent_name || log.agent_id}
                              </td>
                              <td className="py-2.5 px-3 whitespace-nowrap">
                                <div className="flex items-center gap-1.5">
                                  <span className="font-mono font-semibold text-zinc-900 dark:text-zinc-100">
                                    {log.tool_name}
                                  </span>
                                  <span className={`text-[9.5px] font-bold px-1.5 py-0.2 rounded border ${riskBadgeCls(log.risk_level)}`}>
                                    {log.risk_level}
                                  </span>
                                </div>
                              </td>
                              <td className="py-2.5 px-3 whitespace-nowrap">
                                <span
                                  className={`text-[10.5px] font-mono px-1.5 py-0.5 rounded ${
                                    log.decision === "allow"
                                      ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                                      : log.decision === "deny"
                                      ? "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300"
                                      : "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300"
                                  }`}
                                >
                                  {log.decision}
                                </span>
                              </td>
                              <td className="py-2.5 px-3 font-mono text-[11px] text-zinc-500 tabular-nums whitespace-nowrap">
                                {log.duration_ms} ms
                              </td>
                              <td className="py-2.5 px-3 font-mono text-[11px] text-zinc-600 dark:text-zinc-400 max-w-xs break-all">
                                {log.args_redacted || "—"}
                                {log.detail && (
                                  <div className="text-[10.5px] text-zinc-400 mt-0.5">{log.detail}</div>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}

              {/* SUB-TAB 4: TESTS & PLAN */}
              {activeSubTab === "tests" && (
                <div className="space-y-5 max-w-4xl">
                  {/* Automated Test Result Card */}
                  {(() => {
                    const persistedSummary =
                      activeRun.test_summary && typeof activeRun.test_summary.ok === "boolean"
                        ? activeRun.test_summary
                        : null;
                    const tr = latestTestResult || persistedSummary;
                    return (
                      <div className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3">
                        <div className="flex items-center justify-between gap-3 flex-wrap">
                          <div className="flex items-center gap-2">
                            <FlaskConical className="w-4 h-4 text-zinc-700 dark:text-zinc-300" />
                            <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100">
                              Kết quả Automated Test
                            </h4>
                            {tr && (
                              <span
                                className={`text-[10.5px] font-semibold px-2 py-0.5 rounded border ${
                                  tr.ok
                                    ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30"
                                    : "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30"
                                }`}
                              >
                                {tr.ok ? "PASS" : "FAIL"}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            <button
                              onClick={() => handleRunTests(false)}
                              disabled={!!busyAction}
                              className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-semibold cursor-pointer disabled:opacity-50"
                            >
                              {busyAction === "run-tests" ? "Đang chạy..." : "Chạy Test ngay"}
                            </button>
                            <button
                              onClick={() => handleRunTests(true)}
                              disabled={!!busyAction}
                              className="px-3 py-1.5 rounded-lg border border-zinc-300 dark:border-white/[0.12] text-zinc-700 dark:text-zinc-200 text-[11.5px] font-medium hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer disabled:opacity-50"
                            >
                              {busyAction === "queue-tests" ? "Đang xếp hàng..." : "Đưa vào Hàng đợi nền"}
                            </button>
                          </div>
                        </div>

                        {!tr ? (
                          <p className="text-[12px] text-zinc-500">
                            Chưa có kết quả kiểm thử tự động cho Run này. Bấm "Chạy Test ngay" để phát hiện và chạy test của Workspace.
                          </p>
                        ) : (
                          <div className="space-y-2">
                            <div className="flex items-center flex-wrap gap-3 text-[11.5px] text-zinc-600 dark:text-zinc-400">
                              {tr.display_cmd && (
                                <code className="px-2 py-0.5 rounded bg-zinc-200/70 dark:bg-white/[0.07] font-mono text-zinc-900 dark:text-zinc-100">
                                  {tr.display_cmd}
                                </code>
                              )}
                              {tr.duration_ms !== undefined && <span className="tabular-nums">{tr.duration_ms} ms</span>}
                              {tr.passed !== undefined && (
                                <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                                  Passed: {tr.passed}
                                </span>
                              )}
                              {tr.failed !== undefined && tr.failed > 0 && (
                                <span className="text-rose-600 dark:text-rose-400 font-medium">
                                  Failed: {tr.failed}
                                </span>
                              )}
                            </div>
                            {tr.summary && <p className="text-[12px] text-zinc-700 dark:text-zinc-300">{tr.summary}</p>}
                            {tr.error && <p className="text-[12px] text-rose-600 dark:text-rose-400">{tr.error}</p>}
                            {tr.output && (
                              <pre className="p-3 rounded-lg bg-[#0A0A0D] text-zinc-200 font-mono text-[11px] max-h-56 overflow-auto whitespace-pre-wrap">
                                {tr.output}
                              </pre>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {/* Task Contracts */}
                  <div className="space-y-2.5">
                    <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-2">
                      <ListChecks className="w-4 h-4 text-zinc-600 dark:text-zinc-400" />
                      Task Contracts ({activeRun.task_graph?.length || 0})
                    </h4>
                    {!activeRun.task_graph || activeRun.task_graph.length === 0 ? (
                      <div className="p-5 rounded-xl border border-dashed border-zinc-200 dark:border-white/[0.1] text-center text-xs text-zinc-400">
                        Run này chưa có Task Graph chi tiết.
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        {activeRun.task_graph.map((tc) => (
                          <div
                            key={tc.task_id}
                            className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-2"
                          >
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-2">
                                <span className="text-[11px] font-mono px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.07] text-zinc-600 dark:text-zinc-300">
                                  {tc.task_id}
                                </span>
                                <span className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100">
                                  {tc.agent_name || tc.agent_id}
                                </span>
                              </div>
                              <span className="text-[10.5px] font-medium px-2 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-600 dark:text-zinc-300">
                                {tc.status}
                              </span>
                            </div>
                            <p className="text-[12.5px] text-zinc-700 dark:text-zinc-300">{tc.objective}</p>
                            {tc.allowed_tools && tc.allowed_tools.length > 0 && (
                              <div className="flex flex-wrap gap-1">
                                {tc.allowed_tools.map((t) => (
                                  <span
                                    key={t}
                                    className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.05] text-zinc-600 dark:text-zinc-400"
                                  >
                                    {t}
                                  </span>
                                ))}
                              </div>
                            )}
                            {tc.acceptance_criteria && tc.acceptance_criteria.length > 0 && (
                              <ul className="list-disc pl-5 text-[11.5px] text-zinc-600 dark:text-zinc-400 space-y-0.5">
                                {tc.acceptance_criteria.map((ac, idx) => (
                                  <li key={idx}>{ac}</li>
                                ))}
                              </ul>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* SUB-TAB 5: PROJECT MEMORY */}
              {activeSubTab === "memory" && (
                <div className="space-y-4 max-w-4xl">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div>
                      <h4 className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100">
                        Bộ nhớ kiến trúc & quy ước dự án ({memoryItems.length})
                      </h4>
                      <p className="text-[11.5px] text-zinc-500">
                        Lưu trữ tri thức đã kiểm chứng theo Workspace và tự phát hiện ghi chú lỗi thời (stale).
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        onClick={handleVerifyMemory}
                        disabled={!!busyAction}
                        className="px-3 py-1.5 rounded-lg border border-zinc-300 dark:border-white/[0.12] bg-white dark:bg-[#141418] hover:bg-zinc-100 dark:hover:bg-white/[0.06] text-[12px] font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                      >
                        <ShieldCheck className="w-3.5 h-3.5" />
                        {busyAction === "verify-memory" ? "Đang kiểm tra..." : "Kiểm tra tính mới (Verify)"}
                      </button>
                      <button
                        onClick={() => setMemFormOpen((v) => !v)}
                        className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer"
                      >
                        <Plus className="w-3.5 h-3.5" /> Thêm ghi chú
                      </button>
                    </div>
                  </div>

                  {memFormOpen && (
                    <form
                      onSubmit={handleCreateMemory}
                      className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200 dark:border-white/[0.09] space-y-3"
                    >
                      <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                        <select
                          value={memCategory}
                          onChange={(e) => setMemCategory(e.target.value)}
                          className="px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] outline-none"
                        >
                          <option value="profile">Hồ sơ dự án</option>
                          <option value="architecture">Kiến trúc</option>
                          <option value="completed_task">Tác vụ đã xong</option>
                          <option value="known_issue">Lỗi / Vấn đề đã biết</option>
                          <option value="code_ref">Tham chiếu mã nguồn</option>
                        </select>
                        <input
                          value={memKey}
                          onChange={(e) => setMemKey(e.target.value)}
                          placeholder="Key (tùy chọn)"
                          className="px-3 py-1.5 text-[12px] font-mono rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200 dark:border-white/[0.1] outline-none"
                        />
                        <input
                          value={memSourceRef}
                          onChange={(e) => setMemSourceRef(e.target.value)}
                          placeholder="File tham chiếu (vd: src/App.tsx)"
                          className="px-3 py-1.5 text-[12px] font-mono rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200 dark:border-white/[0.1] outline-none"
                        />
                      </div>
                      <input
                        required
                        value={memTitle}
                        onChange={(e) => setMemTitle(e.target.value)}
                        placeholder="Tiêu đề ghi chú kiến trúc..."
                        className="w-full px-3 py-1.5 text-[12.5px] rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200 dark:border-white/[0.1] outline-none"
                      />
                      <textarea
                        required
                        rows={3}
                        value={memContent}
                        onChange={(e) => setMemContent(e.target.value)}
                        placeholder="Nội dung quy ước, ràng buộc hoặc thiết kế..."
                        className="w-full px-3 py-1.5 text-[12px] rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200 dark:border-white/[0.1] outline-none"
                      />
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setMemFormOpen(false)}
                          className="px-3 py-1.5 rounded-lg text-[12px] text-zinc-500 hover:text-zinc-900 cursor-pointer"
                        >
                          Hủy
                        </button>
                        <button
                          type="submit"
                          disabled={busyAction === "create-memory"}
                          className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold cursor-pointer disabled:opacity-50"
                        >
                          Lưu ghi chú
                        </button>
                      </div>
                    </form>
                  )}

                  {memoryItems.length === 0 ? (
                    <div className="p-6 rounded-xl border border-dashed border-zinc-200 dark:border-white/[0.1] text-center text-xs text-zinc-400">
                      Chưa có mục bộ nhớ dự án nào cho Workspace này.
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {memoryItems.map((item) => {
                        const badge = memoryStatusBadge(item.status);
                        return (
                          <div
                            key={item.id}
                            className="p-4 rounded-xl bg-white dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-2"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <div className="flex items-center gap-2 flex-wrap">
                                  <span className={`text-[10px] font-semibold px-1.5 py-0.5 rounded border ${badge.cls}`}>
                                    {badge.text}
                                  </span>
                                  <span className="text-[10.5px] px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-600 dark:text-zinc-300">
                                    {item.category}
                                  </span>
                                  <span className="text-[10.5px] font-mono text-zinc-400">{item.mem_key}</span>
                                </div>
                                <h5 className="text-[13px] font-semibold text-zinc-900 dark:text-zinc-100 mt-1">
                                  {item.title}
                                </h5>
                              </div>
                              <div className="flex items-center gap-1.5 shrink-0">
                                {item.status !== "verified" && (
                                  <button
                                    onClick={() => handleUpdateMemoryStatus(item.id, "verified")}
                                    className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold cursor-pointer"
                                  >
                                    Duyệt (Verify)
                                  </button>
                                )}
                                <button
                                  onClick={() => handleDeleteMemory(item.id)}
                                  title="Xóa"
                                  className="p-1.5 rounded-lg text-zinc-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            </div>
                            <p className="text-[12px] text-zinc-700 dark:text-zinc-300 whitespace-pre-wrap leading-relaxed">
                              {item.content}
                            </p>
                            {item.source_ref && (
                              <div className="text-[11px] font-mono text-zinc-400">
                                Nguồn: {item.source_ref}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* SUB-TAB 6: KHO TRI THỨC (RAG) */}
              {activeSubTab === "rag" && renderRagTab()}

              {/* SUB-TAB 7: MEDIA & TEMPLATES */}
              {activeSubTab === "studio" && renderStudioTab()}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
