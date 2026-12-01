/* 舞台卡里的「总结卡＋当前重点回复＋弹幕回复滚动流＋感谢·欢迎」。
   规则在 reply-flow.ts，「主播已念」在 spoken-match.ts；这里是取数的 hook 和界面。 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { addresseeLabel, ago, bridgeLines, isCompanion, viewerTags, whyToggle, type AdviceDisplay, type AdviceState, type LiveScene, type RollCall } from "./AdvicePanel";
import { displayNickname, displayText } from "./display-text";
import { emptyFlow, FLOW_HOLD_MS, flowStep, isBossTag, isGiftCard, sourceLine, type FlowCard, type FlowMemory, type FlowView } from "./reply-flow";
import { heardSince, saidAny, type HeardPiece } from "./spoken-match";
import "./reply-flow.css";
import { FlavorBadge, FlavorPair, FlavorStatus, flavorShown, originalOf, ToneLine, useFlavor, versionsOf } from "./FlavorRewrite";
import {ADMIN_TAG_HINT, badgeInfo, GIFT_TAG_HINT, ViewerAvatar, ViewerBadges} from "./viewer-info";

/** 只在卡出来后这么久之内比对「念没念」（和技能统计的窗口一致）。 */
const READ_WINDOW_MS = 150_000;
/** 自动判定「已念」只看接话类的卡：话题、陪伴带播、方案提醒常常复述主播自己正在说的话，容易误判。 */
const autoReadable = (card: FlowCard) => card.lane === "reply" || !card.kind || card.kind === "reply";

export type ReplyFlowInput = {
  advice: AdviceState | null | undefined;
  /** 后端的回复卡列表；null = 后端还没有这个功能（页面退回原来的单卡舞台）。 */
  replyCards: FlowCard[] | null;
  transcripts: HeardPiece[];
  accountId: string;
  sessionId?: string;
  active: boolean;
  /** 服务器时间 − 本机时间。 */
  offsetMs: number;
  /** operator_state.feedback_by_advice（含自动「已念」）。 */
  feedback: Record<string, "used" | "unsuitable"> | null | undefined;
  /** B17: how each feedback came in (「auto」 = heard in the transcript), so 「主播已念」 survives a reload. */
  feedbackOrigin?: Record<string, "button" | "auto"> | null;
  /** 本页刚点的「用上了 / 不合适」（还在 5 秒撤销期内）。 */
  answered: { id: string; value: "used" | "unsuitable" } | null;
  /** 舞台卡在眼前。 */
  inSight: boolean;
  /** 转写比对判定「主播已念」时调用一次：写进「用上了」，带 origin=auto。 */
  onAutoRead?: (adviceId: string) => void;
  /** 正在「更撩／更逗」改写的卡：改写中不因「停够了」被换走。 */
  rewriting?: string | null;
};

