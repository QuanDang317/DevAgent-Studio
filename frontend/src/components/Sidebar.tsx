import {
  AlertTriangle,
  ChevronRight,
  Folder,
  Hash,
  KeyRound,
  PlayCircle,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import { useState } from "react";
import { formatTime } from "../api";
import type { Agent, AppSettings, Channel, ProviderStatus, TypingState, WorkspaceInfo } from "../types";
import { AgentAvatar } from "./BrandMark";

interface SidebarProps {
  channels: Channel[];
  agents: Agent[];
  activeChannelId: string;
  typingMap: Record<string, TypingState>;
  providers: ProviderStatus | null;
  settings: AppSettings | null;
  workspaceInfo: WorkspaceInfo | null;
  backendError?: string | null;
  coreLoaded?: boolean;
  width?: number;
  onSelectChannel: (id: string) => void;
  onOpenSettings: (tab?: "keys" | "agents" | "general") => void;
  onOpenWorkspaceSwitcher: () => void;
  onRetryConnection?: () => void;
}

export function Sidebar({
  channels,
  agents,
  activeChannelId,
  typingMap,
  providers,
  settings,
  workspaceInfo,
  backendError = null,
  coreLoaded = true,
  width,
  onSelectChannel,
  onOpenSettings,
  onOpenWorkspaceSwitcher,
  onRetryConnection,
}: SidebarProps) {
  const [query, setQuery] = useState("");
  const agentMap = new Map(agents.map((a) => [a.id, a]));

  const hasAnyKey =
    providers &&
    (providers.gemini.configured || providers.groq.configured || providers.openrouter.configured);

  const filtered = channels.filter((c) => {
    if (!query.trim()) return true;
    const q = query.toLowerCase();
    const ag = c.agent_id ? agentMap.get(c.agent_id) : null;
    return (
      c.name.toLowerCase().includes(q) ||
      c.description.toLowerCase().includes(q) ||
      (ag && (ag.name.toLowerCase().includes(q) || ag.role_title.toLowerCase().includes(q)))
    );
  });

  const groupChannels = filtered.filter((c) => c.type === "group");
  const dmChannels = filtered.filter((c) => c.type === "dm");
  const activeCount = agents.filter((a) => a.is_active).length;

  return (
    <aside
      style={{ width: width ?? 260 }}
      className="shrink-0 bg-[#FAFAFA] dark:bg-[#0C0C0E] border-r border-zinc-200/80 dark:border-white/[0.07] flex flex-col h-full select-none transition-colors"
    >
      {/* Top Workspace Header */}
      <div className="px-3.5 pt-3.5 pb-3 border-b border-zinc-200/70 dark:border-white/[0.06] space-y-2.5">
        <div className="flex items-center justify-between px-0.5">
          <div>
            <h1 className="text-[14px] font-semibold text-zinc-950 dark:text-zinc-100 tracking-tight">
              Crew Studio
            </h1>
            <p className="text-[11px] text-zinc-500 flex items-center gap-1.5 mt-0.5">
              {backendError ? (
                <>
                  <span className="w-1.5 h-1.5 rounded-full bg-rose-500 inline-block shrink-0" />
                  <span className="text-rose-600 dark:text-rose-400">Mất kết nối backend</span>
                </>
              ) : !coreLoaded ? (
                <>
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse inline-block shrink-0" />
                  <span>Đang kết nối...</span>
                </>
              ) : (
                <>
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 inline-block shrink-0" />
                  <span>{activeCount} thành viên sẵn sàng</span>
                </>
              )}
            </p>
          </div>
          <button
            onClick={() => onOpenSettings("agents")}
            title="Quản lý đội ngũ"
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] transition-colors cursor-pointer"
          >
            <SlidersHorizontal className="w-4 h-4" strokeWidth={1.8} />
          </button>
        </div>

        {/* Active Project Bar */}
        {workspaceInfo && (
          <button
            onClick={onOpenWorkspaceSwitcher}
            title={workspaceInfo.current}
            className="w-full px-2.5 py-2 rounded-lg bg-white dark:bg-[#131316] hover:bg-zinc-50 dark:hover:bg-[#18181C] border border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between gap-2 transition-colors cursor-pointer group"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Folder className="w-3.5 h-3.5 text-zinc-400 group-hover:text-zinc-700 dark:group-hover:text-zinc-200 shrink-0" />
              <span className="text-[12px] font-medium text-zinc-800 dark:text-zinc-200 truncate">
                {workspaceInfo.current_name}
              </span>
            </div>
            <ChevronRight className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
          </button>
        )}

        {/* Backend Unreachable Banner */}
        {backendError && (
          <button
            onClick={() => onRetryConnection?.()}
            title={backendError}
            className="w-full px-2.5 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/10 border border-rose-200/80 dark:border-rose-500/25 hover:bg-rose-100/80 dark:hover:bg-rose-500/15 text-left flex items-center gap-2 transition-colors cursor-pointer"
          >
            <AlertTriangle className="w-3.5 h-3.5 text-rose-600 dark:text-rose-400 shrink-0" />
            <span className="text-[11.5px] font-medium text-rose-800 dark:text-rose-200 truncate">
              Không kết nối được backend • Thử lại
            </span>
          </button>
        )}

        {/* API Key / Demo Banner */}
        {coreLoaded && !backendError && providers !== null && !hasAnyKey && !settings?.demo_mode && (
          <button
            onClick={() => onOpenSettings("keys")}
            className="w-full px-2.5 py-2 rounded-lg bg-amber-50 dark:bg-amber-500/10 border border-amber-200/80 dark:border-amber-500/25 text-left flex items-center gap-2 transition-colors cursor-pointer"
          >
            <KeyRound className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 shrink-0" />
            <span className="text-[11.5px] font-medium text-amber-900 dark:text-amber-200 truncate">
              Cần cấu hình API Key
            </span>
          </button>
        )}

        {coreLoaded && !backendError && settings?.demo_mode && (
          <button
            onClick={() => onOpenSettings("keys")}
            className="w-full px-2.5 py-2 rounded-lg bg-zinc-100 dark:bg-white/[0.05] border border-zinc-200 dark:border-white/[0.08] text-left flex items-center gap-2 transition-colors cursor-pointer"
          >
            <PlayCircle className="w-3.5 h-3.5 text-zinc-600 dark:text-zinc-300 shrink-0" />
            <span className="text-[11.5px] font-medium text-zinc-700 dark:text-zinc-300 truncate">
              Chế độ Demo • Bấm nhập Key
            </span>
          </button>
        )}

        {/* Search */}
        <div className="relative">
          <Search className="w-3.5 h-3.5 text-zinc-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Tìm kênh hoặc thành viên..."
            className="w-full pl-8 pr-2.5 py-1.5 text-[12px] bg-zinc-200/50 dark:bg-white/[0.04] focus:bg-white dark:focus:bg-[#131316] text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 dark:placeholder:text-zinc-500 border border-transparent focus:border-zinc-300 dark:focus:border-white/[0.14] rounded-lg outline-none transition-all"
          />
        </div>
      </div>

      {/* Channels & DMs */}
      <div className="flex-1 overflow-y-auto px-2 py-2.5 space-y-4">
        {groupChannels.length > 0 && (
          <div>
            <div className="px-2 mb-1 text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400 dark:text-zinc-500">
              Kênh nhóm
            </div>
            <div className="space-y-0.5">
              {groupChannels.map((ch) => {
                const active = ch.id === activeChannelId;
                const typing = typingMap[ch.id];
                return (
                  <button
                    key={ch.id}
                    onClick={() => onSelectChannel(ch.id)}
                    className={`w-full text-left px-2.5 py-2 rounded-lg flex items-center gap-2.5 transition-colors cursor-pointer ${
                      active
                        ? "bg-zinc-200/75 dark:bg-white/[0.08] text-zinc-950 dark:text-white"
                        : "hover:bg-zinc-200/40 dark:hover:bg-white/[0.04] text-zinc-700 dark:text-zinc-300"
                    }`}
                  >
                    <div className="w-8 h-8 rounded-[10px] bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center shrink-0">
                      <Hash className="w-4 h-4" strokeWidth={2.2} />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-1">
                        <span className="text-[13px] font-medium truncate">
                          {ch.name.replace(" — Team AI", "")}
                        </span>
                        <span className="text-[10px] text-zinc-400 dark:text-zinc-500 tabular-nums shrink-0">
                          {formatTime(ch.last_message_at)}
                        </span>
                      </div>
                      <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400 truncate mt-0.5">
                        {typing?.agent ? (
                          <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                            {typing.agent.name} đang xử lý...
                          </span>
                        ) : ch.last_message ? (
                          <>
                            {ch.last_sender ? <span className="text-zinc-600 dark:text-zinc-300">{ch.last_sender}: </span> : null}
                            {ch.last_message.replace(/[#*`]/g, "")}
                          </>
                        ) : (
                          ch.description
                        )}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {dmChannels.length > 0 && (
          <div>
            <div className="px-2 mb-1 flex items-center justify-between text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400 dark:text-zinc-500">
              <span>Trực tiếp (1-1)</span>
              <span className="font-normal normal-case">{dmChannels.length}</span>
            </div>
            <div className="space-y-0.5">
              {dmChannels.map((ch) => {
                const ag = ch.agent_id ? agentMap.get(ch.agent_id) : undefined;
                const active = ch.id === activeChannelId;
                const typing = typingMap[ch.id];
                const status = typing?.agent ? "busy" : ag?.is_active ? "online" : "offline";
                return (
                  <button
                    key={ch.id}
                    onClick={() => onSelectChannel(ch.id)}
                    className={`w-full text-left px-2.5 py-2 rounded-lg flex items-center gap-2.5 transition-colors cursor-pointer ${
                      active
                        ? "bg-zinc-200/75 dark:bg-white/[0.08] text-zinc-950 dark:text-white"
                        : "hover:bg-zinc-200/40 dark:hover:bg-white/[0.04] text-zinc-700 dark:text-zinc-300"
                    }`}
                  >
                    <AgentAvatar
                      name={ag?.name || ch.name}
                      color={ag?.color}
                      size="md"
                      status={status}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-1">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span className="text-[13px] font-medium truncate">
                            {ag?.name || ch.name}
                          </span>
                          {ag?.role === "leader" && (
                            <span className="text-[9.5px] font-semibold px-1.5 py-0.5 rounded bg-zinc-200/80 dark:bg-white/[0.09] text-zinc-600 dark:text-zinc-300 shrink-0">
                              Lead
                            </span>
                          )}
                        </div>
                        <span className="text-[10px] text-zinc-400 dark:text-zinc-500 tabular-nums shrink-0">
                          {formatTime(ch.last_message_at)}
                        </span>
                      </div>
                      <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400 truncate mt-0.5">
                        {typing?.agent ? (
                          <span className="text-emerald-600 dark:text-emerald-400 font-medium">Đang trả lời...</span>
                        ) : (
                          ag?.role_title || ch.description
                        )}
                      </p>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
