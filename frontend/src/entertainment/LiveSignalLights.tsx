/* G2: three lights in the top bar — 弹幕, 收音, 画面. Green when fine; amber and gently
   breathing after a channel has been down 15 s (the system is reconnecting, D9); a short green flash
   when it comes back. They read the same state as the one amber notice (live-channels.ts). */
import {useEffect, useRef, useState} from "react";
import type {ChannelKey} from "./live-channels";
import type {LightState} from "./live-channels";
import {SERVICE_DOWN_WORD} from "./live-channels";

/* L-3 (R3): on phones each dot keeps one character (弹 / 音 / 画) so it is not a bare dot. */
const NAMES: [ChannelKey, string, string][] = [["events", "弹幕", "弹"], ["audio", "收音", "音"], ["video", "画面", "画"]];
const WORDS: Record<LightState, string> = {ok: "正常", down: "暂时断开，正在自动重连", waiting: "连接中", off: "未开启"};
export const RECOVER_FLASH_MS = 1200;
/** B9: a light that was fine shows 「连接中」 only after it has lasted this long (the picture
    channel re-reports 连接中 on every planned renewal; it flickered 10 times in 80 s). */
export const WAITING_SHOW_MS = 3000;

/** The lights as shown: ok → waiting is held as ok for WAITING_SHOW_MS. Worked out during render
    (not one effect later), so a change shows in the same paint; a timer only ends the hold. */
function useSteadyLights(lights: Record<ChannelKey, LightState>): Record<ChannelKey, LightState> {
 const shownRef = useRef(lights);
 const holdSince = useRef<Partial<Record<ChannelKey, number>>>({});
 const [, redraw] = useState(0);
 const now = Date.now();
 const shown = {} as Record<ChannelKey, LightState>;
 for (const [key] of NAMES) {
  const next = lights[key];
  if (next === "waiting" && shownRef.current[key] === "ok") {
   const since = holdSince.current[key] ?? (holdSince.current[key] = now);
   shown[key] = now - since >= WAITING_SHOW_MS ? "waiting" : "ok";
  } else {
   delete holdSince.current[key];
   shown[key] = next;
  }
 }
 shownRef.current = shown;
 const held = NAMES.filter(([key]) => holdSince.current[key] !== undefined && shown[key] === "ok").map(([key]) => holdSince.current[key]!);
 const wake = held.length ? Math.min(...held) + WAITING_SHOW_MS : null;
 useEffect(() => {
  if (wake === null) return;
  const timer = window.setTimeout(() => redraw(value => value + 1), Math.max(0, wake - Date.now()));
  return () => window.clearTimeout(timer);
 }, [wake]);
 return shown;
}

export function LiveSignalLights({lights: incoming, ended, lost, serviceDown, idle, noAudio}: {lights: Record<ChannelKey, LightState>; ended?: boolean; /** B5: this page no longer controls the session (grey, 「已断开」). */ lost?: boolean; /** L-3: the page cannot reach the service; every light says so. */ serviceDown?: boolean; /** L-1: shown before a start too, so the top bar does not change width when a session begins. */ idle?: boolean; /** 线 3a 后续: the stream itself carries no sound — 收音 says 没声音 (not 未开启). */ noAudio?: boolean}) {
 const lights = useSteadyLights(incoming);
 const previous = useRef(lights);
 const timers = useRef<Partial<Record<ChannelKey, number>>>({});
 const [flash, setFlash] = useState<ChannelKey[]>([]);
 useEffect(() => {
  for (const [key] of NAMES) {
   const before = previous.current[key], now = lights[key];
   if (before === "down" && now === "ok") {
    // Each channel has its own timer, so one channel coming back cannot cut another's flash short.
    window.clearTimeout(timers.current[key]);
    setFlash(old => old.includes(key) ? old : [...old, key]);
    timers.current[key] = window.setTimeout(() => setFlash(old => old.filter(item => item !== key)), RECOVER_FLASH_MS);
   } else if (now !== "ok" && before !== now) {
    window.clearTimeout(timers.current[key]);
    setFlash(old => old.filter(item => item !== key));
   }
  }
  previous.current = lights;
 }, [lights.events, lights.audio, lights.video]);
 useEffect(() => () => {for (const timer of Object.values(timers.current)) window.clearTimeout(timer);}, []);
 return <span className="live-lights" role="group" aria-label="弹幕、收音、画面状态">
  {NAMES.map(([key, name, short]) => {
   const state = ended || idle || lost ? "off" : serviceDown ? "down" : lights[key];
   const silent = key === "audio" && noAudio && !ended && !idle && !lost && !serviceDown;
   const word = idle ? "尚未开始" : ended ? "已停止" : lost ? "已断开" : serviceDown ? SERVICE_DOWN_WORD : silent ? "这场直播没有声音" : WORDS[state];
   return <span key={key} className={`live-light is-${silent ? "off is-noaudio" : state}${flash.includes(key) ? " recovered" : ""}`} data-channel={key} title={`${name}：${word}`} aria-label={`${name}：${word}`}><i aria-hidden="true"/><span className="live-light-name" aria-hidden="true">{name}</span><span className="live-light-short" aria-hidden="true">{short}</span></span>;
  })}
 </span>;
}
