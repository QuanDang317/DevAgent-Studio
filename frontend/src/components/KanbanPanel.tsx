import { ArrowRight, CheckCircle2, Circle, Clock, HelpCircle, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import type { Agent, TaskItem, TaskStatus } from "../types";
import { AgentAvatar } from "./BrandMark";

interface KanbanPanelProps {
  tasks: TaskItem[];
  agents: Agent[];
  onRefresh: () => void;
}

const COLUMNS: Array<{
  key: TaskStatus;
  label: string;
  dot: string;
  icon: typeof Circle;
}> = [
  { key: "todo", label: "Cần làm", dot: "bg-zinc-400", icon: Circle },
  { key: "working", label: "Đang xử lý", dot: "bg-blue-500", icon: Clock },
  { key: "needs_you", label: "Chờ duyệt", dot: "bg-amber-500", icon: HelpCircle },
  { key: "in_review", label: "Đang review", dot: "bg-violet-500", icon: ShieldCheck },
  { key: "done", label: "Hoàn thành", dot: "bg-emerald-500", icon: CheckCircle2 },
];

const NEXT_STATUS: Record<TaskStatus, TaskStatus> = {
  todo: "working",
  working: "in_review",
  needs_you: "working",
  in_review: "done",
  done: "todo",
};

export function KanbanPanel({ tasks, agents, onRefresh }: KanbanPanelProps) {
  const [title, setTitle] = useState("");
  const [desc, setDesc] = useState("");
  const [assignedId, setAssignedId] = useState<string>("leader");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState("");

  const agentMap = new Map(agents.map((a) => [a.id, a]));

  const handleAdd = async () => {
    if (!title.trim()) return;
    setError("");
    try {
      await api.createTask({
        title: title.trim(),
        description: desc.trim(),
        assigned_agent_id: assignedId || null,
        status: "todo",
        priority: "medium",
      });
      setTitle("");
      setDesc("");
      setAdding(false);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const moveTask = async (task: TaskItem, status: TaskStatus) => {
    setError("");
    try {
      await api.updateTask(task.id, { status });
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const deleteTask = async (id: string) => {
    setError("");
    try {
      await api.deleteTask(id);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="flex-1 flex flex-col h-full bg-[#FAFAFA] dark:bg-[#09090B] min-w-0 transition-colors">
      <header className="h-14 px-6 bg-white dark:bg-[#09090B] border-b border-zinc-200/80 dark:border-white/[0.07] flex items-center justify-between shrink-0">
        <div>
          <h2 className="text-[14.5px] font-semibold text-zinc-950 dark:text-zinc-100 tracking-tight">
            Bảng công việc
          </h2>
          <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400">
            Đồng bộ tự động với đội ngũ AI theo thời gian thực.
          </p>
        </div>
        <button
          onClick={() => setAdding((v) => !v)}
          className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer"
        >
          <Plus className="w-3.5 h-3.5" /> Thêm task
        </button>
      </header>

      {error && (
        <div className="mx-6 mt-4 px-3.5 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/25 text-rose-700 dark:text-rose-300 text-xs flex items-center justify-between gap-2">
          <span>{error}</span>
          <button onClick={() => setError("")} className="underline cursor-pointer shrink-0">
            Đóng
          </button>
        </div>
      )}

      {adding && (
        <div className="mx-6 mt-4 p-4 bg-white dark:bg-[#111114] rounded-xl border border-zinc-200 dark:border-white/[0.08] flex flex-wrap gap-3 items-end">
          <div className="flex-1 min-w-[220px]">
            <label className="text-[11px] font-medium text-zinc-500 block mb-1">Tiêu đề</label>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Nhập tên công việc..."
              className="w-full px-3 py-1.5 text-[12.5px] bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none focus:border-zinc-400"
            />
          </div>
          <div className="flex-1 min-w-[220px]">
            <label className="text-[11px] font-medium text-zinc-500 block mb-1">Mô tả</label>
            <input
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="Chi tiết thêm..."
              className="w-full px-3 py-1.5 text-[12.5px] bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none focus:border-zinc-400"
            />
          </div>
          <div className="w-40">
            <label className="text-[11px] font-medium text-zinc-500 block mb-1">Phụ trách</label>
            <select
              value={assignedId}
              onChange={(e) => setAssignedId(e.target.value)}
              className="w-full px-2.5 py-1.5 text-[12.5px] border border-zinc-200 dark:border-white/[0.1] rounded-lg bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 outline-none"
            >
              <option value="">Chưa gán</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex gap-2">
            <button
              onClick={() => setAdding(false)}
              className="px-3 py-1.5 rounded-lg text-[12px] text-zinc-500 hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
            >
              Hủy
            </button>
            <button
              onClick={handleAdd}
              className="px-3.5 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[12px] font-semibold cursor-pointer"
            >
              Tạo
            </button>
          </div>
        </div>
      )}

      <div className="flex-1 overflow-x-auto p-6">
        <div className="grid grid-cols-5 gap-3.5 min-w-[1040px] h-full">
          {COLUMNS.map((col) => {
            const colTasks = tasks.filter((t) => t.status === col.key);
            return (
              <div
                key={col.key}
                className="bg-zinc-100/60 dark:bg-[#0E0E11] border border-zinc-200/70 dark:border-white/[0.06] rounded-xl p-2.5 flex flex-col min-h-[380px]"
              >
                <div className="flex items-center justify-between px-1.5 mb-2.5">
                  <div className="flex items-center gap-2 text-[12px] font-semibold text-zinc-700 dark:text-zinc-200">
                    <span className={`w-2 h-2 rounded-full ${col.dot}`} />
                    <span>{col.label}</span>
                  </div>
                  <span className="text-[10.5px] font-mono text-zinc-500 tabular-nums">
                    {colTasks.length}
                  </span>
                </div>

                <div className="space-y-2 flex-1 overflow-y-auto">
                  {colTasks.map((t) => {
                    const ag = t.assigned_agent_id ? agentMap.get(t.assigned_agent_id) : undefined;
                    return (
                      <div
                        key={t.id}
                        className="bg-white dark:bg-[#131317] rounded-lg p-3 border border-zinc-200/80 dark:border-white/[0.07] space-y-2 hover:border-zinc-300 dark:hover:border-white/[0.15] transition-colors"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <h4 className="text-[12.5px] font-medium text-zinc-900 dark:text-zinc-100 leading-snug">
                            {t.title}
                          </h4>
                          <button
                            onClick={() => deleteTask(t.id)}
                            className="text-zinc-300 dark:text-zinc-600 hover:text-rose-500 cursor-pointer shrink-0"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                        {t.description && (
                          <p className="text-[11.5px] text-zinc-500 dark:text-zinc-400 leading-relaxed line-clamp-3">
                            {t.description}
                          </p>
                        )}
                        <div className="flex items-center justify-between pt-1">
                          {ag ? (
                            <div className="flex items-center gap-1.5">
                              <AgentAvatar name={ag.name} color={ag.color} size="sm" />
                              <span className="text-[11px] font-medium text-zinc-600 dark:text-zinc-300">{ag.name}</span>
                            </div>
                          ) : (
                            <span className="text-[11px] text-zinc-400">Chưa gán</span>
                          )}

                          <button
                            onClick={() => moveTask(t, NEXT_STATUS[t.status])}
                            className="text-[11px] font-medium text-zinc-500 hover:text-zinc-950 dark:hover:text-white px-1.5 py-0.5 rounded hover:bg-zinc-100 dark:hover:bg-white/[0.06] flex items-center gap-1 cursor-pointer"
                          >
                            <span>Tiếp</span>
                            <ArrowRight className="w-3 h-3" />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                  {colTasks.length === 0 && (
                    <div className="text-center py-8 text-[11px] text-zinc-400 dark:text-zinc-600">Trống</div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
