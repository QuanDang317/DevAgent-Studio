import {
  Activity,
  FolderKanban,
  GitPullRequest,
  MessageSquare,
  Moon,
  Settings,
  Sun,
  TerminalSquare,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ensureSessionToken, wsUrl } from "./api";
import { useResizablePane } from "./hooks/useResizablePane";
import { ArtifactDrawer } from "./components/ArtifactDrawer";
import { BrandLogo } from "./components/BrandMark";
import { ChatArea } from "./components/ChatArea";
import { KanbanPanel } from "./components/KanbanPanel";
import { QuotaPanel } from "./components/QuotaPanel";
import { RunCenterPanel } from "./components/RunCenterPanel";
import { SettingsModal } from "./components/SettingsModal";
import { Sidebar } from "./components/Sidebar";
import { WorkspacePanel } from "./components/WorkspacePanel";
import { WorkspaceSwitcherModal } from "./components/WorkspaceSwitcherModal";
import type {
  Agent,
  AppSettings,
  ArtifactRef,
  BackgroundJobItem,
  Channel,
  ChatMessage,
  JobItem,
  ModelCatalogItem,
  ProviderStatus,
  TaskItem,
  TypingState,
  UsageSummary,
  WorkflowType,
  WorkspaceFile,
  WorkspaceInfo,
} from "./types";

type NavTab = "chat" | "runs" | "kanban" | "workspace" | "quota";

