export type ThemeChoice = "mono-light" | "mono-dark" | "system";
const KEY = "micro.theme";

export function savedTheme(): ThemeChoice | null {
  try {
    const t = localStorage.getItem(KEY);
    return t === "mono-light" || t === "mono-dark" || t === "system" ? t : null;
  } catch {
    return null;
  }
}

export function applyTheme(choice: ThemeChoice, persist = false): void {
  const root = document.documentElement;
  if (choice === "system") delete root.dataset.theme;
  else root.dataset.theme = choice;
  if (!persist) return;
  try {
    localStorage.setItem(KEY, choice);
  } catch {
    /* storage blocked */
  }
}
