import {
  Bot,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Lock,
  Plus,
  Save,
  Shield,
  Sliders,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type {
  Agent,
  AppSettings,
  ModelCatalogItem,
  ProviderStatus,
  SecurityStatus,
  ToolCatalogItem,
  ToolRiskLevel,
} from "../types";
import { AgentAvatar } from "./BrandMark";

interface SettingsModalProps {
  initialTab: "keys" | "agents" | "general";
  agents: Agent[];
  models: ModelCatalogItem[];
  providers: ProviderStatus | null;
  settings: AppSettings | null;
  onClose: () => void;
  onUpdated: () => void;
}

const COLOR_PRESETS = ["#2563eb", "#0891b2", "#db2777", "#059669", "#d97706", "#7c3aed", "#dc2626", "#52525b"];

function riskBadgeCls(level: ToolRiskLevel) {
  if (level === "HIGH") {
    return "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30";
  }
  if (level === "MEDIUM") {
    return "bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30";
  }
  return "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30";
}

export function SettingsModal({
  initialTab,
  agents,
  models,
  providers,
  settings,
  onClose,
  onUpdated,
}: SettingsModalProps) {
  const [tab, setTab] = useState<"keys" | "agents" | "general">(initialTab);

  const [geminiKey, setGeminiKey] = useState("");
  const [groqKey, setGroqKey] = useState("");
  const [openrouterKey, setOpenrouterKey] = useState("");
  const [ollamaUrl, setOllamaUrl] = useState(providers?.ollama.base_url || "http://localhost:11434/v1");
  const [demoMode, setDemoMode] = useState(Boolean(settings?.demo_mode));
  const [offlineMode, setOfflineMode] = useState(Boolean(settings?.offline_mode));
  const [offlineModel, setOfflineModel] = useState(settings?.offline_model || "qwen2.5:3b");
  const [savingKeys, setSavingKeys] = useState(false);
  const [keysSavedMsg, setKeysSavedMsg] = useState("");
  const [keysError, setKeysError] = useState("");

  const [selectedAgentId, setSelectedAgentId] = useState<string>(agents[0]?.id || "leader");
  const currentAgent = agents.find((a) => a.id === selectedAgentId) || agents[0];
  const [agForm, setAgForm] = useState<Partial<Agent>>(currentAgent || {});
  const [savingAgent, setSavingAgent] = useState(false);
  const [agentSavedMsg, setAgentSavedMsg] = useState("");
  const [agentError, setAgentError] = useState("");

  const [userName, setUserName] = useState(settings?.user_name || "Sếp");
  const [maxTurns, setMaxTurns] = useState(String(settings?.max_chain_turns ?? 4));
  const [savingGeneral, setSavingGeneral] = useState(false);
  const [generalError, setGeneralError] = useState("");

  const [toolsCatalog, setToolsCatalog] = useState<ToolCatalogItem[]>([]);
  const [defaultRoleTools, setDefaultRoleTools] = useState<Record<string, string[]>>({});
  const [securityStatus, setSecurityStatus] = useState<SecurityStatus | null>(null);
  const [migratingSecrets, setMigratingSecrets] = useState(false);

  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const prevActive = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCloseRef.current();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      if (prevActive && prevActive.isConnected) {
        prevActive.focus();
      }
    };
  }, []);

  useEffect(() => {
    api
      .getTools()
      .then((res) => {
        setToolsCatalog(res.tools);
        setDefaultRoleTools(res.default_role_tools || {});
      })
      .catch(() => {});
    api
      .getSecurityStatus()
      .then((res) => setSecurityStatus(res))
      .catch(() => {});
  }, []);

  useEffect(() => {
    setDemoMode(Boolean(settings?.demo_mode));
    setOfflineMode(Boolean(settings?.offline_mode));
    setOfflineModel(settings?.offline_model || "qwen2.5:3b");
    setUserName(settings?.user_name || "Sếp");
    setMaxTurns(String(settings?.max_chain_turns ?? 4));
  }, [settings?.demo_mode, settings?.offline_mode, settings?.offline_model, settings?.user_name, settings?.max_chain_turns]);

  useEffect(() => {
    if (providers?.ollama.base_url) {
      setOllamaUrl(providers.ollama.base_url);
    }
  }, [providers?.ollama.base_url]);

  useEffect(() => {
    const matched = agents.find((a) => a.id === selectedAgentId) || agents[0];
    if (matched) {
      if (matched.id !== selectedAgentId) {
        setSelectedAgentId(matched.id);
      }
      setAgForm({ ...matched });
    }
  }, [agents, selectedAgentId]);

  const selectAgent = (ag: Agent) => {
    setSelectedAgentId(ag.id);
    setAgForm({ ...ag });
    setAgentSavedMsg("");
    setAgentError("");
  };

  const handleSaveKeys = async () => {
    setSavingKeys(true);
    setKeysSavedMsg("");
    setKeysError("");
    try {
      const payload: Record<string, string> = {};
      const hasNewApiKey = Boolean(
        geminiKey.trim() || groqKey.trim() || openrouterKey.trim()
      );
      if (geminiKey.trim()) payload.gemini_api_key = geminiKey.trim();
      if (groqKey.trim()) payload.groq_api_key = groqKey.trim();
      if (openrouterKey.trim()) payload.openrouter_api_key = openrouterKey.trim();
      if (ollamaUrl.trim()) payload.ollama_base_url = ollamaUrl.trim();
      if (Object.keys(payload).length > 0) {
        const res = await api.updateKeys(payload);
        setGeminiKey("");
        setGroqKey("");
        setOpenrouterKey("");
        setDemoMode(res.settings.demo_mode);
      }
      const settingsPatch: Partial<AppSettings> = {
        offline_mode: offlineMode,
        offline_model: offlineModel.trim() || "qwen2.5:3b",
      };
      if (!hasNewApiKey) {
        settingsPatch.demo_mode = demoMode;
      }
      await api.updateSettings(settingsPatch);
      setKeysSavedMsg(
        hasNewApiKey
          ? "Đã lưu an toàn và tự động tắt Demo Mode"
          : "Đã lưu cấu hình API Keys"
      );
      api
        .getSecurityStatus()
        .then((res) => setSecurityStatus(res))
        .catch(() => {});
      onUpdated();
    } catch (err) {
      setKeysError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingKeys(false);
    }
  };

  const handleMigrateSecrets = async () => {
    if (
      !window.confirm(
        "Chuyển các khóa API từ file .env trong dự án sang vùng lưu trữ bí mật riêng (ngoài thư mục Git/Workspace)?"
      )
    ) {
      return;
    }
    setMigratingSecrets(true);
    setKeysError("");
    setKeysSavedMsg("");
    try {
      const res = await api.migrateSecrets();
      setSecurityStatus((prev) =>
        prev
          ? { ...prev, secret_storage: res.secret_storage }
          : {
              secret_storage: res.secret_storage,
              permission_tiers: { LOW: "", MEDIUM: "", HIGH: "" },
            }
      );
      setKeysSavedMsg(
        res.migrated_keys.length > 0
          ? `Đã tách ${res.migrated_keys.length} khóa sang ${res.isolated_path}`
          : `Đã kích hoạt vùng lưu trữ bí mật tại ${res.isolated_path}`
      );
      onUpdated();
    } catch (err) {
      setKeysError(err instanceof Error ? err.message : String(err));
    } finally {
      setMigratingSecrets(false);
    }
  };

  const getEffectiveAllowedTools = (): string[] => {
    if (Array.isArray(agForm.allowed_tools)) return agForm.allowed_tools;
    const role = agForm.role || currentAgent?.role || "";
    return defaultRoleTools[role] || [];
  };

  const toggleAgentTool = (toolName: string) => {
    const current = getEffectiveAllowedTools();
    const next = current.includes(toolName)
      ? current.filter((t) => t !== toolName)
      : [...current, toolName];
    setAgForm({ ...agForm, allowed_tools: next });
  };

  const handleSaveAgent = async () => {
    if (!currentAgent) return;
    setSavingAgent(true);
    setAgentSavedMsg("");
    setAgentError("");
    try {
      await api.updateAgent(currentAgent.id, {
        name: agForm.name,
        role_title: agForm.role_title,
        color: agForm.color,
        provider: agForm.provider,
        model: agForm.model,
        fallback_provider: agForm.fallback_provider,
        fallback_model: agForm.fallback_model,
        system_prompt: agForm.system_prompt,
        daily_token_limit: Number(agForm.daily_token_limit) || 120000,
        daily_request_limit: Number(agForm.daily_request_limit) || 80,
        is_active: agForm.is_active,
        allowed_tools: agForm.allowed_tools,
      });
      setAgentSavedMsg("Đã lưu thay đổi");
      onUpdated();
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingAgent(false);
    }
  };

  const handleAddAgent = async () => {
    setAgentError("");
    setAgentSavedMsg("");
    try {
      const slug = `agent_${Date.now().toString().slice(-4)}`;
      const created = await api.createAgent({
        id: slug,
        name: "Thành viên mới",
        role: "custom",
        role_title: "Chuyên viên",
        avatar_emoji: "AI",
        color: "#7c3aed",
        provider: "groq",
        model: "openai/gpt-oss-120b",
        fallback_provider: "gemini",
        fallback_model: "gemini-3.5-flash-lite",
        system_prompt: "Bạn là một trợ lý AI chuyên nghiệp trong nhóm. Trả lời súc tích, rõ ràng bằng tiếng Việt.",
      });
      onUpdated();
      selectAgent(created.agent);
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDeleteAgent = async (id: string) => {
    if (!window.confirm("Xóa thành viên AI này?")) return;
    setAgentError("");
    setAgentSavedMsg("");
    try {
      await api.deleteAgent(id);
      const remaining = agents.filter((a) => a.id !== id);
      if (remaining[0]) {
        selectAgent(remaining[0]);
      }
      onUpdated();
    } catch (err) {
      setAgentError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveGeneral = async () => {
    setSavingGeneral(true);
    setGeneralError("");
    try {
      await api.updateSettings({
        user_name: userName.trim() || "Sếp",
        max_chain_turns: Math.max(1, Math.min(8, Number(maxTurns) || 4)),
      });
      onUpdated();
      onClose();
    } catch (err) {
      setGeneralError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingGeneral(false);
    }
  };

  const inputCls =
    "w-full px-3 py-2 text-[12.5px] bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 placeholder:text-zinc-400 dark:placeholder:text-zinc-600 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none focus:border-zinc-500 dark:focus:border-white/[0.25]";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 backdrop-blur-[2px] p-4">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-modal-title"
        tabIndex={-1}
        className="bg-white dark:bg-[#0E0E11] rounded-2xl shadow-2xl border border-zinc-200 dark:border-white/[0.08] w-full max-w-4xl max-h-[86vh] flex flex-col overflow-hidden outline-none"
      >
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-zinc-200 dark:border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-4">
            <h2 id="settings-modal-title" className="text-[14.5px] font-semibold text-zinc-950 dark:text-zinc-100">Cài đặt</h2>
            <div
              role="tablist"
              aria-label="Mục cài đặt"
              className="flex bg-zinc-100 dark:bg-white/[0.05] p-0.5 rounded-lg gap-0.5"
            >
              {[
                { id: "keys" as const, label: "API Keys", icon: KeyRound },
                { id: "agents" as const, label: `Đội ngũ (${agents.length})`, icon: Bot },
                { id: "general" as const, label: "Chung", icon: Sliders },
              ].map((t) => {
                const Icon = t.icon;
                return (
                  <button
                    key={t.id}
                    type="button"
                    id={`settings-tab-${t.id}`}
                    role="tab"
                    aria-selected={tab === t.id}
                    aria-controls={`settings-panel-${t.id}`}
                    onClick={() => setTab(t.id)}
                    className={`px-3 py-1 rounded-md text-[12px] font-medium flex items-center gap-1.5 cursor-pointer ${
                      tab === t.id
                        ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs"
                        : "text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
                    }`}
                  >
                    <Icon className="w-3.5 h-3.5" /> {t.label}
                  </button>
                );
              })}
            </div>
          </div>

          <button
            type="button"
            aria-label="Đóng cài đặt"
            onClick={onClose}
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6">
          {tab === "keys" && (
            <div
              role="tabpanel"
              id="settings-panel-keys"
              aria-labelledby="settings-tab-keys"
              className="space-y-4 max-w-2xl"
            >
              <div className="p-3.5 rounded-xl bg-[#FAFAFA] dark:bg-white/[0.03] border border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between gap-4">
                <div>
                  <label
                    htmlFor="settings-demo-mode"
                    className="text-[13px] font-semibold text-zinc-900 dark:text-zinc-100 block cursor-pointer"
                  >
                    Chế độ dùng thử (Demo Mode)
                  </label>
                  <div id="settings-demo-mode-desc" className="text-[11.5px] text-zinc-500">
                    Mô phỏng 5 AI phối hợp tạo file mẫu mà chưa cần API key.
                  </div>
                </div>
                <input
                  id="settings-demo-mode"
                  type="checkbox"
                  checked={demoMode}
                  onChange={(e) => setDemoMode(e.target.checked)}
                  aria-label="Chế độ dùng thử (Demo Mode)"
                  aria-describedby="settings-demo-mode-desc"
                  className="w-4 h-4 accent-zinc-900 dark:accent-zinc-100 cursor-pointer shrink-0"
                />
              </div>

              {[
                {
                  inputId: "settings-key-groq",
                  title: "Groq Cloud",
                  badge: "Miễn phí · Siêu nhanh",
                  link: "https://console.groq.com/keys",
                  configured: providers?.groq.configured,
                  preview: providers?.groq.preview,
                  val: groqKey,
                  set: setGroqKey,
                  ph: "GROQ_API_KEY (gsk_...) — để trống nếu giữ nguyên",
                },
                {
                  inputId: "settings-key-gemini",
                  title: "Google AI Studio (Gemini)",
                  badge: "Miễn phí",
                  link: "https://aistudio.google.com/apikey",
                  configured: providers?.gemini.configured,
                  preview: providers?.gemini.preview,
                  val: geminiKey,
                  set: setGeminiKey,
                  ph: "GEMINI_API_KEY (AIza...) — để trống nếu giữ nguyên",
                },
                {
                  inputId: "settings-key-openrouter",
                  title: "OpenRouter",
                  badge: "Đa model",
                  link: "https://openrouter.ai/keys",
                  configured: providers?.openrouter.configured,
                  preview: providers?.openrouter.preview,
                  val: openrouterKey,
                  set: setOpenrouterKey,
                  ph: "OPENROUTER_API_KEY (sk-or-...)",
                },
              ].map((p) => (
                <div
                  key={p.inputId}
                  className="p-4 rounded-xl border border-zinc-200/80 dark:border-white/[0.07] bg-white dark:bg-[#111114] space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <label htmlFor={p.inputId} className="text-[13px] font-semibold text-zinc-900 dark:text-zinc-100">
                        {p.title}
                      </label>
                      <span className="text-[10.5px] px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-white/[0.06] text-zinc-500 dark:text-zinc-400">
                        {p.badge}
                      </span>
                    </div>
                    <a
                      href={p.link}
                      target="_blank"
                      rel="noreferrer"
                      className="text-[11.5px] font-medium text-zinc-500 hover:text-zinc-950 dark:hover:text-white flex items-center gap-1"
                    >
                      Lấy key <ExternalLink className="w-3 h-3" />
                    </a>
                  </div>
                  {p.configured && (
                    <div className="text-[11.5px] text-emerald-600 dark:text-emerald-400 flex items-center gap-1.5 font-mono">
                      <CheckCircle2 className="w-3.5 h-3.5" /> {p.preview}
                    </div>
                  )}
                  <input
                    id={p.inputId}
                    type="password"
                    value={p.val}
                    onChange={(e) => p.set(e.target.value)}
                    placeholder={p.ph}
                    className={`${inputCls} font-mono`}
                  />
                </div>
              ))}

              <div className="p-4 rounded-xl border border-zinc-200/80 dark:border-white/[0.07] bg-white dark:bg-[#111114] space-y-3">
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <label htmlFor="settings-offline-mode" className="text-[13px] font-semibold text-zinc-900 dark:text-zinc-100 block">
                      Chế độ 100% Offline (Ollama Local)
                    </label>
                    <p id="settings-offline-mode-desc" className="text-[11.5px] text-zinc-500 mt-0.5">
                      Ép toàn bộ 5 Agent và Hybrid RAG dùng Ollama nội bộ, chặn hoàn toàn gọi Cloud/Internet.
                    </p>
                  </div>
                  <input
                    id="settings-offline-mode"
                    type="checkbox"
                    checked={offlineMode}
                    onChange={(e) => setOfflineMode(e.target.checked)}
                    aria-label="Chế độ 100% Offline (Ollama Local)"
                    aria-describedby="settings-offline-mode-desc"
                    className="w-4 h-4 accent-zinc-900 dark:accent-zinc-100 cursor-pointer shrink-0"
                  />
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  <div>
                    <label htmlFor="settings-ollama-url" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Ollama Base URL
                    </label>
                    <input
                      id="settings-ollama-url"
                      type="text"
                      value={ollamaUrl}
                      onChange={(e) => setOllamaUrl(e.target.value)}
                      className={`${inputCls} font-mono`}
                    />
                  </div>
                  <div>
                    <label htmlFor="settings-offline-model" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Model mặc định khi Offline
                    </label>
                    <input
                      id="settings-offline-model"
                      type="text"
                      value={offlineModel}
                      onChange={(e) => setOfflineModel(e.target.value)}
                      placeholder="qwen2.5:3b"
                      className={`${inputCls} font-mono`}
                    />
                  </div>
                </div>
              </div>

              {securityStatus && (
                <div className="p-3.5 rounded-xl border border-zinc-200/80 dark:border-white/[0.07] bg-[#FAFAFA] dark:bg-white/[0.02] flex items-center justify-between gap-3 flex-wrap">
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="text-[12.5px] font-semibold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
                      <Lock className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400 shrink-0" />
                      <span>
                        Secret Storage:{" "}
                        {securityStatus.secret_storage.isolated_active
                          ? "Đã tách ra vùng bí mật riêng"
                          : "Đang lưu ở .env dự án"}
                      </span>
                    </div>
                    <p className="text-[11px] font-mono text-zinc-500 truncate">
                      {securityStatus.secret_storage.isolated_path}
                      {securityStatus.secret_storage.keys_in_isolated.length > 0
                        ? ` · ${securityStatus.secret_storage.keys_in_isolated.length} khóa đã tách`
                        : ""}
                    </p>
                  </div>
                  {(!securityStatus.secret_storage.isolated_active ||
                    securityStatus.secret_storage.legacy_env_exists) && (
                    <button
                      type="button"
                      onClick={handleMigrateSecrets}
                      disabled={migratingSecrets}
                      className="px-3 py-1.5 rounded-lg border border-zinc-300 dark:border-white/[0.12] bg-white dark:bg-[#141418] hover:bg-zinc-100 dark:hover:bg-white/[0.06] text-[11.5px] font-medium text-zinc-800 dark:text-zinc-200 cursor-pointer disabled:opacity-50 shrink-0"
                    >
                      {migratingSecrets ? "Đang tách..." : "Tách khóa API ra khỏi thư mục dự án"}
                    </button>
                  )}
                </div>
              )}

              <div className="flex items-center justify-between pt-2 gap-3">
                <div className="min-w-0">
                  {keysError ? (
                    <span className="text-[12px] font-medium text-rose-600 dark:text-rose-400">{keysError}</span>
                  ) : (
                    <span className="text-[12px] font-medium text-emerald-600 dark:text-emerald-400">{keysSavedMsg}</span>
                  )}
                </div>
                <button
                  onClick={handleSaveKeys}
                  disabled={savingKeys}
                  className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
                >
                  <Save className="w-3.5 h-3.5" />
                  {savingKeys ? "Đang lưu..." : "Lưu API Keys"}
                </button>
              </div>
            </div>
          )}

          {tab === "agents" && currentAgent && (
            <div
              role="tabpanel"
              id="settings-panel-agents"
              aria-labelledby="settings-tab-agents"
              className="flex gap-6 min-h-[440px]"
            >
              <div className="w-52 shrink-0 space-y-1">
                {agents.map((a) => (
                  <button
                    key={a.id}
                    type="button"
                    onClick={() => selectAgent(a)}
                    className={`w-full px-2.5 py-2 rounded-lg flex items-center gap-2.5 text-left transition-colors cursor-pointer ${
                      selectedAgentId === a.id
                        ? "bg-zinc-200/75 dark:bg-white/[0.09] text-zinc-950 dark:text-white"
                        : "hover:bg-zinc-100 dark:hover:bg-white/[0.04] text-zinc-700 dark:text-zinc-300"
                    }`}
                  >
                    <AgentAvatar name={a.name} color={a.color} size="sm" />
                    <div className="min-w-0 flex-1">
                      <div className="text-[12.5px] font-semibold truncate">{a.name}</div>
                      <div className="text-[10.5px] text-zinc-500 truncate">{a.role_title}</div>
                    </div>
                  </button>
                ))}
                <button
                  type="button"
                  onClick={handleAddAgent}
                  className="w-full mt-2 px-3 py-2 rounded-lg border border-dashed border-zinc-300 dark:border-white/[0.15] hover:border-zinc-500 text-[12px] font-medium text-zinc-600 dark:text-zinc-400 flex items-center justify-center gap-1.5 cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" /> Thêm thành viên
                </button>
              </div>

              <div className="flex-1 space-y-4 border-l border-zinc-200/70 dark:border-white/[0.07] pl-6">
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="settings-agent-name" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Tên hiển thị
                    </label>
                    <input
                      id="settings-agent-name"
                      value={agForm.name || ""}
                      onChange={(e) => setAgForm({ ...agForm, name: e.target.value })}
                      className={inputCls}
                    />
                  </div>
                  <div>
                    <label htmlFor="settings-agent-role-title" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Vai trò
                    </label>
                    <input
                      id="settings-agent-role-title"
                      value={agForm.role_title || ""}
                      onChange={(e) => setAgForm({ ...agForm, role_title: e.target.value })}
                      className={inputCls}
                    />
                  </div>
                </div>

                <div role="group" aria-labelledby="settings-agent-color-label">
                  <span id="settings-agent-color-label" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1.5">
                    Màu nhận diện
                  </span>
                  <div className="flex items-center gap-3">
                    <AgentAvatar name={agForm.name || "AI"} color={agForm.color} size="lg" />
                    <div className="flex flex-wrap gap-2">
                      {COLOR_PRESETS.map((c) => (
                        <button
                          key={c}
                          type="button"
                          aria-label={`Chọn màu ${c}`}
                          aria-pressed={agForm.color === c}
                          onClick={() => setAgForm({ ...agForm, color: c })}
                          className={`w-6 h-6 rounded-full cursor-pointer ${
                            agForm.color === c ? "ring-2 ring-offset-2 ring-zinc-900 dark:ring-white dark:ring-offset-[#0E0E11]" : ""
                          }`}
                          style={{ backgroundColor: c }}
                        />
                      ))}
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="settings-agent-primary-model" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Model chính
                    </label>
                    <select
                      id="settings-agent-primary-model"
                      value={`${agForm.provider}::${agForm.model}`}
                      onChange={(e) => {
                        const [provider, model] = e.target.value.split("::");
                        setAgForm({ ...agForm, provider, model });
                      }}
                      className={inputCls}
                    >
                      {models.map((m) => (
                        <option key={`${m.provider}::${m.model}`} value={`${m.provider}::${m.model}`}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="settings-agent-fallback-model" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Model dự phòng
                    </label>
                    <select
                      id="settings-agent-fallback-model"
                      value={`${agForm.fallback_provider}::${agForm.fallback_model}`}
                      onChange={(e) => {
                        const [fallback_provider, fallback_model] = e.target.value.split("::");
                        setAgForm({ ...agForm, fallback_provider, fallback_model });
                      }}
                      className={inputCls}
                    >
                      {models.map((m) => (
                        <option key={`fb-${m.provider}::${m.model}`} value={`${m.provider}::${m.model}`}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="settings-agent-token-limit" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Token / ngày
                    </label>
                    <input
                      id="settings-agent-token-limit"
                      type="number"
                      value={agForm.daily_token_limit ?? 120000}
                      onChange={(e) => setAgForm({ ...agForm, daily_token_limit: Number(e.target.value) })}
                      className={`${inputCls} font-mono`}
                    />
                  </div>
                  <div>
                    <label htmlFor="settings-agent-request-limit" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      Request / ngày
                    </label>
                    <input
                      id="settings-agent-request-limit"
                      type="number"
                      value={agForm.daily_request_limit ?? 80}
                      onChange={(e) => setAgForm({ ...agForm, daily_request_limit: Number(e.target.value) })}
                      className={`${inputCls} font-mono`}
                    />
                  </div>
                </div>

                <div>
                  <label htmlFor="settings-agent-system-prompt" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                    System Prompt & Tính cách
                  </label>
                  <textarea
                    id="settings-agent-system-prompt"
                    rows={4}
                    value={agForm.system_prompt || ""}
                    onChange={(e) => setAgForm({ ...agForm, system_prompt: e.target.value })}
                    className={inputCls}
                  />
                </div>

                {toolsCatalog.length > 0 && (
                  <div className="space-y-2" role="group" aria-labelledby="settings-agent-tools-label">
                    <div className="flex items-center justify-between gap-2">
                      <span id="settings-agent-tools-label" className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 flex items-center gap-1.5">
                        <Shield className="w-3.5 h-3.5" />
                        Phân quyền công cụ (Allowed Tools)
                      </span>
                      {defaultRoleTools[agForm.role || currentAgent.role || ""] && (
                        <button
                          type="button"
                          onClick={() =>
                            setAgForm({
                              ...agForm,
                              allowed_tools: [...defaultRoleTools[agForm.role || currentAgent.role || ""]],
                            })
                          }
                          className="text-[11px] text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200 underline cursor-pointer"
                        >
                          Mặc định vai trò
                        </button>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {toolsCatalog.map((tool) => {
                        const enabled = getEffectiveAllowedTools().includes(tool.name);
                        return (
                          <button
                            key={tool.name}
                            type="button"
                            aria-pressed={enabled}
                            onClick={() => toggleAgentTool(tool.name)}
                            title={`${tool.description} (${tool.name})`}
                            className={`px-2.5 py-1.5 rounded-lg border text-[11px] font-medium flex items-center gap-1.5 transition-all cursor-pointer ${
                              enabled
                                ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 border-zinc-900 dark:border-zinc-100"
                                : "bg-[#FAFAFA] dark:bg-white/[0.03] text-zinc-500 dark:text-zinc-400 border-zinc-200 dark:border-white/[0.08] hover:border-zinc-400 dark:hover:border-white/[0.2]"
                            }`}
                          >
                            <span>{tool.label || tool.name}</span>
                            <span
                              className={`text-[9px] font-bold px-1 py-0.2 rounded border ${
                                enabled
                                  ? "bg-white/15 dark:bg-black/10 border-white/25 dark:border-black/15 text-current"
                                  : riskBadgeCls(tool.risk_level)
                              }`}
                            >
                              {tool.risk_level}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}

                <div className="flex items-center justify-between pt-1 gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    {currentAgent.id !== "leader" && (
                      <button
                        onClick={() => handleDeleteAgent(currentAgent.id)}
                        className="text-[11.5px] text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/15 px-2.5 py-1.5 rounded-lg flex items-center gap-1 cursor-pointer shrink-0"
                      >
                        <Trash2 className="w-3.5 h-3.5" /> Xóa
                      </button>
                    )}
                    {agentError ? (
                      <span className="text-[12px] font-medium text-rose-600 dark:text-rose-400">{agentError}</span>
                    ) : (
                      <span className="text-[12px] font-medium text-emerald-600 dark:text-emerald-400">{agentSavedMsg}</span>
                    )}
                  </div>
                  <button
                    onClick={handleSaveAgent}
                    disabled={savingAgent}
                    className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12.5px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50 shrink-0"
                  >
                    <Save className="w-3.5 h-3.5" /> {savingAgent ? "Đang lưu..." : "Lưu thay đổi"}
                  </button>
                </div>
              </div>
            </div>
          )}

          {tab === "general" && (
            <div
              role="tabpanel"
              id="settings-panel-general"
              aria-labelledby="settings-tab-general"
              className="space-y-4 max-w-md"
            >
              <div>
                <label htmlFor="settings-general-user-name" className="text-[12px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                  Tên hiển thị của bạn
                </label>
                <input
                  id="settings-general-user-name"
                  value={userName}
                  onChange={(e) => setUserName(e.target.value)}
                  className={inputCls}
                />
              </div>

              <div>
                <label htmlFor="settings-general-max-turns" className="text-[12px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                  Số lượt tối đa AI phối hợp nối tiếp (1–8)
                </label>
                <input
                  id="settings-general-max-turns"
                  type="number"
                  min={1}
                  max={8}
                  value={maxTurns}
                  onChange={(e) => setMaxTurns(e.target.value)}
                  className={`${inputCls} font-mono`}
                />
              </div>

              {generalError && (
                <div className="px-3 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-[12px]">
                  {generalError}
                </div>
              )}

              <button
                onClick={handleSaveGeneral}
                disabled={savingGeneral}
                className="px-4 py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12.5px] font-semibold cursor-pointer disabled:opacity-50"
              >
                {savingGeneral ? "Đang lưu..." : "Lưu cài đặt"}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