export default function App() {
  const [nav, setNav] = useState<NavTab>("chat");
  const [agents, setAgents] = useState<Agent[]>([]);
  const [channels, setChannels] = useState<Channel[]>([]);
  const [activeChannelId, setActiveChannelId] = useState<string>("team-general");
  const [messagesByChannel, setMessagesByChannel] = useState<Record<string, ChatMessage[]>>({});
  const [typingMap, setTypingMap] = useState<Record<string, TypingState>>({});
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [runs, setRuns] = useState<JobItem[]>([]);
  const [bgJobs, setBgJobs] = useState<BackgroundJobItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [files, setFiles] = useState<WorkspaceFile[]>([]);
  const [workspacePath, setWorkspacePath] = useState<string>("");
  const [workspaceInfo, setWorkspaceInfo] = useState<WorkspaceInfo | null>(null);
  const [workspaceModalOpen, setWorkspaceModalOpen] = useState(false);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [models, setModels] = useState<ModelCatalogItem[]>([]);
  const [providers, setProviders] = useState<ProviderStatus | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [coreLoaded, setCoreLoaded] = useState(false);

  const [openArtifact, setOpenArtifact] = useState<ArtifactRef | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<"keys" | "agents" | "general">("keys");
  const {
    size: sidebarWidth,
    minSize: sidebarMinWidth,
    maxSize: sidebarMaxWidth,
    isDragging: isSidebarDragging,
    startResize: startSidebarResize,
    resetSize: resetSidebarSize,
    handleKeyDown: handleSidebarKeyDown,
  } = useResizablePane({
    storageKey: "crew_studio_sidebar_width",
    defaultSize: 260,
    minSize: 210,
    maxSize: 400,
    direction: "horizontal",
  });
  const [theme, setTheme] = useState<"light" | "dark">(() =>
    document.documentElement.classList.contains("dark") ? "dark" : "light"
  );

  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.classList.toggle("dark", next === "dark");
    try {
      localStorage.setItem("team_ai_theme", next);
    } catch {
      // ignore
    }
  };

  const activeChannelRef = useRef(activeChannelId);
  activeChannelRef.current = activeChannelId;
  const messagesByChannelRef = useRef(messagesByChannel);
  messagesByChannelRef.current = messagesByChannel;
  const latestChannelReqRef = useRef(0);
  const backendErrorRef = useRef<string | null>(backendError);
  backendErrorRef.current = backendError;

  const refreshCore = useCallback(async () => {
    const [agRes, chRes, tRes, fRes, uRes, mRes, sRes, wRes, rRes, bgRes] = await Promise.allSettled([
      api.getAgents(),
      api.getChannels(),
      api.getTasks(),
      api.getFiles(),
      api.getUsage(),
      api.getModels(),
      api.getSettings(),
      api.getWorkspace(),
      api.getRuns(),
      api.getBgJobs(),
    ]);
    const allCoreFailed =
      agRes.status === "rejected" &&
      chRes.status === "rejected" &&
      sRes.status === "rejected";
    if (allCoreFailed) {
      setBackendError("Không kết nối được tới backend. Hãy kiểm tra dịch vụ đã chạy chưa.");
      return;
    }

    setBackendError(null);
    setCoreLoaded(true);
    if (agRes.status === "fulfilled") setAgents(agRes.value.agents);
    if (chRes.status === "fulfilled") setChannels(chRes.value.channels);
    if (tRes.status === "fulfilled") setTasks(tRes.value.tasks);
    if (fRes.status === "fulfilled") {
      setFiles(fRes.value.files);
      setWorkspacePath(fRes.value.workspace);
    }
    if (uRes.status === "fulfilled") setUsage(uRes.value);
    if (mRes.status === "fulfilled") setModels(mRes.value.models);
    if (sRes.status === "fulfilled") {
      setProviders(sRes.value.providers);
      setSettings(sRes.value.settings);
    }
    if (wRes.status === "fulfilled") setWorkspaceInfo(wRes.value);
    if (rRes.status === "fulfilled") setRuns(rRes.value.runs);
    if (bgRes.status === "fulfilled") setBgJobs(bgRes.value.jobs);
  }, []);

  const loadChannelMessages = useCallback(async (cid: string) => {
    const reqSeq = ++latestChannelReqRef.current;
    const knownIdsBeforeFetch = new Set((messagesByChannelRef.current[cid] || []).map((m) => m.id));
    try {
      const res = await api.getMessages(cid);
      if (reqSeq !== latestChannelReqRef.current || activeChannelRef.current !== cid) {
        return;
      }
      setMessagesByChannel((prev) => {
        const existing = prev[cid] || [];
        const seen = new Set(res.messages.map((m) => m.id));
        const extraWs = existing.filter((m) => !seen.has(m.id) && !knownIdsBeforeFetch.has(m.id));
        return { ...prev, [cid]: [...res.messages, ...extraWs] };
      });
    } catch {
      // ignore transient channel fetch error
    }
  }, []);

  useEffect(() => {
    refreshCore();
  }, [refreshCore]);

  useEffect(() => {
    if (activeChannelId) {
      loadChannelMessages(activeChannelId);
    }
  }, [activeChannelId, loadChannelMessages]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let pingTimer: ReturnType<typeof setInterval> | null = null;
    let hasConnectedOnce = false;
    let attempt = 0;

    const scheduleReconnect = () => {
      if (!alive || timer) return;
      const delay = Math.min(1000 * Math.pow(2, attempt), 10000);
      attempt += 1;
      timer = setTimeout(() => {
        timer = null;
        connect(true);
      }, delay);
    };

    const connect = async (forceRefreshToken = false) => {
      if (!alive) return;
      const token = await ensureSessionToken(forceRefreshToken || hasConnectedOnce);
      if (!alive) return;
      if (!token) {
        scheduleReconnect();
        return;
      }

      ws = new WebSocket(wsUrl("/ws/events", token));

      ws.onopen = () => {
        attempt = 0;
        const hadBackendError = Boolean(backendErrorRef.current);
        setBackendError(null);
        if (hasConnectedOnce || hadBackendError) {
          // Resync full state after reconnect so missed events / stale typing states are reconciled
          setTypingMap({});
          refreshCore().catch(() => {});
          if (activeChannelRef.current) {
            loadChannelMessages(activeChannelRef.current).catch(() => {});
          }
        }
        hasConnectedOnce = true;

        if (pingTimer) clearInterval(pingTimer);
        pingTimer = setInterval(() => {
          if (ws?.readyState === WebSocket.OPEN) ws.send("ping");
        }, 25000);
      };

      ws.onmessage = (ev) => {
        if (ev.data === "pong") return;
        try {
          const event = JSON.parse(ev.data);
          const { type, payload } = event;

          if (type === "message") {
            const msg = payload as ChatMessage;
            setMessagesByChannel((prev) => {
              const existing = prev[msg.channel_id] || [];
              if (existing.some((m) => m.id === msg.id)) return prev;
              return { ...prev, [msg.channel_id]: [...existing, msg] };
            });
            setChannels((prev) =>
              prev.map((c) =>
                c.id === msg.channel_id
                  ? {
                      ...c,
                      last_message: msg.content,
                      last_sender: msg.sender_name,
                      last_message_at: msg.created_at,
                    }
                  : c
              )
            );
          } else if (type === "typing") {
            const t = payload as TypingState;
            setTypingMap((prev) => ({ ...prev, [t.channel_id]: t }));
          } else if (type === "usage_updated") {
            setUsage(payload as UsageSummary);
          } else if (type === "task_updated") {
            const task = payload as TaskItem;
            setTasks((prev) => {
              const exists = prev.some((x) => x.id === task.id);
              return exists ? prev.map((x) => (x.id === task.id ? task : x)) : [task, ...prev];
            });
          } else if (type === "task_deleted") {
            setTasks((prev) => prev.filter((x) => x.id !== payload.id));
          } else if (type === "job_updated") {
            const job = payload as JobItem;
            setRuns((prev) => {
              const exists = prev.some((x) => x.id === job.id);
              return exists ? prev.map((x) => (x.id === job.id ? job : x)) : [job, ...prev];
            });
          } else if (type === "bg_job_updated") {
            const bgJob = payload as BackgroundJobItem;
            setBgJobs((prev) => {
              const exists = prev.some((x) => x.id === bgJob.id);
              return exists ? prev.map((x) => (x.id === bgJob.id ? bgJob : x)) : [bgJob, ...prev];
            });
          } else if (type === "files_updated") {
            api
              .getFiles()
              .then((r) => {
                setFiles(r.files);
                setWorkspacePath(r.workspace);
              })
              .catch(() => {});
          } else if (type === "workspace_changed") {
            const info = payload as WorkspaceInfo;
            setWorkspaceInfo(info);
            setWorkspacePath(info.current);
            api
              .getFiles()
              .then((r) => {
                setFiles(r.files);
                setWorkspacePath(r.workspace);
              })
              .catch(() => {});
          } else if (type === "agents_updated") {
            setAgents(payload.agents);
            setChannels(payload.channels);
          } else if (type === "settings_updated") {
            setSettings(payload);
          } else if (type === "providers_updated") {
            setProviders(payload);
          } else if (type === "channel_cleared") {
            setMessagesByChannel((prev) => ({ ...prev, [payload.channel_id]: [] }));
          }
        } catch {
          // ignore
        }
      };

      ws.onclose = () => {
        if (pingTimer) {
          clearInterval(pingTimer);
          pingTimer = null;
        }
        scheduleReconnect();
      };
    };

    connect(false);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      if (pingTimer) clearInterval(pingTimer);
      if (ws) {
        ws.onclose = null;
        ws.close();
      }
    };
  }, [refreshCore, loadChannelMessages]);

  const needsYouCount = tasks.filter((t) => t.status === "needs_you").length;
  const attentionRunsCount = runs.filter(
    (r) => r.status === "waiting_human" || r.status === "ready_to_merge"
  ).length;
  const activeChannel = channels.find((c) => c.id === activeChannelId);
  const activeChannelRun = runs.find(
    (r) =>
      r.channel_id === activeChannelId &&
      (r.status === "waiting_human" || r.status === "ready_to_merge")
  );

  const openSettings = (tab: "keys" | "agents" | "general" = "keys") => {
    setSettingsTab(tab);
    setSettingsOpen(true);
  };

  const handleSendMessage = useCallback(
    async (
      text: string,
      workflowType: WorkflowType,
      useWorktree: boolean,
      attachments?: ArtifactRef[]
    ) => {
      await api.sendMessage(activeChannelId, text, settings?.user_name, workflowType, useWorktree, attachments);
    },
    [activeChannelId, settings?.user_name]
  );

  const handleApproveRun = useCallback(
    async (runId: string, decision: "approve" | "reject", answer?: string) => {
      await api.approveRun(runId, decision, answer);
      api
        .getRuns()
        .then((r) => setRuns(r.runs))
        .catch(() => {});
    },
    []
  );

  const navBtnCls = (active: boolean) =>
    `relative w-9 h-9 rounded-lg flex items-center justify-center transition-all cursor-pointer ${
      active
        ? "bg-white dark:bg-white/[0.1] text-zinc-950 dark:text-white shadow-2xs ring-1 ring-zinc-200/90 dark:ring-white/[0.08]"
        : "text-zinc-500 dark:text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200 hover:bg-zinc-200/50 dark:hover:bg-white/[0.05]"
    }`;

  return (
    <div className="h-screen w-screen flex overflow-hidden bg-[#FAFAFA] dark:bg-[#09090B] transition-colors">
      {/* Architectural Navigation Rail */}
      <nav className="w-[58px] shrink-0 bg-[#F4F4F5] dark:bg-[#09090B] border-r border-zinc-200/80 dark:border-white/[0.07] flex flex-col items-center py-3.5 justify-between select-none">
        <div className="flex flex-col items-center gap-2">
          <div className="mb-3" title="Crew Studio">
            <BrandLogo size={32} />
          </div>

          <button onClick={() => setNav("chat")} title="Hội thoại" className={navBtnCls(nav === "chat")}>
            <MessageSquare className="w-[17px] h-[17px]" strokeWidth={1.85} />
          </button>

          <button onClick={() => setNav("runs")} title="Run Center & Duyệt Diff" className={navBtnCls(nav === "runs")}>
            <GitPullRequest className="w-[17px] h-[17px]" strokeWidth={1.85} />
            {attentionRunsCount > 0 && (
              <span className="absolute -top-1 -right-1 min-w-[16px] h-[16px] px-1 rounded-full bg-emerald-500 text-white text-[9.5px] font-bold flex items-center justify-center tabular-nums">
                {attentionRunsCount}
              </span>
            )}
          </button>

          <button onClick={() => setNav("kanban")} title="Bảng công việc" className={navBtnCls(nav === "kanban")}>
            <FolderKanban className="w-[17px] h-[17px]" strokeWidth={1.85} />
            {needsYouCount > 0 && (
              <span className="absolute -top-1 -right-1 min-w-[16px] h-[16px] px-1 rounded-full bg-amber-500 text-white text-[9.5px] font-bold flex items-center justify-center tabular-nums">
                {needsYouCount}
              </span>
            )}
          </button>

          <button onClick={() => setNav("workspace")} title="Workspace & Terminal" className={navBtnCls(nav === "workspace")}>
            <TerminalSquare className="w-[17px] h-[17px]" strokeWidth={1.85} />
          </button>

          <button onClick={() => setNav("quota")} title="Quota & Hiệu suất" className={navBtnCls(nav === "quota")}>
            <Activity className="w-[17px] h-[17px]" strokeWidth={1.85} />
            {settings?.paused && (
              <span className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-rose-500 ring-2 ring-[#F4F4F5] dark:ring-[#09090B]" />
            )}
          </button>
        </div>

        <div className="flex flex-col items-center gap-1.5">
          <button
            onClick={toggleTheme}
            title={theme === "dark" ? "Chuyển sang nền sáng" : "Chuyển sang nền tối"}
            className="w-9 h-9 rounded-lg text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] flex items-center justify-center transition-colors cursor-pointer"
          >
            {theme === "dark" ? <Sun className="w-[17px] h-[17px]" strokeWidth={1.85} /> : <Moon className="w-[17px] h-[17px]" strokeWidth={1.85} />}
          </button>
          <button
            onClick={() => openSettings("keys")}
            title="Cài đặt hệ thống"
            className="w-9 h-9 rounded-lg text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] flex items-center justify-center transition-colors cursor-pointer"
          >
            <Settings className="w-[17px] h-[17px]" strokeWidth={1.85} />
          </button>
        </div>
      </nav>

      {/* Main Content */}
      <main className="flex-1 flex min-w-0 h-full">
        {nav === "chat" && (
          <>
            <Sidebar
              channels={channels}
              agents={agents}
              activeChannelId={activeChannelId}
              typingMap={typingMap}
              providers={providers}
              settings={settings}
              workspaceInfo={workspaceInfo}
              backendError={backendError}
              coreLoaded={coreLoaded}
              width={sidebarWidth}
              onSelectChannel={setActiveChannelId}
              onOpenSettings={openSettings}
              onOpenWorkspaceSwitcher={() => setWorkspaceModalOpen(true)}
              onRetryConnection={refreshCore}
            />
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Kéo để thay đổi độ rộng thanh kênh chat"
              aria-valuenow={sidebarWidth}
              aria-valuemin={sidebarMinWidth}
              aria-valuemax={sidebarMaxWidth}
              tabIndex={0}
              title="Kéo hoặc dùng phím mũi tên để thay đổi độ rộng (nhấp đúp hoặc Enter/0 để đặt lại)"
              onPointerDown={startSidebarResize}
              onDoubleClick={resetSidebarSize}
              onKeyDown={handleSidebarKeyDown}
              className={`w-1.5 -ml-[3px] z-10 shrink-0 cursor-col-resize touch-none transition-colors hover:bg-blue-500/40 active:bg-blue-500/60 focus-visible:outline-none focus-visible:bg-blue-500/60 ${
                isSidebarDragging ? "bg-blue-500/60" : ""
              }`}
            />
            {isSidebarDragging && <div className="fixed inset-0 z-[70] cursor-col-resize" />}
            <ChatArea
              channel={activeChannel}
              agents={agents}
              messages={messagesByChannel[activeChannelId] || []}
              typing={typingMap[activeChannelId]}
              activeChannelRun={activeChannelRun}
              workspaceInfo={workspaceInfo}
              onSend={handleSendMessage}
              onStop={async () => {
                await api.stopChannel(activeChannelId);
              }}
              onClear={async () => {
                await api.clearMessages(activeChannelId);
              }}
              onOpenArtifact={(art) => setOpenArtifact(art)}
              onApproveRun={handleApproveRun}
              onOpenRunCenter={(runId) => {
                setSelectedRunId(runId);
                setNav("runs");
              }}
            />
          </>
        )}

        {nav === "runs" && (
          <RunCenterPanel
            runs={runs}
            agents={agents}
            workspaceInfo={workspaceInfo}
            selectedRunId={selectedRunId}
            activeChannelId={activeChannelId}
            bgJobs={bgJobs}
            onSelectRun={setSelectedRunId}
            onSwitchToChat={() => setNav("chat")}
            onRefreshRuns={() =>
              api
                .getRuns()
                .then((r) => setRuns(r.runs))
                .catch(() => {})
            }
            onRefreshBgJobs={() =>
              api
                .getBgJobs()
                .then((r) => setBgJobs(r.jobs))
                .catch(() => {})
            }
            onRefreshFiles={() =>
              api
                .getFiles()
                .then((r) => {
                  setFiles(r.files);
                  setWorkspacePath(r.workspace);
                })
                .catch(() => {})
            }
            onWorkspaceUpdated={(info) => {
              setWorkspaceInfo(info);
              setWorkspacePath(info.current);
            }}
            onOpenArtifact={(art) => setOpenArtifact(art)}
          />
        )}

        {nav === "kanban" && (
          <KanbanPanel
            tasks={tasks}
            agents={agents}
            onRefresh={() =>
              api
                .getTasks()
                .then((r) => setTasks(r.tasks))
                .catch(() => {})
            }
          />
        )}

        {nav === "workspace" && (
          <WorkspacePanel
            files={files}
            workspacePath={workspacePath}
            workspaceInfo={workspaceInfo}
            onRefreshFiles={() =>
              api
                .getFiles()
                .then((r) => {
                  setFiles(r.files);
                  setWorkspacePath(r.workspace);
                })
                .catch(() => {})
            }
            onOpenWorkspaceSwitcher={() => setWorkspaceModalOpen(true)}
          />
        )}

        {nav === "quota" && (
          <QuotaPanel
            usage={usage}
            settings={settings}
            onRefresh={refreshCore}
            onOpenSettings={openSettings}
          />
        )}
      </main>

      <ArtifactDrawer
        artifact={openArtifact}
        onClose={() => setOpenArtifact(null)}
        onSaved={() =>
          api
            .getFiles()
            .then((r) => setFiles(r.files))
            .catch(() => {})
        }
      />

      {settingsOpen && (
        <SettingsModal
          initialTab={settingsTab}
          agents={agents}
          models={models}
          providers={providers}
          settings={settings}
          onClose={() => setSettingsOpen(false)}
          onUpdated={refreshCore}
        />
      )}

      {workspaceModalOpen && (
        <WorkspaceSwitcherModal
          workspaceInfo={workspaceInfo}
          onClose={() => setWorkspaceModalOpen(false)}
          onChanged={(info) => {
            setWorkspaceInfo(info);
            setWorkspacePath(info.current);
            api
              .getFiles()
              .then((r) => {
                setFiles(r.files);
                setWorkspacePath(r.workspace);
              })
              .catch(() => {});
          }}
        />
      )}
    </div>
  );
}
