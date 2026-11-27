import { useEffect, useLayoutEffect, useState } from "react";
import type { ITheme } from "@xterm/xterm";

export const THEME_CHOICES = ["dark", "light", "contrast", "midnight", "phosphor", "system"] as const;
type ThemeChoice = typeof THEME_CHOICES[number];
type ResolvedTheme = Exclude<ThemeChoice, "system">;

const STORAGE_KEY = "mac-theme";
const SYSTEM_LIGHT = "(prefers-color-scheme: light)";

function readChoice(): ThemeChoice {
  const stored = window.localStorage.getItem(STORAGE_KEY);
  return THEME_CHOICES.find((choice) => choice === stored) ?? "dark";
}

export function useTheme() {
  const [choice, setChoice] = useState(readChoice);
  const [systemLight, setSystemLight] = useState(() => window.matchMedia(SYSTEM_LIGHT).matches);
  const resolved = choice === "system" ? (systemLight ? "light" : "dark") : choice;

  useEffect(() => {
    const media = window.matchMedia(SYSTEM_LIGHT);
    const update = () => setSystemLight(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = resolved;
    const chromeColor = getComputedStyle(root).getPropertyValue("--theme-shell").trim() || "#101713";
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", chromeColor);
  }, [resolved]);

  function choose(next: ThemeChoice) {
    window.localStorage.setItem(STORAGE_KEY, next);
    setChoice(next);
  }

  return { choice, choose, resolved };
}

export type TerminalAppearance = {
  theme: ITheme;
  minimumContrastRatio: number;
};

export const TERMINAL_APPEARANCES: Record<ResolvedTheme, TerminalAppearance> = {
  dark: {
    minimumContrastRatio: 1,
    theme: {
      background: "#101713",
      foreground: "#e9f2ec",
      cursor: "#9be5b3",
      selectionBackground: "#41664d88",
    },
  },
  light: {
    minimumContrastRatio: 4.5,
    theme: {
      background: "#f6f8fc",
      foreground: "#233249",
      cursor: "#1559a1",
      cursorAccent: "#fff",
      selectionBackground: "#b9d7f877",
      black: "#202939",
      red: "#a12e39",
      green: "#146044",
      yellow: "#835208",
      blue: "#1559a1",
      magenta: "#773882",
      cyan: "#176777",
      white: "#4c617c",
    },
  },
  contrast: {
    minimumContrastRatio: 7,
    theme: {
      background: "#000000",
      foreground: "#ffffff",
      cursor: "#ffff74",
      cursorAccent: "#000000",
      selectionBackground: "#a1eeff70",
    },
  },
  midnight: {
    minimumContrastRatio: 4.5,
    theme: {
      background: "#0b1024",
      foreground: "#e0e4ff",
      cursor: "#c8adff",
      cursorAccent: "#17112d",
      selectionBackground: "#a18ef577",
      red: "#ff93b5",
      green: "#99f2dd",
      yellow: "#ffe0b3",
      blue: "#a7c9ff",
      magenta: "#cfbbff",
      cyan: "#a8eaff",
      white: "#e0e4ff",
    },
  },
  phosphor: {
    minimumContrastRatio: 4.5,
    theme: {
      background: "#140d07",
      foreground: "#f4dcbd",
      cursor: "#ffca83",
      cursorAccent: "#211107",
      selectionBackground: "#df9f4f66",
      red: "#ffab91",
      green: "#d6e7a7",
      yellow: "#ffcf7e",
      blue: "#b2cade",
      magenta: "#f6acc7",
      cyan: "#b3d9d5",
      white: "#fff0d6",
    },
  },
};
