import React from "react";
import ReactDOM from "react-dom/client";
import {EntertainmentApp, FIRST_SCREEN_EVENT} from "./App";
import {AppErrorBoundary} from "./AppErrorBoundary";
import {watchForUpdates} from "./version-check";
import "./design.css";
import "./design-tokens.css";
import "./frame.css";
import "./brand.css";
import "./r7-visual.css";

/* 首屏骨架（entertainment.html 内联）先显示；入口样式表以 preload 方式加载，
   等它到位再渲染，避免一瞬间的无样式页面。最多等 8 秒，之后照常渲染。 */
function stylesReady(timeoutMs = 8000): Promise<void> {
 const applied = (link: HTMLLinkElement) => link.rel === "stylesheet" && !!link.sheet;
 const pending = Array.from(document.querySelectorAll<HTMLLinkElement>("link[data-app-css]")).filter(link => !applied(link));
 if (!pending.length) return Promise.resolve();
 return new Promise(resolve => {
  let left = pending.length;
  const settle = (link: HTMLLinkElement, onLoad: () => void) => {link.removeEventListener("load", onLoad); if (--left <= 0) resolve();};
  for (const link of pending) {
   // The preload's load event flips rel to "stylesheet"; a second load event follows once applied.
   const onLoad = () => {if (applied(link)) settle(link, onLoad);};
   link.addEventListener("load", onLoad);
   link.addEventListener("error", () => {link.rel = "stylesheet"; settle(link, onLoad);}, {once: true});
  }
  setTimeout(resolve, timeoutMs);
 });
}

/* 首屏可操作后，空闲时预取最常用的两页，切过去不用再等下载。
   H-6：等首屏真的读完（App 发出 FIRST_SCREEN_EVENT）再开始数；Safari 没有 requestIdleCallback，
   原来固定 3 秒就开始下载陪跑页的大包，慢网络下会和首屏抢带宽。最多等 20 秒。 */
function prefetchLikelyPages() {
 const idle = (window as Window & {requestIdleCallback?: (cb: () => void, options?: {timeout: number}) => void}).requestIdleCallback;
 const run = () => {void import("./pages").then(module => {module.preloadPage("live"); module.preloadPage("prep");});};
 let started = false;
 const start = () => {if (started) return; started = true; window.removeEventListener(FIRST_SCREEN_EVENT, start); window.setTimeout(() => idle ? idle(run, {timeout: 4000}) : run(), 2000);};
 window.addEventListener(FIRST_SCREEN_EVENT, start);
 window.setTimeout(start, 20000);
}

type BootWindow = Window & {__bobanBooted?: boolean; __bobanBootDone?: () => void};
void stylesReady().then(() => {
 ReactDOM.createRoot(document.getElementById("root")!).render(<React.StrictMode><AppErrorBoundary><EntertainmentApp/></AppErrorBoundary></React.StrictMode>);
 const boot = window as BootWindow;
 boot.__bobanBooted = true;
 boot.__bobanBootDone?.();
 watchForUpdates();
 prefetchLikelyPages();
});
