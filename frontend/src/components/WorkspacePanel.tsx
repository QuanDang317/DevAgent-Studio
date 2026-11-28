import {
  ArrowLeftRight,
  ChevronDown,
  ChevronUp,
  Code2,
  Database,
  Eye,
  FileCode2,
  FilePlus,
  FileSpreadsheet,
  FileText,
  Folder,
  Image as ImageIcon,
  Lock,
  Play,
  RefreshCw,
  Save,
  Square,
  Table2,
  Terminal as TerminalIcon,
  Trash2,
  Unlock,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, ensureSessionToken, formatBytes, rawFileUrl, wsUrl } from "../api";
import { useResizablePane } from "../hooks/useResizablePane";
import type {
  DatasetProfileResult,
  DatasetSqlResult,
  WorkspaceFile,
  WorkspaceInfo,
} from "../types";

interface WorkspacePanelProps {
  files: WorkspaceFile[];
  workspacePath: string;
  workspaceInfo: WorkspaceInfo | null;
  onRefreshFiles: () => void;
  onOpenWorkspaceSwitcher: () => void;
}

interface TermLine {
  id: number;
  type: "cmd" | "stdout" | "stderr" | "info";
  text: string;
}

const DATASET_EXTS = [".csv", ".tsv", ".xlsx", ".xlsm", ".parquet", ".jsonl"];
const IMAGE_PREVIEW_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
const TEXT_DATASET_EXTS = [".csv", ".tsv", ".jsonl"];
const SMALL_TEXT_DATASET_LIMIT = 200 * 1024;

function hasAnyExt(path: string, exts: string[]): boolean {
  const lower = path.toLowerCase();
  return exts.some((ext) => lower.endsWith(ext));
}

function isDatasetPath(path: string): boolean {
  return hasAnyExt(path, DATASET_EXTS);
}

function isImagePreviewPath(path: string): boolean {
  return hasAnyExt(path, IMAGE_PREVIEW_EXTS);
}

function isPdfPath(path: string): boolean {
  return path.toLowerCase().endsWith(".pdf");
}

function isDocxPath(path: string): boolean {
  return path.toLowerCase().endsWith(".docx");
}

