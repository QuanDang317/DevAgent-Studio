import {
  Activity,
  AlertTriangle,
  Coins,
  Cpu,
  PauseCircle,
  PlayCircle,
  RefreshCw,
  ShieldAlert,
  Zap,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api, formatTime } from "../api";
import type { AppSettings, UsageSummary } from "../types";
import { AgentAvatar } from "./BrandMark";

interface QuotaPanelProps {
  usage: UsageSummary | null;
  settings: AppSettings | null;
  onRefresh: () => void;
  onOpenSettings: (tab?: "keys" | "agents" | "general") => void;
}

export function QuotaPanel({ usage, settings, onRefresh, onOpenSettings }: QuotaPanelProps) {
  const [tokenLimit, setTokenLimit] = useState(String(settings?.daily_token_limit ?? 500000));
  const [reqLimit, setReqLimit] = useState(String(settings?.daily_request_limit ?? 200));
  const [costLimit, setCostLimit] = useState(String(settings?.daily_cost_limit ?? 5.0));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!settings) return;
    setTokenLimit(String(settings.daily_token_limit ?? 500000));
    setReqLimit(String(settings.daily_request_limit ?? 200));
    setCostLimit(String(settings.daily_cost_limit ?? 5.0));
  }, [settings?.daily_token_limit, settings?.daily_request_limit, settings?.daily_cost_limit]);

  const togglePause = async () => {
    if (!settings) return;
    setError("");
    try {
      await api.updateSettings({ paused: !settings.paused });
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const toggleAutoFallback = async () => {
    if (!settings) return;
    setError("");
    try {
      await api.updateSettings({ auto_fallback: !settings.auto_fallback });
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const saveLimits = async () => {
    setSaving(true);
    setError("");
    try {
      await api.updateSettings({
        daily_token_limit: Math.max(1000, Number(tokenLimit) || 500000),
        daily_request_limit: Math.max(5, Number(reqLimit) || 200),
        daily_cost_limit: Math.max(0.1, Number(costLimit) || 5.0),
      });
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  if (!usage || !settings) {
    return <div className="flex-1 flex items-center justify-center text-zinc-400 text-xs">Đang tải dữ liệu...</div>;
  }

  const reqPct = Math.min(100, Math.round((usage.today.requests / Math.max(1, usage.limits.daily_request_limit)) * 100));
  const tokPct = Math.min(100, Math.round((usage.today.total_tokens / Math.max(1, usage.limits.daily_token_limit)) * 100));

  return (
    <div className="flex-1 flex flex-col h-full bg-[#FAFAFA] dark:bg-[#09090B] min-w-0 overflow-y-auto transition-colors">
      <header className="h-14 px-6 bg-white dark:bg-[#09090B] border-b border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between shrink-0">
        <div>
          <h2 className="text-[14.5px] font-semibold text-zinc-950 dark:text-zinc-100 tracking-tight">
            Quota & Hiệu suất
          </h2>
          <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400">
            Theo dõi token, chi phí và tự động chuyển model dự phòng.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={toggleAutoFallback}
            className={`px-3 py-1.5 rounded-lg text-[11.5px] font-medium border flex items-center gap-1.5 cursor-pointer transition-colors ${
              settings.auto_fallback
                ? "bg-emerald-50 dark:bg-emerald-500/10 border-emerald-200 dark:border-emerald-500/25 text-emerald-700 dark:text-emerald-300"
                : "bg-zinc-100 dark:bg-white/[0.05] border-zinc-200 dark:border-white/[0.08] text-zinc-500"
            }`}
          >
            <Zap className="w-3.5 h-3.5" />
            Dự phòng: {settings.auto_fallback ? "Bật" : "Tắt"}
          </button>

          <button
            onClick={togglePause}
            className={`px-3 py-1.5 rounded-lg text-[11.5px] font-semibold flex items-center gap-1.5 cursor-pointer transition-colors ${
              settings.paused
                ? "bg-emerald-600 hover:bg-emerald-700 text-white"
                : "bg-rose-600 hover:bg-rose-700 text-white"
            }`}
          >
            {settings.paused ? (
              <>
                <PlayCircle className="w-3.5 h-3.5" /> Tiếp tục
              </>
            ) : (
              <>
                <PauseCircle className="w-3.5 h-3.5" /> Tạm dừng
              </>
            )}
          </button>

          <button
            onClick={onRefresh}
            className="p-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.08] bg-white dark:bg-[#111114] hover:bg-zinc-50 dark:hover:bg-white/[0.06] text-zinc-500 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </header>

      <div className="p-6 space-y-5 max-w-6xl w-full mx-auto">
        {error && (
          <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-rose-700 dark:text-rose-300 flex items-center justify-between gap-3 text-[12.5px]">
            <span>{error}</span>
            <button onClick={() => setError("")} className="underline cursor-pointer shrink-0">
              Đóng
            </button>
          </div>
        )}

        {settings.paused && (
          <div className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-rose-900 dark:text-rose-200 flex items-center gap-3 text-[12.5px]">
            <ShieldAlert className="w-4 h-4 text-rose-600 dark:text-rose-400 shrink-0" />
            <span>
              <strong>Hệ thống đang tạm dừng.</strong> Mọi lệnh gọi API đã được khóa.
            </span>
          </div>
        )}

        {/* KPI Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
          {[
            {
              label: "Lượt gọi hôm nay",
              value: usage.today.requests.toString(),
              sub: `/ ${usage.limits.daily_request_limit}`,
              pct: reqPct,
              icon: Activity,
            },
            {
              label: "Token hôm nay",
              value: usage.today.total_tokens.toLocaleString(),
              sub: `${tokPct}% hạn mức`,
              pct: tokPct,
              icon: Cpu,
            },
            {
              label: "Chi phí ước tính",
              value: `$${usage.today.cost_usd.toFixed(4)}`,
              sub: `Trần $${usage.limits.daily_cost_limit.toFixed(2)}/ngày`,
              pct: null,
              icon: Coins,
            },
            {
              label: "Chạm Rate Limit (429)",
              value: usage.today.rate_limit_hits.toString(),
              sub: `Tổng lịch sử: ${usage.all_time.requests}`,
              pct: null,
              icon: AlertTriangle,
            },
          ].map((k, i) => {
            const Icon = k.icon;
            return (
              <div
                key={i}
                className="bg-white dark:bg-[#111114] rounded-xl p-4 border border-zinc-200/80 dark:border-white/[0.07]"
              >
                <div className="flex items-center justify-between text-zinc-500 text-[11.5px] mb-2">
                  <span>{k.label}</span>
                  <Icon className="w-3.5 h-3.5 text-zinc-400" />
                </div>
                <div className="flex items-baseline gap-1.5">
                  <span className="text-2xl font-semibold text-zinc-950 dark:text-zinc-50 tabular-nums tracking-tight">
                    {k.value}
                  </span>
                  <span className="text-[11px] text-zinc-400 tabular-nums">{k.sub}</span>
                </div>
                {k.pct !== null && (
                  <div className="mt-3 h-1.5 bg-zinc-100 dark:bg-white/[0.07] rounded-full overflow-hidden">
                    <div
                      className={`h-full rounded-full ${
                        k.pct >= 90 ? "bg-rose-500" : k.pct >= 75 ? "bg-amber-500" : "bg-zinc-900 dark:bg-zinc-100"
                      }`}
                      style={{ width: `${k.pct}%` }}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>

        {/* Per-Agent + Limits */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
          <div className="lg:col-span-2 bg-white dark:bg-[#111114] rounded-xl border border-zinc-200/80 dark:border-white/[0.07] p-5">
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100">Hạn mức từng thành viên</h3>
              <button
                onClick={() => onOpenSettings("agents")}
                className="text-[11.5px] font-medium text-zinc-500 hover:text-zinc-950 dark:hover:text-white cursor-pointer"
              >
                Đổi model →
              </button>
            </div>
            <div className="space-y-3">
              {usage.per_agent.map((ag) => {
                const pct = Math.min(100, Math.round((ag.total_tokens_today / Math.max(1, ag.daily_token_limit)) * 100));
                return (
                  <div
                    key={ag.agent_id}
                    className="p-3 rounded-lg bg-[#FAFAFA] dark:bg-[#0B0B0E] border border-zinc-200/60 dark:border-white/[0.06]"
                  >
                    <div className="flex items-center justify-between gap-2 mb-2">
                      <div className="flex items-center gap-2.5">
                        <AgentAvatar name={ag.name} color={ag.color} size="sm" />
                        <span className="text-[13px] font-semibold text-zinc-900 dark:text-zinc-100">{ag.name}</span>
                        <span className="text-[10.5px] font-mono px-1.5 py-0.5 rounded bg-white dark:bg-white/[0.05] border border-zinc-200/70 dark:border-white/[0.08] text-zinc-500 dark:text-zinc-400">
                          {ag.provider}/{ag.model}
                        </span>
                      </div>
                      <div className="text-[11.5px] font-mono text-zinc-500 tabular-nums">
                        {ag.requests_today}/{ag.daily_request_limit} · {ag.total_tokens_today.toLocaleString()} tok
                      </div>
                    </div>
                    <div className="h-1.5 bg-zinc-200/70 dark:bg-white/[0.06] rounded-full overflow-hidden">
                      <div
                        className="h-full rounded-full transition-all"
                        style={{
                          width: `${pct}%`,
                          backgroundColor: pct >= 90 ? "#ef4444" : pct >= 75 ? "#f59e0b" : ag.color,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="bg-white dark:bg-[#111114] rounded-xl border border-zinc-200/80 dark:border-white/[0.07] p-5 flex flex-col justify-between">
            <div>
              <h3 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 mb-1">Ngưỡng bảo vệ</h3>
              <p className="text-[11.5px] text-zinc-500 mb-4">
                Tự chặn gọi API nếu vượt hạn mức trong ngày.
              </p>
              <div className="space-y-3">
                {[
                  { label: "Request / ngày", val: reqLimit, set: setReqLimit, step: "1" },
                  { label: "Token / ngày", val: tokenLimit, set: setTokenLimit, step: "1000" },
                  { label: "Chi phí ($ / ngày)", val: costLimit, set: setCostLimit, step: "0.5" },
                ].map((f, idx) => (
                  <div key={idx}>
                    <label className="text-[11.5px] font-medium text-zinc-600 dark:text-zinc-400 block mb-1">
                      {f.label}
                    </label>
                    <input
                      type="number"
                      step={f.step}
                      value={f.val}
                      onChange={(e) => f.set(e.target.value)}
                      className="w-full px-3 py-1.5 text-[12.5px] font-mono bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none focus:border-zinc-400"
                    />
                  </div>
                ))}
              </div>
            </div>
            <button
              onClick={saveLimits}
              disabled={saving}
              className="mt-5 w-full py-2 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12.5px] font-semibold cursor-pointer disabled:opacity-50"
            >
              {saving ? "Đang lưu..." : "Lưu hạn mức"}
            </button>
          </div>
        </div>

        {/* Logs */}
        <div className="bg-white dark:bg-[#111114] rounded-xl border border-zinc-200/80 dark:border-white/[0.07] p-5">
          <h3 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 mb-3">Nhật ký API gần nhất</h3>
          {usage.recent_logs.length === 0 ? (
            <div className="text-[12px] text-zinc-400 py-4 text-center">Chưa có lượt gọi nào hôm nay.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[11.5px] text-left">
                <thead>
                  <tr className="border-b border-zinc-200/70 dark:border-white/[0.06] text-zinc-400">
                    <th className="py-2 pr-3 font-medium">Giờ</th>
                    <th className="py-2 pr-3 font-medium">Agent</th>
                    <th className="py-2 pr-3 font-medium">Model</th>
                    <th className="py-2 pr-3 font-medium">Tokens</th>
                    <th className="py-2 pr-3 font-medium">Trạng thái</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-100 dark:divide-white/[0.05]">
                  {usage.recent_logs.map((log) => (
                    <tr key={log.id} className="hover:bg-zinc-50 dark:hover:bg-white/[0.02]">
                      <td className="py-2 pr-3 text-zinc-500 tabular-nums">{formatTime(log.created_at)}</td>
                      <td className="py-2 pr-3 font-medium text-zinc-900 dark:text-zinc-200">{log.agent_id}</td>
                      <td className="py-2 pr-3 font-mono text-zinc-500">{log.provider}/{log.model}</td>
                      <td className="py-2 pr-3 font-mono text-zinc-500 tabular-nums">
                        {log.tokens_in.toLocaleString()} / {log.tokens_out.toLocaleString()}
                      </td>
                      <td className="py-2 pr-3">
                        <span
                          className={`px-2 py-0.5 rounded text-[10.5px] font-medium ${
                            log.status === "ok"
                              ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                              : log.status === "rate_limited"
                              ? "bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300"
                              : "bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300"
                          }`}
                        >
                          {log.status}
                        </span>
                        {log.error_message && (
                          <span className="ml-2 text-[11px] text-zinc-500 truncate max-w-xs inline-block align-bottom">
                            {log.error_message}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
