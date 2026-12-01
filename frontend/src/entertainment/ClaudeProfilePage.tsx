import { analysisPhase, analysisMessage, saysSomething } from "./display";
import { cloneElement, isValidElement, useEffect, useRef, useState, type ReactNode } from "react";
import { DesignAvatar, DesignIcon } from "./design";
import { PersonaReport, editChanges } from "./PersonaReport";
import { PersonaCard } from "./PersonaCard";
import { confirmGates, isPersona, personaOf, profileConfirmed, type PersonaEdit } from "./profile-draft";
import { GateHint } from "./GateHint";
import { AnalysisProgress } from "./AnalysisProgress";
import { ProfileGuide, ProfileGuideLater, guideLater, guideSkipped, isGuideView, setGuideLater, setGuideSkipped, type GuidePatch } from "./ProfileGuide";
import "./profileGuide.css";
import type { DossierEvidence } from "./PersonaDossier";

type DossierColumn = DossierEvidence["column"];
export interface ClaudeProfilePageProps {
  account: any;
  profile: any;
  edit: PersonaEdit;
  onEdit: (values: Partial<PersonaEdit>) => void;
  onSave: () => Promise<boolean>;
  onHistory: () => void;
  onAnalyze: () => void;
  onRefresh: () => void;
  onEvidence: (refs?: string[], kind?: string, snapshotId?: string) => void;
  onAuthorization: () => void;
  onConnect?: () => void;
  onPrepare?: () => void;
  onReloadDraft?: () => Promise<boolean>;
  busy: boolean;
  dirty?: boolean;
  draftConflict?: boolean;
  error?: string;
  works?: any[];
  comments?: any[];
  dataPanel?: ReactNode;
  evidenceBrowser?: ReactNode;
  /** G5: open the assistant with a starter sentence (D2: and the slot it answers); absent when the assistant is off. */
  onAskAssistant?: (draft: string, slot?: string) => void;
  /** D10: save the one-line persona typed on the 名片. */
  onSaveTone?: (text: string) => Promise<boolean>;
  /** 人设档案自己改一栏（整栏换成主播写的）。 */
  onSaveDossier?: (column: DossierColumn, values: string[]) => Promise<boolean>;
  /** undo the newest change (the version now on screen); resolves true on success. */
  onUndo?: (revision: number) => Promise<true | "conflict" | false>;
  /** D1：底部保存条的「放弃修改」：丢掉这次没保存的修改。 */
  onDiscard?: () => void;
  /** 完整画像里有一项正打开改着（字还没「改好」）：页面要按「有修改」拦离开。 */
  onPendingEdit?: (pending: boolean) => void;
  /** 「3 件事」里有没记下的字：只拦离开（页面另记一份，保存后重新读画像也不清）。 */
  onUnsavedInput?: (typed: boolean) => void;
  /** 引导提问的回答一次写进画像（PUT persona）；resolves true on success. */
  onSaveGuide?: (patch: GuidePatch) => Promise<boolean>;
}
/** D1：保存后「已保存 · 撤销」留多久。 */
const SAVED_MS = 8000;
export function ClaudeProfilePage({
  account,
  profile,
  edit,
  onEdit,
  onSave,
  onHistory,
  onAnalyze,
  onRefresh,
  onEvidence,
  onAuthorization,
  onConnect,
  onPrepare,
  onReloadDraft,
  busy,
  dirty = false,
  draftConflict = false,
  error,
  works = [],
  comments = [],
  dataPanel,
  evidenceBrowser,
  onAskAssistant,
  onSaveTone,
  onSaveDossier,
  onUndo,
  onDiscard,
  onPendingEdit,
  onUnsavedInput,
  onSaveGuide,
}: ClaudeProfilePageProps) {
  const [showAll, setShowAll] = useState(false);
  const [entryPending, setEntryPending] = useState(false);
  // 「3 件事」里没记下的字：只拦离开，不挡保存（不进 entryPending）。
  const [inputTyped, setInputTyped] = useState(false);
  useEffect(() => {
    onPendingEdit?.(entryPending);
  }, [entryPending]);
  useEffect(() => {
    onUnsavedInput?.(inputTyped);
  }, [inputTyped]);
  // 离开画像页（或换账号）时这页的输入框都没了，不再算没保存。
  useEffect(() => () => onUnsavedInput?.(false), []);
  const [editToken, setEditToken] = useState(0);
  // 完整画像、作品和评论收进「依据和细节」；自己改、有没保存的修改时自动打开。
  const [basisOpen, setBasisOpen] = useState(false);
  // 本页自己点「保存修改」时记下当时的版本，名片不把这一版说成「画像已更新」。
  const ownSave = useRef<number | null>(null);
  const persona = personaOf(profile),
    confirmed = profileConfirmed(profile),
    running = profile?.job?.status === "running";
  // D11：主页没有作品时，「主页还没有作品」只在名片下面说一次；右栏只留重新读取。
  const noWorks = persona?.material_basis === "no_works";
  // D1：这次改了哪几处；保存后同一位置变「已保存 · 撤销」，几秒后收起。
  const changes = dirty ? editChanges(persona, edit, profile?.tag_library) : [];
  // 草稿和已保存的内容真的不一样才算「还没保存」（改了又改回原样就没有要存的）。
  const pending = dirty && changes.length > 0;
  const [resetToken, setResetToken] = useState(0);
  const [justSaved, setJustSaved] = useState<null | { titles: string[]; note?: string }>(null);
  const [undoing, setUndoing] = useState(false);
  const savedTimer = useRef(0);
  useEffect(() => () => window.clearTimeout(savedTimer.current), []);
  useEffect(() => {
    if (dirty) setJustSaved(null);
  }, [dirty]);
  const showSaved = (value: { titles: string[]; note?: string }, ms = SAVED_MS) => {
    window.clearTimeout(savedTimer.current);
    setJustSaved(value);
    savedTimer.current = window.setTimeout(() => setJustSaved(null), ms);
  };
  function save() {
    const titles = changes.map((c) => c.title);
    ownSave.current = persona?.revision ?? null;
    void onSave().then((ok) => {
      if (!ok) ownSave.current = null;
      else showSaved({ titles });
    });
  }
  async function undoSave() {
    if (!onUndo || !persona || undoing) return;
    setUndoing(true);
    ownSave.current = persona.revision;
    let result: true | "conflict" | false = false;
    try {
      result = await onUndo(persona.revision);
    } catch {
      result = false;
    }
    setUndoing(false);
    if (result !== true) ownSave.current = null;
    showSaved(
      {
        titles: justSaved?.titles || [],
        note:
          result === true
            ? "已撤销，画像回到这次修改之前。"
            : result === "conflict"
              ? "画像刚刚又改过，这次没法直接撤销，可以在「以前的画像」里恢复。"
              : "撤销没成功，可以再点一次。",
      },
      result === false ? SAVED_MS : 3000,
    );
  }
  // 资料不足时主动问；资料够时只给「选风格标签」。直播中不在这页，不打扰陪跑。
  const guide = isGuideView(profile?.profile_guide) && isPersona(persona) && !!onSaveGuide ? profile.profile_guide : null;
  const styleField = guide?.style.field || "host_style";
  const styleTags: string[] = persona?.tag_overrides?.[styleField] || [];
  const [guideMode, setGuideMode] = useState<null | "full" | "tags">(() =>
    guide?.needed && !guideLater(account?.id) && !guideSkipped(account?.id) ? "full" : null,
  );
  const [guideFolded, setGuideFolded] = useState(
    () => !!guide?.needed && guideLater(account?.id) && !guideSkipped(account?.id),
  );
  const [guideRun, setGuideRun] = useState(0);
  useEffect(() => {
    // 第一次读到画像（或画像刚生成）时才知道要不要问。
    if (guide?.needed && guideMode === null && !guideFolded && !guideLater(account?.id) && !guideSkipped(account?.id)) setGuideMode("full");
  }, [guide?.needed]); // eslint-disable-line react-hooks/exhaustive-deps
  const access = profile?.data_access || {};
  const connectable =
    account?.platform === "douyin" && !!access.can_connect && access.connection_state !== "connected" && !!onConnect;
  // 打开后就一直留着，直到主播保存或收起：保存冲突后重新读到的画像即使不再「需要」，回答也不丢。
  const guideOpen = guide && guideMode && !dirty;
  const guidePanel = guide && guideOpen ? (
    <ProfileGuide
      key={`${guideMode}:${guideRun}`}
      view={guide}
      mode={guideMode!}
      currentTags={styleTags}
      connectable={connectable}
      onConnect={onConnect}
      onLater={() => {
        if (guideMode === "full") {
          // 「跳过，不再问」：这个账号不再自动弹，也不留「继续回答」那条。
          setGuideLater(account?.id, true);
          setGuideSkipped(account?.id);
          setGuideFolded(false);
        }
        setGuideMode(null);
      }}
      onSave={async (patch) => {
        const ok = await onSaveGuide!(patch);
        if (ok) {
          // 答过一次就不再自动弹，也不再收成「继续回答」：一次最多问 3 步；
          // 还想补的从「选风格标签」「我来说」进。
          if (guideMode === "full") {
            setGuideLater(account?.id, true);
            setGuideSkipped(account?.id);
          }
          setGuideMode(null);
          setGuideFolded(false);
        }
        return ok;
      }}
    />
  ) : guide && guideFolded && guide.needed && !dirty ? (
    <ProfileGuideLater
      left={guide.open_steps.length}
      onResume={() => {
        setGuideLater(account?.id, false);
        setGuideFolded(false);
        setGuideRun((n) => n + 1);
        setGuideMode("full");
      }}
    />
  ) : null;
  const gates = busy
    ? []
    : confirmGates({ persona, running, draftConflict, goal: edit?.goal, entryPending });
  return (
    <div className="page page-profile">
      <div className="main-col">
        {/* G5：有画像时进度并进名片下面那一行（分步进度收在「正在补全画像」里），这里只在还没有画像时显示。 */}
        {isPersona(persona) ? null : running && profile?.analysis_progress ? (
          <AnalysisProgress progress={profile.analysis_progress} />
        ) : (
          (running || ["failed", "paused", "cancelled"].includes(profile?.job?.status)) && (
            <section className="analysis-progress" role="status">
              <h3>
                {running
                  ? "画像还在整理，已取得的内容先展示，整理完自动更新"
                  : "本次分析没有完成，已有内容保留"}
              </h3>
              <strong>{analysisPhase(profile.job.phase)}</strong>
              <p>{analysisMessage(profile.job)}</p>
            </section>
          )
        )}
        {isPersona(persona) ? (
          <PersonaCard
            account={account}
            persona={persona}
            edit={edit}
            running={running}
            confirmed={confirmed}
            works={works}
            progress={
              <>
                {/* D11：没作品时「已读 0 条作品」和九个 0 的明细不再摆出来（名片下已说明）。 */}
                {noWorks && !running ? null : isValidElement(dataPanel) ? cloneElement(dataPanel as React.ReactElement<{ variant?: string }>, { variant: "line" }) : dataPanel}
                {running && (
                  <details className="pc-progress-more">
                    <summary>画像进度 · {analysisPhase(profile?.job?.phase)}</summary>
                    {profile?.analysis_progress ? (
                      <AnalysisProgress progress={profile.analysis_progress} />
                    ) : (
                      <p className="hint">{analysisMessage(profile?.job)}</p>
                    )}
                  </details>
                )}
              </>
            }
            ownSave={ownSave}
            onAskAssistant={onAskAssistant}
            onSaveTone={
              dirty || !onSaveTone
                ? undefined
                : async (text) => {
                    // 自己写的这一句不再提示「已更新 · 撤销」（和本页「保存修改」一样）。
                    ownSave.current = persona?.revision ?? null;
                    const ok = await onSaveTone(text);
                    if (!ok) ownSave.current = null;
                    return ok;
                  }
            }
            onUndo={onUndo}
            onSaveDossier={dirty ? undefined : onSaveDossier}
            onReread={busy || running ? undefined : onRefresh}
            onEditSelf={() => {
              setEditToken((n) => n + 1);
              setBasisOpen(true);
              window.setTimeout(() => document.getElementById("profile-confirm")?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
            }}
            onOpenWork={(id) => onEvidence([id], "work")}
            styleTags={guide ? styleTags : undefined}
            onPickStyle={
              guide && (!guide.needed || guideSkipped(account?.id) || !guideOpen) && !dirty
                ? () => {
                    setGuideRun((n) => n + 1);
                    setGuideMode("tags");
                  }
                : undefined
            }
          />
        ) : (
          <section className="card head-card">
            <DesignAvatar account={account} size={100} />
            <div className="head-info">
              <h2>{account.nickname}</h2>
              <p>{account.bio || "尚无公开简介"}</p>
              <span className="chip">{running ? "主播画像生成中" : "主播画像还没生成"}</span>
              {onAskAssistant && !running && (
                <button type="button" className="btn btn-outline" onClick={() => onAskAssistant("我先介绍一下自己：")}>
                  跟助理介绍你自己
                </button>
              )}
            </div>
          </section>
        )}
        {guidePanel}
        {((dirty && gates.length > 0) || draftConflict || error) && (
          <section className="profile-save-bar" aria-label="保存修改">
            {error && (
              <div className="alert error" role="alert">
                {error}
              </div>
            )}
            {draftConflict && (
              <div className="alert error" role="alert" id="profile-conflict">
                <p>画像刚刚更新过。你的修改还在，请先刷新再看一下。</p>
                <button disabled={busy || !onReloadDraft} onClick={() => void onReloadDraft?.()}>
                  刷新，保留我的修改
                </button>
              </div>
            )}
            {dirty && <GateHint title="保存修改还差" gates={gates} />}
          </section>
        )}
        {confirmed && !dirty && onPrepare && (
          <div className="profile-next">
            <button className="btn btn-outline" disabled={busy} onClick={onPrepare}>
              去播前准备
              <DesignIcon name="arrow" />
            </button>
          </div>
        )}
        <details
          className="profile-basis"
          id="profile-confirm"
          open={basisOpen || dirty || draftConflict || !isPersona(persona) || undefined}
          onToggle={(event) => setBasisOpen((event.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>
            <span>依据和细节</span>
            <small>画像的每一项（都能改）、读过的作品和评论</small>
          </summary>
          <div className="profile-basis-body">
            <div className="card-head">
              <h3 className="card-title sm">主播画像</h3>
              <button className="link" disabled={busy} onClick={onHistory}>
                以前的画像
              </button>
            </div>
            {/* D1：有没保存的修改时不写「已自动保存」；保存状态只看底部那一条。 */}
            {!pending && (
            <p className="hint">
              {confirmed
                ? "已自动保存，陪跑和播前准备都会用它。这里能逐项改、选本阶段目标；也可以直接跟播伴AI助理说，它改完会告诉你改了什么。"
                : running
                  ? "画像生成后会自动保存，不用再点确认。"
                  : "资料还不够生成画像。可以继续分析，或跟右下角的播伴AI助理介绍你自己。"}
            </p>
            )}
            <PersonaReport
              persona={persona}
              running={running}
              edit={edit}
              onEdit={onEdit}
              disabled={busy || draftConflict}
              onPendingChange={setEntryPending}
              onUnsavedInput={setInputTyped}
              dataAccess={profile?.data_access}
              tagLibrary={profile?.tag_library}
              onConnect={onConnect}
              summaryAbove={isPersona(persona)}
              editToken={editToken}
              resetToken={resetToken}
              followers={account.followers}
              onReread={busy || running ? undefined : onRefresh}
            />
            <section className="profile-basis-part" aria-label="读过的作品">
              <div className="card-head">
                <h3 className="card-title sm">读过的作品</h3>
                <button className="link" onClick={() => setShowAll((v) => !v)}>
                  {showAll ? "收起" : "查看更多"}
                </button>
              </div>
              {(showAll ? works : works.slice(0, 3)).map((work) => (
                <article className="saved-evidence" key={work.id}>
                  <p>{work.text?.trim() || "（这条作品没有文案）"}</p>
                  <button className="link" onClick={() => onEvidence([work.id], "work")}>
                    查看这条作品
                  </button>
                </article>
              ))}
              <div className="card-head">
                <button className="link" onClick={() => onEvidence(undefined, "work")}>
                  查看作品
                </button>
                <button className="link" onClick={() => onEvidence(undefined, "comment")}>
                  查看评论
                </button>
              </div>
              {!works.length && !noWorks && <p className="hint">还没有读到作品。</p>}
            </section>
            {isValidElement(evidenceBrowser) ? (
              cloneElement(evidenceBrowser as React.ReactElement<{ plain?: boolean }>, { plain: true })
            ) : evidenceBrowser || (
              <section className="profile-basis-part" aria-label="观众评论">
                <h3 className="card-title sm">观众评论</h3>
                {(showAll ? comments : comments.slice(0, 3))
                  .filter((c) => saysSomething(c.text))
                  .map((c) => (
                    <p key={c.id}>{c.text}</p>
                  ))}
                <p className="hint">来自公开评论，只是一部分观众的话。</p>
              </section>
            )}
          </div>
        </details>
        {pending && (
          <div className="profile-savebar" role="region" aria-label="还没保存的修改">
            <div className="profile-savebar-text">
              <b>有 {changes.length} 处修改还没保存</b>
              <small>改了：{changes.map((c) => c.title).join("、")}</small>
            </div>
            <div className="profile-savebar-actions">
              {onDiscard && (
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={busy}
                  onClick={() => {
                    setResetToken((n) => n + 1);
                    onDiscard();
                  }}
                >
                  放弃修改
                </button>
              )}
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || draftConflict || !persona || entryPending}
                onClick={save}
              >
                {busy ? "正在保存…" : "保存修改"}
              </button>
            </div>
          </div>
        )}
        {!pending && justSaved && (
          <div className="profile-savebar is-saved" role="status">
            <div className="profile-savebar-text">
              <b>
                <DesignIcon name="check" />
                {justSaved.note ? (justSaved.note.startsWith("已撤销") ? "已撤销" : "撤销没完成") : "已保存"}
              </b>
              <small>
                {justSaved.note ||
                  `${justSaved.titles.length ? `改了：${justSaved.titles.join("、")}。` : ""}陪跑和播前准备会用新的画像。`}
              </small>
            </div>
            {!justSaved.note && onUndo && (
              <div className="profile-savebar-actions">
                <button type="button" className="btn btn-ghost" disabled={undoing || busy} onClick={() => void undoSave()}>
                  {undoing ? "正在撤销…" : "撤销"}
                </button>
              </div>
            )}
          </div>
        )}
      </div>
      <aside className="side-col">
        {!isPersona(persona) && dataPanel}
        {noWorks ? (
          <section className="card" id="profile-analysis">
            <h3 className="card-title">画像资料</h3>
            <p>发了新作品后，点这里重新分析。</p>
            <button className="btn btn-outline btn-block" disabled={busy || running} onClick={onRefresh}>
              重新分析
            </button>
          </section>
        ) : (
        <section className="card" id="profile-analysis">
          <h3 className="card-title">画像资料</h3>
          <strong>{analysisPhase(profile?.job?.phase)}</strong>
          <p>{analysisMessage(profile?.job)}</p>
          <p className="hint">
            {profile?.collection
              ? "播伴AI读的是公开作品和评论里的一部分，用来认识你，不代表全部粉丝。"
              : "还没有读资料。"}
          </p>
          <button
            className="btn btn-outline btn-block"
            disabled={busy || running}
            onClick={onAnalyze}
          >
            继续补全分析
          </button>
          <button
            className="link"
            disabled={busy || running}
            onClick={onRefresh}
          >
            重新分析
          </button>
          <button className="link" onClick={onAuthorization}>
            播伴AI能读到哪些资料
          </button>
        </section>
        )}
      </aside>
    </div>
  );
}
