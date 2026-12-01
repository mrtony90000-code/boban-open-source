/* 决定 4（按的选择定方案 A）：主卡「更撩／更逗」，点一下重写这一条。
   - 两颗按钮放在「当前重点回复」那一行；这一行放不下（手机竖屏、大字跟随里还有「锁定」）就收进一个「换味道」小菜单。
   - 只对回复卡（lane=reply）出现；主播已念（或点了用上了/不合适）就收起；锁定时照常出现。
   - 改写是一次操作（kind=flavor），后端用出卡提示词＋改写方向写好后，同一张卡 revision+1；原句留在 flavor_history。
   ReplyFlowStage 只在有 FlavorContext 时画这些（LiveRoom 提供）。 */
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { FlowCard } from "./reply-flow";
import { APIError } from "./client";
import { displayText } from "./display-text";
import "./flavor-rewrite.css";

export type Flavor = "flirt" | "tease";
export const FLAVOR_LABEL: Record<Flavor, string> = { flirt: "更撩", tease: "更逗" };
/** 同一张卡最多改几次（后端 FLAVOR_MAX）。 */
export const FLAVOR_MAX = 3;
/** 等多久还没改好就当没改成（后端一次调用通常 3 秒内）。 */
export const FLAVOR_WAIT_MS = 15_000;
/** 「没改成」的提示停多久。 */
export const FLAVOR_FAIL_MS = 4_000;

export type FlavorFields = {
  flavor?: Flavor | null;
  flavor_count?: number;
  /** 改写前的每一版，最早的是原句。 */
  flavor_history?: string[];
  flavor_state?: { state: "done" | "failed"; flavor?: Flavor; at?: string } | null;
};
export type FlavorCard = FlowCard & FlavorFields;
export const flavorOf = (card: FlowCard) => (card as FlavorCard).flavor || null;
export const originalOf = (card: FlowCard) => (card as FlavorCard).flavor_history?.[0] || null;
export const versionsOf = (card: FlowCard) => [card.say, ...((card as FlavorCard).flavor_history || [])].filter((line): line is string => typeof line === "string" && !!line.trim());

export type FlavorSlot = {
  /** 正在改写的卡、方向和点的时候看到的版本。 */
  pending: { id: string; flavor: Flavor; base: number; at: number; count: number; failedAt?: string } | null;
  /** 上一次没改成：哪张卡、提示什么（4 秒）。 */
  failed: { id: string; text: string } | null;
  /** 正在看原句的卡。 */
  original: string | null;
  rewrite: (card: FlowCard, flavor: Flavor) => void;
  toggleOriginal: (id: string) => void;
  /** 本场味道：点过「更撩／更逗」后本场后面的卡都按它出（下一场自动沿用）；null = 默认。 */
  tone: Flavor | null;
  /** 点完的轻提示（3 秒），例如「本场后面都按更撩来」。 */
  toneHint: string | null;
  /** 「改回默认」：清掉本场味道和账号里记的偏好。 */
  resetTone: () => void;
};
export const FlavorContext = createContext<FlavorSlot | null>(null);

export const FLAVOR_FAIL_TEXT = "这次没改成，原句还在，可以再点一次";
/** 后端自己的、写给主播看的拒绝原因（已念、改满 3 次、卡已换掉）照原样显示；其它一律中性的一句。 */
const OWN_REASONS = new Set(["flavor_limit", "flavor_read", "operator_advice_missing"]);
export type FlavorAction = { kind: "flavor"; advice_id: string; flavor: Flavor; base_revision: number };
export type ToneAction = { kind: "tone"; tone: "none" };
/** 点完「更撩／更逗」或「改回默认」后，页面先按点的显示，等服务器的本场味道跟上（最多等这么久）。 */
export const TONE_SETTLE_MS = 10_000;
/** 轻提示停多久。 */
export const TONE_HINT_MS = 3_000;
export const toneHintText = (flavor: Flavor) => `本场后面都按${FLAVOR_LABEL[flavor]}来`;
export const TONE_RESET_HINT = "已改回默认";
export const TONE_RESET_FAIL = "没改回去，再点一次";

/** LiveRoom 的「更撩／更逗」状态：点了 → 发一次操作 → 等同一张卡出新版本（revision 变大）；
 *  卡上写着这次失败（flavor_state.failed）或等了 15 秒还没好，就提示没改成，原句不动。 */
