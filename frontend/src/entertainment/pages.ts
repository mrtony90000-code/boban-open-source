/* 按页面拆包（第四批 F 线 A1）。首包只留外壳、账号接入页和必须同步运行的逻辑；
   画像、播前、陪跑（含 hls.js）、复盘、助理、向导各自成块，进入时再下载。
   测试里 vitest 把本文件替换成 pages.eager.ts，组件同步渲染，原有测试不受影响。 */
import {lazyNamed} from "./lazy";

export const ClaudeProfilePage = lazyNamed(() => import("./ClaudeProfilePage"), "ClaudeProfilePage");
export const DataProgressPanel = lazyNamed(() => import("./DataProgressPanel"), "DataProgressPanel");
export const DouyinConnectionPanel = lazyNamed(() => import("./DouyinConnectionPanel"), "DouyinConnectionPanel");
export const EvidenceBrowser = lazyNamed(() => import("./EvidenceBrowser"), "EvidenceBrowser");
export const PreliveOpsPage = lazyNamed(() => import("./PreliveOps"), "PreliveOpsPage");
export const LiveRoom = lazyNamed(() => import("./LiveRoom"), "LiveRoom");
export const ReviewPage = lazyNamed(() => import("./ReviewPage"), "ReviewPage");
export const AssistantDock = lazyNamed(() => import("./AssistantDock"), "AssistantDock");
export const OnboardingWizard = lazyNamed(() => import("./OnboardingWizard"), "OnboardingWizard");
export const preloadPage = (key: string) => {
 const loaders: Record<string, () => Promise<unknown>> = {
  profile: () => import("./ClaudeProfilePage"), prep: () => import("./PreliveOps"), live: () => import("./LiveRoom"), review: () => import("./ReviewPage"),
 };
 void loaders[key]?.().catch(() => { /* The page's own boundary reports a real failure. */ });
};
