/* 问题反馈：全站任何地方都可以 openFeedback 打开反馈弹窗，
   由工作区框架（App.tsx）监听并显示。所有「请联系我们」都指向这里。 */
import {useSyncExternalStore} from "react";
import {api} from "./client";
import {noticePage, recentErrors, type RecentError} from "./notice";
import {runningBuild} from "./version-check";

export const feedbackEvent = "boban:open-feedback";
/** 引导主播去反馈入口时统一用这句（帮助菜单在桌面右上角，手机在「我的」里）。 */
export const FEEDBACK_HINT = "可以在「问题反馈」里告诉我们";

let available = false;
const listeners = new Set<() => void>();
/** 工作区读到功能开关后登记；入口关掉时，帮助菜单和报错条都不显示「问题反馈」。 */
export function setFeedbackAvailable(value: boolean) {
 if (available === value) return;
 available = value;
 listeners.forEach(listener => listener());
}
export const feedbackAvailable = () => available;
const subscribe = (listener: () => void) => {listeners.add(listener); return () => {listeners.delete(listener);};};
export const useFeedbackAvailable = () => useSyncExternalStore(subscribe, feedbackAvailable, feedbackAvailable);

export function openFeedback() {
 window.dispatchEvent(new CustomEvent(feedbackEvent));
}

export type FeedbackBody = {text: string; page?: string; version?: string; errors?: RecentError[]; screenshot?: string};

export function feedbackContext(): {page: string; version: string; errors: RecentError[]} {
 return {page: noticePage() || "播伴AI", version: runningBuild() || "", errors: recentErrors()};
}

export const submitFeedback = (body: FeedbackBody) => api<{id: string; received: boolean}>("/feedback", "POST", body);

const MAX_SIDE = 1600, MAX_BYTES = 2 * 1024 * 1024;

/** 截图缩到长边 1600、转 JPEG；读不出来时抛错。 */
export async function shrinkScreenshot(file: File): Promise<string> {
 if (!file.type.startsWith("image/")) throw new Error("not_image");
 const url = URL.createObjectURL(file);
 try {
  const image = await new Promise<HTMLImageElement>((resolve, reject) => {
   const img = new Image();
   img.onload = () => resolve(img); img.onerror = () => reject(new Error("unreadable"));
   img.src = url;
  });
  const scale = Math.min(1, MAX_SIDE / Math.max(image.naturalWidth || 1, image.naturalHeight || 1));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round((image.naturalWidth || 1) * scale));
  canvas.height = Math.max(1, Math.round((image.naturalHeight || 1) * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("no_canvas");
  context.fillStyle = "#fff"; context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  for (const quality of [0.82, 0.6, 0.4]) {
   const data = canvas.toDataURL("image/jpeg", quality);
   if (data.startsWith("data:image/jpeg") && data.length * 3 / 4 <= MAX_BYTES) return data;
  }
  throw new Error("too_large");
 } finally {URL.revokeObjectURL(url);}
}
