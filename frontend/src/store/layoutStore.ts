import { create } from "zustand";
import { persist } from "zustand/middleware";

export const paneBounds = {
  railWidth: { min: 180, max: 320, initial: 228 },
  listWidth: { min: 272, max: 560, initial: 360 },
};
export type PaneWidth = keyof typeof paneBounds;
type Density = "comfortable" | "compact";

interface LayoutState {
  railWidth: number;
  listWidth: number;
  density: Density;
  setWidth: (pane: PaneWidth, width: number) => void;
  setDensity: (density: Density) => void;
}

export function clampPaneWidth(pane: PaneWidth, width: unknown) {
  const { min, max, initial } = paneBounds[pane];
  return typeof width === "number" && Number.isFinite(width)
    ? Math.max(min, Math.min(max, Math.round(width)))
    : initial;
}

export const useLayoutStore = create<LayoutState>()(persist(
  (set) => ({
    railWidth: paneBounds.railWidth.initial,
    listWidth: paneBounds.listWidth.initial,
    density: "comfortable",
    setWidth: (pane, width) => set({ [pane]: clampPaneWidth(pane, width) }),
    setDensity: (density) => set({ density }),
  }),
  {
    name: "inboxone-layout",
    merge: (stored, current) => {
      const layout = stored as Partial<LayoutState> | undefined;
      return {
        ...current,
        railWidth: clampPaneWidth("railWidth", layout?.railWidth),
        listWidth: clampPaneWidth("listWidth", layout?.listWidth),
        density: layout?.density === "compact" ? "compact" : "comfortable",
      };
    },
  },
));