export function useReplyFlow(input: ReplyFlowInput) {
  const scope = `${input.accountId}:${input.sessionId || ""}`;
  const memory = useRef<FlowMemory>(emptyFlow(scope));
  if (memory.current.scope !== scope && input.sessionId) memory.current = emptyFlow(scope);
  const read = useRef(new Map<string, number>());
  const sent = useRef(new Set<string>());
  /** B17: cards the transcript showed she read (vs. a tapped 「用上了」). */
  const heardRead = useRef(new Set<string>());
  const readScope = useRef(scope);
  if (readScope.current !== scope && input.sessionId) {
    readScope.current = scope;
    read.current = new Map();
    sent.current = new Set();
    heardRead.current = new Set();
  }
  const [now, setNow] = useState(Date.now());
  const force = useRef(false);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, []);
  const enabled = input.replyCards !== null && input.advice?.engine === "v2";
  const own = (card: FlowCard | null | undefined): card is FlowCard =>
    !!card && !!input.sessionId && card.session_id === input.sessionId && card.account_id === input.accountId;
  const advice = input.advice;
  const cards: FlowCard[] = enabled
    ? [...(advice?.recent_cards || []), ...(advice?.cards || []), advice?.active_advice, ...(input.replyCards || [])].filter(own)
    : [];

  const dropped = new Set<string>();
  for (const [id, value] of Object.entries(input.feedback || {})) if (value === "unsuitable") dropped.add(id);
  if (input.answered?.value === "unsuitable") dropped.add(input.answered.id);
  for (const [id, value] of Object.entries(input.feedback || {}))
    if (value === "used" && !read.current.has(id)) read.current.set(id, now);
  // 本页刚点的「用上了」还在 5 秒撤销期内：只在这一轮算已念，撤销了就不算（不进持久记录）。
  const readNow = new Map(read.current);
  if (input.answered?.value === "used" && !readNow.has(input.answered.id))
    readNow.set(input.answered.id, now);

  let view: FlowView | null = null;
  if (enabled) {
    view = flowStep(memory.current, {
      cards,
      now,
      offsetMs: input.offsetMs,
      read: readNow,
      dropped,
      inSight: input.active && input.inSight && (typeof document === "undefined" || document.visibilityState !== "hidden"),
      force: force.current,
      hold: input.rewriting,
    });
    force.current = false;
  }

  // 「主播已念」：置顶和列表里最近 150 秒的卡，各自从出现（或置顶）那一刻起比对主播的话。
  const labels = advice?.scene?.speech_labels;
  useEffect(() => {
    if (!enabled || !input.active || !view) return;
    const checks = [...(view.pinned ? [{ card: view.pinned, since: view.pinnedSince }] : []), ...view.list.map((item) => ({ card: item.card, since: item.arrived }))];
    for (const { card, since } of checks) {
      if (read.current.has(card.id) || now - since > READ_WINDOW_MS || !autoReadable(card)) continue;
      const heard = heardSince(input.transcripts, since, labels, input.offsetMs);
      // 改写过的卡，念了任何一版都算。
      if (!heard.length || !versionsOf(card).some((line) => saidAny(line, heard, card.source?.text))) continue;
      read.current.set(card.id, Date.now());
      heardRead.current.add(card.id);
      if (!sent.current.has(card.id) && !input.feedback?.[card.id]) {
        sent.current.add(card.id);
        input.onAutoRead?.(card.id);
      }
    }
  });

  return {
    enabled,
    view,
    now,
    active: input.active,
    /** B17: true when this card was taken as read from what she said (not a tap). */
    heardRead: (id: string) => heardRead.current.has(id) || input.feedbackOrigin?.[id] === "auto",
    /** 主播点了「下一条」。 */
    next: () => {
      force.current = true;
      setNow(Date.now());
    },
  };
}
export type ReplyFlowState = ReturnType<typeof useReplyFlow>;

function Who({ card }: { card: FlowCard }) {
  const name = card.source?.nickname || (card.addressee?.type === "viewer" ? card.addressee.nickname : null) || card.target?.nickname;
  const to = card.addressee?.type === "all" || card.addressee?.type === "opponent" ? addresseeLabel(card) : null;
  const text = sourceLine(card);
  const tags = viewerTags(card);
  // 回复卡对象的头像、财富等级、粉丝团、贡献榜（后端 viewer_badges，只对弹幕/礼物的发出人）。
  const viewer = card.target && name && name === card.target.nickname ? card.target : null;
  const info = badgeInfo(viewer);
  const masked = !!name && String(name).includes("***");
  if (masked) delete info.avatar; // a masked name may be several people: never one person's avatar
  return (
    <p className="flow-source">
      {name && viewer ? <ViewerAvatar name={String(name)} url={info.avatar} size={24} /> : null}
      {name ? <b>{displayNickname(String(name))}</b> : null}
      {tags.map((tag) => (
        <span key={tag} className={`flow-tag${isBossTag(tag) ? " is-boss" : tag === "常送礼" ? " is-gifter" : tag === "管理员" ? " is-admin" : ""}`} title={isBossTag(tag) || tag === "常送礼" ? GIFT_TAG_HINT : tag === "管理员" ? ADMIN_TAG_HINT : undefined}>{tag}</span>
      ))}
      <ViewerBadges info={info} compact maybe={masked} />
      {to && <span className="flow-to">{to}</span>}
      {text && <span className={isGiftCard(card) ? "flow-source-gift" : "flow-source-text"}>{displayText(text, { names: [name ? String(name) : null] })}</span>}
      {card.basis === "interactions_only" && <span className="flow-basis">只依据弹幕</span>}
    </p>
  );
}

const say = (card: FlowCard) => displayText(card.say, { spoken: true, names: [card.target?.nickname, card.addressee?.nickname] });

