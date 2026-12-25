import { useReaderPrefs } from "@/lib/prefs";
import { useHashRoute } from "@/lib/router";
import { BookPage } from "@/pages/BookPage";
import { LibraryPage } from "@/pages/LibraryPage";
import { ReaderPage } from "@/pages/ReaderPage";

export function App() {
  const { route, navigate } = useHashRoute();
  const { prefs, updatePrefs } = useReaderPrefs();

  if (route.name === "reader") {
    return (
      <ReaderPage
        bookId={route.bookId}
        sectionId={route.sectionId}
        prefs={prefs}
        onUpdatePrefs={updatePrefs}
        onGoLibrary={() => navigate({ name: "library" })}
        onOpenBook={(bookId) => navigate({ name: "book", bookId })}
        onOpenSection={(bookId, sectionId) =>
          navigate({ name: "reader", bookId, sectionId })
        }
      />
    );
  }

  if (route.name === "book") {
    return (
      <BookPage
        bookId={route.bookId}
        prefs={prefs}
        onUpdatePrefs={updatePrefs}
        onGoLibrary={() => navigate({ name: "library" })}
        onOpenSection={(bookId, sectionId) =>
          navigate({ name: "reader", bookId, sectionId })
        }
      />
    );
  }

  return (
    <LibraryPage
      prefs={prefs}
      onUpdatePrefs={updatePrefs}
      onOpenBook={(bookId) => navigate({ name: "book", bookId })}
      onOpenSection={(bookId, sectionId) =>
        navigate({ name: "reader", bookId, sectionId })
      }
    />
  );
}
