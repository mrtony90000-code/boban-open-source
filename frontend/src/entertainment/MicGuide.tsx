import {useState} from "react";
import {problemText, type VoiceProblem} from "./useVoiceInput";

/* 拿不到麦克风时的分步引导（第四批 F 线：Safari 与麦克风）。
   按浏览器和系统给出具体路径；Safari 不会出现在 macOS「隐私与安全性 → 麦克风」列表里，
   它的网站麦克风权限在 Safari 自己的设置里，这一点要明确告诉主播。 */
type Env = {browser: "safari" | "chrome" | "edge" | "firefox" | "other"; os: "mac" | "ios" | "android" | "windows" | "other"};

export function detectEnv(ua = typeof navigator === "undefined" ? "" : navigator.userAgent, touch = typeof navigator === "undefined" ? 0 : navigator.maxTouchPoints || 0): Env {
 const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && touch > 1);
 const os: Env["os"] = ios ? "ios" : /Android/.test(ua) ? "android" : /Macintosh|Mac OS X/.test(ua) ? "mac" : /Windows/.test(ua) ? "windows" : "other";
 const browser: Env["browser"] = /Edg\//.test(ua) ? "edge" : /Firefox|FxiOS/.test(ua) ? "firefox" : /Chrome|CriOS|Chromium/.test(ua) ? "chrome" : /Safari/.test(ua) ? "safari" : "other";
 return {browser, os};
}

const site = () => (typeof location === "undefined" ? "本网站" : location.host);

export function micSteps(problem: VoiceProblem, env: Env = detectEnv()): string[] {
 if (problem === "no-device") return ["插上耳机麦克风，或确认电脑自带麦克风没有被关闭。", env.os === "mac" ? "打开「系统设置 → 声音 → 输入」，选中要用的麦克风，说话时能看到输入电平在跳。" : env.os === "windows" ? "打开「设置 → 系统 → 声音 → 输入」，选中要用的麦克风。" : "检查手机或电脑的声音输入设置。", "回到这里，点「重新检测麦克风」。"];
 if (problem === "busy") return ["关掉正在占用麦克风的程序（直播伴侣、OBS、腾讯会议、微信语音等），或在它们里面先停止使用麦克风。", "回到这里，点「重新检测麦克风」。"];
 if (problem === "unsupported") return ["请把浏览器更新到最新版本，推荐最新版 Chrome 或 Safari。", "如果是在 App 内置浏览器里打开的，请复制网址到 Chrome 或 Safari 打开。", "暂时也可以直接打字回答。"];
 if (problem === "insecure") return [`请用 https://${site()} 打开播伴AI。`];
 const steps: string[] = [];
 if (env.browser === "safari" && env.os === "mac") {
  steps.push(`点屏幕左上角菜单「Safari 浏览器 → 设置…（或偏好设置）→ 网站 → 麦克风」，在右边找到 ${site()}，改成「允许」，然后刷新本页（⌘R）。`);
  steps.push("Safari 不会出现在 macOS「系统设置 → 隐私与安全性 → 麦克风」的列表里，这是正常的，不用在那里找。");
  steps.push("如果仍然不行：退出 Safari（⌘Q）再重新打开本页。");
 } else if (env.os === "ios") {
  steps.push(env.browser === "safari" ? `点地址栏左边的「大小」图标 → 网站设置 → 麦克风，改成「允许」；或打开 iPhone「设置 → Safari 浏览器 → 麦克风」，改成「询问」或「允许」。` : "打开 iPhone「设置」，找到当前使用的浏览器，打开「麦克风」开关。");
 } else if (env.os === "android") {
  steps.push("点地址栏左边的图标 → 权限（或网站设置）→ 麦克风，改成「允许」。");
  steps.push("如果还是不行：打开手机「设置 → 应用 → 浏览器 → 权限 → 麦克风」，改成「允许」。");
 } else {
  const name = env.browser === "edge" ? "Microsoft Edge" : env.browser === "firefox" ? "Firefox" : "Google Chrome";
  steps.push("点地址栏左边的图标（网站信息）→ 麦克风，改成「允许」。");
  if (env.os === "mac") steps.push(`打开 macOS「系统设置 → 隐私与安全性 → 麦克风」，打开「${name}」的开关；改了之后需要退出并重新打开浏览器。`);
  if (env.os === "windows") steps.push("打开 Windows「设置 → 隐私和安全性 → 麦克风」，打开「麦克风访问」和「让桌面应用访问麦克风」。");
 }
 steps.push("回到这里，点「重新检测麦克风」。");
 return steps;
}

export function MicGuide({problem, onRetry}: {problem: VoiceProblem; onRetry: () => Promise<boolean>}) {
 const [checking, setChecking] = useState(false), [failed, setFailed] = useState(false);
 const retry = async () => {setChecking(true); setFailed(false); const ok = await onRetry(); setChecking(false); setFailed(!ok);};
 return <div className="mic-guide" role="status" aria-live="polite">
  <b>{problemText[problem]}可以按下面的步骤打开，或者先直接打字回答。</b>
  <ol>{micSteps(problem).map(step => <li key={step}>{step}</li>)}</ol>
  <div className="mic-guide-actions">
   {problem !== "unsupported" && problem !== "insecure" && <button type="button" className="btn btn-outline btn-sm" disabled={checking} onClick={() => void retry()}>{checking ? "正在检测…" : "重新检测麦克风"}</button>}
   {failed && <span>还没打开，再看一下上面的步骤。</span>}
  </div>
 </div>;
}