export function useFlavorSlot({ sessionId, cards, offsetMs, send, serverTone = null, sendTone }: {
  sessionId?: string;
  cards: FlowCard[] | null;
  /** 服务器时间 − 本机时间。 */
  offsetMs: number;
  send: (action: FlavorAction) => Promise<unknown>;
  /** 服务器记的本场味道（operator_state.flavor）。 */
  serverTone?: Flavor | null;
  sendTone?: (action: ToneAction) => Promise<unknown>;
}): FlavorSlot {
  const [pending, setPending] = useState<FlavorSlot["pending"]>(null);
  const [failed, setFailed] = useState<FlavorSlot["failed"]>(null);
  const [original, setOriginal] = useState<string | null>(null);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  const sendRef = useRef(send);
  sendRef.current = send;
  // 本场味道：点了先按点的显示（local），服务器跟上了或等满 TONE_SETTLE_MS 就回到服务器的值。
  const [toneLocal, setToneLocal] = useState<{ value: Flavor | null; at: number } | null>(null);
  const [toneHint, setToneHint] = useState<string | null>(null);
  const sendToneRef = useRef(sendTone);
  sendToneRef.current = sendTone;
  useEffect(() => { setPending(null); setFailed(null); setOriginal(null); setToneLocal(null); setToneHint(null); }, [sessionId]);
  useEffect(() => {
    if (!toneLocal) return;
    if ((serverTone ?? null) === toneLocal.value) {
      setToneLocal(null);
      return;
    }
    const timer = window.setTimeout(() => setToneLocal((value) => (value === toneLocal ? null : value)), Math.max(0, TONE_SETTLE_MS - (Date.now() - toneLocal.at)));
    return () => window.clearTimeout(timer);
  }, [toneLocal, serverTone]);
  useEffect(() => {
    if (!toneHint) return;
    const timer = window.setTimeout(() => setToneHint((value) => (value === toneHint ? null : value)), TONE_HINT_MS);
    return () => window.clearTimeout(timer);
  }, [toneHint]);
  const tone = toneLocal ? toneLocal.value : (serverTone ?? null);
  const resetTone = useCallback(() => {
    const local = { value: null, at: Date.now() };
    setToneLocal(local);
    setToneHint(TONE_RESET_HINT);
    void (sendToneRef.current?.({ kind: "tone", tone: "none" }) ?? Promise.resolve()).catch(() => {
      setToneLocal((value) => (value === local ? null : value));
      setToneHint(TONE_RESET_FAIL);
    });
  }, []);
  const fail = useCallback((id: string, text = FLAVOR_FAIL_TEXT) => {
    setPending((value) => (value?.id === id ? null : value));
    setFailed({ id, text });
  }, []);
  const card = pending ? (cards || []).find((item) => item.id === pending.id) as FlavorCard | undefined : undefined;
  // 改好了 = 改写次数变多（礼物合并也会让 revision 变大，不算）。
  const count = card?.flavor_count ?? 0;
  const failedAt = card?.flavor_state?.state === "failed" ? card.flavor_state.at : undefined;
  useEffect(() => {
    if (!pending) return;
    if (count > pending.count) {
      setPending(null);
      setOriginal(null);
      return;
    }
    // 卡上的失败要是这一次的：点的时候卡上已有的那条（上一次的失败）不算。
    if (failedAt && failedAt !== pending.failedAt && Date.parse(failedAt) - offsetMs >= pending.at - 2000) {
      fail(pending.id);
      return;
    }
    const left = FLAVOR_WAIT_MS - (Date.now() - pending.at);
    if (left <= 0) {
      fail(pending.id);
      return;
    }
    const timer = window.setTimeout(() => fail(pending.id), left);
    return () => window.clearTimeout(timer);
  }, [pending, count, failedAt, offsetMs, fail]);
  useEffect(() => {
    if (!failed) return;
    const timer = window.setTimeout(() => setFailed((value) => (value === failed ? null : value)), FLAVOR_FAIL_MS);
    return () => window.clearTimeout(timer);
  }, [failed]);
  const rewrite = useCallback((target: FlowCard, flavor: Flavor) => {
    if (pendingRef.current) return;
    const own = target as FlavorCard;
    const item = { id: target.id, flavor, base: target.revision ?? 0, at: Date.now(), count: own.flavor_count ?? 0, failedAt: own.flavor_state?.state === "failed" ? own.flavor_state.at : undefined };
    pendingRef.current = item;
    setFailed(null);
    setOriginal(null);
    setPending(item);
    // 点了就是本场味道（后点的覆盖先点的）；没点成（被拒）就回到服务器的值。
    const local = { value: flavor, at: Date.now() };
    const hint = toneHintText(flavor);
    setToneLocal(local);
    setToneHint(hint);
    sendRef.current({ kind: "flavor", advice_id: target.id, flavor, base_revision: item.base }).catch((error: unknown) => {
      setToneLocal((value) => (value === local ? null : value));
      setToneHint((value) => (value === hint ? null : value)); // a later 「改回默认」 keeps its own hint
      fail(target.id, error instanceof APIError && error.code && OWN_REASONS.has(error.code) ? error.message : FLAVOR_FAIL_TEXT);
    });
  }, [fail]);
  const toggleOriginal = useCallback((id: string) => setOriginal((value) => (value === id ? null : id)), []);
  return useMemo(() => ({ pending, failed, original, rewrite, toggleOriginal, tone, toneHint, resetTone }), [pending, failed, original, rewrite, toggleOriginal, tone, toneHint, resetTone]);
}
export const useFlavor = () => useContext(FlavorContext);

