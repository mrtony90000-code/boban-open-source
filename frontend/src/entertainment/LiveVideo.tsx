import {useEffect, useRef, useState} from "react";
import Hls from "hls.js";
import {api, APIError, boundedSignal} from "./client";
import type {ClientDiagnostic} from "./live-diagnostic-queue";

export type LivePlaybackIntent = {paused: boolean};

/** A pause counts as the viewer's only right after their own pointer/key input on the player. */
const GESTURE_WINDOW_MS = 1500;
/** Browser/system pauses (hidden tab, offscreen power saving, media keys) are resumed this often at most. */
const SYSTEM_RESUME_LIMIT = 3, SYSTEM_RESUME_WINDOW_MS = 60000, SYSTEM_RESUME_DELAY_MS = 800;
/** Fatal HLS errors get bounded in-place recovery before the parent shows a failure. */
const NETWORK_RECOVERIES = 3, MEDIA_RECOVERIES = 2;
/** A live player stuck buffering this long is nudged back to the live edge. */
const STALL_NUDGE_MS = 12000;
/** L-5 (R3): after the tab comes back, a picture that has not moved within this long is reloaded
    (Safari leaves a black, frozen frame behind a hidden tab). */
export const RETURN_CHECK_MS = 2500;

/** 方案 B : the page first plays the platform's own address; without a first frame
    (or stuck) this long it falls back to the server picture, which is kept ready meanwhile. */
export const DIRECT_START_MS = 8000, DIRECT_STALL_MS = 8000;
/** How long the page waits for "which picture?" before simply playing the server picture. */
export const PLAYBACK_QUERY_MS = 2500;
/** Re-ask before a direct address' signature runs out. */
const DIRECT_EXPIRY_MARGIN_MS = 60000;
/** 线 direct-first mode: while neither picture is ready the page asks again this often. */
export const PLAYBACK_POLL_MS = 2000;

type Playback = {mode: "direct" | "proxy" | "none"; epoch: number; proxy_url?: string | null; source_id?: string; sources?: {type: string; url: string}[]; expires_at?: string | null; codec?: string | null};
type DirectReason = "network" | "forbidden" | "expired" | "decode" | "stall" | "unsupported" | "codec" | "other";

const HEVC_PROBE = 'video/mp4; codecs="hvc1.1.6.L93.B0"';
const userAgent = () => (typeof navigator === "undefined" ? "" : navigator.userAgent || "");
/** Safari's own HLS player (macOS/iOS); Chromium-based browsers that now claim native HLS are not. */
export function appleNativeHls(ua = userAgent()): boolean {
 return /Safari\//.test(ua) && !/Chrome|Chromium|CriOS|Edg|OPR|Android|FxiOS|Firefox/.test(ua) || /iPhone|iPad|iPod/.test(ua);
}
/** Coarse browser label for the direct-play statistics, e.g. ``chrome-mac-157`` (never the full UA). */
export function browserLabel(ua = userAgent()): string {
 const family = /MicroMessenger/i.test(ua) ? "wechat" : /DingTalk/i.test(ua) ? "dingtalk" : /Lark|Feishu/i.test(ua) ? "feishu" : /Edg\//.test(ua) ? "edge" : /OPR\//.test(ua) ? "opera" : /Firefox|FxiOS/.test(ua) ? "firefox" : /CriOS|Chrome\//.test(ua) ? "chrome" : /Safari\//.test(ua) ? "safari" : "other";
 const os = /iPhone|iPad|iPod/.test(ua) ? "ios" : /Android/.test(ua) ? "android" : /Mac OS X/.test(ua) ? "mac" : /Windows/.test(ua) ? "win" : "other";
 const version = ({chrome: /(?:Chrome|CriOS)\/(\d+)/, edge: /Edg\/(\d+)/, firefox: /(?:Firefox|FxiOS)\/(\d+)/, safari: /Version\/(\d+)/} as Record<string, RegExp>)[family]?.exec(ua)?.[1];
 return `${family}-${os}${version ? "-" + version.slice(0, 4) : ""}`;
}
/** Can this browser decode the direct address' codec? Unknown codecs are tried (H.264 so far). */
function codecPlayable(codec: string | null | undefined, video: HTMLVideoElement): boolean {
 if (codec !== "hevc") return true;
 try {
  if (typeof MediaSource !== "undefined" && MediaSource.isTypeSupported?.(HEVC_PROBE)) return true;
  return appleNativeHls() && !!video.canPlayType(HEVC_PROBE);
 } catch { return false; }
}

/** The session and capture round a server-picture address belongs to (null for anything else).
 * 第二阶段第 3 步: an address on the session's own worker (`/live/w/<worker>/<sid>/…?vt=…`) also
 * gives where its playback queries go and the token they carry. */
