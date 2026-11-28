import {
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  FileCode2,
  FileText,
  GitBranch,
  GitMerge,
  Hash,
  Image as ImageIcon,
  LayoutTemplate,
  Paperclip,
  ShieldAlert,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Volume2,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, formatBytes, formatTime, rawFileUrl } from "../api";
import type {
  Agent,
  ArtifactRef,
  Channel,
  ChatMessage,
  JobItem,
  TypingState,
  WorkflowTemplateItem,
  WorkflowType,
  WorkspaceInfo,
} from "../types";
import { AgentAvatar } from "./BrandMark";

interface ChatAreaProps {
  channel: Channel | undefined;
  agents: Agent[];
  messages: ChatMessage[];
  typing: TypingState | undefined;
  activeChannelRun?: JobItem;
  workspaceInfo: WorkspaceInfo | null;
  onSend: (
    content: string,
    workflowType: WorkflowType,
    useWorktree: boolean,
    attachments?: ArtifactRef[]
  ) => Promise<void>;
  onStop: () => Promise<void>;
  onClear: () => Promise<void>;
  onOpenArtifact: (art: ArtifactRef) => void;
  onApproveRun: (runId: string, decision: "approve" | "reject", answer?: string) => Promise<void>;
  onOpenRunCenter: (runId: string) => void;
}

const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"];
const AUDIO_EXTS = [".wav", ".mp3", ".ogg", ".m4a"];

function isImagePath(path: string): boolean {
  const lower = path.toLowerCase();
  return IMAGE_EXTS.some((ext) => lower.endsWith(ext));
}

function isAudioPath(path: string): boolean {
  const lower = path.toLowerCase();
  return AUDIO_EXTS.some((ext) => lower.endsWith(ext));
}

const WORKFLOWS: Array<{ id: WorkflowType; label: string }> = [
  { id: "general", label: "Tự do" },
  { id: "feature", label: "Tính năng" },
  { id: "bugfix", label: "Sửa bug" },
  { id: "review", label: "Review" },
  { id: "research", label: "Nghiên cứu" },
  { id: "campaign", label: "Chiến dịch" },
];

const STARTER_PROMPTS = [
  {
    title: "Chiến dịch & Landing Page",
    text: "Lên kế hoạch triển khai chiến dịch Affiliate xuất file Markdown, sau đó tạo trang landing page HTML tối giản trong Workspace.",
  },
  {
    title: "Phân tích & Đặc tả sản phẩm",
    text: "Phân tích yêu cầu ứng dụng quản lý chi tiêu cá nhân, viết tài liệu đặc tả kỹ thuật và kịch bản giới thiệu.",
  },
  {
    title: "Viết & Kiểm thử Script",
    text: "Viết script Python kiểm tra tốc độ phản hồi website lưu trong Workspace và rà soát lỗi.",
  },
];

