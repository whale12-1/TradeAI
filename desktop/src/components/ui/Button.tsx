import { forwardRef, type ButtonHTMLAttributes } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "success";
export type ButtonSize = "xs" | "sm" | "md";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-[#FAFAFA] text-[#09090B] border border-transparent hover:bg-[#E4E4E7] font-medium",
  secondary:
    "bg-[#18181B] text-[#FAFAFA] border border-white/[0.08] hover:bg-[#222226] hover:border-white/[0.14] font-medium",
  ghost:
    "bg-transparent text-[#A1A1AA] border border-transparent hover:bg-white/[0.06] hover:text-[#FAFAFA] font-medium",
  danger:
    "bg-transparent text-red-400 border border-transparent hover:bg-red-500/15 hover:text-red-300 font-medium",
  success:
    "bg-transparent text-emerald-400 border border-transparent hover:bg-emerald-500/15 hover:text-emerald-300 font-medium",
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
  xs: "h-6 px-2 text-[10.5px] rounded-md gap-1",
  sm: "h-7 px-2.5 text-[11px] rounded-md gap-1.5",
  md: "h-8 px-3 text-[12px] rounded-md gap-1.5",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "sm", type = "button", className = "", ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={`inline-flex items-center justify-center whitespace-nowrap shrink-0 cursor-pointer transition-colors disabled:opacity-45 disabled:cursor-not-allowed ${VARIANT_CLASSES[variant]} ${SIZE_CLASSES[size]} ${className}`}
      {...props}
    />
  );
});
