import { Minus, Monitor, Moon, Plus, Sun } from "lucide-react";
import type * as React from "react";
import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Sheet, SheetContent, SheetTrigger } from "@/components/ui/sheet";
import { PHONE_QUERY, useMediaQuery } from "@/lib/useMediaQuery";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import { FONT_SIZE_MAX, FONT_SIZE_MIN } from "@/lib/prefs";
import type { ReaderDensity, ReaderFont, ReaderPrefs, ReaderTheme } from "@/lib/types";

interface AppearancePanelProps {
  prefs: ReaderPrefs;
  onChange: (patch: Partial<ReaderPrefs>) => void;
  /** 阅读页才显示「中文 / 双语」切换；书架页只调外观。 */
  showReadingMode?: boolean;
}

const THEMES: Array<{
  id: ReaderTheme;
  label: string;
  bg: string;
  fg: string;
  icon?: React.ComponentType<{ className?: string }>;
}> = [
  { id: "auto", label: "自动", bg: "linear-gradient(135deg,#fffdf9 50%,#1c1b18 50%)", fg: "#8b8375", icon: Monitor },
  { id: "paper", label: "宣纸", bg: "#fffdf9", fg: "#221f1a", icon: Sun },
  { id: "sepia", label: "羊皮", bg: "#f4ecdc", fg: "#2c2419" },
  { id: "night", label: "暗夜", bg: "#1c1b18", fg: "#e7e1d5", icon: Moon },
];

const DENSITIES: Array<{ id: ReaderDensity; label: string; lines: number }> = [
  { id: "compact", label: "紧凑", lines: 4 },
  { id: "comfortable", label: "适中", lines: 3 },
  { id: "airy", label: "宽松", lines: 2 },
];

const FONTS: Array<{ id: ReaderFont; label: string; sample: string; className: string }> = [
  { id: "serif", label: "宋体", sample: "永", className: "font-serif" },
  { id: "sans", label: "黑体", sample: "永", className: "font-sans" },
];

function SectionLabel({ children }: { children: React.ReactNode }) {
  return <p className="mb-2 text-[11px] font-semibold tracking-[0.08em] text-ink-faint">{children}</p>;
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: Array<{ id: T; node: React.ReactNode; title?: string }>;
  onChange: (id: T) => void;
  label: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="grid gap-1 rounded-xl bg-paper-soft p-1"
      style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}
    >
      {options.map((opt) => {
        const active = opt.id === value;
        return (
          <button
            key={opt.id}
            type="button"
            role="radio"
            aria-checked={active}
            title={opt.title}
            onClick={() => onChange(opt.id)}
            className={cn(
              "flex min-h-9 items-center justify-center gap-1.5 rounded-lg px-2 text-[13px] font-semibold transition-all cursor-pointer",
              active
                ? "bg-paper-raised text-ink shadow-[0_1px_3px_rgba(40,30,20,0.12)]"
                : "text-ink-soft hover:text-ink",
            )}
          >
            {opt.node}
          </button>
        );
      })}
    </div>
  );
}