export function ReplyFlowStage({
  flow,
  display,
  scene,
  rollcall,
  pk,
  busy,
  canReport,
  onRollcallDone,
  onRead,
  empty,
  infoDot,
  big,
  scale,
}: {
  /** The streamer's font step (A−/A+), so the fitted size is worked out again. */
  scale?: number;
  /** B3: 大字跟随 is on — the pinned line fills the stage; 「锁定这一条」 keeps it. */
  big?: { locked: boolean; onLock: () => void };
  flow: ReplyFlowState;
  display: AdviceDisplay;
  scene?: LiveScene | null;
  rollcall?: RollCall | null;
  pk?: ReactNode;
  busy: boolean;
  canReport: boolean;
  onRollcallDone?: (throughSeq: number) => void;
  onRead: (card: FlowCard) => void;
  empty: ReactNode;
  infoDot?: (tip: string) => ReactNode;
}) {
  const view = flow.view;
  // LiveRoom 给了 FlavorContext 才有「更撩／更逗」。
  const flavorSlot = useFlavor();
  const [pointsOpen, setPointsOpen] = useState(false);
  const [whyFull, setWhyFull] = useState<string | null>(null);
  // B13: a new pinned line flashes once and carries 「新」 for 3 seconds.
  const pinnedId = view?.pinned?.id;
  const [fresh, setFresh] = useState<string | null>(null);
  const seenPin = useRef<string | undefined>(pinnedId);
  useEffect(() => {
    if (!pinnedId || pinnedId === seenPin.current) return;
    seenPin.current = pinnedId;
    setFresh(pinnedId);
    const timer = window.setTimeout(() => setFresh((value) => (value === pinnedId ? null : value)), FRESH_MS);
    return () => window.clearTimeout(timer);
  }, [pinnedId]);
  const sayRef = useRef<HTMLSpanElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  useFitLines(sayRef, `${pinnedId}:${view?.pinned?.revision ?? 0}:${view?.pinned?.say}:${scale ?? ""}:${big ? 1 : 0}:${flow.active ? 1 : 0}`, big ? bodyRef : undefined);
  // B3: 「有新的建议」 only for cards that came in after the lock (not the ones already queued).
  const lockedWith = useRef<string | null | undefined>(undefined);
  if (!big?.locked) lockedWith.current = undefined;
  else if (lockedWith.current === undefined) lockedWith.current = view?.next?.id ?? null;
  const newSinceLock = !!big?.locked && !!view?.next && view.next.id !== lockedWith.current;
  if (!view) return null;
  const pinned = view.pinned;
  const now = flow.now;
  const left = Math.max(0, Math.ceil((FLOW_HOLD_MS - (now - view.pinnedSince)) / 1000));
  const part = Math.min(1, (now - view.pinnedSince) / FLOW_HOLD_MS);
  let status: string;
  // B17: only a card matched in what she said reads 「主播已念」; a tapped 「用上了」 is 「已记下」.
  const spoken = !!pinned && flow.heardRead(pinned.id);
  if (view.pinnedRead) status = spoken ? (view.next ? "主播已念，马上换下一条" : "主播已念") : view.next ? "已记下，马上换下一条" : "已记下";
  else if (left > 0) status = `至少停 ${FLOW_HOLD_MS / 1000} 秒 · 还剩 ${left} 秒`;
  else status = view.next ? "下一条马上上来" : "暂时没有新的，先停在这条";
  const points = (scene?.summary || []).filter((line) => typeof line === "string" && line.trim()).slice(0, 3);
  const topic = scene?.topic?.trim();
  const nextTag = view.next ? viewerTags(view.next)[0] : undefined;
  const nextRaw = view.next ? view.next.source?.nickname || view.next.target?.nickname : null;
  const nextName = nextRaw ? displayNickname(String(nextRaw)) : "";
  const flavor = flavorShown(flavorSlot, pinned, view.pinnedRead) ? flavorSlot : null;
  const rewriting = !!pinned && !!flavor && flavor.pending?.id === pinned.id;
  return (
    <div className="flow">
      {flavorSlot && <ToneLine slot={flavorSlot} />}
      {pk && <div className="stage-pk">{pk}</div>}
      {pinned && flow.active ? (
        <section className={`flow-pin${viewerTags(pinned).some(isBossTag) ? " is-boss" : ""}${fresh === pinned.id ? " is-fresh" : ""}${big?.locked ? " is-locked" : ""}`} aria-label="当前重点回复">
          {fresh === pinned.id && <span className="flow-pin-new" aria-hidden="true">新</span>}
          <div className="flow-pin-top">
            <p className="flow-pin-label">当前重点回复</p>
            {flavorSlot && <FlavorBadge slot={flavorSlot} card={pinned} live={!!flavor} />}
            {flavor && <FlavorPair slot={flavor} card={pinned} disabled={!canReport || busy} />}
            {big && (
              <button type="button" className={`flow-lock${big.locked ? " on" : ""}`} aria-pressed={big.locked} onClick={big.onLock}>
                {big.locked ? "已锁定，点一下解锁" : "锁定这一条"}
              </button>
            )}
          </div>
          {newSinceLock && <p className="flow-lock-pending" role="status">有新的建议，解锁后接着换</p>}
          <div key={pinned.id} ref={bodyRef} className="flow-pin-body bb-enter">
            <Who card={pinned} />
            {isCompanion(pinned) && pinned.cheer?.trim() && <p className="flow-cheer">{displayText(pinned.cheer.trim())}</p>}
            <button type="button" className="flow-pin-say" onClick={() => onRead(pinned)} aria-label={big ? say(pinned) : `放大阅读：${say(pinned)}`}>
              <span ref={sayRef} aria-live="polite" aria-busy={rewriting || undefined} className={[(pinned.revision ?? 0) > 0 ? "is-merged" : "", rewriting ? "is-rewriting" : ""].filter(Boolean).join(" ") || undefined} key={`${pinned.id}:${pinned.revision ?? 0}`}>
                {say(pinned)}
              </span>
            </button>
            {flavor && <FlavorStatus slot={flavor} card={pinned} />}
            {flavor && flavor.original === pinned.id && originalOf(pinned) && (
              <p className="flavor-original"><b>原句</b>{displayText(originalOf(pinned)!, { spoken: true, names: [pinned.target?.nickname, pinned.addressee?.nickname] })}</p>
            )}
            {isCompanion(pinned) && !!pinned.steps?.some((step) => step.trim()) && (
              <ol className="flow-steps" aria-label="带播步骤">
                {pinned.steps.filter((step) => step.trim()).slice(0, 3).map((step, index) => (
                  <li key={index}>{displayText(step.trim())}</li>
                ))}
              </ol>
            )}
            {display.bridgeOn && bridgeLines(pinned).length > 0 && (
              <div className="flow-bridge" role="group" aria-label="还可以接着说">
                <b>还可以接着说</b>
                <ol>
                  {bridgeLines(pinned).map((line, index) => (
                    <li key={index}>{displayText(line, { spoken: true, names: [pinned.target?.nickname, pinned.addressee?.nickname] })}</li>
                  ))}
                </ol>
              </div>
            )}
            {pinned.why && (
              <details className={`flow-why${whyFull === pinned.id ? " is-full" : ""}`} open={display.whyOpen}>
                <summary onClick={whyToggle(display)}>为什么这样说</summary>
                {/* G4: on a phone the reason shows one line; a tap on it shows the rest. */}
                <p role="button" tabIndex={0} aria-expanded={whyFull === pinned.id} onClick={() => setWhyFull((value) => (value === pinned.id ? null : pinned.id))} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setWhyFull((value) => (value === pinned.id ? null : pinned.id)); } }}>{displayText(pinned.why, { names: [pinned.target?.nickname] })}</p>
              </details>
            )}
          </div>
          <div className="flow-pin-foot">
            <span className={`flow-pin-bar${view.pinnedRead ? " is-read" : ""}`} aria-hidden="true">
              <i style={{ width: `${view.pinnedRead ? 100 : Math.round(part * 100)}%` }} />
            </span>
            <span className={`flow-pin-status${view.pinnedRead ? " is-read" : ""}`}>
              {view.pinnedRead && <span aria-hidden="true">✓ </span>}
              {status}
            </span>
            {view.next && !big?.locked && (
              <button type="button" className="advice-next flow-next" onClick={flow.next} aria-label="现在就换下一条">
                {/* 下一张没有观众昵称（陪伴带播、对全场说）时只写「下一条」，不再拼成「下一条：下一条」。 */}
                {nextName ? `下一条：${nextName}` : "下一条"}
                {nextTag ? `（${nextTag}）` : ""} ›
              </button>
            )}
            <span className="fb">
              <button className="chip-btn" disabled={!canReport || busy} onClick={() => display.answer("used", pinned.id)}>
                用上了
              </button>
              <button className="chip-btn" disabled={!canReport || busy} onClick={() => display.answer("unsuitable", pinned.id)}>
                不合适
              </button>
            </span>
          </div>
        </section>
      ) : (
        empty
      )}
      <section className="flow-summary" aria-label="总结">
        <p className="flow-now">
          <b>现在在聊</b>
          <span>{topic ? displayText(topic) : "还在听，过一会儿就知道在聊什么"}</span>
          {points.length > 0 && (
            <button type="button" className="flow-points-toggle" aria-expanded={pointsOpen} onClick={() => setPointsOpen((open) => !open)}>
              要点 {pointsOpen ? "▴" : "▾"}
            </button>
          )}
        </p>
        {points.length > 0 && (
          <ul className={`flow-points${pointsOpen ? " is-open" : ""}`}>
            {points.map((line) => (
              <li key={line}>{displayText(line)}</li>
            ))}
          </ul>
        )}
      </section>
      <section className="flow-list-wrap" aria-label="值得回的弹幕">
        <h3 className="flow-title">值得回的弹幕 <small>新的在上</small>{infoDot?.("reply")}</h3>
        {view.list.length === 0 ? (
          <p className="flow-empty">新的值得回的弹幕会一条条出现在这里</p>
        ) : (
          <ol className="flow-list">
            {view.list.map((item) => (
              <li key={item.card.id} className={`flow-item is-${item.state}${item.boss ? " is-boss" : ""}`}>
                <div className="flow-item-meta">
                  <time dateTime={item.card.created_at}>{ago(new Date(item.arrived).toISOString(), now)}</time>
                  {item.read && <span className="flow-item-state">✓ 已念</span>}
                  {item.state === "shown" && <span className="flow-item-state is-shown">置顶过</span>}
                </div>
                <Who card={item.card} />
                <p className="flow-item-say">{say(item.card)}</p>
              </li>
            ))}
          </ol>
        )}
        {view.folded > 0 && <p className="flow-more">更早的 {view.folded} 条已收起</p>}
      </section>
      {rollcall && rollcall.rows.length > 0 && (
        <div className="flow-thanks" role="group" aria-label="感谢·欢迎">
          <b>感谢·欢迎</b>
          <span className="flow-thanks-rows">
            {rollcall.rows.map((row) => (
              <span key={row.reason} className={row.reason === "礼物" ? "is-gift" : undefined}>
                {row.reason === "进场" ? "欢迎 " : row.reason === "礼物" || row.reason === "加团" || row.reason === "关注" ? "谢 " : ""}
                {row.names.length ? row.names.map((name) => displayNickname(name)).join("、") + (row.more > 0 ? ` 等${row.names.length + row.more}人` : "") : `${row.more}位新朋友`}
              </span>
            ))}
          </span>
          <button className="chip-btn" disabled={!onRollcallDone || busy} onClick={() => onRollcallDone?.(rollcall.through_seq)}>
            已点名
          </button>
        </div>
      )}
    </div>
  );
}

