interface BrandLogoProps {
  size?: number;
  className?: string;
}

export function BrandLogo({ size = 34, className = "" }: BrandLogoProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      className={className}
      aria-label="Crew Studio"
    >
      <rect width="64" height="64" rx="16" className="fill-zinc-950 dark:fill-zinc-100" />
      <rect
        x="1"
        y="1"
        width="62"
        height="62"
        rx="15"
        className="stroke-white/15 dark:stroke-black/10"
        strokeWidth="2"
      />
      <path
        d="M22 22L42 22L42 42L22 42Z"
        className="stroke-zinc-600 dark:stroke-zinc-400"
        strokeWidth="2"
        strokeLinejoin="round"
      />
      <path
        d="M32 14L50 32L32 50L14 32Z"
        className="stroke-zinc-50 dark:stroke-zinc-950"
        strokeWidth="2.3"
        strokeLinejoin="round"
      />
      <circle cx="32" cy="14" r="3.4" className="fill-zinc-50 dark:fill-zinc-950" />
      <circle cx="50" cy="32" r="3.4" className="fill-zinc-50 dark:fill-zinc-950" />
      <circle cx="32" cy="50" r="3.4" className="fill-zinc-50 dark:fill-zinc-950" />
      <circle cx="14" cy="32" r="3.4" className="fill-zinc-50 dark:fill-zinc-950" />
      <circle cx="32" cy="32" r="4.5" fill="#10B981" />
    </svg>
  );
}

interface AgentAvatarProps {
  name: string;
  color?: string;
  size?: "sm" | "md" | "lg";
  status?: "online" | "busy" | "offline" | "none";
}

function getInitials(name: string): string {
  const clean = name.trim();
  if (!clean) return "AI";
  const parts = clean.split(/\s+/);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase();
}

export function AgentAvatar({
  name,
  color = "#3b82f6",
  size = "md",
  status = "none",
}: AgentAvatarProps) {
  const sizeCls =
    size === "sm"
      ? "w-7 h-7 text-[10.5px] rounded-lg"
      : size === "lg"
      ? "w-10 h-10 text-[13px] rounded-xl"
      : "w-8 h-8 text-[11.5px] rounded-[10px]";

  const dotCls =
    size === "sm"
      ? "w-2 h-2 -bottom-0.5 -right-0.5 border-[1.5px]"
      : "w-2.5 h-2.5 -bottom-0.5 -right-0.5 border-2";

  return (
    <div
      className={`relative shrink-0 inline-flex items-center justify-center font-semibold tracking-tight select-none ${sizeCls}`}
      style={{
        background: `linear-gradient(155deg, ${color}24 0%, ${color}12 100%)`,
        border: `1px solid ${color}42`,
        color: color,
      }}
    >
      <span>{getInitials(name)}</span>
      {status !== "none" && (
        <span
          className={`rounded-full border-white dark:border-[#0C0C0E] absolute ${dotCls} ${
            status === "busy"
              ? "bg-amber-400 animate-pulse"
              : status === "online"
              ? "bg-emerald-500"
              : "bg-zinc-400 dark:bg-zinc-600"
          }`}
        />
      )}
    </div>
  );
}
