/* F2 / K3: one state source for the three live channels — 弹幕互动, 收音, 画面.
   The page shows at most one amber notice for them (D9: amber = the system is handling it),
   and only after a channel has been down for 15 seconds. G2's signal lights read the same states. */
import {useRef} from "react";

export type ChannelKey = "events" | "audio" | "video";
export type ChannelState = "ok" | "down" | "waiting" | "off";
export type ChannelStates = Record<ChannelKey, ChannelState>;
type Connection = {status?: string; reason?: string};
type SessionLike = {
 status?: string;
 connections?: Record<string, Connection>;
 media_degraded?: {since?: string} | null;
 /** this capture keeps the sound only (Kuaishou H.265 without a decoder). */
 picture_unavailable?: boolean;
} | null | undefined;

/** A channel must be down this long before the page says anything (short blips stay quiet). */
export const CHANNEL_NOTICE_DELAY_MS = 15_000;
const windowReasons = new Set(["live_window_time_limit", "live_window_byte_limit"]);
const okStatuses = new Set(["receiving", "connected", "running", "available"]);
const downStatuses = new Set(["failed", "reconnecting", "degraded", "interrupted"]);
// The media branch says "reconnecting" at the start of every capture epoch (including planned
// window renewals, whose reason the session does not keep); real pull failures arrive as
// "failed" / "degraded" plus session.media_degraded. So for media, reconnecting is continuity.
const mediaDownStatuses = new Set(["failed", "degraded", "interrupted"]);
const offStatuses = new Set(["not_connected", "not_integrated", "unsupported", "disabled", "unavailable", "stopped", "completed", "ended"]);

function stateOf(item: Connection | undefined, media = false): ChannelState {
 const status = item?.status || "";
 if (okStatuses.has(status)) return "ok";
 if (media && status === "reconnecting") return "waiting";
 if (media && mediaDownStatuses.has(status)) return "down";
 // Renewing the capture window is planned continuity, not an outage.
 if (status === "reconnecting" && windowReasons.has(item?.reason || "")) return "waiting";
 if (downStatuses.has(status)) return "down";
 if (offStatuses.has(status)) return "off";
 return "waiting";
}

/** Why the sound counts as down: the pull itself, or only the transcription (pull fine). */
export type AudioCause = "pull" | "transcript" | null;

export function channelStates(session: SessionLike, options: {active: boolean; asrOn: boolean; pullFailed?: boolean}): ChannelStates {
 return channelDetail(session, options).states;
}

/** `pullFailed`: the pull reported "failed" earlier and has not been connected since (the fast
    reconnect in between says "reconnecting", which alone would look like continuity). */
export function channelDetail(session: SessionLike, options: {active: boolean; asrOn: boolean; pullFailed?: boolean; audioFresh?: boolean}): {states: ChannelStates; audioCause: AudioCause} {
 if (!options.active || !session) return {states: {events: "off", audio: "off", video: "off"}, audioCause: null};
 const connections = session.connections || {};
 const media = stateOf(connections.media, true);
 const mediaDown = media === "down" || !!session.media_degraded || (!!options.pullFailed && media !== "ok");
 // The sound runs without a picture by design here: the picture is off, not down.
 const pictureOff = !!session.picture_unavailable && !mediaDown;
 const asr = stateOf(connections.asr);
 // The sound comes from the same pull as the picture. A transcription failure with the pull fine is
 // reported separately (it may only be one preview piece; the 15 s wait filters those out).
 // L-3 / B-4 (R3): a transcript arrived in the last 20 s, so the sound is coming in, whatever the
 // flags say — the light and the notice never claim it is down while new lines keep appearing.
 const audio: ChannelState = !options.asrOn ? "off" : options.audioFresh ? "ok" : mediaDown || asr === "down" ? "down" : asr === "ok" ? "ok" : asr === "off" ? "off" : "waiting";
 return {states: {events: stateOf(connections.events), audio, video: mediaDown ? "down" : pictureOff ? "off" : media}, audioCause: audio !== "down" ? null : mediaDown ? "pull" : "transcript"};
}

/** Keeps the "pull failed" memory across the fast reconnect, cleared once the picture is connected again. */
export function useChannelDetail(session: SessionLike, options: {active: boolean; asrOn: boolean; audioFresh?: boolean}) {
 const failed = useRef(false);
 const status = session?.connections?.media?.status || "";
 if (!options.active || okStatuses.has(status)) failed.current = false;
 else if (mediaDownStatuses.has(status)) failed.current = true;
 return channelDetail(session, {...options, pullFailed: failed.current});
}

