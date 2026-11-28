import {
  Check,
  Code2,
  Copy,
  Eye,
  FileText,
  Film,
  Maximize2,
  Minimize2,
  Music,
  Save,
  ShieldCheck,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, formatBytes, previewFileUrl, rawFileUrl } from "../api";
import { useResizablePane } from "../hooks/useResizablePane";
import type { ArtifactRef } from "../types";

interface ArtifactDrawerProps {
  artifact: ArtifactRef | null;
  onClose: () => void;
  onSaved?: () => void;
}

const BINARY_IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
const AUDIO_EXTS = [".wav", ".mp3", ".ogg", ".m4a"];
const VIDEO_EXTS = [".mp4", ".webm"];

function getFileCategory(path: string) {
  const lower = path.toLowerCase();
  const isSvg = lower.endsWith(".svg");
  const isBinaryImage = BINARY_IMAGE_EXTS.some((ext) => lower.endsWith(ext));
  const isImage = isBinaryImage || isSvg;
  const isAudio = AUDIO_EXTS.some((ext) => lower.endsWith(ext));
  const isVideo = VIDEO_EXTS.some((ext) => lower.endsWith(ext));
  const isPdf = lower.endsWith(".pdf");
  const isHtml = lower.endsWith(".html") || lower.endsWith(".htm");
  const isMarkdown = lower.endsWith(".md");
  return { isSvg, isBinaryImage, isImage, isAudio, isVideo, isPdf, isHtml, isMarkdown };
}

