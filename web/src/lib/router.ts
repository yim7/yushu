import { useCallback, useEffect, useState } from "react";

export type Route =
  | { name: "library" }
  | { name: "book"; bookId: string }
  | { name: "reader"; bookId: string; sectionId: string };

export function parseHash(hash: string): Route {
  const parts = hash
    .replace(/^#\/?/, "")
    .split("/")
    .filter(Boolean)
    .map((part) => {
      try {
        return decodeURIComponent(part);
      } catch {
        return part;
      }
    });
  if (parts[0] === "book" && parts[1]) {
    return { name: "book", bookId: parts[1] };
  }
  if (parts[0] === "read" && parts[1] && parts[2]) {
    return { name: "reader", bookId: parts[1], sectionId: parts[2] };
  }
  return { name: "library" };
}

export function buildHash(route: Route): string {
  if (route.name === "book") return `#/book/${encodeURIComponent(route.bookId)}`;
  if (route.name === "reader") {
    return `#/read/${encodeURIComponent(route.bookId)}/${encodeURIComponent(route.sectionId)}`;
  }
  return "#/";
}

export function useHashRoute() {
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));

  useEffect(() => {
    const onHashChange = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const navigate = useCallback((next: Route) => {
    const targetHash = buildHash(next);
    if (window.location.hash === targetHash) {
      setRoute(next);
      return;
    }
    window.location.hash = targetHash;
  }, []);

  return { route, navigate };
}
