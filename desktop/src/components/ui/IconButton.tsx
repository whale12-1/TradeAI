import { forwardRef, type ButtonHTMLAttributes } from "react";

export type IconButtonSize = "xs" | "sm" | "md";

export interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  size?: IconButtonSize;
  active?: boolean;
  tone?: "default" | "danger" | "positive" | "warning";
}

const SIZE_CLASSES: Record<IconButtonSize, string> = {
  xs: "h-6 w-6 rounded-md",
  sm: "h-7 w-7 rounded-md",
  md: "h-8 w-8 rounded-md",
};

const TONE_CLASSES: Record<NonNullable<IconButtonProps["tone"]>, string> = {
  default: "text-[#A1A1AA] hover:text-[#FAFAFA] hover:bg-white/[0.06] hover:border-white/[0.08]",
  danger: "text-[#A1A1AA] hover:text-red-400 hover:bg-red-500/12 hover:border-red-500/20",
  positive:
    "text-[#A1A1AA] hover:text-emerald-400 hover:bg-emerald-500/12 hover:border-emerald-500/20",
  warning: "text-[#A1A1AA] hover:text-amber-400 hover:bg-amber-500/12 hover:border-amber-500/20",
};

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  {
    size = "sm",
    active = false,
    tone = "default",
    type = "button",
    className = "",
    ...props
  },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={`inline-flex items-center justify-center shrink-0 border cursor-pointer transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${SIZE_CLASSES[size]} ${
        active
          ? "bg-[#222226] border-white/[0.14] text-[#FAFAFA]"
          : `bg-transparent border-transparent ${TONE_CLASSES[tone]}`
      } ${className}`}
      {...props}
    />
  );
});
