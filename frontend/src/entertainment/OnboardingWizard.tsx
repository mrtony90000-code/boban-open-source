import { useEffect, useRef, useState } from "react";
import { DesignAvatar, DesignIcon, PlatformLogo } from "./design";
import { analysisMessage, systemError } from "./display";
import { ErrorNotice } from "./ErrorNotice";
import { toNotice, type Notice } from "./notice";
import { publicDataWording, publicText } from "./publicWording";
import { APIError } from "./client";
import {
  confirmGates,
  profileConfirmed,
  personaOf,
  personaEdit,
  type PersonaEdit,
} from "./profile-draft";
import type { OnboardingWizardProps } from "./onboarding-types";
import { askConfirm } from "./ConfirmDialog";
import { AudiencePanel } from "./AudiencePanel";
import { PersonaReport } from "./PersonaReport";
import { GateHint } from "./GateHint";
import { AnalysisProgress, analysisEta, stoppedHint } from "./AnalysisProgress";
import { StatusView } from "./StatusView";
import { ACCOUNT_NOTE, InfoNote } from "./InfoNote";
import {
  LookupMatchBadge,
  ShareSteps,
  profileLinkTip,
  withoutShareTip,
  candidateFacts,
  candidateHandleParts,
  candidateLine,
  queryProblem,
} from "./lookupMatch";
import { usePhone } from "./usePhone";
import "./onboardingWizard.css";
// D4/D8：第 1、2 步和外框按全站字号规范重做，只用变量；放在旧样式之后覆盖。
import "./onboardingWizard-d4.css";

const platformName = (platform: string) =>
  platform === "kuaishou" ? "快手" : "抖音";
/** 查询超过这么久还没回来，在按钮下面说一句「查询稍慢，请稍等」。 */
export const SLOW_QUERY_MS = 8000;
// 画像生成后自动保存，没有“确认画像/校准”这两步了；改画像点“修改”或找播伴AI助理。
const STAGES = ["填账号", "确认账号", "认识你", "主播画像"];
/** 预览卡「打开主页核对」只接 http(s) 链接。 */
export function profileHref(url: unknown): string {
  if (typeof url !== "string") return "";
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : "";
  } catch {
    return "";
  }
}
function initialStep(p: OnboardingWizardProps) {
  if (!p.account || p.mode === "new") return 1;
  if (profileConfirmed(p.profile) && p.profile?.job?.status !== "running") return 4;
  return 3;
}

/** D8：选中候选后出预览卡（大头像、简介、粉丝和作品数、打开主页核对）；没作品的号确认前提示一次。 */
export function CandidatePreview({ item, platform }: { item: any; platform: string }) {
  const name = platformName(item.platform || platform);
  const facts = candidateFacts(item);
  const handle = candidateHandleParts(item);
  const href = profileHref(item.url);
  return (
    <section className="ob-preview" aria-label="选中的账号">
      <DesignAvatar account={item} size={72} />
      <div className="ob-preview-main">
        <h4>{item.nickname || "昵称未返回"}</h4>
        {handle.handle && (
          <p className="ob-preview-id">
            {name}号 {handle.handle}
            {handle.unverified && <em className="cand-unverified"><span className="sr-only">，</span>待核对</em>}
          </p>
        )}
        <p className="ob-preview-bio">{String(item.bio || "").trim() || "没有公开简介"}</p>
        {(facts.followers !== null || facts.works !== null) && (
          <p className="ob-preview-stats">
            {facts.followers !== null && <span>粉丝 <b>{facts.followers.toLocaleString("zh-CN")}</b></span>}
            {facts.works !== null && <span>作品 <b>{facts.works.toLocaleString("zh-CN")}</b></span>}
          </p>
        )}
        {href && (
          <a className="ob-preview-link" href={href} target="_blank" rel="noreferrer noopener">
            打开主页核对 ↗
          </a>
        )}
      </div>
      {facts.works === 0 && (
        <p className="ob-preview-note" role="note">
          <DesignIcon name="info" />
          这个账号还没有公开作品，画像会先比较简单，开播陪跑后自动补全。
        </p>
      )}
    </section>
  );
}

