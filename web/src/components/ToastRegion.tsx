import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface ToastItem {
  id: number;
  message: string;
  tone: "info" | "error";
}

interface ToastContextValue {
  pushToast: (message: string, tone?: "info" | "error") => void;
}

const ToastContext = createContext<ToastContextValue>({ pushToast: () => {} });

let nextToastId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);

  const pushToast = useCallback((message: string, tone: "info" | "error" = "info") => {
    const id = nextToastId++;
    setItems((prev) => [...prev, { id, message, tone }]);
    window.setTimeout(() => {
      setItems((prev) => prev.filter((item) => item.id !== id));
    }, 4200);
  }, []);

  return (
    <ToastContext.Provider value={{ pushToast }}>
      {children}
      <div
        className="pointer-events-none fixed right-5 bottom-5 z-[120] flex max-w-sm flex-col gap-2"
        aria-live="assertive"
        aria-atomic="true"
      >
        {items.map((item) => (
          <div
            key={item.id}
            className={cn(
              "pointer-events-auto rounded-xl border px-4 py-3 text-sm font-medium shadow-[var(--shadow-lg)]",
              item.tone === "error"
                ? "border-danger/40 bg-accent-wash text-danger"
                : "border-line bg-ink text-paper-raised",
            )}
          >
            {item.message}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}
