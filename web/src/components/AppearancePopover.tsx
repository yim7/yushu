import { Languages, Type } from "lucide-react";
import type * as React from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/cn";
import type { ReaderDensity, ReaderPrefs, ReaderTheme } from "@/lib/types";

interface AppearancePopoverProps {
  prefs: ReaderPrefs;
  onChange: (patch: Partial<ReaderPrefs>) => void;
  trigger?: React.ReactNode;
  align?: "start" | "center" | "end";
}

const THEMES: Array<{ id: ReaderTheme; label: string; swatch: string }> = [
  { id: "paper", label: "宣纸", swatch: "bg-[#fffdf9]" },
  { id: "sepia", label: "羊皮", swatch: "bg-[#ede4d2]" },
  { id: "night", label: "暗夜", swatch: "bg-[#1c1b18]" },
];

const DENSITIES: Array<{ id: ReaderDensity; label: string }> = [
  { id: "compact", label: "紧凑" },
  { id: "comfortable", label: "舒适" },
  { id: "airy", label: "宽松" },
];

export function AppearancePopover({
  prefs,
  onChange,
  trigger,
  align = "end",
}: AppearancePopoverProps) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        {trigger || (
          <Button variant="secondary" aria-label="阅读外观设置">
            <Type className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">外观</span>
          </Button>
        )}
      </PopoverTrigger>
      <PopoverContent align={align} className="space-y-4">
        <div className="space-y-2">
          <p className="text-[11px] font-semibold tracking-wider text-ink-faint">阅读模式</p>
          <div className="grid grid-cols-2 gap-1 rounded-xl border border-line bg-paper p-1">
            <button
              type="button"
              onClick={() => onChange({ bilingualInline: false })}
              aria-pressed={!prefs.bilingualInline}
              className={cn(
                "rounded-lg px-2 py-1.5 text-xs font-semibold transition-colors cursor-pointer",
                !prefs.bilingualInline
                  ? "bg-paper-raised text-accent shadow-xs"
                  : "text-ink-soft hover:text-ink",
              )}
            >
              安静中文
            </button>
            <button
              type="button"
              onClick={() => onChange({ bilingualInline: true })}
              aria-pressed={prefs.bilingualInline}
              className={cn(
                "inline-flex items-center justify-center gap-1 rounded-lg px-2 py-1.5 text-xs font-semibold transition-colors cursor-pointer",
                prefs.bilingualInline
                  ? "bg-paper-raised text-accent shadow-xs"
                  : "text-ink-soft hover:text-ink",
              )}
            >
              <Languages className="h-3.5 w-3.5" />
              逐段双语
            </button>
          </div>
        </div>

        <div className="space-y-2">
          <p className="text-[11px] font-semibold tracking-wider text-ink-faint">纸张主题</p>
          <div className="grid grid-cols-3 gap-2">
            {THEMES.map((item) => {
              const active = prefs.theme === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onChange({ theme: item.id })}
                  aria-pressed={active}
                  className={cn(
                    "flex items-center justify-center gap-1.5 rounded-xl border px-2 py-2 text-xs font-semibold transition-colors cursor-pointer",
                    active
                      ? "border-accent bg-accent-wash text-accent"
                      : "border-line bg-paper text-ink hover:border-accent/40",
                  )}
                >
                  <span
                    className={cn(
                      "h-3 w-3 rounded-full border border-black/15",
                      item.swatch,
                    )}
                    aria-hidden="true"
                  />
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>

        <div className="space-y-2">
          <p className="text-[11px] font-semibold tracking-wider text-ink-faint">正文字号</p>
          <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              className="rounded-xl"
              disabled={prefs.fontSize <= 15}
              onClick={() => onChange({ fontSize: Math.max(15, prefs.fontSize - 1) })}
              aria-label="减小字号"
            >
              A-
            </Button>
            <span className="min-w-14 text-center text-xs font-semibold tabular-nums text-ink-soft">
              {prefs.fontSize} px
            </span>
            <Button
              variant="secondary"
              size="sm"
              className="rounded-xl"
              disabled={prefs.fontSize >= 23}
              onClick={() => onChange({ fontSize: Math.min(23, prefs.fontSize + 1) })}
              aria-label="增大字号"
            >
              A+
            </Button>
          </div>
        </div>

        <div className="space-y-2">
          <p className="text-[11px] font-semibold tracking-wider text-ink-faint">行距与版宽</p>
          <div className="grid grid-cols-3 gap-1 rounded-xl border border-line bg-paper p-1">
            {DENSITIES.map((item) => {
              const active = prefs.density === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onChange({ density: item.id })}
                  aria-pressed={active}
                  className={cn(
                    "rounded-lg px-2 py-1.5 text-xs font-semibold transition-colors cursor-pointer",
                    active
                      ? "bg-paper-raised text-accent shadow-xs"
                      : "text-ink-soft hover:text-ink",
                  )}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
