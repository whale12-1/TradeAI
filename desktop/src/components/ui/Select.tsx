import { forwardRef, type SelectHTMLAttributes } from "react";

export type SelectSize = "sm" | "md";

export interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "size"> {
  uiSize?: SelectSize;
}

const SIZE_CLASSES: Record<SelectSize, string> = {
  sm: "h-7 px-2 text-[11px]",
  md: "h-8 px-2.5 text-[12px]",
};

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { uiSize = "sm", className = "", children, ...props },
  ref,
) {
  return (
    <select
      ref={ref}
      className={`rounded-md bg-[#18181B] border border-white/[0.08] text-[#FAFAFA] focus:outline-none focus:border-white/[0.22] transition-colors cursor-pointer disabled:opacity-50 ${SIZE_CLASSES[uiSize]} ${className}`}
      {...props}
    >
      {children}
    </select>
  );
});
