/* G3：陪跑进行中请求屏幕常亮，停止后释放。
   主播用手机看建议时不碰屏幕，系统会按设置自动变暗、锁屏；静音的小窗视频拦不住熄屏。
   页面切走后浏览器会自动释放，回到页面时重新申请。不支持（旧版内置浏览器等）或被拒时返回
   "unsupported"，由页面提示一句「请把自动锁屏时间调长」。 */
import {useEffect, useState} from "react";

type Sentinel = {release: () => Promise<void>; addEventListener?: (type: "release", listener: () => void) => void};
type WakeLockApi = {request: (type: "screen") => Promise<Sentinel>};

export type ScreenAwake = "idle" | "on" | "unsupported";

function wakeLockApi(): WakeLockApi | null {
 if (typeof navigator === "undefined") return null;
 const api = (navigator as Navigator & {wakeLock?: WakeLockApi}).wakeLock;
 return api && typeof api.request === "function" ? api : null;
}

export function useScreenAwake(wanted: boolean): ScreenAwake {
 const [state, setState] = useState<ScreenAwake>("idle");
 useEffect(() => {
  if (!wanted) {setState("idle"); return;}
  const api = wakeLockApi();
  if (!api) {setState("unsupported"); return;}
  let sentinel: Sentinel | null = null, disposed = false, pending = false;
  const acquire = async () => {
   if (disposed || pending || sentinel || (typeof document !== "undefined" && document.visibilityState === "hidden")) return;
   pending = true;
   try {
    const next = await api.request("screen");
    if (disposed) {void next.release().catch(() => undefined); return;}
    sentinel = next;
    next.addEventListener?.("release", () => {if (sentinel === next) sentinel = null;});
    setState("on");
   } catch {
    // NotAllowedError (power saving, not visible, policy): say so; a later return to the page retries.
    // Refused while the page was hidden is not "unsupported": the next return to the page retries.
    if (!disposed && document.visibilityState !== "hidden") setState("unsupported");
   } finally {pending = false;}
  };
  const onVisible = () => {if (document.visibilityState === "visible") void acquire();};
  void acquire();
  document.addEventListener("visibilitychange", onVisible);
  return () => {
   disposed = true;
   document.removeEventListener("visibilitychange", onVisible);
   const held = sentinel; sentinel = null;
   if (held) void held.release().catch(() => undefined);
  };
 }, [wanted]);
 return state;
}
