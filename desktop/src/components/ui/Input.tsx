import { forwardRef, type InputHTMLAttributes } from "react";

export type InputSize = "sm" | "md";

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "size"> {
  uiSize?: InputSize;
}

const SIZE_CLASSES: Record<InputSize, string> = {
  sm: "h-7 px-2.5 text-[11.5px]",
  md: "h-8 px-2.5 text-[12px]",
};

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { uiSize = "sm", className = "", ...props },
  ref,
) {
  return (
    <input
      ref={ref}
      className={`w-full rounded-md bg-[#18181B] border border-white/[0.08] text-[#FAFAFA] placeholder:text-[#71717A] focus:outline-none focus:border-white/[0.22] transition-colors disabled:opacity-50 ${SIZE_CLASSES[uiSize]} ${className}`}
      {...props}
    />
  );
});