/** B13: how long a new pinned line carries 「新」. */
export const FRESH_MS = 3000;
/** B1 (演示①): the smallest the line to say may shrink to on a computer (phones: 22px). */
export const SAY_MIN_PX = 26;

/** B1: the line to say keeps a fixed number of lines (CSS max-height); a longer line shrinks its
 *  font, step by step, down to SAY_MIN_PX instead of pushing everything below it down. */
function useFitLines(ref: { current: HTMLElement | null }, key: string, box?: { current: HTMLElement | null }) {
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const fit = () => {
      el.style.fontSize = "";
      el.style.maxHeight = "";
      // Phones and short (sideways) screens go down to 22px so a long line still fits the card.
      const min = window.matchMedia?.("(max-width: 760px), (max-height: 500px)").matches ? 22 : SAY_MIN_PX;
      let size = parseFloat(window.getComputedStyle(el).fontSize) || 0;
      // 大字跟随 (box given): also shrink until the card body fits, so 用上了/不合适 stay in view.
      const over = () => el.scrollHeight > el.clientHeight + 1 || (!!box?.current && box.current.scrollHeight > box.current.clientHeight + 1);
      for (let guard = 0; guard < 30 && size > min && over(); guard++) {
        size = Math.max(min, size - 2);
        el.style.fontSize = `${size}px`;
      }
      // Still too long at the smallest size: show all of it (one more line) rather than cut words off.
      if (!box && el.scrollHeight > el.clientHeight + 1) el.style.maxHeight = "none";
    };
    fit();
    // A web font that arrives late changes the measure.
    let live = true;
    void document.fonts?.ready?.then(() => { if (live) fit(); });
    if (typeof ResizeObserver !== "function") return () => { live = false; };
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fit();
    });
    observer.observe(el);
    return () => { live = false; observer.disconnect(); };
  }, [key]);
}
