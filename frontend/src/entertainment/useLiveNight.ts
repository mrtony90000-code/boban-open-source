/* 决策第 10 项（确认演示）：实时陪跑页「夜间模式」。
   只在陪跑页生效：系统是深色就跟着深色，设置里可选「总是浅色」，记在这台设备上。
   做法：陪跑页在眼前时给 <body> 挂 data-live-night，live-night.css 只在这个属性下改颜色变量；
   离开陪跑页就摘掉，别的页面不受影响。 */
import { useCallback, useEffect, useState } from "react";

export type LiveAppearance = "auto" | "light";
export const LIVE_APPEARANCE_KEY = "boban.live.appearance";
const DARK_QUERY = "(prefers-color-scheme: dark)";

function readAppearance(): LiveAppearance {
  try {
    return window.localStorage.getItem(LIVE_APPEARANCE_KEY) === "light" ? "light" : "auto";
  } catch {
    return "auto";
  }
}

function systemDark() {
  return typeof window.matchMedia === "function" && window.matchMedia(DARK_QUERY).matches;
}

/** Returns [appearance, setAppearance, night]: `night` is whether the page is dark right now. */
export function useLiveNight(active: boolean): [LiveAppearance, (value: LiveAppearance) => void, boolean] {
  const [appearance, setState] = useState<LiveAppearance>(readAppearance);
  const [dark, setDark] = useState(systemDark);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(DARK_QUERY);
    const change = () => setDark(query.matches);
    query.addEventListener?.("change", change);
    return () => query.removeEventListener?.("change", change);
  }, []);
  const night = active && dark && appearance === "auto";
  useEffect(() => {
    if (!night || typeof document === "undefined") return;
    document.body.setAttribute("data-live-night", "");
    return () => document.body.removeAttribute("data-live-night");
  }, [night]);
  const setAppearance = useCallback((value: LiveAppearance) => {
    setState(value);
    try {
      if (value === "light") window.localStorage.setItem(LIVE_APPEARANCE_KEY, "light");
      else window.localStorage.removeItem(LIVE_APPEARANCE_KEY);
    } catch {
      /* storage off: the choice lasts while the page stays open */
    }
  }, []);
  return [appearance, setAppearance, night];
}
