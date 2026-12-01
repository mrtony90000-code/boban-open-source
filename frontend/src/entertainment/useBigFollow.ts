/* B3 / G7（演示②）：「大字跟随」开关。
   电脑和手机竖屏默认不进；手机横屏（高 ≤500）默认进。两种情况各记一份主播的选择（存在这台设备上）。 */
import { useCallback, useEffect, useState } from "react";

export const LANDSCAPE_PHONE_QUERY = "(max-height: 500px) and (orientation: landscape) and (pointer: coarse)";
const KEY = "boban.live.bigFollow.";

function landscapeNow() {
  return typeof window.matchMedia === "function" && window.matchMedia(LANDSCAPE_PHONE_QUERY).matches;
}

function stored(landscape: boolean): boolean | null {
  try {
    const value = window.localStorage.getItem(KEY + (landscape ? "landscape" : "other"));
    return value === "on" ? true : value === "off" ? false : null;
  } catch {
    return null;
  }
}

export function useBigFollow(): [boolean, (on: boolean) => void, boolean] {
  const [landscape, setLandscape] = useState(landscapeNow);
  const [, redraw] = useState(0);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(LANDSCAPE_PHONE_QUERY);
    const change = () => setLandscape(query.matches);
    query.addEventListener?.("change", change);
    return () => query.removeEventListener?.("change", change);
  }, []);
  const choice = stored(landscape);
  const set = useCallback(
    (on: boolean) => {
      try {
        window.localStorage.setItem(KEY + (landscape ? "landscape" : "other"), on ? "on" : "off");
        delete memory[landscape ? "landscape" : "other"];
      } catch {
        /* storage off: the choice lasts until the page reloads */
        memory[landscape ? "landscape" : "other"] = on;
      }
      redraw((value) => value + 1);
    },
    [landscape],
  );
  const fallback = memory[landscape ? "landscape" : "other"];
  // A choice that could not be saved (storage full or off) wins over an older saved one.
  return [fallback ?? choice ?? landscape, set, landscape];
}

const memory: { landscape?: boolean; other?: boolean } = {};