function formatCellValue(val: unknown): string {
  if (val === null || val === undefined) return "null";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

export function WorkspacePanel({
  files,
  workspacePath,
  workspaceInfo,
  onRefreshFiles,
  onOpenWorkspaceSwitcher,
}: WorkspacePanelProps) {
  const [selectedPath, setSelectedPath] = useState<string>("");
  const selectedPathRef = useRef<string>("");
  selectedPathRef.current = selectedPath;
  const [content, setContent] = useState<string>("");
  const [fileMtime, setFileMtime] = useState<number | null>(null);
  const [dirty, setDirty] = useState(false);
  const draftVersionRef = useRef(0);
  const [saving, setSaving] = useState(false);
  const [savedToast, setSavedToast] = useState(false);
  const [fileError, setFileError] = useState("");
  const [viewMode, setViewMode] = useState<"edit" | "preview">("edit");
  const [newFileModal, setNewFileModal] = useState(false);
  const [newFilePath, setNewFilePath] = useState("");

  const [datasetProfile, setDatasetProfile] = useState<DatasetProfileResult | null>(null);
  const [datasetLoading, setDatasetLoading] = useState(false);
  const [datasetError, setDatasetError] = useState("");
  const [datasetViewMode, setDatasetViewMode] = useState<"inspector" | "text">("inspector");
  const [sqlQuery, setSqlQuery] = useState("SELECT * FROM data LIMIT 20");
  const [sqlRunning, setSqlRunning] = useState(false);
  const [sqlResult, setSqlResult] = useState<DatasetSqlResult | null>(null);
  const [sqlError, setSqlError] = useState("");
  const profileReqRef = useRef(0);
  const sqlReqRef = useRef(0);
  const fileReadReqRef = useRef(0);

  const [termLines, setTermLines] = useState<TermLine[]>([]);
  const [termInput, setTermInput] = useState("");
  const [termCwd, setTermCwd] = useState(".");
  const [termConnected, setTermConnected] = useState(false);
  const [termHistory, setTermHistory] = useState<string[]>([]);
  const [histIdx, setHistIdx] = useState(-1);
  const [terminalCollapsed, setTerminalCollapsed] = useState(false);

  const {
    size: explorerWidth,
    minSize: explorerMinWidth,
    maxSize: explorerMaxWidth,
    isDragging: isExplorerDragging,
    startResize: startExplorerResize,
    resetSize: resetExplorerSize,
    handleKeyDown: handleExplorerKeyDown,
  } = useResizablePane({
    storageKey: "crew_studio_workspace_explorer_width",
    defaultSize: 256,
    minSize: 190,
    maxSize: 480,
    direction: "horizontal",
  });

  const {
    size: terminalHeight,
    minSize: terminalMinHeight,
    maxSize: terminalMaxHeight,
    isDragging: isTerminalDragging,
    startResize: startTerminalResize,
    resetSize: resetTerminalSize,
    handleKeyDown: handleTerminalKeyDown,
  } = useResizablePane({
    storageKey: "crew_studio_workspace_terminal_height",
    defaultSize: 230,
    minSize: 110,
    maxSize: () => Math.max(110, Math.floor(window.innerHeight * 0.72)),
    direction: "vertical",
    invert: true,
  });

  const isResizing = isExplorerDragging || isTerminalDragging;
  const termWsRef = useRef<WebSocket | null>(null);
  const termEndRef = useRef<HTMLDivElement>(null);
  const lineIdRef = useRef(1);
  const reconnectAttemptRef = useRef(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const connectTermRef = useRef<((forceRefresh?: boolean) => void) | null>(null);
  const savedToastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const onRefreshFilesRef = useRef(onRefreshFiles);
  onRefreshFilesRef.current = onRefreshFiles;

  const pushTerm = (type: TermLine["type"], text: string) => {
    setTermLines((prev) => [...prev.slice(-250), { id: lineIdRef.current++, type, text }]);
  };

  useEffect(() => {
    return () => {
      if (savedToastTimerRef.current) {
        clearTimeout(savedToastTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!selectedPath && files.length > 0) {
      openFile(files[0].path);
    }
  }, [files]);

  const currentWs = workspaceInfo?.current || workspacePath;
  const prevWsRef = useRef(currentWs);
  useEffect(() => {
    if (prevWsRef.current && currentWs && prevWsRef.current !== currentWs) {
      profileReqRef.current += 1;
      sqlReqRef.current += 1;
      fileReadReqRef.current += 1;
      setSelectedPath("");
      setContent("");
      setDirty(false);
      setDatasetProfile(null);
      setDatasetLoading(false);
      setDatasetError("");
      setSqlResult(null);
      setSqlRunning(false);
      setSqlError("");
      if (termWsRef.current?.readyState === WebSocket.OPEN) {
        termWsRef.current.send(JSON.stringify({ type: "reset_cwd" }));
      }
    }
    if (currentWs) {
      prevWsRef.current = currentWs;
    }
  }, [currentWs]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let alive = true;

    const scheduleReconnect = () => {
      if (!alive || reconnectTimerRef.current) return;
      const delay = Math.min(1000 * Math.pow(2, reconnectAttemptRef.current), 10000);
      reconnectAttemptRef.current += 1;
      reconnectTimerRef.current = setTimeout(() => {
        reconnectTimerRef.current = null;
        connect(true);
      }, delay);
    };

    const connect = async (forceRefresh = false) => {
      if (!alive) return;
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.onclose = null;
        ws.close();
      }

      const token = await ensureSessionToken(forceRefresh);
      if (!alive) return;
      if (!token) {
        setTermConnected(false);
        scheduleReconnect();
        return;
      }

      ws = new WebSocket(wsUrl("/ws/terminal", token));
      termWsRef.current = ws;

      ws.onopen = () => {
        reconnectAttemptRef.current = 0;
        setTermConnected(true);
      };
      ws.onclose = () => {
        setTermConnected(false);
        scheduleReconnect();
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "clear") {
            setTermLines([]);
            return;
          }
          if (msg.cwd) setTermCwd(msg.cwd);
          if (msg.type === "info" || msg.type === "stdout" || msg.type === "stderr") {
            pushTerm(msg.type, msg.data || "");
          } else if (msg.type === "exit") {
            onRefreshFilesRef.current();
          }
        } catch {
          // ignore
        }
      };
    };

    connectTermRef.current = (forceRefresh = true) => {
      reconnectAttemptRef.current = 0;
      connect(forceRefresh);
    };

    connect(false);
    return () => {
      alive = false;
      connectTermRef.current = null;
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (ws) {
        ws.onclose = null;
        ws.close();
      }
    };
  }, []);

  useEffect(() => {
    termEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [termLines.length]);

  const loadDatasetProfile = async (path: string, sheetName?: string) => {
    const reqId = ++profileReqRef.current;
    setDatasetLoading(true);
    setDatasetError("");
    try {
      const profile = await api.profileDataset({
        path,
        sample_rows: 10,
        sheet_name: sheetName,
      });
      if (reqId !== profileReqRef.current) return;
      setDatasetProfile(profile);
    } catch (err) {
      if (reqId !== profileReqRef.current) return;
      setDatasetError(err instanceof Error ? err.message : String(err));
      setDatasetProfile(null);
    } finally {
      if (reqId === profileReqRef.current) {
        setDatasetLoading(false);
      }
    }
  };

  const handleRunDatasetSql = async () => {
    const q = sqlQuery.trim();
    if (!selectedPath || !q || sqlRunning) return;
    const reqId = ++sqlReqRef.current;
    setSqlRunning(true);
    setSqlError("");
    try {
      const res = await api.queryDatasetSql({
        dataset_path: selectedPath,
        sheet_name: datasetProfile?.active_sheet || undefined,
        sql_query: q,
        max_rows: 100,
      });
      if (reqId !== sqlReqRef.current) return;
      setSqlResult(res);
    } catch (err) {
      if (reqId !== sqlReqRef.current) return;
      setSqlError(err instanceof Error ? err.message : String(err));
    } finally {
      if (reqId === sqlReqRef.current) {
        setSqlRunning(false);
      }
    }
  };

  const openFile = async (path: string) => {
    if (dirty && selectedPath) {
      const msg =
        path === selectedPath
          ? "File hiện tại có thay đổi chưa lưu. Bạn có muốn tải lại từ đĩa và bỏ qua chỉnh sửa hiện tại không?"
          : "File hiện tại có thay đổi chưa lưu. Bạn có muốn bỏ qua để mở file khác không?";
      if (!window.confirm(msg)) {
        return;
      }
    }
    const readReqId = ++fileReadReqRef.current;
    sqlReqRef.current += 1;
    setSqlRunning(false);
    setFileError("");
    setDatasetError("");
    setSqlError("");
    setSqlResult(null);
    setDatasetProfile(null);

    if (isImagePreviewPath(path) || isPdfPath(path) || isDocxPath(path)) {
      profileReqRef.current += 1;
      setDatasetLoading(false);
      draftVersionRef.current += 1;
      setDirty(false);
      setContent("");
      setFileMtime(null);
      setSelectedPath(path);
      return;
    }

    if (isDatasetPath(path)) {
      draftVersionRef.current += 1;
      setDirty(false);
      setContent("");
      setFileMtime(null);
      setSelectedPath(path);
      setDatasetViewMode("inspector");
      setSqlQuery("SELECT * FROM data LIMIT 20");
      await loadDatasetProfile(path);
      return;
    }

    profileReqRef.current += 1;
    setDatasetLoading(false);
    try {
      const res = await api.readFile(path);
      if (readReqId !== fileReadReqRef.current) return;
      draftVersionRef.current += 1;
      setSelectedPath(path);
      setContent(res.content);
      setFileMtime(res.updated_at ?? null);
      setDirty(false);
      setViewMode("edit");
    } catch (err) {
      if (readReqId !== fileReadReqRef.current) return;
      setFileError(
        `Không thể mở file "${path}": ${err instanceof Error ? err.message : String(err)}`
      );
    }
  };

  const switchDatasetToText = async () => {
    if (!selectedPath) return;
    if (dirty && !window.confirm("File hiện tại có thay đổi chưa lưu. Tải lại từ đĩa?")) {
      return;
    }
    const readReqId = ++fileReadReqRef.current;
    setFileError("");
    try {
      const res = await api.readFile(selectedPath);
      if (readReqId !== fileReadReqRef.current) return;
      draftVersionRef.current += 1;
      setContent(res.content);
      setFileMtime(res.updated_at ?? null);
      setDirty(false);
      setDatasetViewMode("text");
    } catch (err) {
      if (readReqId !== fileReadReqRef.current) return;
      setFileError(
        `Không thể đọc nội dung text "${selectedPath}": ${err instanceof Error ? err.message : String(err)}`
      );
    }
  };

  const handleSave = async () => {
    if (!selectedPath || saving) return;
    const savePath = selectedPath;
    const saveVersion = draftVersionRef.current;
    setSaving(true);
    setFileError("");
    try {
      const res = await api.writeFile(savePath, content, {
        expected_mtime: fileMtime,
      });
      if (selectedPathRef.current === savePath) {
        setFileMtime(res.file.updated_at ?? null);
        if (draftVersionRef.current === saveVersion) {
          setDirty(false);
        }
      }
      setSavedToast(true);
      if (savedToastTimerRef.current) clearTimeout(savedToastTimerRef.current);
      savedToastTimerRef.current = setTimeout(() => setSavedToast(false), 1800);
      onRefreshFiles();
    } catch (err) {
      setFileError(`Không thể lưu file: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const handleCreateFile = async () => {
    const cleaned = newFilePath.trim();
    if (!cleaned) return;
    setFileError("");
    try {
      await api.writeFile(cleaned, "", { create_only: true });
      setNewFilePath("");
      setNewFileModal(false);
      onRefreshFiles();
      await openFile(cleaned);
    } catch (err) {
      setFileError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDeleteFile = async (path: string) => {
    if (!window.confirm(`Xóa file "${path}" khỏi Workspace?`)) return;
    setFileError("");
    try {
      await api.deleteFile(path);
      if (selectedPath === path) {
        setSelectedPath("");
        setContent("");
        setDirty(false);
      }
      onRefreshFiles();
    } catch (err) {
      setFileError(err instanceof Error ? err.message : String(err));
    }
  };

  const runCommand = (cmdOverride?: string) => {
    const cmd = (cmdOverride ?? termInput).trim();
    if (!cmd || !termWsRef.current || termWsRef.current.readyState !== WebSocket.OPEN) return;
    pushTerm("cmd", `$ ${cmd}`);
    termWsRef.current.send(JSON.stringify({ type: "exec", command: cmd }));
    setTermHistory((prev) => [cmd, ...prev.slice(0, 40)]);
    setHistIdx(-1);
    if (!cmdOverride) setTermInput("");
  };

  const killCommand = () => {
    if (termWsRef.current?.readyState === WebSocket.OPEN) {
      termWsRef.current.send(JSON.stringify({ type: "kill" }));
    }
  };

  const isMarkdown = selectedPath.toLowerCase().endsWith(".md");
  const isDataset = isDatasetPath(selectedPath);
  const isImagePreview = isImagePreviewPath(selectedPath);
  const isPdf = isPdfPath(selectedPath);
  const isDocx = isDocxPath(selectedPath);
  const selectedFileMeta = files.find((f) => f.path === selectedPath);
  const canToggleDatasetText =
    isDataset &&
    hasAnyExt(selectedPath, TEXT_DATASET_EXTS) &&
    (selectedFileMeta ? selectedFileMeta.size_bytes < SMALL_TEXT_DATASET_LIMIT : false);
  const isTextEditable =
    Boolean(selectedPath) &&
    !isImagePreview &&
    !isPdf &&
    !isDocx &&
    (!isDataset || datasetViewMode === "text");

  return (
    <div className="flex-1 flex h-full bg-[#FAFAFA] dark:bg-[#09090B] min-w-0 transition-colors">
      {isResizing && (
        <div
          className={`fixed inset-0 z-[70] ${
            isTerminalDragging ? "cursor-row-resize" : "cursor-col-resize"
          }`}
        />
      )}

      {/* File Explorer */}
      <div
        style={{ width: explorerWidth }}
        className="shrink-0 bg-[#FAFAFA] dark:bg-[#0C0C0E] border-r border-zinc-200/80 dark:border-white/[0.07] flex flex-col"
      >
        <div className="px-3.5 py-3 border-b border-zinc-200/70 dark:border-white/[0.06] space-y-2">
          <div className="flex items-center justify-between">
            <div className="min-w-0">
              <h2 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-1.5">
                <Folder className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                <span className="truncate">{workspaceInfo?.current_name || "Workspace"}</span>
              </h2>
              <p className="text-[10.5px] text-zinc-400 dark:text-zinc-500 truncate mt-0.5 font-mono" title={workspacePath}>
                {workspacePath}
              </p>
            </div>
            <div className="flex items-center gap-0.5 shrink-0">
              <button
                onClick={() => setNewFileModal(true)}
                title="Tạo file mới"
                className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] cursor-pointer"
              >
                <FilePlus className="w-3.5 h-3.5" />
              </button>
              <button
                onClick={onRefreshFiles}
                title="Làm mới"
                className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] cursor-pointer"
              >
                <RefreshCw className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          <button
            onClick={onOpenWorkspaceSwitcher}
            className="w-full py-1.5 px-2.5 rounded-lg bg-white dark:bg-[#131317] hover:bg-zinc-100 dark:hover:bg-[#18181D] border border-zinc-200/90 dark:border-white/[0.08] text-zinc-700 dark:text-zinc-200 text-[11.5px] font-medium flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
          >
            <ArrowLeftRight className="w-3 h-3" />
            Đổi thư mục dự án
          </button>
        </div>

        {newFileModal && (
          <div className="p-2.5 bg-zinc-100/80 dark:bg-white/[0.04] border-b border-zinc-200 dark:border-white/[0.07] space-y-2">
            <input
              type="text"
              value={newFilePath}
              onChange={(e) => setNewFilePath(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleCreateFile()}
              placeholder="vd: docs/notes.md hoặc app.py"
              autoFocus
              className="w-full px-2.5 py-1.5 text-[12px] bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-300 dark:border-white/[0.12] rounded-lg outline-none"
            />
            <div className="flex justify-end gap-1.5">
              <button
                onClick={() => setNewFileModal(false)}
                className="px-2 py-1 text-[11px] text-zinc-500 hover:text-zinc-900 dark:hover:text-white cursor-pointer"
              >
                Hủy
              </button>
              <button
                onClick={handleCreateFile}
                className="px-2.5 py-1 text-[11px] font-semibold bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 rounded-md cursor-pointer"
              >
                Tạo
              </button>
            </div>
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-2 space-y-0.5">
          {files.length === 0 ? (
            <div className="p-6 text-center text-xs text-zinc-400">
              Thư mục trống.
            </div>
          ) : (
            files.map((f) => {
              const active = f.path === selectedPath;
              return (
                <div
                  key={f.path}
                  onClick={() => openFile(f.path)}
                  className={`group px-2.5 py-1.5 rounded-lg flex items-center gap-2 cursor-pointer transition-colors ${
                    active
                      ? "bg-zinc-200/75 dark:bg-white/[0.08] text-zinc-950 dark:text-white"
                      : "hover:bg-zinc-200/40 dark:hover:bg-white/[0.04] text-zinc-700 dark:text-zinc-300"
                  }`}
                >
                  {isDatasetPath(f.path) ? (
                    <FileSpreadsheet className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                  ) : isImagePreviewPath(f.path) ? (
                    <ImageIcon className="w-3.5 h-3.5 text-violet-500 shrink-0" />
                  ) : f.path.toLowerCase().endsWith(".md") || isPdfPath(f.path) || isDocxPath(f.path) ? (
                    <FileText className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                  ) : (
                    <FileCode2 className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="text-[12px] font-medium truncate">{f.path}</div>
                    <div className="text-[10px] font-mono text-zinc-400 dark:text-zinc-500 tabular-nums">
                      {formatBytes(f.size_bytes)}
                    </div>
                  </div>
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      handleDeleteFile(f.path);
                    }}
                    className="opacity-0 group-hover:opacity-100 p-1 rounded text-zinc-400 hover:text-rose-500 cursor-pointer"
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </div>
              );
            })
          )}
        </div>
      </div>

      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Kéo để thay đổi độ rộng cây thư mục"
        aria-valuenow={explorerWidth}
        aria-valuemin={explorerMinWidth}
        aria-valuemax={explorerMaxWidth}
        tabIndex={0}
        title="Kéo hoặc dùng phím mũi tên để thay đổi độ rộng (nhấp đúp hoặc Enter/0 để đặt lại)"
        onPointerDown={startExplorerResize}
        onDoubleClick={resetExplorerSize}
        onKeyDown={handleExplorerKeyDown}
        className={`w-1.5 -ml-[3px] z-10 shrink-0 cursor-col-resize touch-none transition-colors hover:bg-blue-500/40 active:bg-blue-500/60 focus-visible:outline-none focus-visible:bg-blue-500/60 ${
          isExplorerDragging ? "bg-blue-500/60" : ""
        }`}
      />

      {/* Right Split: Editor + Terminal */}
      <div className="flex-1 flex flex-col min-w-0">
        <div className="flex-1 flex flex-col min-h-0 border-b border-zinc-200/80 dark:border-white/[0.07] bg-white dark:bg-[#09090B]">
          <div className="h-11 px-4 border-b border-zinc-200/70 dark:border-white/[0.06] flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-[12.5px] font-mono font-medium text-zinc-800 dark:text-zinc-200 truncate">
                {selectedPath || "Chưa chọn file"}
              </span>
              {dirty && (
                <span className="w-2 h-2 rounded-full bg-amber-500 shrink-0" title="Chưa lưu" />
              )}
            </div>

            {selectedPath && (
              <div className="flex items-center gap-2">
                {canToggleDatasetText && (
                  <div className="flex bg-zinc-100 dark:bg-white/[0.06] p-0.5 rounded-lg">
                    <button
                      onClick={() => setDatasetViewMode("inspector")}
                      className={`px-2 py-0.5 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                        datasetViewMode === "inspector"
                          ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs"
                          : "text-zinc-500"
                      }`}
                    >
                      <Table2 className="w-3 h-3" /> Inspector
                    </button>
                    <button
                      onClick={switchDatasetToText}
                      className={`px-2 py-0.5 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                        datasetViewMode === "text"
                          ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs"
                          : "text-zinc-500"
                      }`}
                    >
                      <Code2 className="w-3 h-3" /> Xem Text
                    </button>
                  </div>
                )}
                {isMarkdown && (
                  <div className="flex bg-zinc-100 dark:bg-white/[0.06] p-0.5 rounded-lg">
                    <button
                      onClick={() => setViewMode("edit")}
                      className={`px-2 py-0.5 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                        viewMode === "edit" ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs" : "text-zinc-500"
                      }`}
                    >
                      <Code2 className="w-3 h-3" /> Code
                    </button>
                    <button
                      onClick={() => setViewMode("preview")}
                      className={`px-2 py-0.5 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                        viewMode === "preview" ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs" : "text-zinc-500"
                      }`}
                    >
                      <Eye className="w-3 h-3" /> Xem
                    </button>
                  </div>
                )}
                {isTextEditable && (
                  <button
                    onClick={handleSave}
                    disabled={saving}
                    className="px-3 py-1 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[11.5px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                  >
                    <Save className="w-3 h-3" />
                    {savedToast ? "Đã lưu" : saving ? "Đang lưu..." : "Lưu"}
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="flex-1 min-h-0 overflow-auto">
            {fileError && (
              <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-xs">
                {fileError}
              </div>
            )}
            {!selectedPath ? (
              <div className="h-full flex items-center justify-center text-zinc-400 text-xs">
                Chọn một file bên trái để xem hoặc chỉnh sửa.
              </div>
            ) : isImagePreview ? (
              <div className="h-full p-6 flex items-center justify-center bg-[#FAFAFA] dark:bg-[#09090B]">
                <img
                  src={rawFileUrl(selectedPath)}
                  alt={selectedPath}
                  className="max-w-full max-h-full object-contain rounded-xl border border-zinc-200/80 dark:border-white/[0.08] shadow-xs"
                />
              </div>
            ) : isPdf ? (
              <iframe
                src={rawFileUrl(selectedPath)}
                title={selectedPath}
                className={`w-full h-full border-0 bg-white ${isResizing ? "pointer-events-none" : ""}`}
              />
            ) : isDocx ? (
              <div className="h-full p-6 flex items-center justify-center">
                <div className="max-w-md w-full p-5 rounded-2xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center shrink-0">
                      <FileText className="w-5 h-5" />
                    </div>
                    <div className="min-w-0">
                      <div className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 truncate">
                        {selectedPath.split("/").pop() || selectedPath}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-500">
                        Word Document (.docx)
                        {selectedFileMeta ? ` · ${formatBytes(selectedFileMeta.size_bytes)}` : ""}
                      </div>
                    </div>
                  </div>
                  <p className="text-[12px] text-zinc-600 dark:text-zinc-400 leading-relaxed">
                    File Word nhị phân không mở trực tiếp dưới dạng văn bản thuần. Bạn có thể yêu cầu{" "}
                    <strong className="text-zinc-900 dark:text-zinc-100">Agent</strong> hoặc lập chỉ mục{" "}
                    <strong className="text-zinc-900 dark:text-zinc-100">Kho tri thức (RAG)</strong> để đọc, trích xuất và tóm tắt nội dung file này.
                  </p>
                  <div className="flex items-center gap-2 pt-1">
                    <a
                      href={rawFileUrl(selectedPath)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-semibold inline-flex items-center gap-1.5"
                    >
                      Tải xuống / Mở file
                    </a>
                  </div>
                </div>
              </div>
            ) : isDataset && datasetViewMode === "inspector" ? (
              <div className="p-5 space-y-5">
                {datasetLoading && (
                  <div className="p-6 text-center text-xs text-zinc-500">
                    Đang phân tích Dataset bằng DuckDB...
                  </div>
                )}

                {datasetError && (
                  <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-xs">
                    {datasetError}
                  </div>
                )}

                {datasetProfile && !datasetLoading && (
                  <>
                    {/* Overview Bar */}
                    <div className="p-3.5 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] flex items-center justify-between gap-3 flex-wrap">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="inline-flex items-center gap-1.5 text-[11px] font-mono font-semibold uppercase px-2 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200/80 dark:border-emerald-500/30">
                          <Database className="w-3 h-3" />
                          {datasetProfile.format}
                        </span>
                        <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100 tabular-nums">
                          {datasetProfile.row_count.toLocaleString()} dòng
                        </span>
                        <span className="text-zinc-300 dark:text-zinc-700">·</span>
                        <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100 tabular-nums">
                          {datasetProfile.column_count} cột
                          {datasetProfile.columns_truncated ? " (đã rút gọn)" : ""}
                        </span>
                        <span className="text-zinc-300 dark:text-zinc-700">·</span>
                        <span className="text-[11.5px] font-mono text-zinc-500 tabular-nums">
                          {formatBytes(datasetProfile.file_size_bytes)}
                        </span>
                      </div>

                      <div className="flex items-center gap-2">
                        {datasetProfile.sheets && datasetProfile.sheets.length > 0 && (
                          <label className="flex items-center gap-1.5 text-[11.5px] text-zinc-600 dark:text-zinc-300">
                            <span>Sheet:</span>
                            <select
                              value={datasetProfile.active_sheet}
                              onChange={(e) => {
                                setSqlResult(null);
                                loadDatasetProfile(selectedPath, e.target.value);
                              }}
                              className="px-2 py-1 rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200 dark:border-white/[0.12] text-[11.5px] font-mono text-zinc-900 dark:text-zinc-100 outline-none"
                            >
                              {datasetProfile.sheets.map((sh) => (
                                <option key={sh} value={sh}>
                                  {sh}
                                </option>
                              ))}
                            </select>
                          </label>
                        )}
                        <button
                          onClick={() =>
                            loadDatasetProfile(selectedPath, datasetProfile.active_sheet || undefined)
                          }
                          className="px-2.5 py-1 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-white dark:bg-[#141418] hover:bg-zinc-100 dark:hover:bg-white/[0.06] text-[11.5px] text-zinc-700 dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                        >
                          <RefreshCw className="w-3 h-3" /> Làm mới
                        </button>
                      </div>
                    </div>

                    {/* Schema & Column Stats */}
                    <div className="space-y-2">
                      <h4 className="text-[12.5px] font-semibold text-zinc-950 dark:text-zinc-100">
                        Schema & Thống kê cột
                      </h4>
                      <div className="overflow-x-auto rounded-xl border border-zinc-200/80 dark:border-white/[0.08]">
                        <table className="w-full text-left border-collapse text-[11.5px]">
                          <thead>
                            <tr className="bg-zinc-50 dark:bg-[#111114] border-b border-zinc-200/80 dark:border-white/[0.07] text-[11px] font-semibold text-zinc-500">
                              <th className="py-2 px-3">Tên cột</th>
                              <th className="py-2 px-3">Kiểu</th>
                              <th className="py-2 px-3">Null%</th>
                              <th className="py-2 px-3">Unique</th>
                              <th className="py-2 px-3">Min / Max / Mean</th>
                              <th className="py-2 px-3">Giá trị phổ biến</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-zinc-200/70 dark:divide-white/[0.06]">
                            {datasetProfile.columns.map((col) => (
                              <tr key={col.name} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02] align-top">
                                <td className="py-2 px-3 font-mono font-semibold text-zinc-900 dark:text-zinc-100 whitespace-nowrap">
                                  {col.name}
                                </td>
                                <td className="py-2 px-3 font-mono text-[11px] text-blue-600 dark:text-blue-400 whitespace-nowrap">
                                  {col.dtype}
                                </td>
                                <td className="py-2 px-3 font-mono tabular-nums text-zinc-600 dark:text-zinc-400 whitespace-nowrap">
                                  {col.null_pct.toFixed(1)}% ({col.null_count})
                                </td>
                                <td className="py-2 px-3 font-mono tabular-nums text-zinc-700 dark:text-zinc-300 whitespace-nowrap">
                                  {col.unique_count.toLocaleString()}
                                </td>
                                <td className="py-2 px-3 font-mono text-[11px] text-zinc-600 dark:text-zinc-400 whitespace-nowrap">
                                  <span>min: {formatCellValue(col.min)}</span>
                                  {" · "}
                                  <span>max: {formatCellValue(col.max)}</span>
                                  {col.mean !== null && col.mean !== undefined && (
                                    <span> · mean: {Number(col.mean).toFixed(2)}</span>
                                  )}
                                </td>
                                <td className="py-2 px-3">
                                  {col.top_values && col.top_values.length > 0 ? (
                                    <div className="flex flex-wrap gap-1">
                                      {col.top_values.slice(0, 4).map((tv, idx) => (
                                        <span
                                          key={idx}
                                          className="px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.05] text-[10.5px] font-mono text-zinc-700 dark:text-zinc-300"
                                        >
                                          {tv.value} ({tv.count})
                                        </span>
                                      ))}
                                    </div>
                                  ) : (
                                    <span className="text-zinc-400">—</span>
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>

                    {/* Sample Rows */}
                    <div className="space-y-2">
                      <h4 className="text-[12.5px] font-semibold text-zinc-950 dark:text-zinc-100">
                        Dữ liệu mẫu ({datasetProfile.sample_rows.length} dòng)
                      </h4>
                      {datasetProfile.sample_rows.length === 0 ? (
                        <div className="p-4 rounded-xl border border-dashed border-zinc-200 dark:border-white/[0.1] text-xs text-zinc-400 text-center">
                          Không có dòng dữ liệu mẫu.
                        </div>
                      ) : (
                        (() => {
                          const sampleCols =
                            datasetProfile.columns.length > 0
                              ? datasetProfile.columns.map((c) => c.name)
                              : Object.keys(datasetProfile.sample_rows[0] || {});
                          return (
                            <div className="overflow-x-auto max-h-72 rounded-xl border border-zinc-200/80 dark:border-white/[0.08]">
                              <table className="w-full text-left border-collapse text-[11.5px]">
                                <thead className="sticky top-0 bg-zinc-50 dark:bg-[#111114]">
                                  <tr className="border-b border-zinc-200/80 dark:border-white/[0.07] text-[11px] font-semibold text-zinc-500">
                                    {sampleCols.map((colName) => (
                                      <th key={colName} className="py-2 px-3 font-mono whitespace-nowrap">
                                        {colName}
                                      </th>
                                    ))}
                                  </tr>
                                </thead>
                                <tbody className="divide-y divide-zinc-200/70 dark:divide-white/[0.06]">
                                  {datasetProfile.sample_rows.map((row, rIdx) => (
                                    <tr key={rIdx} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02]">
                                      {sampleCols.map((colName) => (
                                        <td
                                          key={colName}
                                          className="py-1.5 px-3 font-mono text-zinc-700 dark:text-zinc-300 whitespace-nowrap max-w-[260px] truncate"
                                          title={formatCellValue(row[colName])}
                                        >
                                          {formatCellValue(row[colName])}
                                        </td>
                                      ))}
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          );
                        })()
                      )}
                    </div>

                    {/* Quick DuckDB SQL Query Box */}
                    <div className="p-4 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.08] space-y-3">
                      <div className="flex items-center justify-between gap-2 flex-wrap">
                        <h4 className="text-[12.5px] font-semibold text-zinc-950 dark:text-zinc-100 flex items-center gap-1.5">
                          <Database className="w-3.5 h-3.5 text-emerald-500" />
                          Truy vấn SQL nhanh (DuckDB)
                        </h4>
                        <span className="text-[10.5px] font-mono text-zinc-400">
                          Bảng mặc định: <code>data</code>
                        </span>
                      </div>
                      <div className="flex flex-col sm:flex-row gap-2 items-stretch sm:items-start">
                        <textarea
                          rows={2}
                          value={sqlQuery}
                          onChange={(e) => setSqlQuery(e.target.value)}
                          onKeyDown={(e) => {
                            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                              e.preventDefault();
                              handleRunDatasetSql();
                            }
                          }}
                          spellCheck={false}
                          className="flex-1 px-3 py-2 rounded-lg bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] font-mono text-[12px] outline-none focus:border-zinc-400 dark:focus:border-white/[0.25]"
                        />
                        <button
                          onClick={handleRunDatasetSql}
                          disabled={sqlRunning || !sqlQuery.trim()}
                          className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
                        >
                          <Play className="w-3 h-3 fill-current" />
                          {sqlRunning ? "Đang chạy..." : "Chạy SQL"}
                        </button>
                      </div>

                      {sqlError && (
                        <div className="p-2.5 rounded-lg bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-[11.5px]">
                          {sqlError}
                        </div>
                      )}

                      {sqlResult && (
                        <div className="space-y-2">
                          <div className="flex items-center gap-3 flex-wrap text-[11px] text-zinc-500 font-mono">
                            <span>
                              Hiển thị: <strong className="text-zinc-900 dark:text-zinc-100">{sqlResult.row_count}</strong> /{" "}
                              {sqlResult.total_matched} dòng
                            </span>
                            <span className="tabular-nums">Thời gian: {sqlResult.elapsed_ms} ms</span>
                            {sqlResult.truncated && (
                              <span className="px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300">
                                Đã giới hạn dòng hiển thị
                              </span>
                            )}
                          </div>
                          {sqlResult.rows.length === 0 ? (
                            <div className="p-3 rounded-lg bg-white dark:bg-[#09090B] border border-zinc-200/70 dark:border-white/[0.07] text-xs text-zinc-400 text-center">
                              Truy vấn không trả về dòng nào.
                            </div>
                          ) : (
                            <div className="overflow-x-auto max-h-72 rounded-xl border border-zinc-200/80 dark:border-white/[0.08] bg-white dark:bg-[#09090B]">
                              <table className="w-full text-left border-collapse text-[11.5px]">
                                <thead className="sticky top-0 bg-zinc-50 dark:bg-[#111114]">
                                  <tr className="border-b border-zinc-200/80 dark:border-white/[0.07] text-[11px] font-semibold text-zinc-500">
                                    {sqlResult.columns.map((c) => (
                                      <th key={c} className="py-2 px-3 font-mono whitespace-nowrap">
                                        {c}
                                      </th>
                                    ))}
                                  </tr>
                                </thead>
                                <tbody className="divide-y divide-zinc-200/70 dark:divide-white/[0.06]">
                                  {sqlResult.rows.map((row, idx) => (
                                    <tr key={idx} className="hover:bg-zinc-50/70 dark:hover:bg-white/[0.02]">
                                      {sqlResult.columns.map((c) => (
                                        <td
                                          key={c}
                                          className="py-1.5 px-3 font-mono text-zinc-700 dark:text-zinc-300 whitespace-nowrap max-w-[260px] truncate"
                                          title={formatCellValue(row[c])}
                                        >
                                          {formatCellValue(row[c])}
                                        </td>
                                      ))}
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  </>
                )}
              </div>
            ) : viewMode === "preview" && isMarkdown ? (
              <div className="p-6 max-w-3xl md-prose text-[13.5px] text-zinc-800 dark:text-zinc-200">
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    a: ({ node: _node, ...props }) => (
                      <a {...props} target="_blank" rel="noopener noreferrer" />
                    ),
                  }}
                >
                  {content}
                </ReactMarkdown>
              </div>
            ) : (
              <textarea
                value={content}
                onChange={(e) => {
                  draftVersionRef.current += 1;
                  setContent(e.target.value);
                  setDirty(true);
                }}
                onKeyDown={(e) => {
                  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
                    e.preventDefault();
                    handleSave();
                  }
                }}
                spellCheck={false}
                className="w-full h-full p-4 font-mono text-[12.5px] leading-relaxed text-zinc-800 dark:text-zinc-200 bg-transparent outline-none resize-none"
              />
            )}
          </div>
        </div>

        {/* Obsidian Terminal */}
        {!terminalCollapsed && (
          <div
            role="separator"
            aria-orientation="horizontal"
            aria-label="Kéo để thay đổi chiều cao Terminal"
            aria-valuenow={terminalHeight}
            aria-valuemin={terminalMinHeight}
            aria-valuemax={terminalMaxHeight}
            tabIndex={0}
            title="Kéo hoặc dùng phím mũi tên để thay đổi chiều cao Terminal (nhấp đúp hoặc Enter/0 để đặt lại)"
            onPointerDown={startTerminalResize}
            onDoubleClick={resetTerminalSize}
            onKeyDown={handleTerminalKeyDown}
            className={`h-1.5 -mt-[3px] z-10 shrink-0 cursor-row-resize touch-none transition-colors hover:bg-blue-500/40 active:bg-blue-500/60 focus-visible:outline-none focus-visible:bg-blue-500/60 ${
              isTerminalDragging ? "bg-blue-500/60" : ""
            }`}
          />
        )}
        <div
          style={terminalCollapsed ? undefined : { height: terminalHeight }}
          className={`${
            terminalCollapsed ? "h-9" : ""
          } shrink-0 bg-[#0A0A0D] text-zinc-200 flex flex-col`}
        >
          <div
            className={`h-9 px-3.5 bg-[#101014] ${
              terminalCollapsed ? "" : "border-b border-white/[0.06]"
            } flex items-center justify-between text-[11px] shrink-0`}
          >
            <div className="flex items-center gap-2 min-w-0">
              <TerminalIcon className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
              <span className="font-semibold text-zinc-200 shrink-0">Terminal</span>
              <span
                className={`w-1.5 h-1.5 rounded-full shrink-0 ${termConnected ? "bg-emerald-400" : "bg-rose-500"}`}
                title={termConnected ? "Đã kết nối" : "Mất kết nối"}
              />
              {!termConnected && (
                <button
                  onClick={() => connectTermRef.current?.(true)}
                  className="px-2 py-0.5 rounded bg-amber-500/15 hover:bg-amber-500/25 text-amber-300 border border-amber-500/25 text-[10px] font-medium flex items-center gap-1 cursor-pointer shrink-0"
                >
                  <RefreshCw className="w-2.5 h-2.5" /> Kết nối lại
                </button>
              )}
              <button
                onClick={onOpenWorkspaceSwitcher}
                className={`px-1.5 py-0.5 rounded text-[10px] font-medium flex items-center gap-1 shrink-0 cursor-pointer ${
                  workspaceInfo?.terminal_unrestricted
                    ? "bg-amber-500/15 text-amber-300 border border-amber-500/25"
                    : "bg-white/[0.06] text-zinc-300 border border-white/[0.08]"
                }`}
              >
                {workspaceInfo?.terminal_unrestricted ? (
                  <>
                    <Unlock className="w-2.5 h-2.5" /> Full PC
                  </>
                ) : (
                  <>
                    <Lock className="w-2.5 h-2.5" /> Dự án
                  </>
                )}
              </button>
              <span className="text-zinc-500 font-mono truncate">
                {workspaceInfo?.terminal_unrestricted
                  ? termCwd
                  : `${workspaceInfo?.current_name || "workspace"}/${termCwd === "." ? "" : termCwd}`}
              </span>
            </div>

            <div className="flex items-center gap-1.5">
              {["dir", "git status", "python --version"].map((quick) => (
                <button
                  key={quick}
                  onClick={() => runCommand(quick)}
                  className="px-2 py-0.5 rounded bg-white/[0.05] hover:bg-white/[0.1] text-zinc-300 font-mono text-[10.5px] cursor-pointer"
                >
                  {quick}
                </button>
              ))}
              <button
                onClick={killCommand}
                className="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 text-[10.5px] flex items-center gap-1 cursor-pointer"
              >
                <Square className="w-2 h-2 fill-current" /> Dừng
              </button>
              <button
                onClick={() => setTermLines([])}
                className="px-2 py-0.5 rounded bg-white/[0.05] hover:bg-white/[0.1] text-zinc-400 text-[10.5px] cursor-pointer"
              >
                Clear
              </button>
              <button
                type="button"
                onClick={() => setTerminalCollapsed((prev) => !prev)}
                title={terminalCollapsed ? "Mở rộng Terminal" : "Thu gọn Terminal"}
                className="p-1 rounded bg-white/[0.05] hover:bg-white/[0.12] text-zinc-300 hover:text-white cursor-pointer"
              >
                {terminalCollapsed ? (
                  <ChevronUp className="w-3.5 h-3.5" />
                ) : (
                  <ChevronDown className="w-3.5 h-3.5" />
                )}
              </button>
            </div>
          </div>

          {!terminalCollapsed && (
            <>
              <div className="flex-1 overflow-y-auto px-3.5 py-2 font-mono text-[11.5px] leading-relaxed space-y-0.5">
                {termLines.map((line) => (
                  <pre
                    key={line.id}
                    className={`whitespace-pre-wrap break-words font-mono ${
                      line.type === "cmd"
                        ? "text-zinc-100 font-semibold mt-1"
                        : line.type === "stderr"
                        ? "text-rose-400"
                        : line.type === "info"
                        ? "text-zinc-500"
                        : "text-zinc-300"
                    }`}
                  >
                    {line.text}
                  </pre>
                ))}
                <div ref={termEndRef} />
              </div>

              <div className="px-3.5 py-2 border-t border-white/[0.06] flex items-center gap-2">
                <span className="font-mono text-[12px] text-emerald-400 shrink-0">$</span>
                <input
                  type="text"
                  value={termInput}
                  onChange={(e) => setTermInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      runCommand();
                    } else if (e.key === "ArrowUp" && termHistory.length > 0) {
                      e.preventDefault();
                      const next = Math.min(histIdx + 1, termHistory.length - 1);
                      setHistIdx(next);
                      setTermInput(termHistory[next]);
                    } else if (e.key === "ArrowDown") {
                      e.preventDefault();
                      const next = histIdx - 1;
                      if (next < 0) {
                        setHistIdx(-1);
                        setTermInput("");
                      } else {
                        setHistIdx(next);
                        setTermInput(termHistory[next]);
                      }
                    }
                  }}
                  placeholder="Nhập lệnh PowerShell / Python / Node / Git..."
                  className="flex-1 bg-transparent font-mono text-[12px] text-zinc-100 placeholder:text-zinc-600 outline-none"
                />
                <button
                  onClick={() => runCommand()}
                  className="px-2.5 py-1 rounded-md bg-zinc-100 hover:bg-white text-zinc-950 text-[11px] font-semibold flex items-center gap-1 cursor-pointer"
                >
                  <Play className="w-2.5 h-2.5 fill-current" /> Chạy
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
