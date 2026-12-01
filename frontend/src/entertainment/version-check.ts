/* 「有新版本，点击刷新」（第四批 F 线 A1）
   构建时把构建号写进 JS（__BOBAN_BUILD__）和 /version.json。页面切回前台、获得焦点、
   每 5 分钟，以及某个分包加载失败时，读一次 /version.json；不一致就提示刷新。
   不自动刷新：主播可能正在陪跑，由主播自己点。 */
declare const __BOBAN_BUILD__: string | undefined;

export const versionEvent = "boban:new-version";
const running = typeof __BOBAN_BUILD__ === "string" ? __BOBAN_BUILD__ : "";
const disabled = () => !running || import.meta.env.MODE === "test" || import.meta.env.DEV;
let lastCheck = 0, found = "", inFlight: Promise<boolean> | null = null;

export const runningBuild = () => running;
export const newerBuild = () => found;

/** Reads /version.json; resolves true when the server has a different build. Never throws. */
export function checkForUpdate(force = false): Promise<boolean> {
 if (disabled()) return Promise.resolve(false);
 if (found) return Promise.resolve(true);
 if (inFlight) return inFlight;
 if (!force && Date.now() - lastCheck < 60_000) return Promise.resolve(false);
 lastCheck = Date.now();
 inFlight = fetch("/version.json", {cache: "no-store", credentials: "same-origin"})
  .then(response => response.ok ? response.json() : null)
  .then(value => {
   const build = value && typeof value.build === "string" ? value.build : "";
   if (build && build !== running) {
    found = build;
    window.dispatchEvent(new CustomEvent(versionEvent, {detail: {build}}));
    return true;
   }
   return false;
  })
  .catch(() => false)
  .finally(() => {inFlight = null;});
 return inFlight;
}

/** Starts the background checks once; returns a stop function (tests / hot reload). */
export function watchForUpdates(intervalMs = 5 * 60_000): () => void {
 if (disabled()) return () => {};
 const onVisible = () => {if (document.visibilityState === "visible") void checkForUpdate();};
 const onFocus = () => void checkForUpdate();
 document.addEventListener("visibilitychange", onVisible);
 window.addEventListener("focus", onFocus);
 const timer = window.setInterval(() => void checkForUpdate(true), intervalMs);
 return () => {document.removeEventListener("visibilitychange", onVisible); window.removeEventListener("focus", onFocus); window.clearInterval(timer);};
}