export function playbackTarget(src: string): {sid: string; epoch: number; base: string; token?: string} | null {
 try {
  const url = new URL(src, "http://local.invalid");
  const match = /^\/api\/entertainment\/live\/(?:w\/(w[1-8])\/)?([^/]+)\/media\/index\.m3u8$/.exec(url.pathname);
  const epoch = Number(url.searchParams.get("epoch")), token = url.searchParams.get("vt") || undefined;
  if (!match || !Number.isSafeInteger(epoch) || epoch < 1) return null;
  return match[1] && token ? {sid: decodeURIComponent(match[2]), epoch, base: `/live/w/${match[1]}`, token} : {sid: decodeURIComponent(match[2]), epoch, base: "/live"};
 } catch { return null; }
}
/** A playback query to the session's worker taking longer than this goes to the controller. */
export const DIRECT_PLAYBACK_MS = 4_000;
/** One playback query of ``target``: on its worker with its token when it has one, bounded, and
 * asked of the controller instead when the worker does not answer (第二阶段第 3 步). */
async function playbackApi<T = any>(target: {sid: string; base: string; token?: string}, rest: string, method = "GET", body?: unknown, signal?: AbortSignal): Promise<T> {
 const plain = `/live/${encodeURIComponent(target.sid)}${rest}`;
 if (!target.token) return api<T>(plain, method, body, {signal});
 const bounded = boundedSignal(DIRECT_PLAYBACK_MS, signal);
 try { return await api<T>(`${target.base}/${encodeURIComponent(target.sid)}${rest}`, method, body, {signal: bounded, headers: {"X-Live-View-Token": target.token}}); }
 catch (error) {
  if (signal?.aborted || (error instanceof APIError && error.workspaceAnswer)) throw error;
  return api<T>(plain, method, body, {signal});
 }
}

function directHls(value: Playback | null | undefined): {url: string; id: string; expires: number | null} | null {
 if (value?.mode !== "direct" || !Array.isArray(value.sources)) return null;
 const hls = value.sources.find(item => item?.type === "hls" && typeof item.url === "string" && item.url.startsWith("https://"));
 if (!hls) return null;
 const expires = value.expires_at ? Date.parse(value.expires_at) : NaN;
 return {url: hls.url, id: String(value.source_id || hls.url), expires: Number.isFinite(expires) ? expires : null};
}

/** voice-chat rooms (语音厅/点唱厅) send one solid backdrop colour as their picture; the
    platform's own app draws seats on top. A picture this uniform this long gets an explanation. */
export const STILL_SAMPLE_MS = 2000, STILL_SAMPLES = 3, STILL_TOLERANCE = 12;
const STILL_GRID = 16;
/** Is every pixel of this RGBA sample within ``tolerance`` of the others on each channel? */
export function uniformPixels(data: ArrayLike<number>, tolerance = STILL_TOLERANCE): boolean {
 if (data.length < 4) return false;
 const low = [255, 255, 255], high = [0, 0, 0];
 for (let i = 0; i + 3 < data.length; i += 4) for (let c = 0; c < 3; c++) {const v = data[i + c];if (v < low[c]) low[c] = v;if (v > high[c]) high[c] = v;}
 return high.every((v, c) => v - low[c] <= tolerance);
}
export const NO_PICTURE_TITLE = "这场暂时没有主播画面";
export const NO_PICTURE_HINT = "可能是语音厅或主播关了摄像头，声音照常播放。";
export const NO_PICTURE_HINT_MUTED = "可能是语音厅或主播关了摄像头，点「开声音」就能听到声音。";

export const AUTOPLAY_BLOCKED_NOTICE = "画面已接入，点击播放（浏览器未允许自动播放）。";
/* L-5 (R3): no native controls — Safari drew its system play bar over the picture. Play/pause
   goes through the prompt below (autoplay refused, system pause, the viewer's own pause). */
export const SYSTEM_PAUSE_NOTICE = "浏览器暂停了直播画面，点击播放可继续。";

/**
 * Native HLS when supported; a failed native load gets one HLS.js fallback.
 * Window renewals remount this per capture epoch, so a new source must start playing on its
 * own unless the viewer paused it themselves: browser-initiated pauses never become intent.
 */
