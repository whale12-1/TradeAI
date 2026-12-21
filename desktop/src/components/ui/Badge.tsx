import type { HTMLAttributes } from "react";

export type BadgeVariant = "neutral" | "positive" | "negative" | "warning" | "accent";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
}

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  neutral: "bg-white/[0.06] text-[#A1A1AA]",
  positive: "bg-[#22C55E]/[0.12] text-emerald-400",
  negative: "bg-[#EF4444]/[0.12] text-red-400",
  warning: "bg-[#F59E0B]/[0.12] text-amber-400",
  accent: "bg-[#3B82F6]/[0.12] text-blue-400",
};

export function Badge({
  variant = "neutral",
  className = "",
  children,
  ...props
}: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium leading-none whitespace-nowrap shrink-0 ${VARIANT_CLASSES[variant]} ${className}`}
      {...props}
    >
      {children}
    </span>
  );
}
