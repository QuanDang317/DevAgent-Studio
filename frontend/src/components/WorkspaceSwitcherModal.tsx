import {
  ArrowUp,
  Check,
  Clock,
  Folder,
  FolderGit2,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Home,
  Lock,
  Monitor,
  Unlock,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import type { DirEntry, WorkspaceInfo } from "../types";

interface WorkspaceSwitcherModalProps {
  workspaceInfo: WorkspaceInfo | null;
  onClose: () => void;
  onChanged: (info: WorkspaceInfo) => void;
}

export function WorkspaceSwitcherModal({
  workspaceInfo,
  onClose,
  onChanged,
}: WorkspaceSwitcherModalProps) {
  const [browsePath, setBrowsePath] = useState(workspaceInfo?.current || "");
  const [parentPath, setParentPath] = useState("");
  const [dirs, setDirs] = useState<DirEntry[]>([]);
  const [manualPath, setManualPath] = useState(workspaceInfo?.current || "");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [creatingFolder, setCreatingFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const [unrestricted, setUnrestricted] = useState(Boolean(workspaceInfo?.terminal_unrestricted));
  const [saving, setSaving] = useState(false);

  const loadDir = async (targetPath: string) => {
    setLoading(true);
    setError("");
    try {
      const res = await api.listDirs(targetPath);
      setBrowsePath(res.path);
      setParentPath(res.parent);
      setDirs(res.dirs);
      setManualPath(res.path);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setUnrestricted(Boolean(workspaceInfo?.terminal_unrestricted));
  }, [workspaceInfo?.terminal_unrestricted]);

  useEffect(() => {
    loadDir(workspaceInfo?.current || "");
  }, []);

  const handleSelect = async (pathToSelect: string) => {
    setSaving(true);
    setError("");
    try {
      await api.updateSettings({ terminal_unrestricted: unrestricted });
      const info = await api.selectWorkspace(pathToSelect, true);
      onChanged(info);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleUnrestricted = async (val: boolean) => {
    const prev = unrestricted;
    setUnrestricted(val);
    setError("");
    try {
      await api.updateSettings({ terminal_unrestricted: val });
      const info = await api.getWorkspace();
      onChanged(info);
    } catch (err) {
      setUnrestricted(prev);
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreateFolder = async () => {
    const clean = newFolderName.trim();
    if (!clean || !browsePath) return;
    try {
      const created = await api.mkdirWorkspace(browsePath, clean);
      setNewFolderName("");
      setCreatingFolder(false);
      await loadDir(created.path);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 backdrop-blur-[2px] p-4">
      <div className="bg-white dark:bg-[#0E0E11] rounded-2xl shadow-2xl border border-zinc-200 dark:border-white/[0.08] w-full max-w-3xl max-h-[86vh] flex flex-col overflow-hidden">
        <div className="px-5 py-3.5 border-b border-zinc-200 dark:border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center">
              <FolderOpen className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-[14.5px] font-semibold text-zinc-950 dark:text-zinc-100">
                Chọn thư mục dự án
              </h2>
              <p className="text-[11px] text-zinc-500">
                Đổi dự án trực tiếp không cần khởi động lại ứng dụng.
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {workspaceInfo && (
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                onClick={() => loadDir(workspaceInfo.desktop_dir)}
                className="px-2.5 py-1.5 rounded-lg bg-zinc-100 dark:bg-white/[0.05] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] text-[11.5px] font-medium text-zinc-700 dark:text-zinc-200 flex items-center gap-1.5 cursor-pointer"
              >
                <Monitor className="w-3.5 h-3.5 text-zinc-500" /> Desktop
              </button>
              <button
                onClick={() => loadDir(workspaceInfo.default_workspace)}
                className="px-2.5 py-1.5 rounded-lg bg-zinc-100 dark:bg-white/[0.05] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] text-[11.5px] font-medium text-zinc-700 dark:text-zinc-200 flex items-center gap-1.5 cursor-pointer"
              >
                <Home className="w-3.5 h-3.5 text-zinc-500" /> Mặc định
              </button>
              <button
                onClick={() => loadDir(workspaceInfo.documents_dir)}
                className="px-2.5 py-1.5 rounded-lg bg-zinc-100 dark:bg-white/[0.05] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] text-[11.5px] font-medium text-zinc-700 dark:text-zinc-200 flex items-center gap-1.5 cursor-pointer"
              >
                <Folder className="w-3.5 h-3.5 text-zinc-500" /> Documents
              </button>
              {workspaceInfo.drives.map((drv) => (
                <button
                  key={drv}
                  onClick={() => loadDir(drv)}
                  className="px-2.5 py-1.5 rounded-lg bg-zinc-100 dark:bg-white/[0.05] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] text-[11.5px] font-mono text-zinc-600 dark:text-zinc-300 flex items-center gap-1 cursor-pointer"
                >
                  <HardDrive className="w-3 h-3 text-zinc-400" /> {drv}
                </button>
              ))}
            </div>
          )}

          <div className="flex items-center gap-2">
            <button
              onClick={() => parentPath && loadDir(parentPath)}
              disabled={!parentPath}
              className="p-2 rounded-lg border border-zinc-200 dark:border-white/[0.1] bg-[#FAFAFA] dark:bg-white/[0.04] hover:bg-zinc-100 dark:hover:bg-white/[0.08] text-zinc-600 dark:text-zinc-300 disabled:opacity-35 cursor-pointer"
            >
              <ArrowUp className="w-3.5 h-3.5" />
            </button>
            <input
              type="text"
              value={manualPath}
              onChange={(e) => setManualPath(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && loadDir(manualPath)}
              className="flex-1 px-3 py-1.5 text-[12px] font-mono bg-[#FAFAFA] dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-200 dark:border-white/[0.1] rounded-lg outline-none focus:border-zinc-500"
            />
            <button
              onClick={() => loadDir(manualPath)}
              className="px-3 py-1.5 rounded-lg border border-zinc-200 dark:border-white/[0.1] hover:bg-zinc-100 dark:hover:bg-white/[0.06] text-[12px] font-medium text-zinc-700 dark:text-zinc-200 cursor-pointer"
            >
              Mở
            </button>
            <button
              onClick={() => setCreatingFolder((v) => !v)}
              className="px-3 py-1.5 rounded-lg bg-zinc-100 dark:bg-white/[0.06] hover:bg-zinc-200/80 dark:hover:bg-white/[0.1] text-[12px] font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
            >
              <FolderPlus className="w-3.5 h-3.5" /> Tạo mới
            </button>
          </div>

          {creatingFolder && (
            <div className="p-2.5 rounded-xl bg-zinc-100/80 dark:bg-white/[0.04] border border-zinc-200 dark:border-white/[0.08] flex items-center gap-2">
              <input
                type="text"
                value={newFolderName}
                onChange={(e) => setNewFolderName(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleCreateFolder()}
                placeholder="Tên thư mục dự án mới..."
                autoFocus
                className="flex-1 px-2.5 py-1.5 text-[12px] bg-white dark:bg-[#09090B] text-zinc-900 dark:text-zinc-100 border border-zinc-300 dark:border-white/[0.12] rounded-lg outline-none"
              />
              <button
                onClick={handleCreateFolder}
                className="px-3 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-[11.5px] font-semibold cursor-pointer"
              >
                Tạo & Mở
              </button>
              <button
                onClick={() => setCreatingFolder(false)}
                className="px-2 py-1.5 text-[11.5px] text-zinc-500 cursor-pointer"
              >
                Hủy
              </button>
            </div>
          )}

          {error && (
            <div className="px-3 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-[12px] text-rose-700 dark:text-rose-300">
              {error}
            </div>
          )}

          <div className="border border-zinc-200/90 dark:border-white/[0.07] rounded-xl overflow-hidden bg-[#FAFAFA] dark:bg-[#09090B]">
            <div className="px-3.5 py-2 bg-zinc-100/80 dark:bg-[#111114] border-b border-zinc-200/80 dark:border-white/[0.06] text-[10.5px] font-mono text-zinc-500 flex items-center justify-between">
              <span className="truncate">{browsePath}</span>
              <span>{dirs.length} thư mục</span>
            </div>
            <div className="max-h-56 overflow-y-auto divide-y divide-zinc-100 dark:divide-white/[0.05]">
              {loading ? (
                <div className="p-6 text-center text-xs text-zinc-400">Đang đọc...</div>
              ) : dirs.length === 0 ? (
                <div className="p-6 text-center text-xs text-zinc-400">Không có thư mục con.</div>
              ) : (
                dirs.map((d) => (
                  <div
                    key={d.path}
                    onClick={() => loadDir(d.path)}
                    className="px-3.5 py-2 flex items-center justify-between gap-2 hover:bg-zinc-200/40 dark:hover:bg-white/[0.04] cursor-pointer transition-colors"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      {d.is_git ? (
                        <FolderGit2 className="w-4 h-4 text-emerald-500 shrink-0" />
                      ) : (
                        <Folder className="w-4 h-4 text-zinc-400 shrink-0" />
                      )}
                      <span className="text-[12.5px] font-medium text-zinc-800 dark:text-zinc-200 truncate">
                        {d.name}
                      </span>
                      {d.is_git && (
                        <span className="text-[9.5px] font-mono px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                          git
                        </span>
                      )}
                    </div>
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        handleSelect(d.path);
                      }}
                      className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-white dark:bg-[#141418] border border-zinc-200 dark:border-white/[0.1] hover:border-zinc-400 text-zinc-700 dark:text-zinc-200 cursor-pointer shrink-0"
                    >
                      Chọn
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>

          {workspaceInfo && workspaceInfo.recent.length > 0 && (
            <div>
              <div className="text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400 mb-1.5 flex items-center gap-1.5">
                <Clock className="w-3 h-3" /> Mở gần đây
              </div>
              <div className="flex flex-wrap gap-1.5">
                {workspaceInfo.recent.map((rp) => {
                  const active = rp.toLowerCase() === workspaceInfo.current.toLowerCase();
                  return (
                    <button
                      key={rp}
                      onClick={() => handleSelect(rp)}
                      title={rp}
                      className={`px-2.5 py-1 rounded-lg text-[11px] font-mono border flex items-center gap-1.5 cursor-pointer ${
                        active
                          ? "bg-zinc-900 dark:bg-zinc-100 border-zinc-900 dark:border-zinc-100 text-white dark:text-zinc-950 font-semibold"
                          : "bg-white dark:bg-[#111114] border-zinc-200 dark:border-white/[0.08] text-zinc-600 dark:text-zinc-300 hover:border-zinc-400"
                      }`}
                    >
                      {active && <Check className="w-3 h-3 shrink-0" />}
                      <span className="truncate max-w-[260px]">{rp}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="p-3.5 rounded-xl border border-zinc-200/80 dark:border-white/[0.07] bg-[#FAFAFA] dark:bg-white/[0.02] flex items-center justify-between gap-4">
            <div className="flex items-start gap-2.5">
              {unrestricted ? (
                <Unlock className="w-4 h-4 text-amber-500 mt-0.5 shrink-0" />
              ) : (
                <Lock className="w-4 h-4 text-emerald-500 mt-0.5 shrink-0" />
              )}
              <div>
                <div className="text-[12px] font-semibold text-zinc-900 dark:text-zinc-100">
                  Cho phép Terminal `cd` tự do trên toàn máy
                </div>
                <div className="text-[11px] text-zinc-500">
                  {unrestricted
                    ? "Đang mở: Terminal đi tự do trên Desktop/PC. File tool của AI vẫn khóa trong dự án."
                    : "Đang khóa an toàn bên trong thư mục dự án hiện tại."}
                </div>
              </div>
            </div>
            <input
              type="checkbox"
              checked={unrestricted}
              onChange={(e) => handleToggleUnrestricted(e.target.checked)}
              className="w-4 h-4 accent-zinc-900 dark:accent-zinc-100 cursor-pointer shrink-0"
            />
          </div>
        </div>

        <div className="px-5 py-3 border-t border-zinc-200 dark:border-white/[0.07] bg-[#FAFAFA] dark:bg-[#111114] flex items-center justify-between gap-3">
          <div className="text-[11px] text-zinc-500 truncate font-mono">{manualPath}</div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              onClick={onClose}
              className="px-3.5 py-1.5 rounded-lg text-[12px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-200/60 dark:hover:bg-white/[0.06] cursor-pointer"
            >
              Đóng
            </button>
            <button
              onClick={() => handleSelect(manualPath)}
              disabled={saving || !manualPath.trim()}
              className="px-4 py-1.5 rounded-lg bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 text-[12px] font-semibold flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
            >
              <Check className="w-3.5 h-3.5" />
              {saving ? "Đang chuyển..." : "Chọn thư mục này"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