/** 什么时候出现：回复卡（不含陪伴带播）、没念、没改满 3 次。锁定时照常出现（锁住正是想多看这一条）。 */
export function flavorShown(slot: FlavorSlot | null, card: FlowCard | null | undefined, pinnedRead: boolean): slot is FlavorSlot {
  // 陪伴带播卡（kind=companion）也走回复流，但它的打气和带播步骤不会跟着改写，不出按钮。
  if (!slot || !card || pinnedRead || card.lane !== "reply" || card.kind === "companion") return false;
  return ((card as FlavorCard).flavor_count ?? 0) < FLAVOR_MAX;
}

/** 两颗按钮；所在那一行放不下时收进「换味道」菜单。 */
export function FlavorPair({ slot, card, disabled }: { slot: FlavorSlot; card: FlowCard; disabled: boolean }) {
  const busy = slot.pending?.id === card.id;
  const done = flavorOf(card);
  const ref = useRef<HTMLSpanElement | null>(null);
  const [compact, setCompact] = useState(false);
  const [open, setOpen] = useState(false);
  const need = useRef(0);
  const compactRef = useRef(compact);
  compactRef.current = compact;
  // 这一行的内容变了（换卡、出现「更撩版」）就先按两颗按钮量一次。
  const layout = `${card.id}:${done}:${(card as FlavorCard).flavor_count ?? 0}`;
  const measured = useRef(layout);
  useLayoutEffect(() => {
    const row = ref.current?.parentElement;
    if (!row) return;
    if (measured.current !== layout) {
      measured.current = layout;
      if (compactRef.current) {
        setCompact(false);
        return;
      }
    }
    const check = () => {
      if (!compactRef.current) {
        if (row.scrollWidth > row.clientWidth + 1) {
          need.current = row.scrollWidth;
          setCompact(true);
        }
      } else if (row.clientWidth >= need.current) setCompact(false);
    };
    check();
    if (typeof ResizeObserver !== "function") return;
    let width = row.clientWidth;
    const observer = new ResizeObserver(() => {
      if (row.clientWidth === width) return;
      width = row.clientWidth;
      check();
    });
    observer.observe(row);
    return () => observer.disconnect();
  });
  // 菜单：选一个、按 Esc、点到别处就收起。
  useEffect(() => {
    if (!open) return;
    const away = (event: Event) => { if (!ref.current?.contains(event.target as Node)) setOpen(false); };
    const esc = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      ref.current?.querySelector<HTMLButtonElement>(".flavor-menu-btn")?.focus();
    };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  useEffect(() => { if (!compact || busy) setOpen(false); }, [compact, busy]);
  const label = (flavor: Flavor) => (done === flavor ? `再${FLAVOR_LABEL[flavor].slice(1)}一点` : FLAVOR_LABEL[flavor]);
  const buttons = (["flirt", "tease"] as Flavor[]).map((flavor) => {
    const mine = busy && slot.pending?.flavor === flavor;
    const off = disabled || busy;
    return (
      <button
        key={flavor}
        type="button"
        className={`flavor-btn${mine ? " is-busy" : ""}${done === flavor ? " is-on" : ""}`}
        aria-disabled={off || undefined}
        onClick={() => {
          if (off) return;
          if (open) {
            // 菜单里选的：菜单收起后焦点回到「换味道」按钮，不掉到页面最上面。
            setOpen(false);
            window.requestAnimationFrame(() => ref.current?.querySelector<HTMLButtonElement>(".flavor-menu-btn")?.focus());
          }
          slot.rewrite(card, flavor);
        }}
      >
        {mine ? <><i className="flavor-spin" aria-hidden="true" />在改…</> : label(flavor)}
      </button>
    );
  });
  return (
    <span ref={ref} className={`flavor-pair${compact ? " is-compact" : ""}`} role="group" aria-label="换个味道重写这一条">
      {compact ? (
        <>
          <button
            type="button"
            className={`flavor-btn flavor-menu-btn${busy ? " is-busy" : ""}`}
            aria-expanded={open}
            aria-haspopup="true"
            aria-disabled={disabled || busy || undefined}
            onClick={() => !(disabled || busy) && setOpen((value) => !value)}
          >
            {busy ? <><i className="flavor-spin" aria-hidden="true" />在改…</> : <>换味道<span aria-hidden="true"> ▾</span></>}
          </button>
          {open && <span className="flavor-menu">{buttons}</span>}
        </>
      ) : (
        buttons
      )}
    </span>
  );
}

/** 卡片标题行的小标记：改过的卡写「更撩版」，按钮还在时多一颗「看原句」。 */
export function FlavorBadge({ slot, card, live }: { slot: FlavorSlot; card: FlowCard; live: boolean }) {
  const flavor = flavorOf(card);
  if (!flavor) return null;
  return (
    <span className="flavor-badge">
      {FLAVOR_LABEL[flavor]}版
      {live && originalOf(card) && (
        <button type="button" className="flavor-orig-toggle" aria-pressed={slot.original === card.id} onClick={() => slot.toggleOriginal(card.id)}>
          {slot.original === card.id ? "收起原句" : "看原句"}
        </button>
      )}
    </span>
  );
}

/** 改的时候和改完的提示（读屏也能听到）。改好时把新句子一起读出来（主句节点换了，aria-live 不一定播）；
 *  失败提示消失后同一版本不再读「已改成…」。 */
export function FlavorStatus({ slot, card }: { slot: FlavorSlot; card: FlowCard }) {
  const busy = slot.pending?.id === card.id;
  const failed = slot.failed?.id === card.id ? slot.failed.text : null;
  const done = flavorOf(card);
  const version = `${card.id}:${card.revision ?? 0}`;
  const quietAt = useRef<string | null>(null);
  if (failed) quietAt.current = version;
  const text = busy
    ? `正在改得${FLAVOR_LABEL[slot.pending!.flavor]}，大约 3 秒，原句先照念也行`
    : failed
      ? failed
      : done && quietAt.current !== version
        ? `已改成${FLAVOR_LABEL[done]}的说法：${displayText(card.say, { spoken: true, names: [card.target?.nickname, card.addressee?.nickname] })}`
        : "";
  return (
    <p className={`flavor-status${busy ? " is-busy" : ""}${failed ? " is-failed" : ""}${!busy && !failed ? " is-quiet" : ""}`} role="status">
      {text}
    </p>
  );
}

/** 陪跑页顶部的小字「当前味道：更撩 · 改回默认」。没有味道时不显示（刚改回默认时停 3 秒说一声）。
 *  不弹窗、不挡路：直播中能自动就自动，这里只留一个改回默认的入口。 */
export function ToneLine({ slot }: { slot: FlavorSlot }) {
  const { tone, toneHint } = slot;
  if (!tone && !toneHint) return null;
  return (
    <p className="tone-line">
      <span className="tone-line-text" role="status" aria-live="polite">{tone ? (toneHint && toneHint !== TONE_RESET_FAIL ? toneHint : `当前味道：${FLAVOR_LABEL[tone]}`) : toneHint}</span>
      {tone && (
        <>
          <span className="tone-line-dot" aria-hidden="true">·</span>
          <button type="button" className="tone-line-reset" onClick={slot.resetTone}>改回默认</button>
          {toneHint === TONE_RESET_FAIL && <span className="tone-line-text is-failed" role="alert">{toneHint}</span>}
        </>
      )}
    </p>
  );
}
