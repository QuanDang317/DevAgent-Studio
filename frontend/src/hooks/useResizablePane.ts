import { useCallback, useEffect, useRef, useState } from "react";
import type React from "react";

export interface UseResizablePaneOptions {
  storageKey: string;
  defaultSize: number;
  minSize: number;
  maxSize: number | (() => number);
  direction: "horizontal" | "vertical";
  invert?: boolean;
}

export interface UseResizablePaneResult {
  size: number;
  minSize: number;
  maxSize: number;
  isDragging: boolean;
  startResize: (e: React.PointerEvent<HTMLElement>) => void;
  resetSize: () => void;
  setSize: (nextSize: number) => void;
  nudgeSize: (delta: number) => void;
  handleKeyDown: (e: React.KeyboardEvent<HTMLElement>) => void;
}

const KEYBOARD_STEP_PX = 16;

function resolveMaxSize(maxSize: number | (() => number), minSize: number): number {
  const raw = typeof maxSize === "function" ? maxSize() : maxSize;
  if (!Number.isFinite(raw)) return minSize;
  return Math.max(minSize, Math.floor(raw));
}

function clampSize(value: number, minSize: number, maxSize: number | (() => number)): number {
  const maxVal = resolveMaxSize(maxSize, minSize);
  return Math.min(maxVal, Math.max(minSize, Math.round(value)));
}

function saveSize(storageKey: string, value: number) {
  try {
    localStorage.setItem(storageKey, String(Math.round(value)));
  } catch {
    // ignore storage quota / privacy errors
  }
}

export function useResizablePane({
  storageKey,
  defaultSize,
  minSize,
  maxSize,
  direction,
  invert = false,
}: UseResizablePaneOptions): UseResizablePaneResult {
  const [size, setSizeState] = useState<number>(() => {
    try {
      const raw = localStorage.getItem(storageKey);
      if (raw !== null) {
        const parsed = Number(raw);
        if (Number.isFinite(parsed)) {
          return clampSize(parsed, minSize, maxSize);
        }
      }
    } catch {
      // ignore storage read errors
    }
    return clampSize(defaultSize, minSize, maxSize);
  });

  const [isDragging, setIsDragging] = useState(false);
  const sizeRef = useRef(size);
  sizeRef.current = size;

  const optsRef = useRef({ storageKey, defaultSize, minSize, maxSize, direction, invert });
  optsRef.current = { storageKey, defaultSize, minSize, maxSize, direction, invert };

  const cleanupDragRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      cleanupDragRef.current?.();
    };
  }, []);

  useEffect(() => {
    if (typeof maxSize !== "function") return;
    const onResize = () => {
      setSizeState((prev) => {
        const clamped = clampSize(prev, minSize, maxSize);
        sizeRef.current = clamped;
        return clamped;
      });
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [minSize, maxSize]);

  const setSize = useCallback((nextSize: number) => {
    const opts = optsRef.current;
    const clamped = clampSize(nextSize, opts.minSize, opts.maxSize);
    sizeRef.current = clamped;
    setSizeState(clamped);
    saveSize(opts.storageKey, clamped);
  }, []);

  const resetSize = useCallback(() => {
    const opts = optsRef.current;
    const clamped = clampSize(opts.defaultSize, opts.minSize, opts.maxSize);
    sizeRef.current = clamped;
    setSizeState(clamped);
    saveSize(opts.storageKey, clamped);
  }, []);

  const nudgeSize = useCallback((delta: number) => {
    const opts = optsRef.current;
    const clamped = clampSize(sizeRef.current + delta, opts.minSize, opts.maxSize);
    sizeRef.current = clamped;
    setSizeState(clamped);
    saveSize(opts.storageKey, clamped);
  }, []);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLElement>) => {
      const opts = optsRef.current;
      const sign = opts.invert ? -1 : 1;
      const isHorizontalPane = opts.direction === "horizontal";

      if (isHorizontalPane && e.key === "ArrowLeft") {
        e.preventDefault();
        nudgeSize(-KEYBOARD_STEP_PX * sign);
      } else if (isHorizontalPane && e.key === "ArrowRight") {
        e.preventDefault();
        nudgeSize(KEYBOARD_STEP_PX * sign);
      } else if (!isHorizontalPane && e.key === "ArrowUp") {
        e.preventDefault();
        nudgeSize(-KEYBOARD_STEP_PX * sign);
      } else if (!isHorizontalPane && e.key === "ArrowDown") {
        e.preventDefault();
        nudgeSize(KEYBOARD_STEP_PX * sign);
      } else if (e.key === "Home") {
        e.preventDefault();
        setSize(opts.minSize);
      } else if (e.key === "End") {
        e.preventDefault();
        setSize(resolveMaxSize(opts.maxSize, opts.minSize));
      } else if (e.key === "Enter" || e.key === "0") {
        e.preventDefault();
        resetSize();
      }
    },
    [nudgeSize, resetSize, setSize]
  );

  const startResize = useCallback((e: React.PointerEvent<HTMLElement>) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();

    cleanupDragRef.current?.();

    const opts = optsRef.current;
    const startCoord = opts.direction === "vertical" ? e.clientY : e.clientX;
    const startSize = sizeRef.current;
    const prevUserSelect = document.body.style.userSelect;
    const prevCursor = document.body.style.cursor;

    document.body.style.userSelect = "none";
    document.body.style.cursor = opts.direction === "vertical" ? "row-resize" : "col-resize";
    setIsDragging(true);

    const onPointerMove = (ev: PointerEvent) => {
      const currentOpts = optsRef.current;
      const currentCoord = currentOpts.direction === "vertical" ? ev.clientY : ev.clientX;
      const rawDelta = currentCoord - startCoord;
      const delta = currentOpts.invert ? -rawDelta : rawDelta;
      const next = clampSize(startSize + delta, currentOpts.minSize, currentOpts.maxSize);
      sizeRef.current = next;
      setSizeState(next);
    };

    const finishDrag = () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", finishDrag);
      window.removeEventListener("pointercancel", finishDrag);
      window.removeEventListener("blur", finishDrag);
      document.body.style.userSelect = prevUserSelect;
      document.body.style.cursor = prevCursor;
      setIsDragging(false);
      cleanupDragRef.current = null;
      saveSize(optsRef.current.storageKey, sizeRef.current);
    };

    cleanupDragRef.current = finishDrag;
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", finishDrag);
    window.addEventListener("pointercancel", finishDrag);
    window.addEventListener("blur", finishDrag);
  }, []);

  const resolvedMaxSize = resolveMaxSize(maxSize, minSize);

  return {
    size,
    minSize,
    maxSize: resolvedMaxSize,
    isDragging,
    startResize,
    resetSize,
    setSize,
    nudgeSize,
    handleKeyDown,
  };
}