export function LiveVideo({src, onFailure, onEvent, playbackIntent, onStale, directFirst = false}: {src: string; onFailure: () => void; onEvent?: (event: ClientDiagnostic) => void; playbackIntent?: LivePlaybackIntent; /** L-5: the picture froze behind a hidden tab; the parent mounts a fresh player. */ onStale?: () => void;
 /** 线 (only while direct play is switched on): mounted as soon as the session runs, the
     player tries the direct picture on its own (the server picture may not be ready yet) and
     survives capture-round changes of ``src`` without reloading a direct picture. */
 directFirst?: boolean}) {
 const localIntent = useRef<LivePlaybackIntent>({paused: false}), intent = playbackIntent || localIntent.current;
 const latestSrc = useRef(src), srcChanged = useRef<((next: string) => void) | null>(null);
 latestSrc.current = src;
 // Direct-first players are keyed by the session, not by the capture round (no reload per round).
 const mountKey = directFirst ? `direct-first:${playbackTarget(src)?.sid ?? src}` : src;
 const [waitingPicture, setWaitingPicture] = useState(false);
 const element = useRef<HTMLVideoElement>(null), failure = useRef(onFailure), report = useRef(onEvent), stale = useRef(onStale);
 stale.current = onStale;
 const generation = useRef(0), playControl = useRef<(() => void) | null>(null);
 // L-5: without native controls the viewer turns the sound on here (muted by default so autoplay is allowed).
 const [muted,setMuted] = useState(true);
 useEffect(()=>{if(element.current)element.current.muted=muted;},[muted]);
 const [playNotice,setPlayNotice] = useState<{src:string;message:string}|null>(null), [playBusy,setPlayBusy] = useState(false), [pausedByUser,setPausedByUser] = useState(intent.paused);
 failure.current = onFailure; report.current = onEvent;
 useEffect(() => {
  const video = element.current;
  if (!video) return;
  const own=++generation.current;
  let hls: Hls | undefined, disposed = false, usedHls = false, frame: number | undefined;
  // 方案 B: what is playing now. ``direct`` is the platform address; the server picture is ``src``.
  let current = src, direct = false, directId = "", directFailed = false, framed = false;
  // statistics and the direct-first state.
  let directStartedAt = 0, directEngine: "native" | "hls" = "hls", directReported = false, directUrl = "";
  let pollTimer: ReturnType<typeof setTimeout> | undefined, lastSrc = src, polls = 0, asked = 0;
  let expiryTimer: ReturnType<typeof setTimeout> | undefined, lastReason: DirectReason = "other";
  const spentDirect = new Set<string>(), rereported = new Set<string>(), recentFallbacks: number[] = [];
  const noticeKey = mountKey; // prompts belong to this player, not to one capture round
  let directTimer: ReturnType<typeof setTimeout> | undefined;
  const target = playbackTarget(src);
  let abortQuery = () => {}, directEpoch = target?.epoch ?? 0;
  let loadGeneration=0, playRequest=0, autoAttempted=false, switching=true;
  let lastGesture=-Infinity, resumeOnVisible=false, networkRecoveries=0, mediaRecoveries=0;
  const systemResumes:number[]=[], timers=new Set<ReturnType<typeof setTimeout>>();
  let stallTimer: ReturnType<typeof setTimeout> | undefined;
  const later=(fn:()=>void,ms:number)=>{const id=setTimeout(()=>{timers.delete(id);if(!disposed && own===generation.current)fn();},ms);timers.add(id);return id;};
  video.autoplay=!intent.paused;
  setPlayNotice(null);setPlayBusy(false);setPausedByUser(intent.paused);
  const emit = (event: string, reason_code?: string) => {if(!disposed) report.current?.({stage:"player",event,reason_code,video_ready_state:video.readyState,video_network_state:video.networkState});};
  function requestPlay(manual=false) {
   if(disposed || own!==generation.current || (!manual && (autoAttempted || intent.paused)))return;
   if(!manual)autoAttempted=true;
   else {intent.paused=false;video!.autoplay=true;setPausedByUser(false);systemResumes.length=0;}
   const load=loadGeneration, request=++playRequest;
   const current=()=>!disposed && own===generation.current && load===loadGeneration && request===playRequest;
   setPlayBusy(true);
   let pending:Promise<void>|undefined;
   try {pending=video!.play();} catch(error) {pending=Promise.reject(error);}
   Promise.resolve(pending).then(()=>{
    if(current()){setPlayBusy(false);setPlayNotice(null);}
   },(error:unknown)=>{
    if(!current())return;
    setPlayBusy(false);
    const name=typeof (error as {name?:unknown}|null)?.name==="string"?(error as {name:string}).name:"";
    if(name==="AbortError" && (switching || intent.paused))return;
    const denied=name==="NotAllowedError";
    setPlayNotice({src:noticeKey,message:denied?AUTOPLAY_BLOCKED_NOTICE:"画面暂未开始播放，请点击重试。"});
    emit("error",denied?"permission_denied":name==="AbortError"?"player_aborted":name==="NotSupportedError"?"player_source_unsupported":"unclassified");
   });
  }
  playControl.current=()=>requestPlay(true);
  function resumeAfterSystemPause() {
   if(intent.paused || !video!.paused || video!.ended)return;
   if(document.hidden){resumeOnVisible=true;return;}
   const at=Date.now();
   while(systemResumes.length && at-systemResumes[0]>SYSTEM_RESUME_WINDOW_MS)systemResumes.shift();
   if(systemResumes.length>=SYSTEM_RESUME_LIMIT){setPlayNotice({src:noticeKey,message:SYSTEM_PAUSE_NOTICE});return;}
   systemResumes.push(at);
   later(()=>{if(!intent.paused && video!.paused && !video!.ended){autoAttempted=false;requestPlay();}},SYSTEM_RESUME_DELAY_MS);
  }
  // iOS native fullscreen and picture-in-picture controls never reach the page element.
  const nativeChrome=()=>document.pictureInPictureElement===video || (video as HTMLVideoElement & {webkitDisplayingFullscreen?:boolean}).webkitDisplayingFullscreen===true;
  const gesture=()=>{lastGesture=Date.now();};
  const gestures=["pointerdown","keydown"];
  for(const name of gestures)video.addEventListener(name,gesture);
  let returnCheck: ReturnType<typeof setTimeout> | undefined;
  const visibility=()=>{
   if(document.hidden)return;
   if(resumeOnVisible){resumeOnVisible=false;resumeAfterSystemPause();}
   // L-5: back from a hidden tab — if the picture does not move soon, ask for a fresh player.
   const before=video.currentTime;
   if(returnCheck!==undefined){clearTimeout(returnCheck);timers.delete(returnCheck);}
   returnCheck=later(()=>{returnCheck=undefined;if(intent.paused || document.hidden)return;if(video.readyState<2 || video.currentTime<=before){emit("retry","player_stale_after_hidden");stale.current?.();}},RETURN_CHECK_MS);
  };
  document.addEventListener("visibilitychange",visibility);
  const clearStall=()=>{if(stallTimer!==undefined){clearTimeout(stallTimer);timers.delete(stallTimer);stallTimer=undefined;}};
  const listeners = ["loadeddata","play","playing","waiting","stalled","ended","pause"].map(name => {
   const listener = () => {
    if(disposed || own!==generation.current)return;
    if(name==="play" && !video.paused){intent.paused=false;setPausedByUser(false);}
    if(name==="playing"){clearStall();clearDirectTimer();framed=true;networkRecoveries=0;mediaRecoveries=0;reportDirectFrame();if(intent.paused){video.pause();return;}setPlayNotice(null);setPlayBusy(false);}
    if((name==="waiting" || name==="stalled") && direct && directTimer===undefined && !video.paused && !intent.paused)directTimer=later(()=>{directTimer=undefined;if(direct && !intent.paused && !document.hidden)fallBack("stall");},DIRECT_STALL_MS);
    if(name==="pause" && !switching && !video.error && !video.ended){
     clearStall();
     if(!document.hidden && (Date.now()-lastGesture<=GESTURE_WINDOW_MS || nativeChrome())){intent.paused=true;video.autoplay=false;playRequest++;setPlayBusy(false);setPausedByUser(true);}
     else {emit("retry","player_system_pause");resumeAfterSystemPause();}
    }
    if((name==="waiting" || name==="stalled") && hls && stallTimer===undefined)stallTimer=later(()=>{stallTimer=undefined;if(video.paused || intent.paused)return;emit("retry","player_network_error");const edge=hls?.liveSyncPosition;if(typeof edge==="number" && Number.isFinite(edge) && edge>video.currentTime)video.currentTime=edge;hls?.startLoad();},STALL_NUDGE_MS);
    if(name!=="pause" && name!=="play")emit(name);
   }; video.addEventListener(name,listener);return {name,listener};
  });
  const canPlay=()=>{if(disposed)return;switching=false;if(video!.readyState>=2)requestPlay();};
  video.addEventListener("canplay",canPlay);
  if(typeof video.requestVideoFrameCallback === "function") frame=video.requestVideoFrameCallback(()=>emit("first_frame"));
  function clearDirectTimer(){if(directTimer!==undefined){clearTimeout(directTimer);timers.delete(directTimer);directTimer=undefined;}}
  /** Statistics only: the first frame of a direct address (once per address). */
  function reportDirectFrame(){
   if(!direct || directReported || !target)return;
   directReported=true;
   void playbackApi(target,"/playback/report","POST",{epoch:directEpoch,first_frame_ms:Math.min(600000,Math.max(0,Math.round(Date.now()-directStartedAt))),browser:browserLabel(),engine:directEngine}).catch(()=>undefined);
  }
  /** Direct-first: the server picture failing belongs to a round the page has already left. */
  function serverPictureOutdated(){
   if(!directFirst || direct)return false;
   const playing=playbackTarget(current), latest=playbackTarget(latestSrc.current);
   return !!playing && !!latest && playing.epoch<latest.epoch;
  }
  function clearPoll(){if(pollTimer!==undefined){clearTimeout(pollTimer);timers.delete(pollTimer);pollTimer=undefined;}}
  function resetLoad(){loadGeneration++;playRequest++;autoAttempted=false;switching=true;framed=false;setPlayBusy(false);setPlayNotice(null);}
  /** Plays ``url``: native HLS where the browser has it, otherwise HLS.js (one fallback). */
  function begin(url: string, isDirect: boolean) {
   if (disposed) return;
   clearDirectTimer();clearStall();
   if (hls) {hls.destroy();hls = undefined;}
   clearPoll();
   if (directFirst) setWaitingPicture(false);
   current = url;direct = isDirect;usedHls = false;
   resetLoad();
   video!.removeAttribute("src");
   if (isDirect) {
    directStartedAt = Date.now();directReported = false;directUrl = url;
    // No first frame within the bound: the server picture takes over (it is kept ready).
    // A picture that loaded but sits paused (the browser refused autoplay) is not a failure.
    directTimer = later(() => {directTimer = undefined;if (direct && !framed && !intent.paused && !document.hidden && !(video!.paused && video!.readyState >= 2)) fallBack("stall");}, DIRECT_START_MS);
   }
   // A direct address plays in Safari's own HLS player; other browsers that claim native HLS
   // (recent Chromium) use HLS.js, whose native player rejected real addresses on.
   const native = !!video!.canPlayType("application/vnd.apple.mpegurl") && (!isDirect || appleNativeHls() || !Hls.isSupported());
   if (isDirect) directEngine = native ? "native" : "hls";
   if (native) {video!.src = url;video!.load?.();}
   else startHls();
  }
  /** Direct play failed: tell the server (it answers with the server picture) and play ``src``. */
  function fallBack(reason: DirectReason, loaded = true) {
   if (disposed || !direct || directFailed) return;
   directFailed = true;lastReason = reason;recentFallbacks.push(Date.now());
   emit("retry", reason === "decode" ? "player_decode_error" : reason === "unsupported" || reason === "codec" ? "player_source_unsupported" : "player_network_error");
   const body = {epoch: directEpoch, reason, browser: browserLabel(), engine: directEngine, elapsed_ms: Math.min(86400000, Math.max(0, Math.round(Date.now() - directStartedAt)))};
   if (directFirst && target) {
    // The server picture may not be ready yet: play whatever the answer offers, else wait.
    spentDirect.add(reason === "expired" ? directUrl : directId); // an expired signature spends that address only
    if (loaded) stopPicture(); else direct = false; // a skipped address never replaced the picture
    const mine = ++asked;
    void playbackApi<Playback>(target, "/playback/fallback", "POST", body).then(value => {if (mine === asked) choose(value);}, () => {if (mine === asked) choose(null);});
    return;
   }
   if (target) void playbackApi(target, "/playback/fallback", "POST", body).catch(() => undefined);
   begin(src, false);
  }
  /** Direct-first: stop showing anything (the overlay says the picture is coming). */
  function stopPicture() {
   clearDirectTimer();clearStall();
   if (hls) {hls.destroy();hls = undefined;}
   direct = false;resetLoad();video!.removeAttribute("src");video!.load?.();
  }
  /** Direct-first: neither picture is ready; ask again shortly. */
  function waitForPicture() {
   if (disposed || !target) return;
   if (!framed) setWaitingPicture(true); // an older round still playing stays visible meanwhile
   clearPoll();
   // 2 s, then slowly up to 8 s while nothing changes (a new capture round asks at once).
   pollTimer = later(() => {pollTimer = undefined;query();}, Math.min(PLAYBACK_POLL_MS * 2 ** Math.floor(polls++ / 3), PLAYBACK_POLL_MS * 4));
  }
  /** Direct-first: play the direct address, else the server picture once it exists, else wait. */
  function choose(value: Playback | null) {
   if (disposed || own !== generation.current) return;
   if (value?.mode === "none") {stopPicture();setWaitingPicture(true);return;}
   let chosen = directHls(value);
   // Already playing it (an older answer arriving late): nothing to reload.
   if (chosen && direct && !directFailed && chosen.id === directId) {if (framed) emit("playing");return;}
   // Own brake: after 3 failed direct addresses within 30 s, only the server picture for a while.
   while (recentFallbacks.length && Date.now() - recentFallbacks[0] > 30000) recentFallbacks.shift();
   if (recentFallbacks.length >= 3) chosen = null;
   if (chosen && spentDirect.has(chosen.url)) chosen = null;
   if (chosen && spentDirect.has(chosen.id) && Number.isSafeInteger(value?.epoch) && !rereported.has(`${chosen.id}:${value!.epoch}`)) {
    // The server still offers an address this page already failed on: the earlier report was
    // lost or named an older round. Report it once more for this round, then follow the answer.
    rereported.add(`${chosen.id}:${value!.epoch}`);
    const mine = ++asked;
    void playbackApi<Playback>(target!, "/playback/fallback", "POST", {epoch: value!.epoch, reason: lastReason, browser: browserLabel(), engine: directEngine}).then(next => {if (mine === asked) choose(next);}, () => {if (mine === asked) waitForPicture();});
    return;
   }
   if (chosen && !spentDirect.has(chosen.id)) {
    if (!codecPlayable(value?.codec, video!)) {
     // This browser cannot decode it: count it once and move on without trying.
     const wasPlaying = direct && !directFailed; // a playing direct picture must stop; a server picture stays
     directId = chosen.id;directEpoch = Number.isSafeInteger(value?.epoch) ? value!.epoch : directEpoch;
     direct = true;directFailed = false;directStartedAt = Date.now();directEngine = appleNativeHls() || !Hls.isSupported() ? "native" : "hls";
     fallBack("codec", wasPlaying);return;
    }
    directId = chosen.id;directEpoch = Number.isSafeInteger(value?.epoch) ? value!.epoch : directEpoch;directFailed = false;
    begin(chosen.url, true);watchExpiry(chosen.expires);return;
   }
   const latest = playbackTarget(latestSrc.current);
   if ((value?.mode === "proxy" || value?.mode === "direct") && value.proxy_url && latest && Number.isSafeInteger(value.epoch) && value.epoch >= latest.epoch) {
    polls = 0;
    // The server may already be one round ahead of the page's address: same address, its round.
    const next = serverPicture(value.epoch);
    // Already playing this round's server picture: nothing to do.
    if (!direct && framed && current === next) return;
    lastSrc = latestSrc.current;begin(next, false);return;
   }
   waitForPicture();
  }
  function serverPicture(epoch: number): string {
   try {const url = new URL(latestSrc.current, "http://local.invalid");url.searchParams.set("epoch", String(epoch));return url.pathname + url.search;}
   catch {return latestSrc.current;}
  }
  function query() {
   if (disposed || !target) return;
   const mine = ++asked; // only the newest answer counts (a poll, a round change and a report can overlap)
   void playbackApi<Playback>(target, "/playback").then(value => {if (mine === asked) choose(value);}, () => {if (!disposed && own === generation.current && mine === asked) waitForPicture();});
  }
  /** Direct-first: ``src`` moved to a new capture round. A direct picture keeps playing when its
      address is unchanged (no reload); the server picture follows the new round. */
  srcChanged.current = next => {
   if (!directFirst || disposed || own !== generation.current || next === lastSrc) return;
   lastSrc = next;polls = 0;
   if (!target) return;
   // The server picture of an older round is about to vanish (its files go 410): stop it and
   // let the answer below pick this round's picture, instead of failing on the old one.
   if (!direct && current !== next) {stopPicture();setWaitingPicture(true);}
   const mine = ++asked;
   void playbackApi<Playback>(target, "/playback").then(value => {
    if (disposed || own !== generation.current || mine !== asked) return;
    const chosen = directHls(value);
    if (direct && !directFailed && chosen && chosen.id === directId) {
     directEpoch = Number.isSafeInteger(value?.epoch) ? value.epoch : directEpoch;
     if (framed) emit("playing"); // the parent resets its frame light per round: the picture never stopped
     return;
    }
    if (direct && !directFailed && !chosen && value?.mode === "proxy" && !value.proxy_url) {
     // Round still starting and no new direct address: keep the picture, ask again shortly.
     if (framed) emit("playing");
     waitForPicture();return;
    }
    choose(value);
   }, () => {if (!disposed && own === generation.current && mine === asked) {if (direct && framed) emit("playing");waitForPicture();}});
  };
  function watchExpiry(expires: number | null) {
   if (expiryTimer !== undefined) {clearTimeout(expiryTimer);timers.delete(expiryTimer);expiryTimer = undefined;}
   if (expires === null || !target) return;
   expiryTimer = later(() => {expiryTimer = undefined;
    if (!direct) return;
    const mine = ++asked, watched = directUrl;
    void playbackApi<Playback>(target, "/playback").then(value => {
     if (disposed || own !== generation.current || !direct || mine !== asked || watched !== directUrl) return;
     let next = directHls(value);
     if (next && (spentDirect.has(next.id) || spentDirect.has(next.url))) next = null;
     // The same stream comes back re-signed on every lookup: switch when the address changed.
     if (next && (next.id !== directId || next.url !== directUrl)) {directId = next.id;directEpoch = Number.isSafeInteger(value?.epoch) ? value.epoch : directEpoch;begin(next.url, true);watchExpiry(next.expires);}
     else if (next) watchExpiry(Math.max(next.expires ?? 0, Date.now() + DIRECT_EXPIRY_MARGIN_MS + 10000)); // same address: check again shortly
     else fallBack("expired");
    }, () => {if (!disposed && own === generation.current && direct && watched === directUrl) watchExpiry(Date.now() + DIRECT_EXPIRY_MARGIN_MS + 15000);}); // check again shortly
   }, Math.min(Math.max(0, expires - Date.now() - DIRECT_EXPIRY_MARGIN_MS), 2 ** 31 - 1));
  }
  function startHls() {
   if (usedHls || disposed) return;
   usedHls = true;
   resetLoad();
   video!.removeAttribute("src");
   if (!Hls.isSupported()) {emit("error","player_source_unsupported");if(direct){fallBack("unsupported");return;}failure.current(); return; }
   const withCredentials = !direct; // the platform CDN is another origin: never send our cookies
   hls = new Hls({debug: false, maxBufferLength: 15, maxMaxBufferLength: 30, backBufferLength: 20, maxBufferSize: 20 * 1024 * 1024, xhrSetup: xhr => { xhr.withCredentials = withCredentials; }});
   hls.on(Hls.Events.ERROR, (_event, data) => {
    if (!data.fatal || disposed) return;
    const reason=data.type === "networkError" ? "hls_network_fatal" : data.type === "mediaError" ? "hls_media_fatal" : "hls_other_fatal";
    emit("error",reason);
    if(direct){
     const status=(data as {response?:{code?:number}}).response?.code;
     fallBack(/IncompatibleCodecs/i.test(String(data.details||""))?"codec":data.type==="mediaError"?"decode":status===403||status===404?"forbidden":"network");
     return;
    }
    // A rotation or a segment racing ffmpeg's cleanup is usually brief: recover in place first.
    // startLoad() never refetches a failed manifest, so manifest errors fail straight away.
    if(data.type==="networkError" && !String(data.details||"").startsWith("manifest") && networkRecoveries<NETWORK_RECOVERIES){networkRecoveries++;emit("retry",reason);later(()=>hls?.startLoad(),1000*2**(networkRecoveries-1));return;}
    if(data.type==="mediaError" && mediaRecoveries<MEDIA_RECOVERIES){mediaRecoveries++;emit("retry",reason);hls?.recoverMediaError();return;}
    if(serverPictureOutdated()){stopPicture();query();return;}
    failure.current();
   });
   hls.loadSource(current); hls.attachMedia(video!);
  }
  function nativeError() {
   // An error left over from the address just replaced (direct -> server picture) is not ours.
   if (!usedHls && video!.currentSrc) {
    try {if (video!.currentSrc !== new URL(current, window.location.href).href) return;} catch {/* compare failed: handle it */}
   }
   const code=video!.error?.code || 0;
   emit("error",({1:"player_aborted",2:"player_network_error",3:"player_decode_error",4:"player_source_unsupported"} as Record<number,string>)[code] || "unclassified");
   // A native player that refuses a direct address gets one HLS.js attempt first (the
   // "unsupported" browser recovered its server picture the same way).
   if (direct && !usedHls && (code === 3 || code === 4) && Hls.isSupported()) {directEngine = "hls";startHls();return;}
   if (direct) {fallBack(code === 3 ? "decode" : code === 4 ? "unsupported" : "network");return;}
   if (!usedHls) {startHls();return;}
   if (serverPictureOutdated()) {stopPicture();query();}
  }
  video.addEventListener("error", nativeError);
  if (!target) {
   // Not a live session picture (or no session information): play it as given.
   if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = src;
   else startHls();
  } else if (directFirst) {
   // the direct picture is tried on its own; the server picture only when ready.
   query();
  } else {
   // 方案 B: ask which picture to play; any doubt (slow, error, no address) means ``src``.
   const asked = new AbortController();
   abortQuery = () => asked.abort();
   const giveUp = later(() => asked.abort(), PLAYBACK_QUERY_MS);
   playbackApi<Playback>(target, "/playback", "GET", undefined, asked.signal).then(value => {
    clearTimeout(giveUp);timers.delete(giveUp);
    if (disposed || own !== generation.current) return;
    const chosen = directHls(value);
    if (chosen) {directId = chosen.id;directEpoch = Number.isSafeInteger(value?.epoch) ? value.epoch : directEpoch;begin(chosen.url, true);watchExpiry(chosen.expires);}
    else begin(src, false);
   }, () => {clearTimeout(giveUp);timers.delete(giveUp);if (!disposed && own === generation.current) begin(src, false);});
  }
  return () => { disposed = true;abortQuery();playRequest++;if(generation.current===own){generation.current++;playControl.current=null;}for(const id of timers)clearTimeout(id);timers.clear();document.removeEventListener("visibilitychange",visibility);for(const name of gestures)video.removeEventListener(name,gesture);video.removeEventListener("canplay",canPlay);video.removeEventListener("error", nativeError);for(const item of listeners)video.removeEventListener(item.name,item.listener);if(frame!==undefined)video.cancelVideoFrameCallback?.(frame); hls?.destroy(); video.pause(); video.removeAttribute("src"); video.load(); };
 }, [mountKey, intent]);
 useEffect(() => {srcChanged.current?.(src);}, [src]);
 // a picture that stays one solid colour (voice-chat rooms) gets an explanation instead
 // of a bare purple strip. Pictures the page cannot read (another origin) are left as they are.
 const [stillPicture, setStillPicture] = useState(false);
 useEffect(() => {
  const video = element.current;
  setStillPicture(false);
  if (!video || typeof document === "undefined") return;
  let canvas: HTMLCanvasElement | null = null, context: CanvasRenderingContext2D | null = null, streak = 0, lastSource = "", lastTime = -1, unreadable = "";
  const sample = () => {
   if (document.hidden || video.paused || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return;
   if (video.currentSrc !== lastSource) {lastSource = video.currentSrc;streak = 0;lastTime = -1;setStillPicture(false);}
   if (unreadable && unreadable === video.currentSrc) return; // this source could not be read; wait for the next one
   unreadable = "";
   // Only a picture that is actually moving counts: a stalled first frame is "loading", not "no picture".
   const moved = video.currentTime > lastTime;lastTime = video.currentTime;
   if (!moved) return; // no new frame: neither builds the streak nor drops a shown explanation
   try {
    if (!canvas) {canvas = document.createElement("canvas");canvas.width = STILL_GRID;canvas.height = STILL_GRID;context = canvas.getContext("2d", {willReadFrequently: true}) as CanvasRenderingContext2D | null;}
    if (!context) return;
    context.drawImage(video, 0, 0, STILL_GRID, STILL_GRID);
    const still = uniformPixels(context.getImageData(0, 0, STILL_GRID, STILL_GRID).data);
    streak = still ? streak + 1 : 0;
    setStillPicture(streak >= STILL_SAMPLES);
   } catch (error) {
    if ((error as {name?: unknown} | null)?.name !== "SecurityError") {streak = 0;setStillPicture(false);return;}
    // Another origin's picture cannot be read and it marks the canvas unreadable for good:
    // drop the canvas so the next (same-origin) source starts clean, and leave this source alone.
    streak = 0;canvas = null;context = null;unreadable = video.currentSrc;setStillPicture(false);
   }
  };
  const timer = setInterval(sample, STILL_SAMPLE_MS);
  return () => clearInterval(timer);
 }, [mountKey]);
 const notice=pausedByUser?"直播画面已暂停，点击播放可继续。":playNotice?.src===mountKey?playNotice.message:null;
 return <><video ref={element} autoPlay={!intent.paused} muted playsInline disablePictureInPicture disableRemotePlayback aria-label="当前房间真实直播视频"/><button type="button" className="live-sound-toggle" aria-pressed={!muted} onClick={()=>{const video=element.current;setMuted(value=>!value);if(video && muted && video.paused && !intent.paused)playControl.current?.();}}>{muted?"开声音":"关声音"}</button>{directFirst && waitingPicture && !notice && <div className="v-overlay"><div className="v-center"><strong>等待直播画面</strong></div></div>}{stillPicture && !notice && !(directFirst && waitingPicture) && <div className="v-overlay live-no-picture" role="status"><div className="v-center"><strong>{NO_PICTURE_TITLE}</strong><p>{muted ? NO_PICTURE_HINT_MUTED : NO_PICTURE_HINT}</p></div></div>}{notice && <div className="live-playback-prompt" role="status"><span>{notice}</span><button type="button" disabled={playBusy} onClick={()=>playControl.current?.()}>{playBusy?"正在播放…":"播放直播画面"}</button></div>}</>;
}