export function OnboardingWizard(p: OnboardingWizardProps) {
  const [step, setStep] = useState(() => initialStep(p));
  const phone = usePhone();
  // D4：标题和「让系统帮我找」入口按「打开向导那一刻」工作区里有没有自己的账号定，接入过程中不跳。
  const ownAtOpen = useRef<{ flow: string; own: boolean } | null>(null);
  if (!p.open) ownAtOpen.current = null;
  else if (!ownAtOpen.current || ownAtOpen.current.flow !== p.flowKey)
    ownAtOpen.current = { flow: p.flowKey, own: !!p.hasOwnAccount };
  const hasOwn = ownAtOpen.current?.own ?? !!p.hasOwnAccount;
  const [platform, setPlatform] = useState("douyin");
  const [query, setQuery] = useState("");
  const [queryHint, setQueryHint] = useState("");
  const [selected, setSelected] = useState("");
  const [pending, setPending] = useState("");
  // 确认要等主页核对，个别账号要十几秒；等过 3 秒就说清楚，不让人以为卡住了。
  const [slowConfirm, setSlowConfirm] = useState(false);
  useEffect(() => {
    if (pending !== "confirm") {
      setSlowConfirm(false);
      return;
    }
    const timer = window.setTimeout(() => setSlowConfirm(true), 3000);
    return () => window.clearTimeout(timer);
  }, [pending]);
  // M2：向导里操作失败带错误码和追踪号（Notice）；读状态类提示仍来自 useOnboarding（字符串）。
  const [localError, setLocalError] = useState<Notice | null>(null);
  const [savedNote, setSavedNote] = useState(false);
  // F14: a query that found nothing keeps the wizard on step 1 with the guidance in view.
  const [queried, setQueried] = useState(0);
  const [missed, setMissed] = useState(false);
  const [slowQuery, setSlowQuery] = useState(false);
  // 后端给的提示在页面上显示前过一遍 publicText（不露服务商、不露程序原文）。
  const lookupNotice = publicText(p.lookupNotice, "");
  const missRef = useRef<HTMLDivElement>(null);
  // K12: the first portrait's button and any error scroll into view on their own.
  const firstLookRef = useRef<HTMLButtonElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const noticeRef = useRef<HTMLDivElement>(null);
  const dialog = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLElement>(null);
  const generation = useRef(0);
  const flow = useRef(p.flowKey);
  const accountId = String(p.account?.id || "");
  const previousAccount = useRef(accountId);
  const confirmingAccount = useRef<string | null>(null);
  const accountRef = useRef(accountId);
  accountRef.current = accountId;
  /** 确认开始时的账号，和确认返回、页面还没换到的新账号编号（W-1）。 */
  const confirmingFrom = useRef(accountId);
  const expectedAccount = useRef<string | null>(null);
  const active = useRef(p.open);
  active.current = p.open;
  const locked = p.busy || !!pending;
  const latest = useRef(p);
  latest.current = p;
  const portrait = personaOf(p.profile);
  const [personEdit, setPersonEdit] = useState<PersonaEdit>(() => personaEdit(p.profile));
  const [personDirty, setPersonDirty] = useState(false);
  const [entryPending, setEntryPending] = useState(false);
  // A save that hit a newer version (deep reading wrote meanwhile) can be retried on top of the
  // newest version without losing the streamer's edit.
  const [conflict, setConflict] = useState(false);
  const [rebase, setRebase] = useState(false);
  useEffect(() => {
    if (!personDirty) setPersonEdit(personaEdit(p.profile));
  }, [portrait?.revision, personDirty]);
  useEffect(() => {
    if (!rebase) return;
    setPersonEdit((v) => ({ ...v, revision: portrait?.revision || 0, accepted_controversy_ids: [] }));
    setRebase(false);
    setConflict(false);
  }, [rebase, portrait?.revision]);
  const editPersona = (patch: Partial<PersonaEdit>) => {
    setPersonEdit((v) => ({ ...v, ...patch }));
    if (Object.keys(patch).length) {
      setPersonDirty(true);
      setSavedNote(false);
    }
  };
  const ready = p.profile?.analysis_state?.ready === true;
  const saved = profileConfirmed(p.profile);
  const job = p.profile?.job;
  const running = job?.status === "running";
  const progress = p.profile?.analysis_progress;
  const counts = p.profile?.data_progress?.collection?.counts;

  useEffect(() => {
    if (flow.current !== p.flowKey) {
      flow.current = p.flowKey;
      generation.current++;
      setStep(initialStep(p));
      setQuery("");
      setQueryHint("");
      setSelected("");
      setPending("");
      setLocalError(null);
      setSavedNote(false);
      setMissed(false);
      confirmingAccount.current = null;
      setPersonDirty(false);
      setPersonEdit(personaEdit(p.profile));
    }
  }, [p.flowKey]); // The caller supplies a fresh identity on workspace/epoch switches.
  // 「再添加一个账号」（mode=new）总是从「填账号」开始，哪怕当前账号的画像卡在第三步。
  useEffect(() => {
    if (p.open && p.mode === "new" && step === 3 && !running && !ready && !confirmingAccount.current) {
      setLocalError(null);
      setQueryHint("");
      setQueried(0);
      setStep(1);
    }
  }, [p.open, p.mode, p.flowKey]);
  useEffect(() => {
    if (previousAccount.current !== accountId) {
      previousAccount.current = accountId;
      setPersonDirty(false);
      setPersonEdit(personaEdit(p.profile));
      // IXD-15：接入中页面换到新账号时保持选中态，不让勾消失。
      if (confirmingAccount.current === null) setSelected("");
      setSavedNote(false);
      // A successful confirm deliberately changes account; its own action advances to scan.
      // W-1：接入后的账号编号和候选编号不是同一个，不能拿候选编号比对（以前比对失败，
      // 向导被重置回第 1 步）。确认还没回来时先不动，等确认返回账号编号后在 act 里核对。
      const expected = expectedAccount.current;
      expectedAccount.current = null;
      if (confirmingAccount.current === null && expected !== accountId) {
        generation.current++;
        setPending("");
        setStep(initialStep(p));
      }
    }
  }, [accountId]);
  const shownCandidates = p.candidates.filter(
    (item) => !item.platform || item.platform === platform,
  );
  const chosen = shownCandidates.find((item) => item.id === selected);
  // A3: one candidate is selected for you, so confirming is one click.
  useEffect(() => {
    if (step === 2 && shownCandidates.length === 1 && !selected)
      setSelected(shownCandidates[0].id);
  }, [step, shownCandidates.length, shownCandidates[0]?.id]);
  useEffect(() => {
    if (!queried) return;
    if (shownCandidates.length) {
      setMissed(false);
      setStep(2);
    } else setMissed(true);
  }, [queried]);
  useEffect(() => {
    if (missed) missRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }, [missed]);
  // 查询超过 8 秒还在等，说一句「查询稍慢，请稍等」，免得以为卡住了。
  useEffect(() => {
    setSlowQuery(false);
    if (pending !== "query") return;
    const timer = setTimeout(() => setSlowQuery(true), SLOW_QUERY_MS);
    return () => clearTimeout(timer);
  }, [pending]);
  useEffect(() => {
    // A12：操作按钮固定在第 3 步底部（样式里 sticky），第一版出来时按钮已在视野里；
    // 分析一结束回到顶部，让主播先看到结论「第一份画像已经整理好」，而不是一屏统计条。
    if (step === 3 && ready && running) firstLookRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    if (step === 3 && !running) bodyRef.current?.scrollTo?.({ top: 0, behavior: "smooth" });
  }, [step, ready, running]);
  // 在「认识你」这一步等到第一版画像出来，就直接进画像页（后台继续补全），
  // 不再要主播点「看看我的画像」。只有这次真的看到过「还在整理」（任务在跑，或明确还没就绪）
  // 才算等到了：接入已有画像的账号、画像资料晚于向导才读到，都不自动跳。
  const [resetToken, setResetToken] = useState(0);
  // 「3 件事」里打了字还没点「记下」：离开向导前先问一句（和画像页一致）。
  const [threeTyped, setThreeTyped] = useState(false);
  async function leaveTo(target: "prep" | "profile" | "close") {
    if (
      threeTyped &&
      !(await askConfirm({
        title: "「3 件事」里还有没记下的字",
        body: "现在离开，这些字不会保存。要留下，先点「记下」，再保存修改。",
        confirmLabel: "不要了，离开",
        cancelLabel: "留在这里",
      }))
    )
      return;
    if (target === "close") p.onClose();
    else p.onNavigate(target);
  }
  const waitedFirst = useRef(false);
  const portraitOwn = !!portrait && String(portrait.account_id || "") === accountId;
  const inProgress =
    !!p.profile &&
    (!portrait || portraitOwn) &&
    (["running", "queued", "pending"].includes(String(p.profile?.job?.status || "")) ||
      p.profile?.analysis_state?.ready === false);
  useEffect(() => {
    if (!p.open || step !== 3 || !accountId) {
      waitedFirst.current = false;
      return;
    }
    if (!(ready && portraitOwn)) {
      if (inProgress) waitedFirst.current = true;
      return;
    }
    if (waitedFirst.current && !pending) {
      waitedFirst.current = false;
      p.onNavigate("profile");
    }
  }, [p.open, step, ready, portraitOwn, accountId, pending, inProgress]);
  const shownError = conflict ? "" : localError || p.error;
  useEffect(() => {
    // 操作失败的 ErrorNotice 在页面顶部：滚到它（主播可能是在页面底部点的按钮）。
    if (shownError) (localError ? noticeRef : errorRef).current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }, [shownError]);
  useEffect(() => {
    if (!p.open) {
      generation.current++;
      confirmingAccount.current = null;
      setPending("");
      return;
    }
    const previous = document.activeElement as HTMLElement | null;
    const oldOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    dialog.current?.focus();
    return () => {
      document.body.style.overflow = oldOverflow;
      // A2：还焦点时不滚动，否则浏览器会把首页深色主卡横向滚过去（内容左移被裁）。
      previous?.focus({preventScroll: true});
    };
  }, [p.open]);

  async function act(
    name: string,
    work: () => Promise<unknown>,
    next?: number,
    success?: () => void,
  ) {
    if (locked) return;
    const token = generation.current;
    setPending(name);
    if (name === "confirm") {
      confirmingAccount.current = selected;
      confirmingFrom.current = accountRef.current;
      expectedAccount.current = null;
    }
    setLocalError(null);
    try {
      const result = await work();
      if (name === "confirm" && token === generation.current) {
        const started = confirmingFrom.current;
        confirmingAccount.current = null;
        // 确认返回的是接入后的账号编号。页面可能还没换到它（稍后才换），也可能期间在别处换成了
        // 别的账号——后者按换账号处理，回到开头。
        if (typeof result === "string" && result && result !== accountRef.current) {
          if (accountRef.current !== started) {
            generation.current++;
            setPending("");
            setStep(initialStep(latest.current));
            return;
          }
          expectedAccount.current = result;
        }
      }
      if (token === generation.current) {
        success?.();
        if (active.current && next) setStep(next);
      }
    } catch (error) {
      if (name === "confirm" && token === generation.current) {
        confirmingAccount.current = null;
        // 账号已经接上、页面也换过去了，只是后面开始分析没成功：留在「认识你」，那里有「重新分析」。
        if (accountRef.current && accountRef.current !== confirmingFrom.current && active.current) {
          setStep(3);
          latest.current.onCandidatesConsumed?.(); // 账号已接上，候选用完了（D6）
        }
      }
      if (
        name === "save" &&
        token === generation.current &&
        error instanceof APIError &&
        ["revision_conflict", "profile_draft_changed"].includes(error.code || "")
      )
        setConflict(true);
      // W-6（D9）：查询账号失败是系统那头没查到，用琥珀色，不用红色。
      if (token === generation.current) setLocalError(toNotice(error, { fallback: "本次操作未完成，请稍后重试。", ...(name === "query" ? { tone: "system" as const } : {}) }));
    } finally {
      if (token === generation.current) setPending("");
    }
  }
  const selectedUnread = shownCandidates.some((item: any) => item.id === selected && item.lookup_match === "link_unread");
  function submitQuery() {
    const problem = queryProblem(query, platform);
    setQueryHint(problem);
    if (problem) return; // No request for empty or unreadable input.
    setSelected("");
    setMissed(false);
    void act("query", () => p.onQuery(platform, query.trim()), undefined, () =>
      setQueried((value) => value + 1),
    );
  }
  function saveEdit() {
    void act("save", () => p.onConfirmProfile(personEdit), undefined, () => {
      setPersonDirty(false);
      setSavedNote(true);
    });
  }
  // W-3：Esc 收起向导（后台照常认识你）。焦点不在向导里（点了空白处、按钮刚换掉）
  // 时也要收得起，所以挂在 window 上；上面另有弹窗时让那个弹窗先处理。
  // 关闭（右上角 ×、Esc）和「去播前准备」一样：「3 件事」有没记下的字先问一句。
  const closeRef = useRef(() => void leaveTo("close"));
  closeRef.current = () => void leaveTo("close");
  useEffect(() => {
    if (!p.open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      const target = event.target instanceof Element ? event.target : null;
      const otherDialog = target?.closest('[role="dialog"],[role="alertdialog"]');
      if (otherDialog && otherDialog !== dialog.current) return;
      // 正在接入时先不收：收起后页面就不跟着换账号、开始分析了。
      if (confirmingAccount.current !== null) return;
      event.preventDefault();
      closeRef.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [p.open]);
  function keyDown(event: React.KeyboardEvent) {
    if (event.key !== "Tab") return;
    const items = dialog.current?.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], [tabindex="0"]',
    );
    if (!items?.length) return;
    const first = items[0],
      last = items[items.length - 1];
    if (
      event.shiftKey &&
      (document.activeElement === first ||
        document.activeElement === dialog.current)
    ) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }
  if (!p.open) return null;
  const gates = locked
    ? []
    : confirmGates({ persona: portrait, goal: personEdit.goal, entryPending, idPrefix: "ob-" });
  const stage = step - 1;
  const error = conflict ? "" : localError ? "" : p.error;
  return (
    <div className="onboarding-backdrop">
      <div
        ref={dialog}
        tabIndex={-1}
        className={`onboarding-dialog ob-d4 ob-step-${step}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="onboarding-title"
        onKeyDown={keyDown}
      >
        <header className="ob-header">
          <h2 id="onboarding-title">
            <DesignIcon name="spark" />
            {step <= 2 && p.mode === "new" && hasOwn ? "再添加一个账号" : "让播伴AI先认识你"}
          </h2>
          <button
            type="button"
            className="ob-close"
            aria-label="暂时关闭向导，保留进度"
            onClick={() => void leaveTo("close")}
          >
            <DesignIcon name="x" />
          </button>
        </header>
        <ol className="ob-stages" aria-label="账号接入阶段">
          {STAGES.map((label, index) => (
            <li
              key={label}
              className={
                index === stage ? "current" : index < stage ? "complete" : ""
              }
              aria-current={index === stage ? "step" : undefined}
            >
              <span>{index < stage ? <DesignIcon name="check" /> : <i className="ob-dot" />}</span>
              <b>{label}</b>
            </li>
          ))}
        </ol>
        <main className="ob-body" ref={bodyRef}>
          {!conflict && localError && (
            <div ref={noticeRef}>
              <ErrorNotice standalone notice={localError} keep="已保存的资料会保留。" actionLabel="刷新状态"
                onAction={locked ? undefined : () => void act("reload", p.onReload)} />
            </div>
          )}
          {error && (
            <div className="ob-error" role="alert" ref={errorRef}>
              <DesignIcon name="info" />
              {systemError(error)}
              <span>已保存的资料会保留。</span>
              <button
                type="button"
                className="ob-text-button"
                disabled={locked}
                onClick={() => void act("reload", p.onReload)}
              >
                刷新状态
              </button>
            </div>
          )}
          {step === 1 && (
            <div className="ob-intro">
              <h3>先找到你的直播账号</h3>
              <p>
                {platform === "kuaishou"
                  ? "粘贴主页链接最准，也可以输入快手号或昵称"
                  : "粘贴主页分享最准，也可以输入抖音号或昵称"}
              </p>
              <div
                className="ob-platforms"
                role="radiogroup"
                aria-label="选择平台"
              >
                {["douyin", "kuaishou"].map((value) => (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={platform === value}
                    disabled={locked}
                    className={platform === value ? "selected" : ""}
                    onClick={() => {
                      setPlatform(value);
                      setSelected("");
                      setMissed(false);
                    }}
                  >
                    <PlatformLogo platform={value} size={28} />
                    {platformName(value)}
                  </button>
                ))}
              </div>
              <form
                className="ob-query"
                onSubmit={(event) => {
                  event.preventDefault();
                  submitQuery();
                }}
              >
                <label className="sr-only" htmlFor="ob-query-input">
                  {platformName(platform)}主页分享、账号或昵称
                </label>
                <div>
                  <DesignIcon name="search" />
                  <input
                    id="ob-query-input"
                    value={query}
                    disabled={locked}
                    aria-describedby="ob-query-hint"
                    onChange={(event) => {
                      setQuery(event.target.value);
                      setQueryHint("");
                      setMissed(false);
                    }}
                    placeholder={
                      platform === "douyin"
                        ? phone
                          ? "粘贴主页分享或抖音号" /* MOB-25：375 宽下不被截断 */
                          : "粘贴主页分享（最准），或输入抖音号、昵称"
                        : "输入快手号、昵称，或粘贴主页链接"
                    }
                    autoComplete="off"
                  />
                </div>
                <p id="ob-query-hint" className="ob-query-hint" role="alert">
                  {queryHint}
                </p>
                {/* IXD-19：提示放在输入框正下方，矮窗口里也不会被底栏压住。 */}
                {!missed && !queryHint && (
                  <p className="ob-query-tip">{profileLinkTip(platform)}</p>
                )}
                <button
                  type="submit"
                  className="ob-button primary"
                  disabled={locked}
                >
                  {pending === "query" ? "正在查询…" : "查询账号"}
                  <DesignIcon name="arrow" />
                </button>
                {pending === "query" && slowQuery && (
                  <p className="ob-query-slow" role="status">
                    查询稍慢，请稍等
                  </p>
                )}
              </form>
              {/* 「让系统帮我找」和「填我自己的账号」并列：主按钮正下方居中的正式次要按钮；已有自己的账号时不显示。 */}
              {p.onTryOthers && !hasOwn && (
                <div className="ob-try-others">
                  <p>或者</p>
                  <button type="button" className="ob-button secondary" disabled={locked} onClick={p.onTryOthers}>
                    让系统帮我找一个正在开播的主播
                  </button>
                </div>
              )}
              {missed && (
                <div className="ob-miss" role="status" ref={missRef}>
                  <StatusView
                    tone="empty"
                    compact
                    title="这次没有找到你的账号"
                    body={
                      withoutShareTip(lookupNotice || "") ||
                      "请核对输入，也可以换成完整主页分享再查询。"
                    }
                  >
                    <ShareSteps platform={platform} />
                  </StatusView>
                </div>
              )}
              <details className="ob-read-note">
                <summary>
                  <DesignIcon name="info" />
                  播伴AI会读哪些资料
                </summary>
                <p>{ACCOUNT_NOTE}</p>
              </details>
            </div>
          )}
          {step === 2 && (
            <>
              <div className="ob-heading">
                <h3>{shownCandidates.length === 1 ? "这是你的账号吗？" : "哪个是你的账号？"}</h3>
                <p>
                  {shownCandidates.length > 1
                    ? `找到 ${shownCandidates.length} 个${shownCandidates.length > 4 ? "，往下滑还有" : ""}`
                    : "看头像、昵称和简介认出自己。"}
                </p>
              </div>
              <div
                className="ob-candidates"
                role="radiogroup"
                aria-label="候选账号"
              >
                {shownCandidates.map((item) => {
                  // K12: compact 56 px rows (avatar, name, 抖音号 · 粉丝 · 作品) so 20 results fit.
                  const name = platformName(item.platform || platform);
                  const line = candidateLine(item, name, false);
                  const handle = candidateHandleParts(item);
                  return (
                    <button
                      type="button"
                      key={item.id}
                      role="radio"
                      aria-checked={selected === item.id}
                      disabled={locked}
                      className={`ob-candidate ${selected === item.id ? "selected" : ""}`}
                      title={candidateFacts(item).bio || undefined}
                      onClick={() => setSelected(item.id)}
                    >
                      <span className="ob-radio">
                        {selected === item.id && <DesignIcon name="check" />}
                      </span>
                      <DesignAvatar account={item} size={36} />
                      <span className="ob-candidate-main">
                        <b>
                          {item.nickname || "昵称未返回"}
                          <LookupMatchBadge item={item} />
                        </b>
                        <small>
                          {handle.handle && (
                            <span className="cand-handle">
                              {name}号 {handle.handle}
                              {handle.unverified && !handle.badged && (
                                <em className="cand-unverified"><span className="sr-only">，</span>待核对</em>
                              )}
                            </span>
                          )}
                          {handle.handle && line && " · "}
                          {line || (!handle.handle && "没有公开简介")}
                        </small>
                      </span>
                    </button>
                  );
                })}
              </div>
              {!shownCandidates.length && (
                <div className="ob-empty" role="status">
                  <DesignIcon name="search" />
                  <h4>这次没有找到你的账号</h4>
                  <p>
                    {lookupNotice ||
                      "请核对输入，也可以换成完整主页分享链接再查询。"}
                  </p>
                </div>
              )}
              {lookupNotice && shownCandidates.length > 0 && (
                <p className="ob-note">{lookupNotice}</p>
              )}
              {shownCandidates.length > 1 &&
                !lookupNotice?.includes("主页链接最准") && (
                  <p className="ob-note">{profileLinkTip(platform)}</p>
                )}
              {chosen && <CandidatePreview item={chosen} platform={platform} />}
              {/* W-2：确认这一步仍带一次「说明 ⓘ」（不代表平台官方认证）。 */}
              <InfoNote className="ob-info ob-step2-info" />
            </>
          )}
          {step === 3 && (
            <>
              <div className="ob-heading">
                <div className="ob-account-line">
                  <DesignAvatar account={p.account} size={36} />
                  <span>{p.account?.nickname || "你的账号"}</span>
                </div>
                <h3>
                  {running
                    ? "正在一点点认识你"
                    : ready
                      ? "第一份画像已经整理好"
                      : "这次没整理出画像"}
                </h3>
                <p>
                  {running
                    ? `${analysisEta(p.account?.platform || platform)}画像出来就自动保存。`
                    : saved
                      ? "已经自动保存，陪跑和播前准备会直接用。"
                      : ready
                        ? "资料还不够，画像只做到了基础版，可以先看看，或重新分析。"
                        : analysisMessage(job)}
                </p>
              </div>
              <div className="ob-scan-grid">
                {progress ? (
                  <AnalysisProgress progress={progress} />
                ) : (
                  <section className="analysis-live" aria-label="画像分析进度">
                    <h4>{running ? "正在读取公开资料" : "分析进度"}</h4>
                    <p>
                      已读 {counts?.works ?? 0} 条作品 · {counts?.comments ?? 0} 条评论 ·{" "}
                      {counts?.replies ?? 0} 条回复
                    </p>
                    <p>{analysisMessage(job)}</p>
                  </section>
                )}
                <section
                  className={`ob-findings ${running ? "scanning" : ""}`}
                  aria-live="polite"
                >
                  <span className="ob-eyebrow">
                    <DesignIcon name="spark" />
                    目前了解到
                  </span>
                  {portrait ? (
                    <>
                      <h4>主播画像</h4>
                      {portrait.entries
                        // Fixed system boundaries are the same for everyone: show what was
                        // learned about this streamer (homepage/live facts first when no works).
                        .filter((item) => item.status !== "rejected" && !item.id.startsWith("system-"))
                        .sort(
                          (a, b) =>
                            Number(b.slot === "tone") - Number(a.slot === "tone") ||
                            Number(b.id.startsWith("presence-")) - Number(a.id.startsWith("presence-")),
                        )
                        .slice(0, 3)
                        .map((item) => (
                          <div key={item.id}>
                            <b>
                              {portrait.slot_titles?.[item.slot] || "公开观察"}
                            </b>
                            <p>{publicDataWording(item.value)}</p>
                          </div>
                        ))}
                      <AudiencePanel panel={portrait.audience_panel} followers={p.account?.followers} compact />
                    </>
                  ) : (
                    <>
                      <h4>{p.account?.nickname || "你的公开资料"}</h4>
                      <p>
                        {p.account?.bio || "公开简介暂未返回，先保留为空。"}
                      </p>
                    </>
                  )}
                  <small>
                    {ready
                      ? running
                        ? "第一版已经可以看了，全部完成后会自动更新。"
                        : saved
                          ? "已经自动保存，哪里不像你可以随时修改。"
                          : "资料还不够，可以重新分析，或打开右下角的播伴AI助理介绍你自己。"
                      : running
                        ? "读到新内容会马上出现在这里。"
                        : stoppedHint(job)}
                  </small>
                </section>
              </div>
              <div className="ob-actions">
                {ready ? (
                  <button
                    ref={firstLookRef}
                    type="button"
                    className="ob-button primary"
                    disabled={locked}
                    // W-1：「先看看」直接带到画像页（向导收起，后台继续补全）。
                    onClick={() => p.onNavigate("profile")}
                  >
                    {running ? "先看看" : "看看我的画像"}
                    <DesignIcon name="arrow" />
                  </button>
                ) : (
                  !running && (
                    <button
                      type="button"
                      className="ob-button primary"
                      disabled={locked}
                      onClick={() => void act("analysis", p.onContinueAnalysis)}
                    >
                      重新分析公开资料
                    </button>
                  )
                )}
                {!running && !ready && (
                  // 画像卡住时也能去接别的账号；这个账号留在账号列表里，可以单独继续分析。
                  <button
                    type="button"
                    className="ob-button secondary"
                    disabled={locked}
                    onClick={() => {
                      generation.current++;
                      setPending("");
                      setSelected("");
                      setQuery("");
                      setMissed(false);
                      setLocalError(null);
                      setQueryHint("");
                      setQueried(0);
                      p.onCandidatesConsumed?.();
                      setStep(1);
                    }}
                  >
                    换一个账号
                  </button>
                )}
                {/* 画像这次没整理出来，也留着「先开始陪跑」。 */}
                {(running || !ready) && p.pendingLiveAllowed && (
                  // D8: an on-air streamer must not wait behind the wizard.
                  <button
                    type="button"
                    className="ob-button secondary ob-live-now"
                    onClick={() => p.onNavigate("live")}
                  >
                    正在直播？先开始陪跑
                  </button>
                )}
              </div>
            </>
          )}
          {step === 4 && (
            <>
              <div className="ob-heading">
                <h3>
                  {saved
                    ? running
                      ? "第一版画像已保存，其余部分还在整理"
                      : "你的主播画像已保存"
                    : "这是播伴AI认识的你"}
                </h3>
                <p>
                  陪跑和播前准备都会直接用它。哪里不像你，点下面的「修改」，或直接跟右下角的播伴AI助理说。
                </p>
              </div>
              {running && progress && <AnalysisProgress progress={progress} compact />}
              <section className="ob-profile" aria-label="你的主播画像">
                <PersonaReport
                  persona={portrait}
                  running={running}
                  edit={personEdit}
                  onEdit={editPersona}
                  disabled={locked}
                  onPendingChange={setEntryPending}
                  tagLibrary={p.profile?.tag_library}
                  idPrefix="ob-"
                  resetToken={resetToken}
                  onUnsavedInput={setThreeTyped}
                />
              </section>
              {personDirty && (
                <>
                  {conflict && (
                    <div className="ob-error" role="alert">
                      <DesignIcon name="info" />
                      画像刚刚更新过（已全部完成）。你的修改还在，刷新后再保存即可。
                      <button
                        type="button"
                        className="ob-text-button"
                        disabled={locked}
                        onClick={() =>
                          void act("reload", async () => {
                            await p.onReload();
                            setRebase(true);
                          })
                        }
                      >
                        刷新，保留我的修改
                      </button>
                    </div>
                  )}
                  <GateHint title="保存修改还差" gates={gates} />
                  <div className="ob-actions">
                    <button
                      type="button"
                      className="ob-button secondary"
                      disabled={locked}
                      onClick={() => {
                        setPersonDirty(false);
                        setConflict(false);
                        setPersonEdit(personaEdit(p.profile));
                        setResetToken((n) => n + 1); // 关掉正在改的项、清空「3 件事」没记下的字
                      }}
                    >
                      放弃修改
                    </button>
                    <button
                      type="button"
                      className="ob-button primary"
                      disabled={locked || entryPending || !portrait || conflict}
                      onClick={saveEdit}
                    >
                      {pending === "save" ? "正在保存…" : "保存修改"}
                      <DesignIcon name="check" />
                    </button>
                  </div>
                </>
              )}
              {savedNote && !personDirty && (
                <p className="ob-note" role="status">
                  <DesignIcon name="check" />
                  修改已保存，下一场就按新的来。
                </p>
              )}
              {!personDirty && (
                <div className="ob-actions">
                  <button
                    type="button"
                    className="ob-button primary"
                    disabled={!saved}
                    onClick={() => void leaveTo("prep")}
                  >
                    去播前准备
                    <DesignIcon name="arrow" />
                  </button>
                  <button
                    type="button"
                    className="ob-button secondary"
                    onClick={() => void leaveTo("profile")}
                  >
                    查看主播画像
                  </button>
                </div>
              )}
            </>
          )}
        </main>
        {/* D8：第 2 步的操作按钮固定在向导底部，不随候选列表滚走。 */}
        {step === 2 && (
          <footer className="ob-foot">
            <button
              type="button"
              className="ob-button secondary"
              disabled={locked}
              onClick={() => setStep(1)}
            >
              重新查询
            </button>
            {shownCandidates.length > 0 && (
              <button
                type="button"
                className="ob-button primary"
                disabled={locked || !selected}
                onClick={() =>
                  // 主页一时没读到的链接候选不能直接接入（看不到头像昵称），
                  // 按钮改为再读一次主页，读到了再让主播认。
                  selectedUnread
                    ? submitQuery()
                    : void act(
                        "confirm",
                        () => p.onConfirm(selected, platform),
                        3,
                        // D6：接入成功、离开第 2 步之后才清空候选（确认过程中候选一直在）。
                        () => p.onCandidatesConsumed?.(),
                      )
                }
              >
                {pending === "confirm" ? (slowConfirm ? "正在核对主页，可能要十几秒" : "正在接入…") : pending === "query" ? "正在读取…" : selectedUnread ? "再读一次主页" : selected ? "确认是我，开始分析" : "先选出你的账号"}
                <DesignIcon name="arrow" />
              </button>
            )}
          </footer>
        )}
        {step > 2 && (
          <footer className="ob-footer">
            <InfoNote className="ob-info" />
          </footer>
        )}
      </div>
    </div>
  );
}
export default OnboardingWizard;