export function AppearancePanel({ prefs, onChange, showReadingMode = false }: AppearancePanelProps) {
  const canShrink = prefs.fontSize > FONT_SIZE_MIN;
  const canGrow = prefs.fontSize < FONT_SIZE_MAX;
  return (
    <div className="space-y-5">
      {showReadingMode && (
        <div>
          <SectionLabel>阅读模式</SectionLabel>
          <Segmented
            label="阅读模式"
            value={prefs.bilingualInline ? "bi" : "zh"}
            onChange={(id) => onChange({ bilingualInline: id === "bi" })}
            options={[
              { id: "zh", node: "仅中文", title: "安静阅读译文，点击段落查看原文" },
              { id: "bi", node: "中英对照", title: "每段译文下方附英文原文" },
            ]}
          />
        </div>
      )}

      <div>
        <SectionLabel>字号</SectionLabel>
        <div className="flex items-center gap-3">
          <Button
            variant="icon"
            size="icon"
            className="h-10 w-10 shrink-0"
            disabled={!canShrink}
            onClick={() => onChange({ fontSize: prefs.fontSize - 1 })}
            aria-label="减小字号"
          >
            <Minus className="h-4 w-4" />
          </Button>
          <div className="relative flex-1">
            <input
              type="range"
              min={FONT_SIZE_MIN}
              max={FONT_SIZE_MAX}
              step={1}
              value={prefs.fontSize}
              onChange={(e) => onChange({ fontSize: Number(e.currentTarget.value) })}
              aria-label="正文字号"
              aria-valuetext={`${prefs.fontSize} 像素`}
              className="reader-range w-full"
              style={
                {
                  "--range-fill": `${((prefs.fontSize - FONT_SIZE_MIN) / (FONT_SIZE_MAX - FONT_SIZE_MIN)) * 100}%`,
                } as React.CSSProperties
              }
            />
            <div className="mt-1 flex justify-between text-[10px] text-ink-faint" aria-hidden="true">
              <span className="font-serif text-[12px]">A</span>
              <span className="tabular-nums font-semibold text-ink-soft">{prefs.fontSize}</span>
              <span className="font-serif text-[17px] leading-none">A</span>
            </div>
          </div>
          <Button
            variant="icon"
            size="icon"
            className="h-10 w-10 shrink-0"
            disabled={!canGrow}
            onClick={() => onChange({ fontSize: prefs.fontSize + 1 })}
            aria-label="增大字号"
          >
            <Plus className="h-4 w-4" />
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        <div>
          <SectionLabel>字体</SectionLabel>
          <Segmented
            label="正文字体"
            value={prefs.fontFamily}
            onChange={(id) => onChange({ fontFamily: id })}
            options={FONTS.map((f) => ({
              id: f.id,
              node: <span className={f.className}>{f.label}</span>,
            }))}
          />
        </div>
        <div>
          <SectionLabel>行距</SectionLabel>
          <Segmented
            label="行距与版宽"
            value={prefs.density}
            onChange={(id) => onChange({ density: id })}
            options={DENSITIES.map((d) => ({
              id: d.id,
              title: d.label,
              node: (
                <span className="flex flex-col items-center" aria-label={d.label}>
                  <span
                    aria-hidden="true"
                    className="flex w-4 flex-col"
                    style={{ gap: `${5 - d.lines}px` }}
                  >
                    {Array.from({ length: d.lines }).map((_, i) => (
                      <span key={i} className="h-[1.5px] rounded bg-current" />
                    ))}
                  </span>
                </span>
              ),
            }))}
          />
        </div>
      </div>

      <div>
        <SectionLabel>主题</SectionLabel>
        <div role="radiogroup" aria-label="纸张主题" className="grid grid-cols-4 gap-2">
          {THEMES.map((item) => {
            const active = prefs.theme === item.id;
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => onChange({ theme: item.id })}
                className="group flex flex-col items-center gap-1.5 cursor-pointer"
              >
                <span
                  className={cn(
                    "grid h-11 w-full place-items-center rounded-xl border font-serif text-[15px] font-semibold transition-all",
                    active
                      ? "border-accent ring-2 ring-accent/25"
                      : "border-line group-hover:border-ink-faint",
                  )}
                  style={{ background: item.bg, color: item.fg }}
                  aria-hidden="true"
                >
                  {item.id === "auto" && Icon ? (
                    <Icon className="h-4 w-4 text-[#8b8375]" />
                  ) : (
                    "文"
                  )}
                </span>
                <span
                  className={cn(
                    "text-[11px] font-medium",
                    active ? "text-accent" : "text-ink-soft",
                  )}
                >
                  {item.label}
                </span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

interface AppearancePopoverProps {
  prefs: ReaderPrefs;
  onChange: (patch: Partial<ReaderPrefs>) => void;
  trigger: React.ReactNode;
  align?: "start" | "center" | "end";
  showReadingMode?: boolean;
}

/**
 * 外观设置入口：桌面 / iPad 锚定为气泡面板；手机竖屏改为底部抽屉，
 * 避免气泡被底部工具栏或软键盘遮挡，也方便单手操作。
 */
export function AppearancePopover({
  prefs,
  onChange,
  trigger,
  align = "end",
  showReadingMode,
}: AppearancePopoverProps) {
  const isPhone = useMediaQuery(PHONE_QUERY);
  const [open, setOpen] = useState(false);
  if (isPhone) {
    return (
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetTrigger asChild>{trigger}</SheetTrigger>
        <SheetContent side="bottom" title="阅读外观" subtitle="设置会保存在这台设备上">
          <AppearancePanel prefs={prefs} onChange={onChange} showReadingMode={showReadingMode} />
        </SheetContent>
      </Sheet>
    );
  }
  return (
    <Popover>
      <PopoverTrigger asChild>{trigger}</PopoverTrigger>
      <PopoverContent align={align} className="w-[320px] p-5">
        <AppearancePanel prefs={prefs} onChange={onChange} showReadingMode={showReadingMode} />
      </PopoverContent>
    </Popover>
  );
}
