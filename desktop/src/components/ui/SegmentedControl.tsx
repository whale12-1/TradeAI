export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  title?: string;
  testId?: string;
  disabled?: boolean;
  badge?: string | number;
}

export interface SegmentedControlProps<T extends string> {
  value: T;
  options: ReadonlyArray<SegmentedOption<T>>;
  onChange: (next: T) => void;
  ariaLabel?: string;
  size?: "xs" | "sm";
  className?: string;
  testId?: string;
}

export function SegmentedControl<T extends string>({
  value,
  options,
  onChange,
  ariaLabel,
  size = "sm",
  className = "",
  testId,
}: SegmentedControlProps<T>) {
  const btnHeight = size === "xs" ? "h-5 px-2 text-[10.5px]" : "h-6 px-2.5 text-[11px]";
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      data-testid={testId}
      className={`inline-flex items-center gap-0.5 rounded-md bg-[#18181B] border border-white/[0.06] p-0.5 shrink-0 ${className}`}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            disabled={opt.disabled}
            aria-pressed={active}
            title={opt.title}
            data-testid={opt.testId}
            onClick={() => onChange(opt.value)}
            className={`${btnHeight} rounded font-medium whitespace-nowrap inline-flex items-center gap-1 cursor-pointer transition-colors disabled:opacity-45 disabled:cursor-not-allowed ${
              active
                ? "bg-[#27272A] text-[#FAFAFA]"
                : "bg-transparent text-[#A1A1AA] hover:text-[#FAFAFA] hover:bg-white/[0.04]"
            }`}
          >
            <span>{opt.label}</span>
            {opt.badge !== undefined && (
              <span className="text-[9.5px] font-num opacity-75">{opt.badge}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