export function ChatArea({
  channel,
  agents,
  messages,
  typing,
  activeChannelRun,
  workspaceInfo,
  onSend,
  onStop,
  onClear,
  onOpenArtifact,
  onApproveRun,
  onOpenRunCenter,
}: ChatAreaProps) {
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const [busyActionRunId, setBusyActionRunId] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const [workflowType, setWorkflowType] = useState<WorkflowType>("general");
  const [useWorktree, setUseWorktree] = useState(false);
  const [showMentions, setShowMentions] = useState(false);
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});
  const [attachments, setAttachments] = useState<ArtifactRef[]>([]);
  const [uploading, setUploading] = useState(false);
  const [templatesOpen, setTemplatesOpen] = useState(false);
  const [templates, setTemplates] = useState<WorkflowTemplateItem[]>([]);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [templatesError, setTemplatesError] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const templatesBoxRef = useRef<HTMLDivElement>(null);
  const templatesReqRef = useRef(0);

  const activeAgents = agents.filter((a) => a.is_active);
  const isGroup = channel?.type === "group";
  const dmAgent = channel?.agent_id ? agents.find((a) => a.id === channel.agent_id) : undefined;

  useEffect(() => {
    setSendError("");
    setActionError("");
  }, [channel?.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, typing?.status_text]);

  useEffect(() => {
    if (!templatesOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (templatesBoxRef.current && !templatesBoxRef.current.contains(e.target as Node)) {
        setTemplatesOpen(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setTemplatesOpen(false);
    };
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleEsc);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleEsc);
    };
  }, [templatesOpen]);

  const handleToggleTemplates = async () => {
    const nextOpen = !templatesOpen;
    setTemplatesOpen(nextOpen);
    if (!nextOpen) return;
    const reqId = ++templatesReqRef.current;
    setTemplatesLoading(true);
    setTemplatesError("");
    try {
      const res = await api.getTemplates();
      if (reqId === templatesReqRef.current) {
        setTemplates(Array.isArray(res.templates) ? res.templates : []);
      }
    } catch (err) {
      if (reqId === templatesReqRef.current) {
        setTemplatesError(err instanceof Error ? err.message : "Không thể tải mẫu quy trình.");
      }
    } finally {
      if (reqId === templatesReqRef.current) {
        setTemplatesLoading(false);
      }
    }
  };

  const handleApplyTemplate = (tpl: WorkflowTemplateItem) => {
    setWorkflowType(tpl.workflow_type);
    setUseWorktree(Boolean(tpl.use_worktree));
    const currentGoal = input.trim();
    let nextPrompt = tpl.prompt_template || "";
    if (currentGoal) {
      if (nextPrompt.includes("{goal}")) {
        nextPrompt = nextPrompt.replace(/\{goal\}/g, currentGoal);
      } else {
        nextPrompt = `${nextPrompt}\n\n${currentGoal}`.trim();
      }
    }
    setInput(nextPrompt);
    setTemplatesOpen(false);
    inputRef.current?.focus();
  };

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || uploading) return;
    setUploading(true);
    setSendError("");
    try {
      const res = await api.uploadFile(file);
      const path = res.artifact?.path || res.upload.path;
      const filename = res.artifact?.filename || res.upload.original_name || file.name;
      const sizeBytes = res.artifact?.size_bytes ?? res.upload.size_bytes ?? file.size;
      const fileType =
        res.artifact?.file_type || filename.split(".").pop()?.toLowerCase() || "file";
      const nextArtifact: ArtifactRef = {
        filename,
        path,
        size_bytes: sizeBytes,
        file_type: fileType,
        summary: res.artifact?.summary,
      };
      setAttachments((prev) => {
        if (prev.some((p) => p.path === path)) return prev;
        return [...prev, nextArtifact];
      });
    } catch (err) {
      setSendError(err instanceof Error ? err.message : "Không thể tải file lên.");
    } finally {
      setUploading(false);
    }
  };

  const handleSend = async (overrideText?: string) => {
    const rawText = overrideText ?? input;
    const baseText = rawText.trim();
    const currentAttachments = overrideText ? [] : attachments;
    if ((!baseText && currentAttachments.length === 0) || sending) return;

    const effectiveText =
      baseText || (currentAttachments.length > 0 ? "Hãy xem và phân tích file đính kèm." : "");
    const attachmentLines = currentAttachments.map((att) => `[File đính kèm: ${att.path}]`).join("\n");
    const finalText = [effectiveText, attachmentLines].filter(Boolean).join("\n\n");

    const savedInput = overrideText ? input : rawText;
    const savedAttachments = currentAttachments;
    setSending(true);
    setSendError("");
    if (!overrideText) {
      setInput("");
      setAttachments([]);
    }
    setShowMentions(false);
    try {
      await onSend(
        finalText,
        workflowType,
        useWorktree,
        currentAttachments.length > 0 ? currentAttachments : undefined
      );
    } catch (err) {
      if (!overrideText) {
        setInput(savedInput);
        setAttachments(savedAttachments);
      }
      setSendError(err instanceof Error ? err.message : "Không thể gửi tin nhắn.");
    } finally {
      setSending(false);
      inputRef.current?.focus();
    }
  };

  const handleInlineApprove = async (
    runId: string,
    decision: "approve" | "reject",
    answer?: string
  ) => {
    if (busyActionRunId === runId) return;
    setBusyActionRunId(runId);
    setActionError("");
    try {
      await onApproveRun(runId, decision, answer);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Không thể xử lý yêu cầu.");
    } finally {
      setBusyActionRunId(null);
    }
  };

  const insertMention = (name: string) => {
    setInput((prev) => {
      const replaced = prev.replace(/@[\w\u00C0-\u1EF9]*$/, "");
      return `${replaced}@${name} `;
    });
    setShowMentions(false);
    inputRef.current?.focus();
  };

  const handleInputChange = (val: string) => {
    setInput(val);
    if (isGroup && /@[\w\u00C0-\u1EF9]*$/.test(val)) {
      setShowMentions(true);
    } else {
      setShowMentions(false);
    }
  };

  const renderMessageArtifacts = (artifacts: ArtifactRef[] | undefined, alignEnd = false) => {
    if (!artifacts || artifacts.length === 0) return null;
    const imageArtifacts = artifacts.filter((art) => isImagePath(art.path));
    const audioArtifacts = artifacts.filter((art) => isAudioPath(art.path));
    const fileArtifacts = artifacts.filter((art) => !isImagePath(art.path) && !isAudioPath(art.path));

    return (
      <div className={`space-y-2 pt-0.5 ${alignEnd ? "flex flex-col items-end" : ""}`}>
        {imageArtifacts.length > 0 && (
          <div className={`flex flex-wrap gap-2 ${alignEnd ? "justify-end" : ""}`}>
            {imageArtifacts.map((art, idx) => (
              <button
                key={`img-${art.path}-${idx}`}
                type="button"
                onClick={() => onOpenArtifact(art)}
                title={`Nhấn để phóng to ${art.filename}`}
                className="group overflow-hidden rounded-xl bg-white dark:bg-[#131317] border border-zinc-200/90 dark:border-white/[0.1] hover:border-zinc-400 dark:hover:border-white/[0.22] transition-all text-left cursor-pointer shadow-2xs"
              >
                <div className="bg-zinc-50 dark:bg-[#0D0D11] flex items-center justify-center">
                  <img
                    src={rawFileUrl(art.path)}
                    alt={art.filename}
                    className="max-h-72 max-w-full rounded-t-xl object-contain block"
                  />
                </div>
                <div className="px-3 py-1.5 border-t border-zinc-200/70 dark:border-white/[0.07] flex items-center justify-between gap-2 text-[11px]">
                  <span className="font-medium text-zinc-800 dark:text-zinc-200 truncate max-w-[200px] flex items-center gap-1.5">
                    <ImageIcon className="w-3 h-3 text-zinc-400 shrink-0" />
                    <span className="truncate">{art.filename}</span>
                  </span>
                  <span className="font-mono text-zinc-400 shrink-0 tabular-nums">
                    {formatBytes(art.size_bytes)}
                  </span>
                </div>
              </button>
            ))}
          </div>
        )}

        {audioArtifacts.length > 0 && (
          <div className={`flex flex-wrap gap-2 ${alignEnd ? "justify-end" : ""}`}>
            {audioArtifacts.map((art, idx) => (
              <div
                key={`audio-${art.path}-${idx}`}
                className="w-full max-w-sm rounded-xl bg-white dark:bg-[#131317] border border-zinc-200/90 dark:border-white/[0.09] p-2.5 space-y-2 shadow-2xs"
              >
                <div className="flex items-center justify-between gap-2 text-[11px]">
                  <button
                    type="button"
                    onClick={() => onOpenArtifact(art)}
                    className="font-medium text-zinc-800 dark:text-zinc-200 hover:underline truncate flex items-center gap-1.5 cursor-pointer"
                    title={`Mở ${art.filename}`}
                  >
                    <Volume2 className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
                    <span className="truncate">{art.filename}</span>
                    <ArrowUpRight className="w-3 h-3 text-zinc-400 shrink-0" />
                  </button>
                  <span className="font-mono text-zinc-400 shrink-0 tabular-nums">
                    {formatBytes(art.size_bytes)}
                  </span>
                </div>
                <audio controls src={rawFileUrl(art.path)} className="w-full h-9" />
              </div>
            ))}
          </div>
        )}

        {fileArtifacts.length > 0 && (
          <div className={`flex flex-wrap gap-2 ${alignEnd ? "justify-end" : ""}`}>
            {fileArtifacts.map((art, idx) => {
              const isMd = art.path.toLowerCase().endsWith(".md");
              return (
                <button
                  key={`file-${art.path}-${idx}`}
                  type="button"
                  onClick={() => onOpenArtifact(art)}
                  className="group flex items-center gap-3 px-3 py-2.5 rounded-xl bg-white dark:bg-[#131317] hover:bg-zinc-50 dark:hover:bg-[#18181D] border border-zinc-200/90 dark:border-white/[0.08] hover:border-zinc-400/70 dark:hover:border-white/[0.18] transition-all text-left max-w-sm cursor-pointer"
                >
                  <div className="w-8 h-8 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center shrink-0">
                    {isMd ? <FileText className="w-4 h-4" /> : <FileCode2 className="w-4 h-4" />}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100 truncate flex items-center gap-1">
                      <span className="truncate">{art.filename}</span>
                      <ArrowUpRight className="w-3.5 h-3.5 text-zinc-400 group-hover:text-zinc-900 dark:group-hover:text-white shrink-0 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                    </div>
                    <div className="text-[11px] font-mono text-zinc-500 dark:text-zinc-400 tabular-nums">
                      {art.file_type} · {formatBytes(art.size_bytes)}
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  if (!channel) {
    return (
      <div className="flex-1 flex items-center justify-center text-zinc-400 text-sm">
        Chọn một kênh trò chuyện để bắt đầu.
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col h-full bg-white dark:bg-[#09090B] min-w-0 transition-colors">
      {/* Crisp Minimal Header */}
      <header className="h-14 px-5 bg-white/90 dark:bg-[#09090B]/90 backdrop-blur-md border-b border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between gap-4 shrink-0">
        <div className="flex items-center gap-3 min-w-0">
          {isGroup ? (
            <div className="w-8 h-8 rounded-[10px] bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center shrink-0">
              <Hash className="w-4 h-4" strokeWidth={2.2} />
            </div>
          ) : (
            <AgentAvatar name={dmAgent?.name || channel.name} color={dmAgent?.color} size="md" />
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="text-[14px] font-semibold text-zinc-950 dark:text-zinc-100 tracking-tight truncate">
                {isGroup ? channel.name.replace(" — Team AI", "") : dmAgent?.name || channel.name}
              </h2>
              {!isGroup && dmAgent && (
                <span className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-500 dark:text-zinc-400 truncate">
                  {dmAgent.model}
                </span>
              )}
            </div>
            <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400 truncate">
              {isGroup ? channel.description : dmAgent?.role_title}
            </p>
          </div>
        </div>

        {/* Member Quick-Mention Chips + Controls */}
        <div className="flex items-center gap-1.5 shrink-0">
          {isGroup && (
            <div className="hidden xl:flex items-center gap-1 mr-2">
              {activeAgents.map((ag) => (
                <button
                  key={ag.id}
                  onClick={() => insertMention(ag.name)}
                  title={`Nhắc @${ag.name} — ${ag.role_title}`}
                  className="px-2 py-1 rounded-md text-[11.5px] font-medium text-zinc-600 dark:text-zinc-300 bg-zinc-100/80 dark:bg-white/[0.05] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] border border-transparent hover:border-zinc-300/60 dark:hover:border-white/[0.1] flex items-center gap-1.5 transition-colors cursor-pointer"
                >
                  <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: ag.color }} />
                  <span>{ag.name}</span>
                </button>
              ))}
            </div>
          )}

          {typing?.agent && (
            <button
              onClick={() => {
                onStop().catch((err) => {
                  setSendError(err instanceof Error ? err.message : "Không thể dừng kênh.");
                });
              }}
              className="px-2.5 py-1.5 rounded-lg bg-rose-50 dark:bg-rose-500/10 hover:bg-rose-100 dark:hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 text-[11.5px] font-medium flex items-center gap-1.5 border border-rose-200/80 dark:border-rose-500/25 transition-colors cursor-pointer"
            >
              <Square className="w-2.5 h-2.5 fill-current" />
              Dừng
            </button>
          )}

          <button
            onClick={() => {
              if (window.confirm("Xóa toàn bộ tin nhắn trong kênh này?")) {
                onClear().catch((err) => {
                  setSendError(err instanceof Error ? err.message : "Không thể xóa tin nhắn.");
                });
              }
            }}
            title="Xóa lịch sử đoạn chat"
            className="p-1.5 rounded-lg text-zinc-400 hover:text-rose-600 dark:hover:text-rose-400 hover:bg-zinc-100 dark:hover:bg-white/[0.06] transition-colors cursor-pointer"
          >
            <Trash2 className="w-4 h-4" strokeWidth={1.8} />
          </button>
        </div>
      </header>

      {/* Editorial Message Feed */}
      <div className="flex-1 overflow-y-auto px-6 py-6">
        <div className="max-w-3xl mx-auto space-y-5">
          {messages.map((msg) => {
            const isUser = msg.sender_type === "user";
            const isSystem = msg.sender_type === "system";

            if (isSystem) {
              return (
                <div key={msg.id} className="flex justify-center">
                  <div className="w-full max-w-2xl bg-amber-50/70 dark:bg-amber-500/[0.07] border border-amber-200/80 dark:border-amber-500/20 rounded-xl px-4 py-3 text-[12.5px] text-amber-950 dark:text-amber-100">
                    <div className="flex items-center justify-between font-semibold text-amber-900 dark:text-amber-200 mb-1">
                      <span>{msg.sender_name}</span>
                      <span className="text-[10.5px] font-normal text-amber-600/80 dark:text-amber-400/70 tabular-nums">
                        {formatTime(msg.created_at)}
                      </span>
                    </div>
                    <div className="md-prose text-[12.5px]">
                      <ReactMarkdown
                        remarkPlugins={[remarkGfm]}
                        components={{
                          a: ({ node: _node, ...props }) => (
                            <a {...props} target="_blank" rel="noopener noreferrer" />
                          ),
                        }}
                      >
                        {msg.content}
                      </ReactMarkdown>
                    </div>
                  </div>
                </div>
              );
            }

            if (isUser) {
              return (
                <div key={msg.id} className="flex justify-end">
                  <div className="max-w-[78%] flex flex-col items-end space-y-1.5">
                    <div className="bg-zinc-900 dark:bg-zinc-100 text-zinc-50 dark:text-zinc-950 rounded-2xl rounded-br-sm px-4 py-2.5 text-[13.5px] leading-relaxed whitespace-pre-wrap shadow-2xs">
                      {msg.content}
                    </div>
                    {renderMessageArtifacts(msg.artifacts, true)}
                    <span className="text-[10.5px] text-zinc-400 dark:text-zinc-500 px-1 tabular-nums">
                      {msg.sender_name} · {formatTime(msg.created_at)}
                    </span>
                  </div>
                </div>
              );
            }

            const hasTools = msg.tool_calls && msg.tool_calls.length > 0;
            const toolsOpen = !!expandedTools[msg.id];
            const totalTokens = (msg.tokens_in || 0) + (msg.tokens_out || 0);

            return (
              <div key={msg.id} className="flex items-start gap-3">
                <div className="mt-0.5">
                  <AgentAvatar name={msg.sender_name} color={msg.sender_color} size="md" />
                </div>

                <div className="min-w-0 flex-1 space-y-2">
                  {/* Metadata Row */}
                  <div className="flex items-center flex-wrap gap-2">
                    <span className="text-[13px] font-semibold text-zinc-950 dark:text-zinc-100">
                      {msg.sender_name}
                    </span>
                    <span className="text-[11px] text-zinc-400 dark:text-zinc-500 tabular-nums">
                      {formatTime(msg.created_at)}
                    </span>
                    {msg.model_used && (
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.05] text-zinc-500 dark:text-zinc-400 tabular-nums">
                        {msg.model_used.split("/").slice(-1)[0]}
                        {totalTokens > 0 ? ` · ${totalTokens.toLocaleString()} tok` : ""}
                      </span>
                    )}
                  </div>

                  {/* Clean Editorial Content Card */}
                  <div className="bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/75 dark:border-white/[0.07] rounded-xl rounded-tl-xs px-4 py-3 text-[13.5px] text-zinc-800 dark:text-zinc-200 md-prose">
                    <ReactMarkdown
                      remarkPlugins={[remarkGfm]}
                      components={{
                        a: ({ node: _node, ...props }) => (
                          <a {...props} target="_blank" rel="noopener noreferrer" />
                        ),
                      }}
                    >
                      {msg.content}
                    </ReactMarkdown>
                  </div>

                  {/* Sleek File & Inline Image Artifact Cards */}
                  {renderMessageArtifacts(msg.artifacts, false)}

                  {/* Subtle Tool Calls Accordion */}
                  {hasTools && (
                    <div>
                      <button
                        onClick={() =>
                          setExpandedTools((prev) => ({ ...prev, [msg.id]: !prev[msg.id] }))
                        }
                        className="inline-flex items-center gap-1.5 text-[11px] text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 cursor-pointer"
                      >
                        {toolsOpen ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                        <Terminal className="w-3 h-3" />
                        <span>{msg.tool_calls.length} thao tác hệ thống</span>
                      </button>
                      {toolsOpen && (
                        <div className="mt-1.5 space-y-1 pl-3 border-l border-zinc-200 dark:border-white/[0.1]">
                          {msg.tool_calls.map((tc, idx) => (
                            <div
                              key={idx}
                              className="text-[11px] font-mono text-zinc-600 dark:text-zinc-400 bg-zinc-100/80 dark:bg-white/[0.04] px-2.5 py-1 rounded-md truncate"
                            >
                              <span className="font-semibold text-zinc-900 dark:text-zinc-200">{tc.tool}</span>(
                              {JSON.stringify(tc.args)})
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}

          {/* Subtle Typing Indicator */}
          {typing?.agent && (
            <div className="flex items-center gap-3 pt-1">
              <AgentAvatar name={typing.agent.name} color={typing.agent.color} size="md" status="busy" />
              <div className="inline-flex items-center gap-2.5 bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200/80 dark:border-white/[0.07] rounded-xl px-3.5 py-2">
                <span className="text-[12px] font-medium text-zinc-600 dark:text-zinc-300">
                  {typing.status_text || `${typing.agent.name} đang xử lý`}
                </span>
                <span className="flex items-center gap-1">
                  <span className="w-1.5 h-1.5 rounded-full bg-zinc-500 dark:bg-zinc-400 typing-dot" />
                  <span className="w-1.5 h-1.5 rounded-full bg-zinc-500 dark:bg-zinc-400 typing-dot" />
                  <span className="w-1.5 h-1.5 rounded-full bg-zinc-500 dark:bg-zinc-400 typing-dot" />
                </span>
              </div>
            </div>
          )}

          {/* Editorial Starter Prompts */}
          {isGroup && messages.length <= 1 && !typing?.agent && (
            <div className="pt-4">
              <p className="text-[11px] font-semibold text-zinc-400 dark:text-zinc-500 uppercase tracking-wider mb-2.5">
                Bắt đầu nhanh
              </p>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                {STARTER_PROMPTS.map((item, i) => (
                  <button
                    key={i}
                    onClick={() => handleSend(item.text)}
                    className="text-left p-3.5 rounded-xl bg-[#FAFAFA] dark:bg-[#111114] hover:bg-zinc-100/80 dark:hover:bg-[#16161B] border border-zinc-200/80 dark:border-white/[0.07] hover:border-zinc-300 dark:hover:border-white/[0.15] transition-all cursor-pointer group"
                  >
                    <div className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100 mb-1 flex items-center justify-between">
                      <span>{item.title}</span>
                      <ArrowUpRight className="w-3.5 h-3.5 text-zinc-400 opacity-0 group-hover:opacity-100 transition-opacity" />
                    </div>
                    <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400 leading-relaxed line-clamp-3">
                      {item.text}
                    </p>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>
      </div>

      {/* Floating Minimal Composer */}
      <div className="px-6 pb-4 pt-2 bg-gradient-to-t from-white via-white dark:from-[#09090B] dark:via-[#09090B] to-transparent relative">
        <div className="max-w-3xl mx-auto space-y-2 relative">
          {/* Inline Actionable Approval / Diff Merge Banner */}
          {activeChannelRun?.status === "waiting_human" && (
            <div className="p-3 rounded-xl bg-amber-50/90 dark:bg-amber-500/10 border border-amber-300/80 dark:border-amber-500/30 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-[12px] font-semibold text-amber-900 dark:text-amber-200">
                  <ShieldAlert className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 shrink-0" />
                  <span className="truncate">{activeChannelRun.question}</span>
                </div>
                <button
                  onClick={() => onOpenRunCenter(activeChannelRun.id)}
                  className="text-[11px] font-medium text-amber-700 dark:text-amber-300 hover:underline shrink-0 cursor-pointer"
                >
                  Mở Run Center →
                </button>
              </div>
              {actionError && (
                <div className="text-[11.5px] text-rose-600 dark:text-rose-400">
                  {actionError}
                </div>
              )}
              {activeChannelRun.pending_action?.type === "shell" ? (
                <div className="flex items-center gap-2 flex-wrap">
                  <code className="text-[11px] font-mono px-2 py-1 rounded bg-[#0A0A0D] text-zinc-100">
                    {activeChannelRun.pending_action.command}
                  </code>
                  <button
                    onClick={() => handleInlineApprove(activeChannelRun.id, "approve")}
                    disabled={busyActionRunId === activeChannelRun.id}
                    className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <Check className="w-3 h-3" />
                    {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Duyệt & Chạy"}
                  </button>
                  <button
                    onClick={() => handleInlineApprove(activeChannelRun.id, "reject", "Từ chối chạy lệnh")}
                    disabled={busyActionRunId === activeChannelRun.id}
                    className="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <X className="w-3 h-3" />
                    {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Từ chối"}
                  </button>
                </div>
              ) : activeChannelRun.pending_action?.type === "tool_approval" ? (
                <div className="space-y-1.5">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-amber-200/70 dark:bg-amber-500/20 text-amber-900 dark:text-amber-200">
                      {activeChannelRun.pending_action.tool_name || "tool"}
                    </span>
                    {activeChannelRun.pending_action.arguments && (
                      <code className="text-[11px] font-mono px-2 py-0.5 rounded bg-[#0A0A0D] text-zinc-100 truncate max-w-md">
                        {JSON.stringify(activeChannelRun.pending_action.arguments)}
                      </code>
                    )}
                  </div>
                  <div className="flex items-center gap-2 flex-wrap">
                    <button
                      onClick={() => handleInlineApprove(activeChannelRun.id, "approve")}
                      disabled={busyActionRunId === activeChannelRun.id}
                      className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <Check className="w-3 h-3" />
                      {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Duyệt & Chạy"}
                    </button>
                    <button
                      onClick={() => handleInlineApprove(activeChannelRun.id, "reject", "Từ chối thực thi công cụ")}
                      disabled={busyActionRunId === activeChannelRun.id}
                      className="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <X className="w-3 h-3" />
                      {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Từ chối"}
                    </button>
                  </div>
                </div>
              ) : activeChannelRun.pending_action?.type === "worktree_fallback" ? (
                <div className="space-y-1.5">
                  {activeChannelRun.pending_action.reason && (
                    <div className="text-[11px] text-amber-800 dark:text-amber-200/90">
                      Lý do: {activeChannelRun.pending_action.reason}
                    </div>
                  )}
                  <div className="flex items-center gap-2 flex-wrap">
                    <button
                      onClick={() => handleInlineApprove(activeChannelRun.id, "approve", "Chạy trực tiếp trên Workspace chính")}
                      disabled={busyActionRunId === activeChannelRun.id}
                      className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <Check className="w-3 h-3" />
                      {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Chạy trực tiếp trên Workspace chính"}
                    </button>
                    <button
                      onClick={() => handleInlineApprove(activeChannelRun.id, "reject", "Dừng Run")}
                      disabled={busyActionRunId === activeChannelRun.id}
                      className="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11.5px] font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      <X className="w-3 h-3" />
                      {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : "Dừng Run"}
                    </button>
                  </div>
                </div>
              ) : activeChannelRun.options && activeChannelRun.options.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  {activeChannelRun.options.map((opt, idx) => (
                    <button
                      key={idx}
                      onClick={() => handleInlineApprove(activeChannelRun.id, "approve", opt)}
                      disabled={busyActionRunId === activeChannelRun.id}
                      className="px-2.5 py-1 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-medium hover:opacity-90 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      {busyActionRunId === activeChannelRun.id ? "Đang xử lý..." : opt}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          )}

          {activeChannelRun?.status === "ready_to_merge" && (
            <div className="px-3.5 py-2 rounded-xl bg-emerald-50/80 dark:bg-emerald-500/10 border border-emerald-200/80 dark:border-emerald-500/25 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[12px] text-emerald-800 dark:text-emerald-200 min-w-0">
                <GitMerge className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">
                  Nhánh <code className="font-mono font-semibold">{activeChannelRun.branch_name}</code> đã có thay đổi chờ bạn duyệt Diff & Merge.
                </span>
              </div>
              <button
                onClick={() => onOpenRunCenter(activeChannelRun.id)}
                className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11.5px] font-semibold shrink-0 cursor-pointer"
              >
                Xem Diff & Merge →
              </button>
            </div>
          )}

          {/* Workflow Selector, Templates & Git Worktree Toggle */}
          <div ref={templatesBoxRef} className="relative flex items-center justify-between gap-2 flex-wrap px-0.5">
            <div className="flex items-center gap-1 flex-wrap">
              {WORKFLOWS.map((wf) => (
                <button
                  key={wf.id}
                  onClick={() => {
                    setWorkflowType(wf.id);
                    if ((wf.id === "bugfix" || wf.id === "feature") && workspaceInfo?.is_git) {
                      setUseWorktree(true);
                    }
                  }}
                  className={`px-2 py-0.5 rounded-md text-[11px] font-medium transition-colors cursor-pointer ${
                    workflowType === wf.id
                      ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950"
                      : "text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
                  }`}
                >
                  {wf.label}
                </button>
              ))}

              <button
                type="button"
                onClick={handleToggleTemplates}
                title="Chọn nhanh Mẫu quy trình (Workflow Templates)"
                className={`ml-1 px-2 py-0.5 rounded-md text-[11px] font-medium border flex items-center gap-1 transition-colors cursor-pointer ${
                  templatesOpen
                    ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 border-zinc-900 dark:border-zinc-100"
                    : "border-zinc-200 dark:border-white/[0.08] text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.06]"
                }`}
              >
                <LayoutTemplate className="w-3 h-3" />
                <span>Mẫu quy trình</span>
              </button>
            </div>

            {templatesOpen && (
              <div className="absolute bottom-8 left-0 w-full max-w-lg bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/[0.12] rounded-xl shadow-xl p-2 z-30 space-y-1.5">
                <div className="flex items-center justify-between px-2 py-1 border-b border-zinc-200/70 dark:border-white/[0.07]">
                  <span className="text-[11px] font-semibold text-zinc-700 dark:text-zinc-200 flex items-center gap-1.5">
                    <LayoutTemplate className="w-3.5 h-3.5" />
                    Chọn nhanh Mẫu quy trình
                  </span>
                  <button
                    type="button"
                    onClick={() => setTemplatesOpen(false)}
                    className="text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 cursor-pointer"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>

                {templatesLoading ? (
                  <div className="p-4 text-center text-[11.5px] text-zinc-400">
                    Đang tải danh sách mẫu...
                  </div>
                ) : templatesError ? (
                  <div className="p-3 text-[11.5px] text-rose-600 dark:text-rose-400">
                    {templatesError}
                  </div>
                ) : templates.length === 0 ? (
                  <div className="p-4 text-center text-[11.5px] text-zinc-400">
                    Chưa có mẫu quy trình nào.
                  </div>
                ) : (
                  <div className="max-h-64 overflow-y-auto space-y-1 pr-0.5">
                    {templates.map((tpl) => (
                      <button
                        key={tpl.id}
                        type="button"
                        onClick={() => handleApplyTemplate(tpl)}
                        className="w-full text-left p-2.5 rounded-lg hover:bg-zinc-100/90 dark:hover:bg-white/[0.06] border border-transparent hover:border-zinc-200 dark:hover:border-white/[0.1] transition-colors cursor-pointer space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100 truncate">
                            {tpl.name}
                          </span>
                          <div className="flex items-center gap-1 shrink-0">
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.07] text-zinc-600 dark:text-zinc-300">
                              {WORKFLOWS.find((w) => w.id === tpl.workflow_type)?.label || tpl.workflow_type}
                            </span>
                            {tpl.use_worktree && (
                              <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                                Worktree
                              </span>
                            )}
                          </div>
                        </div>
                        {tpl.description && (
                          <p className="text-[11px] text-zinc-500 dark:text-zinc-400 line-clamp-2">
                            {tpl.description}
                          </p>
                        )}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            <button
              onClick={() => setUseWorktree((v) => !v)}
              title={
                workspaceInfo?.is_git
                  ? "Tạo nhánh Git Worktree cô lập cho Run này để xem Diff trước khi Merge"
                  : "Workspace chưa bật Git (vào Run Center bấm 'Khởi tạo Git')"
              }
              className={`px-2 py-0.5 rounded-md text-[11px] font-medium border flex items-center gap-1 transition-colors cursor-pointer ${
                useWorktree
                  ? "bg-emerald-50 dark:bg-emerald-500/15 border-emerald-300 dark:border-emerald-500/35 text-emerald-700 dark:text-emerald-300"
                  : "border-zinc-200 dark:border-white/[0.08] text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
              }`}
            >
              <GitBranch className="w-3 h-3" />
              <span>Nhánh cô lập {useWorktree ? "Bật" : "Tắt"}</span>
            </button>
          </div>

          {showMentions && isGroup && (
            <div className="absolute bottom-16 left-0 bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/[0.1] rounded-xl shadow-xl p-1.5 w-60 z-20">
              <div className="px-2 py-1 text-[10px] font-semibold text-zinc-400 uppercase tracking-wider">
                Nhắc tên thành viên
              </div>
              {activeAgents.map((ag) => (
                <button
                  key={ag.id}
                  onClick={() => insertMention(ag.name)}
                  className="w-full px-2 py-1.5 rounded-lg hover:bg-zinc-100 dark:hover:bg-white/[0.07] flex items-center gap-2.5 text-left cursor-pointer"
                >
                  <AgentAvatar name={ag.name} color={ag.color} size="sm" />
                  <div className="min-w-0">
                    <div className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100">{ag.name}</div>
                    <div className="text-[10.5px] text-zinc-500 truncate">{ag.role_title}</div>
                  </div>
                </button>
              ))}
            </div>
          )}

          {sendError && (
            <div className="px-3 py-1.5 rounded-lg bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-[11.5px] text-rose-700 dark:text-rose-300 flex items-center justify-between gap-2">
              <span className="truncate">{sendError}</span>
              <button
                onClick={() => setSendError("")}
                className="text-rose-500 hover:text-rose-700 dark:hover:text-rose-200 cursor-pointer shrink-0"
                title="Đóng thông báo"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {attachments.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {attachments.map((att) => {
                const isImg = isImagePath(att.path);
                return (
                  <div
                    key={att.path}
                    className="inline-flex items-center gap-2 px-2.5 py-1.5 rounded-xl bg-zinc-100 dark:bg-white/[0.06] border border-zinc-200 dark:border-white/[0.1] text-[11.5px] text-zinc-700 dark:text-zinc-200"
                  >
                    {isImg ? (
                      <img
                        src={rawFileUrl(att.path)}
                        alt={att.filename}
                        className="w-7 h-7 rounded-md object-cover border border-zinc-200 dark:border-white/[0.12] shrink-0 bg-white dark:bg-[#09090B]"
                      />
                    ) : (
                      <Paperclip className="w-3.5 h-3.5 text-zinc-400 shrink-0" />
                    )}
                    <span className="truncate max-w-[180px] font-medium">{att.filename}</span>
                    {isImg && (
                      <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-700 dark:text-violet-300 border border-violet-300/60 dark:border-violet-500/30 text-[10px] font-semibold shrink-0">
                        <Sparkles className="w-2.5 h-2.5" />
                        Vision
                      </span>
                    )}
                    {att.size_bytes !== undefined && (
                      <span className="text-[10px] font-mono text-zinc-400 tabular-nums">
                        {formatBytes(att.size_bytes)}
                      </span>
                    )}
                    <button
                      onClick={() => setAttachments((prev) => prev.filter((x) => x.path !== att.path))}
                      className="text-zinc-400 hover:text-rose-500 cursor-pointer ml-0.5"
                      title="Gỡ file"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                );
              })}
            </div>
          )}

          <div className="bg-[#FAFAFA] dark:bg-[#111114] border border-zinc-200 dark:border-white/[0.09] focus-within:border-zinc-400 dark:focus-within:border-white/[0.22] focus-within:bg-white dark:focus-within:bg-[#131317] rounded-xl p-2 flex items-end gap-2 transition-all shadow-2xs">
            <input
              ref={fileInputRef}
              type="file"
              onChange={handleFileUpload}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading || sending}
              title={uploading ? "Đang tải file lên..." : "Đính kèm file vào Workspace"}
              className="w-8 h-8 rounded-lg text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] flex items-center justify-center transition-colors shrink-0 cursor-pointer disabled:opacity-50"
            >
              <Paperclip className={`w-4 h-4 ${uploading ? "animate-pulse text-amber-500" : ""}`} strokeWidth={2} />
            </button>
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              onChange={(e) => handleInputChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder={
                isGroup
                  ? "Giao việc cho nhóm... (gõ @ để nhắc thành viên, Enter để gửi)"
                  : `Nhắn trực tiếp cho ${dmAgent?.name || "AI"}...`
              }
              className="flex-1 px-2.5 py-1.5 text-[13.5px] text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 dark:placeholder:text-zinc-500 outline-none resize-none max-h-36 bg-transparent"
            />
            <button
              onClick={() => handleSend()}
              disabled={(!input.trim() && attachments.length === 0) || sending || uploading}
              title="Gửi (Enter)"
              className="w-8 h-8 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white disabled:bg-zinc-200 dark:disabled:bg-white/[0.06] disabled:text-zinc-400 dark:disabled:text-zinc-600 text-white dark:text-zinc-950 flex items-center justify-center transition-colors shrink-0 cursor-pointer"
            >
              <ArrowUp className="w-4 h-4" strokeWidth={2.2} />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
