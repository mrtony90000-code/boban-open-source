import {useEffect, useRef, useState} from "react";

/** Hold-to-talk recording with MediaRecorder（第四批 F 线：完整兼容 Safari）。
 * - 拿不到麦克风时按原因分类（没授权 / 没设备 / 被占用 / 不支持），页面据此给出分步引导；
 * - 「unavailable」不再一次失败就永久锁死：主播改好设置后点「重新检测麦克风」即可；
 * - 第一次按下时浏览器会弹授权框，松手早于授权完成时不录音，提示「再按住说话」；
 * - 所有提示都是中文，不把 Safari 的英文 DOMException 原文给主播看。 */
export type VoiceState = "idle" | "recording" | "unavailable";
export type VoiceProblem = "denied" | "no-device" | "busy" | "unsupported" | "insecure" | "failed";

// Safari 18.4+ records WebM/Opus; older Safari only MP4/AAC. The server accepts both.
const TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];

export function voiceSupported() {
 return typeof window !== "undefined" && typeof (window as any).MediaRecorder === "function" && !!navigator.mediaDevices?.getUserMedia;
}

function initialProblem(): VoiceProblem | undefined {
 if (typeof window === "undefined") return "unsupported";
 if (window.isSecureContext === false) return "insecure";
 return voiceSupported() ? undefined : "unsupported";
}

export function classifyMicError(cause: unknown): VoiceProblem {
 const name = (cause as {name?: string})?.name || "";
 if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") return "denied";
 if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") return "no-device";
 if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") return "busy";
 if (name === "NotSupportedError" || name === "TypeError") return "unsupported";
 return "failed";
}

export const problemText: Record<VoiceProblem, string> = {
 denied: "浏览器还没允许使用麦克风。",
 "no-device": "没有检测到麦克风设备。",
 busy: "麦克风正被其他程序占用（如直播伴侣、OBS、会议软件）。",
 unsupported: "当前浏览器不支持网页录音。",
 insecure: "当前网址不是安全连接，浏览器不允许录音。",
 failed: "麦克风暂时打不开。",
};

export function useVoiceInput(maxSeconds: number, onAudio: (audio: Blob) => void) {
 const first = initialProblem();
 const [state, setState] = useState<VoiceState>(first ? "unavailable" : "idle");
 const [problem, setProblem] = useState<VoiceProblem | undefined>(first);
 const [hint, setHint] = useState("");
 const recorder = useRef<MediaRecorder | null>(null), chunks = useRef<Blob[]>([]), timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
 const stream = useRef<MediaStream | null>(null), wanted = useRef(false), requesting = useRef(false);
 const onAudioRef = useRef(onAudio); onAudioRef.current = onAudio;
 const alive = useRef(true);
 const release = () => {stream.current?.getTracks().forEach(track => track.stop()); stream.current = null;};
 useEffect(() => {
  alive.current = true;
  return () => {
   // Leaving the page stops the microphone and drops a half-finished recording (no upload).
   alive.current = false; wanted.current = false; clearTimeout(timer.current);
   const current = recorder.current; recorder.current = null;
   if (current && current.state !== "inactive") {current.ondataavailable = null; current.onstop = () => release(); try {current.stop();} catch {release();}}
   else release();
  };
 }, []);

 function fail(next: VoiceProblem) {
  wanted.current = false; release();
  setProblem(next); setState("unavailable"); setHint("");
 }

 async function start() {
  if (state !== "idle" || requesting.current) return;
  wanted.current = true; requesting.current = true; setHint("");
  // First use: the browser shows its own permission prompt and getUserMedia waits for it.
  const prompt = setTimeout(() => {if (requesting.current) setHint("请在浏览器弹出的提示里点「允许」使用麦克风，然后再按住说话。");}, 600);
  let media: MediaStream;
  try {
   media = await navigator.mediaDevices.getUserMedia({audio: true});
  } catch (cause) {
   clearTimeout(prompt); requesting.current = false; fail(classifyMicError(cause)); return;
  }
  clearTimeout(prompt); requesting.current = false;
  if (!alive.current) {media.getTracks().forEach(track => track.stop()); return;}
  stream.current = media;
  if (!wanted.current) {release(); setHint("麦克风已允许，请再按住说话。"); return;} // released before permission
  setHint("");
  const Recorder = (window as any).MediaRecorder as typeof MediaRecorder;
  const supported = (value: string) => {try {return typeof Recorder.isTypeSupported !== "function" || Recorder.isTypeSupported(value);} catch {return false;}};
  const type = TYPES.find(supported);
  let value: MediaRecorder;
  try {value = new Recorder(media, type ? {mimeType: type} : undefined);}
  catch {
   try {value = new Recorder(media);} catch {fail("unsupported"); return;}
  }
  chunks.current = [];
  value.ondataavailable = event => {if (event.data?.size) chunks.current.push(event.data);};
  value.onstop = () => {
   release();
   const kind = (value.mimeType || type || "audio/mp4").split(";")[0] || "audio/mp4";
   const blob = new Blob(chunks.current, {type: kind});
   if (blob.size && alive.current) onAudioRef.current(blob);
  };
  try {value.start();} catch {fail("failed"); return;}
  recorder.current = value; setState("recording");
  timer.current = setTimeout(stop, maxSeconds * 1000);
 }

 function stop() {
  wanted.current = false; clearTimeout(timer.current);
  if (recorder.current && recorder.current.state !== "inactive") {try {recorder.current.stop();} catch {release();}}
  recorder.current = null;
  setState(current => current === "recording" ? "idle" : current);
 }

 /** 主播改好浏览器/系统设置后重新检测；成功后恢复「按住说话」。 */
 async function retry(): Promise<boolean> {
  const blocked = initialProblem();
  if (blocked) {fail(blocked); return false;}
  try {
   const media = await navigator.mediaDevices.getUserMedia({audio: true});
   media.getTracks().forEach(track => track.stop());
  } catch (cause) {fail(classifyMicError(cause)); return false;}
  setProblem(undefined); setState("idle"); setHint("麦克风可以用了，按住按钮说话。");
  return true;
 }

 const reason = problem ? problemText[problem] : "";
 return {state, reason, problem, hint, start, stop, retry};
}