export type ChannelNotice = {key: string; text: string; down: ChannelKey[]; audioCause?: AudioCause; /** Every channel down ≥15 s (the picture is not folded into the sound here); G2 lights use it. */ overdue: ChannelKey[]};

/** The one sentence for what is down: what it means for the advice, that it retries by itself, and that nothing is needed from the streamer.
    L-3 (R3): the sound reads the same whatever broke (pull or transcription) and in every browser. */
export function noticeText(down: ChannelKey[], _audioCause: AudioCause = "pull", eventsOff = false): string {
 const has = (key: ChannelKey) => down.includes(key);
 if (has("audio") && has("events")) return "收音和弹幕都暂时断开，正在自动重连，你照常播就行";
 // no 弹幕 channel on this platform yet, so never point the streamer at it.
 if (has("audio") && eventsOff) return "收音没接上，正在自动重试，你照常播就行";
 if (has("audio")) return "收音没接上，建议暂时只看弹幕，正在自动重试，你照常播就行";
 if (has("events")) return "弹幕和互动暂时断开，建议暂时只看画面和你说的话，正在自动重连，你照常播就行";
 return "直播画面暂时拉不到，正在自动重试，建议和弹幕照常，你照常播就行";
}

/** What the current advice could see while a channel is down; shown as a small tag on the card. */
export function basisTag(down: ChannelKey[], eventsOff = false): string | undefined {
 const audio = down.includes("audio"), events = down.includes("events") || eventsOff;
 if (audio && events) return "信息有限";
 if (events) return "只依据画面和转写";
 if (audio) return "只依据弹幕";
 return undefined;
}

/** Tracks when each channel went down and returns the single notice once one has been down ≥15 s. */
/** `eventsMissing`: the room has no interaction channel at all (互动 `not_connected`, Kuaishou today). */
export function useChannelNotice(states: ChannelStates, now: number, serverSince?: Partial<Record<ChannelKey, string | undefined>>, audioCause: AudioCause = "pull", eventsMissing = false): ChannelNotice | null {
 const since = useRef<Partial<Record<ChannelKey, number>>>({});
 const down: ChannelKey[] = [];
 for (const key of ["audio", "events", "video"] as ChannelKey[]) {
  if (states[key] !== "down") {delete since.current[key]; continue;}
  // Only the pull reports when it broke (media_degraded.since). For 弹幕 there is no such time —
  // a last-message time is not an outage start (a quiet room would alarm at once) — so it is timed here.
  const reported = key === "events" ? NaN : Date.parse(serverSince?.[key] || "");
  const first = since.current[key] ?? Math.min(now, Number.isFinite(reported) ? reported : now);
  since.current[key] = first;
  if (now - first >= CHANNEL_NOTICE_DELAY_MS) down.push(key);
 }
 // The picture is part of the same pull as the sound; when the sound is down, say it once.
 const shown = down.includes("audio") ? down.filter(key => key !== "video") : down;
 const cause = shown.includes("audio") ? audioCause : null;
 return shown.length ? {key: shown.slice().sort().join("+") + (cause === "transcript" ? ":asr" : ""), text: noticeText(shown, cause, eventsMissing), down: shown, audioCause: cause, overdue: down} : null;
}

/** The notice as StatusView title + body: the first clause says what happened, the rest what it means. */
export function noticeParts(text: string): {title: string; body: string} {
 const cut = text.indexOf("，");
 return cut < 0 ? {title: text, body: ""} : {title: text.slice(0, cut), body: text.slice(cut + 1) + "。"};
}

export type LightState = "ok" | "down" | "waiting" | "off";
/** G2: what each light shows. Amber only after the same 15 s as the notice; a short blip reads as 连接中. */
export function lightStates(states: ChannelStates, notice: ChannelNotice | null): Record<ChannelKey, LightState> {
 const overdue = new Set(notice?.overdue || []);
 const one = (key: ChannelKey): LightState => overdue.has(key) ? "down" : states[key] === "down" ? "waiting" : states[key];
 return {events: one("events"), audio: one("audio"), video: one("video")};
}

/** L-3 (R3): the page's own reads keep failing (offline, server unreachable) — every light turns amber
    and says so; the session itself keeps running on the server. */
export const SERVICE_DOWN_WORD = "暂时连不上服务";
export const SERVICE_DOWN_NOTICE = {title: "暂时连不上服务", body: "页面正在自动重连，连上后会自动恢复；陪跑在服务器上照常进行，你照常播就行。"};
export function serviceDownLights(): Record<ChannelKey, LightState> {
 return {events: "down", audio: "down", video: "down"};
}