export function ArtifactDrawer({ artifact, onClose, onSaved }: ArtifactDrawerProps) {
  const [content, setContent] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [mode, setMode] = useState<"preview" | "edit">("preview");
  const [copied, setCopied] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [error, setError] = useState("");
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const {
    size: drawerWidth,
    minSize: drawerMinWidth,
    maxSize: drawerMaxWidth,
    isDragging,
    startResize,
    resetSize,
    setSize,
    handleKeyDown: handleDrawerKeyDown,
  } = useResizablePane({
    storageKey: "crew_studio_artifact_drawer_width",
    defaultSize: 672,
    minSize: 420,
    maxSize: () => Math.max(420, Math.floor(window.innerWidth * 0.92)),
    direction: "horizontal",
    invert: true,
  });

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!artifact) return;
    let cancelled = false;
    const { isBinaryImage, isAudio, isVideo, isPdf, isMarkdown, isHtml, isSvg } = getFileCategory(artifact.path);

    setError("");
    setContent("");
    setMode(
      isMarkdown || isHtml || isImageCategory(artifact.path) || isPdf || isAudio || isVideo
        ? "preview"
        : "edit"
    );

    if (isBinaryImage || isPdf || isAudio || isVideo) {
      setLoading(false);
      return;
    }

    setLoading(true);
    api
      .readFile(artifact.path)
      .then((res) => {
        if (!cancelled) setContent(res.content);
      })
      .catch((err) => {
        if (!cancelled && !isSvg) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [artifact]);

  if (!artifact) return null;

  const { isSvg, isBinaryImage, isImage, isAudio, isVideo, isPdf, isHtml, isMarkdown } = getFileCategory(artifact.path);
  const canTogglePreviewEdit = isMarkdown || isHtml || isSvg;
  const canEditText = !isBinaryImage && !isPdf && !isAudio && !isVideo;

  const handleSave = async () => {
    if (!canEditText) return;
    setSaving(true);
    setError("");
    try {
      await api.writeFile(artifact.path, content);
      setSavedNotice(true);
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
      saveTimerRef.current = setTimeout(() => setSavedNotice(false), 2000);
      onSaved?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleCopy = () => {
    navigator.clipboard.writeText(content).catch(() => {});
    setCopied(true);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => setCopied(false), 1800);
  };

  const viewportWidth = typeof window !== "undefined" ? window.innerWidth : 1280;
  const isExpanded = drawerWidth >= Math.floor(viewportWidth * 0.72);
  const handleToggleExpand = () => {
    const w = typeof window !== "undefined" ? window.innerWidth : 1280;
    setSize(isExpanded ? Math.floor(w * 0.5) : Math.floor(w * 0.88));
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-[2px]">
      {isDragging && <div className="fixed inset-0 z-[70] cursor-col-resize" />}

      <div
        style={{ width: `min(100vw, ${drawerWidth}px)` }}
        className="relative bg-white dark:bg-[#0E0E11] h-full shadow-2xl border-l border-zinc-200 dark:border-white/[0.08] flex flex-col shrink-0"
      >
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Kéo để thay đổi độ rộng bảng xem tệp"
          aria-valuenow={drawerWidth}
          aria-valuemin={drawerMinWidth}
          aria-valuemax={drawerMaxWidth}
          tabIndex={0}
          title="Kéo hoặc dùng phím mũi tên để thay đổi độ rộng (nhấp đúp hoặc Enter/0 để đặt lại)"
          onPointerDown={startResize}
          onDoubleClick={resetSize}
          onKeyDown={handleDrawerKeyDown}
          className={`absolute left-0 top-0 bottom-0 w-1.5 -translate-x-1/2 z-20 cursor-col-resize touch-none transition-colors hover:bg-blue-500/50 active:bg-blue-500/70 focus-visible:outline-none focus-visible:bg-blue-500/60 ${
            isDragging ? "bg-blue-500/70" : ""
          }`}
        />
        <div className="px-5 py-3.5 border-b border-zinc-200 dark:border-white/[0.07] flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center shrink-0">
              <FileText className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h3 className="text-[13.5px] font-semibold text-zinc-950 dark:text-zinc-100 truncate">{artifact.filename}</h3>
              <p className="text-[11px] font-mono text-zinc-500 truncate">
                {artifact.path} · {formatBytes(artifact.size_bytes)}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {canTogglePreviewEdit && (
              <div className="flex bg-zinc-100 dark:bg-white/[0.06] p-0.5 rounded-lg mr-1">
                <button
                  onClick={() => setMode("preview")}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                    mode === "preview" ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs" : "text-zinc-500"
                  }`}
                >
                  <Eye className="w-3 h-3" /> {isHtml ? "Live Preview" : "Xem"}
                </button>
                <button
                  onClick={() => setMode("edit")}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-medium flex items-center gap-1 cursor-pointer ${
                    mode === "edit" ? "bg-white dark:bg-zinc-800 text-zinc-950 dark:text-white shadow-2xs" : "text-zinc-500"
                  }`}
                >
                  <Code2 className="w-3 h-3" /> {isHtml ? "Sửa code" : "Sửa"}
                </button>
              </div>
            )}
            {canEditText && (
              <>
                <button
                  onClick={handleCopy}
                  className="px-2.5 py-1.5 rounded-lg text-[11.5px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-white/[0.06] flex items-center gap-1 cursor-pointer"
                >
                  {copied ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
                  {copied ? "Đã chép" : "Chép"}
                </button>
                <button
                  onClick={handleSave}
                  disabled={saving}
                  className="px-3 py-1.5 rounded-lg text-[11.5px] font-semibold bg-zinc-900 dark:bg-zinc-100 hover:bg-zinc-800 dark:hover:bg-white text-white dark:text-zinc-950 flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                >
                  <Save className="w-3.5 h-3.5" />
                  {savedNotice ? "Đã lưu" : saving ? "Đang lưu..." : "Lưu"}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={handleToggleExpand}
              title={isExpanded ? "Thu gọn (50% màn hình)" : "Mở rộng (88% màn hình)"}
              className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
            >
              {isExpanded ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
            </button>
            <button
              onClick={onClose}
              className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-900 dark:hover:text-white hover:bg-zinc-100 dark:hover:bg-white/[0.06] cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto">
          {isPdf ? (
            <iframe
              src={rawFileUrl(artifact.path)}
              className={`w-full h-full border-0 ${isDragging ? "pointer-events-none" : ""}`}
              title={artifact.filename}
            />
          ) : isAudio ? (
            <div className="w-full h-full p-6 flex flex-col items-center justify-center gap-4 bg-[#FAFAFA] dark:bg-[#09090B]">
              <div className="w-14 h-14 rounded-2xl bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-950 flex items-center justify-center shadow-xs">
                <Music className="w-7 h-7" />
              </div>
              <div className="text-center space-y-1 max-w-md">
                <div className="text-[13.5px] font-semibold text-zinc-900 dark:text-zinc-100 truncate">
                  {artifact.filename}
                </div>
                <div className="text-[11px] font-mono text-zinc-500">
                  {artifact.file_type} · {formatBytes(artifact.size_bytes)}
                </div>
              </div>
              <audio controls src={rawFileUrl(artifact.path)} className="w-full max-w-md" />
            </div>
          ) : isVideo ? (
            <div className="w-full h-full p-6 flex flex-col items-center justify-center gap-3 bg-[#FAFAFA] dark:bg-[#09090B]">
              <div className="flex items-center gap-1.5 text-[11.5px] font-mono text-zinc-500">
                <Film className="w-3.5 h-3.5" />
                <span>{artifact.filename}</span>
              </div>
              <video
                controls
                src={rawFileUrl(artifact.path)}
                className="max-h-[75vh] max-w-full rounded-xl border border-zinc-200/80 dark:border-white/[0.08] shadow-xs"
              />
            </div>
          ) : isImage && (isBinaryImage || mode === "preview") ? (
            <div className="w-full h-full p-6 flex items-center justify-center bg-[#FAFAFA] dark:bg-[#09090B]">
              <img
                src={rawFileUrl(artifact.path)}
                alt={artifact.filename}
                className="max-w-full max-h-full object-contain rounded-lg border border-zinc-200/80 dark:border-white/[0.08] shadow-xs"
              />
            </div>
          ) : isHtml && mode === "preview" ? (
            <div className="flex flex-col h-full">
              <div className="px-4 py-1.5 bg-amber-50/80 dark:bg-amber-500/10 border-b border-amber-200/70 dark:border-amber-500/20 text-[11px] text-amber-800 dark:text-amber-200 flex items-center gap-1.5 shrink-0">
                <ShieldCheck className="w-3.5 h-3.5 shrink-0" />
                <span>Đang chạy trong sandbox cô lập (CSP chặt)</span>
              </div>
              <iframe
                src={previewFileUrl(artifact.path)}
                sandbox="allow-scripts"
                referrerPolicy="no-referrer"
                className={`w-full flex-1 bg-white border-0 ${isDragging ? "pointer-events-none" : ""}`}
                title={artifact.filename}
              />
            </div>
          ) : loading ? (
            <div className="p-8 text-center text-zinc-400 text-xs">Đang tải nội dung...</div>
          ) : error ? (
            <div className="p-6 text-rose-500 text-xs">{error}</div>
          ) : mode === "preview" && isMarkdown ? (
            <div className="p-6 md-prose text-[13.5px] text-zinc-800 dark:text-zinc-200">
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
              onChange={(e) => setContent(e.target.value)}
              spellCheck={false}
              className="w-full h-full p-5 font-mono text-[12.5px] leading-relaxed text-zinc-800 dark:text-zinc-200 bg-[#FAFAFA] dark:bg-[#09090B] outline-none resize-none"
            />
          )}
        </div>
      </div>
    </div>
  );
}

function isImageCategory(path: string) {
  return getFileCategory(path).isImage;
}
