import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type * as React from "react";
import { cn } from "@/lib/cn";

export const Sheet = DialogPrimitive.Root;
export const SheetTrigger = DialogPrimitive.Trigger;
export const SheetClose = DialogPrimitive.Close;

export function SheetContent({
  className,
  side = "right",
  title,
  subtitle,
  children,
  ...props
}: React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> & {
  side?: "left" | "right" | "bottom";
  title: string;
  subtitle?: string;
}) {
  const isBottom = side === "bottom";
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay
        className={cn(
          "anim-overlay fixed inset-0 z-50 backdrop-blur-[2px]",
          isBottom ? "bg-black/28" : "bg-black/35",
        )}
      />
      <DialogPrimitive.Content
        tabIndex={-1}
        onOpenAutoFocus={(event) => {
          if (props.onOpenAutoFocus) {
            props.onOpenAutoFocus(event);
            return;
          }
          event.preventDefault();
          (event.currentTarget as HTMLElement | null)?.focus();
        }}
        className={cn(
          "fixed z-50 flex flex-col bg-paper-raised text-ink shadow-[var(--shadow-lg)] outline-none",
          isBottom
            ? "anim-sheet-bottom inset-x-0 bottom-0 max-h-[82dvh] rounded-t-3xl border-t border-line pb-[env(safe-area-inset-bottom,0px)]"
            : side === "right"
              ? "anim-sheet-right top-0 right-0 bottom-0 w-[min(460px,92vw)] border-l border-line pt-[env(safe-area-inset-top,0px)] pb-[env(safe-area-inset-bottom,0px)]"
              : "anim-sheet-left top-0 bottom-0 left-0 w-[min(380px,86vw)] border-r border-line pt-[env(safe-area-inset-top,0px)] pb-[env(safe-area-inset-bottom,0px)]",
          className,
        )}
        {...props}
      >
        {isBottom && (
          <div className="flex justify-center pt-2.5 pb-1" aria-hidden="true">
            <span className="h-1 w-10 rounded-full bg-line" />
          </div>
        )}
        <div
          className={cn(
            "flex items-start justify-between gap-4 border-b border-line-soft",
            isBottom ? "px-5 pt-2 pb-3.5" : "px-5 py-4 sm:px-6 sm:py-5",
          )}
        >
          <div className="min-w-0">
            <DialogPrimitive.Title
              className={cn(
                "font-serif font-semibold text-ink",
                isBottom ? "text-base" : "text-lg sm:text-xl",
              )}
            >
              {title}
            </DialogPrimitive.Title>
            {subtitle && (
              <DialogPrimitive.Description className="mt-0.5 text-xs text-ink-faint">
                {subtitle}
              </DialogPrimitive.Description>
            )}
          </div>
          <DialogPrimitive.Close
            className="-mr-1 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-soft hover:bg-[var(--hover-tint)] hover:text-ink cursor-pointer"
            aria-label="关闭"
          >
            <X className="h-[18px] w-[18px]" />
          </DialogPrimitive.Close>
        </div>
        <div
          className={cn(
            "flex-1 overflow-y-auto overscroll-contain",
            isBottom ? "px-5 py-4" : "px-5 py-4 sm:px-6 sm:py-5",
          )}
        >
          {children}
        </div>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}
