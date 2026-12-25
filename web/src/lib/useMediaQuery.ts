import { useSyncExternalStore } from "react";

/** 订阅 CSS 媒体查询；SSR / 无 matchMedia 环境返回 fallback。 */
export function useMediaQuery(query: string, fallback = false): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const mql = typeof window !== "undefined" ? window.matchMedia?.(query) : undefined;
      if (!mql) return () => {};
      mql.addEventListener?.("change", onChange);
      return () => mql.removeEventListener?.("change", onChange);
    },
    () => {
      const mql = typeof window !== "undefined" ? window.matchMedia?.(query) : undefined;
      return mql ? mql.matches : fallback;
    },
    () => fallback,
  );
}

/** 手机竖屏：底部工具栏 + 底部抽屉。 */
export const PHONE_QUERY = "(max-width: 767px)";
/** 宽屏桌面：右侧原文常驻栏。 */
export const WIDE_QUERY = "(min-width: 1024px)";
/** 主要输入为触摸（手机 / iPad）：划词工具栏停靠底部，避开系统选区菜单。 */
export const COARSE_POINTER_QUERY = "(pointer: coarse)";
