import {useCallback, useEffect, useRef, useState} from "react";
import {
  CONNECTION_CONSENT_VERSION, CONNECTION_EXTENSION_VERSION, CONNECTION_PROTOCOL,
  type ConnectionAttemptState, type ConnectionExternalResponse, type ConnectionPreview,
  type ConnectionSubmission, type ConnectionTransport, type ConnectionView, type ConnectionWorkspace, type DouyinConnectionPanelProps,
} from "./connectionTypes";
import {stickyNotices, toNotice, validTraceId, type Notice} from "./notice";

/** 服务器答复的失败带错误码和追踪号（Notice）；连接助手、浏览器本地的提示没有请求，用纯文字；"" 表示没有。 */
export type ConnectionError = Notice | string;

export type ConnectionAction = "start" | "cancel" | "disconnect" | "check" | "refresh" | null;
export type ConnectionHelperState = "unknown" | "checking" | "missing" | "incompatible" | "opened" | "unavailable" | "cancelled" | "submitted";
type LocalState = {key: string; view: ConnectionView | null; loading: boolean; action: ConnectionAction; error: ConnectionError; checkMessage: string; helper: ConnectionHelperState; preview: ConnectionPreview | null};
type Snapshot = {key: string; sequence: number; workspace: ConnectionWorkspace; accountId: string; accountRevision: number};
type HelperBinding = {key: string; challenge: string; attemptId: string; extensionId: string; transport: ConnectionTransport};
function releaseHelper(binding: HelperBinding | null) {
  if (!binding) return;
  // Best effort only: the backend lease/fence remains the cancellation authority.
  try {void bounded(binding.transport.extension(binding.extensionId, {type: "CANCEL", protocol: CONNECTION_PROTOCOL, challenge: binding.challenge, attempt_id: binding.attemptId})).catch(() => {});} catch { /* No secret is retained or resent. */ }
}
const unfinished = (state?: ConnectionAttemptState) => state === "awaiting_confirmation" || state === "validating";
const empty = (key: string): LocalState => ({key, view: null, loading: false, action: null, error: "", checkMessage: "", helper: "unknown", preview: null});
const sameWorkspace = (a: ConnectionWorkspace, b: ConnectionWorkspace) => !!a.identity && a.identity === b.identity && a.epoch === b.epoch && a.ready && b.ready;

type Poll = ReturnType<typeof stickyNotices>;
/** poll：后台自动读状态的失败——琥珀色、连续失败沿用同一个追踪号。 */
function safeError(error: unknown, poll?: Poll): ConnectionError {
  const code = error && typeof error === "object" && "code" in error ? String(error.code) : "";
  const messages: Record<string, string> = {
    workspace_epoch_expired: "这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。",
    workspace_resetting: "正在重新开始，完成后可以重新连接。",
    connection_account_changed: "账号资料刚变过，请刷新后再连接。",
    connection_conflict: "连接状态刚变过，请先点「刷新」。",
    connection_attempt_finished: "本次连接验证已有结果，请点「刷新」查看；不会再次发送登录信息。",
    connection_attempt_gone: "本次连接验证已失效，请点「刷新」。",
    connection_key_unavailable: "连接密钥暂不可用，请稍后重试；不会保存未核实的登录信息。",
    connection_identity_mismatch: "官网登录的账号和播伴AI里要连接的账号不同，没有连接上。请核对官网账号后重新连接。",
    connection_session_expired: "登录信息已失效，请在官网由本人重新登录后连接。",
    connection_identity_response_invalid: "官网身份响应未能核对，未建立新连接。请不要连续重复提交，可以稍后再试。",
    connection_identity_rejected: "官网未接受本次身份核验，未建立新连接。请稍后重试或反馈结果。",
    connection_identity_unavailable: "当前验证方式无法确认账号归属，重复操作不会解决。请继续使用公开资料分析，等待连接功能完善。",
    connection_disabled: "这个网站没有开启抖音登录，公开账号分析仍可正常使用。",
    connection_verification_disabled: "这个网站没有开启抖音登录，公开账号分析仍可正常使用。",
    connection_handle_conflict: "页面抖音号与当前记录不一致，请切换官网账号或更新播伴AI里的账号资料。",
    connection_preview_unavailable: "尚未取得官网账号线索，请在抖音官网确认登录后再试。",
    connection_revision_conflict: "账号或连接状态刚变过，请刷新后再操作。",
    connection_capability_consumed: "本次登录信息已经提交过，请读取结果，不要重复提交。",
    connection_verification_busy: "另一次连接验证还在进行，请稍后点「刷新」。",
    connection_provider_unavailable: "连接验证暂时无法使用，公开资料分析仍可继续。",
    connection_upstream_timeout: "本次连接验证等太久了，请点「刷新」后再试一次。",
    connection_upstream_unavailable: "数据服务暂时未能响应，请稍后重新开始连接验证。",
    connection_response_timeout: "暂未收到本次操作结果，请先点「刷新」；不会自动重试。",
    extension_missing: "未检测到连接助手，请先安装，再返回此处重试。",
    extension_incompatible: "连接助手版本不匹配，请安装此页提供的版本。",
    connection_response_invalid: "这次没读懂连接结果，请点「刷新」。",
  };
  const message = messages[code] || "暂时看不到连接状态，请点「刷新」；不会自动重复提交登录信息。";
  // 经过 api() 的请求（服务器答复，或断网时的本地码 BB-SYS-8001，都带追踪号）显示错误码；连接助手没响应、超时这类本地情况只给说明。
  const served = !!error && typeof error === "object" && (validTraceId((error as {traceId?: unknown}).traceId) || typeof (error as {status?: unknown}).status === "number");
  if (!served) return message;
  return poll ? poll.fail("connection-read", error, {message, autoRetry: true}) : toNotice(error, {message});
}
function rejected(code: string): Error & {code: string} {return Object.assign(new Error("connection action rejected"), {code});}
function bounded<T>(request: Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(rejected("connection_response_timeout")), 10_000);
    request.then(value => {clearTimeout(timer); resolve(value);}, error => {clearTimeout(timer); reject(error);});
  });
}
function validPreview(preview: unknown): preview is ConnectionPreview {
  if (!preview || typeof preview !== "object") return false;
  const p = preview as ConnectionPreview;
  if (![p.nickname, p.handle, p.profile_url].every(value => value === null || (typeof value === "string" && !/[\u0000-\u001f\u007f-\u009f]/u.test(value)))) return false;
  return !!(p.nickname?.trim() || p.handle?.trim() || p.profile_url?.trim());
}
function validView(view: ConnectionView, snapshot: Snapshot): boolean {
  return view?.protocol === CONNECTION_PROTOCOL && view.account?.id === snapshot.accountId && view.account?.revision === snapshot.accountRevision
    && view.account?.platform === "douyin" && (!view.enabled || /^[a-p]{32}$/.test(view.installation?.extension_id ?? ""))
    && view.installation?.version === CONNECTION_EXTENSION_VERSION && ["verify_only", "connect_verified"].includes(view.scope?.purpose)
    && view.scope?.version === "creator-session-identity-v2" && view.scope?.consent_version === CONNECTION_CONSENT_VERSION
    && view.scope?.capture_url === "https://creator.douyin.com/" && view.scope?.cookie_policy === "url_matching_set_v1"
    && view.scope?.operation === "creator_identity_v1" && Number.isSafeInteger(view.connection?.fence_revision)
    && view.connection.fence_revision >= 0 && Number.isSafeInteger(view.connection?.credential_revision) && view.connection.credential_revision >= 0;
}
function validSubmission(submission: ConnectionSubmission, view: ConnectionView, helperVersion: string): boolean {
  return submission?.protocol === CONNECTION_PROTOCOL && submission.extension_id === view.installation.extension_id
    && submission.extension_version === helperVersion && typeof submission.capability === "string"
    && /^[A-Za-z0-9_-]{43}$/.test(submission.capability) && submission.attempt_id === view.attempt?.id
    && submission.expires_at === view.attempt.expires_at && Number.isFinite(Date.parse(submission.expires_at))
    && Date.parse(submission.expires_at) > Date.now() && submission.scope?.purpose === view.scope.purpose
    && submission.scope.version === view.scope.version && submission.scope.consent_version === view.scope.consent_version
    && submission.scope.capture_url === view.scope.capture_url && submission.scope.cookie_policy === view.scope.cookie_policy
    && submission.scope.operation === view.scope.operation;
}
function challenge(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** The page transports a one-use ticket once; it never receives or persists platform cookies. */
export function useDouyinConnection(options: DouyinConnectionPanelProps) {
  const {account, enabled, workspace} = options;
  const key = `${workspace.identity ?? ""}:${workspace.epoch}:${account?.id ?? ""}:${account?.revision ?? ""}:${enabled}:${workspace.ready}`;
  const current = useRef(options); current.current = options;
  const keyRef = useRef(key); keyRef.current = key;
  const sequence = useRef(0), mounted = useRef(false), action = useRef<ConnectionAction>(null), failures = useRef(0);
  const pollNotices = useRef(stickyNotices());
  const viewRef = useRef<ConnectionView | null>(null), readSequence = useRef(0);
  const helperBinding = useRef<HelperBinding | null>(null);
  const [stored, setStored] = useState<LocalState>(() => empty(key));
  const state = stored.key === key ? stored : empty(key);
  const canUse = workspace.ready && !!workspace.identity && !!account && account.platform === "douyin" && Number.isSafeInteger(account.revision) && account.revision >= 1;

  const snapshot = useCallback((): Snapshot | null => {
    const now = current.current;
    if (!mounted.current || !now.account || !sameWorkspace(now.workspace, now.currentWorkspace())) return null;
    return {key: keyRef.current, sequence: sequence.current, workspace: {...now.workspace}, accountId: now.account.id, accountRevision: now.account.revision};
  }, []);
  const live = useCallback((s: Snapshot) => mounted.current && s.key === keyRef.current && s.sequence === sequence.current
    && sameWorkspace(s.workspace, current.current.currentWorkspace()) && sameWorkspace(s.workspace, current.current.workspace), []);
  const update = useCallback((s: Snapshot, patch: Partial<LocalState>) => {
    if (live(s)) setStored(previous => ({...(previous.key === s.key ? previous : empty(s.key)), ...patch, key: s.key}));
  }, [live]);
  const accept = useCallback((s: Snapshot, view: ConnectionView) => {
    if (!live(s)) return false;
    if (!validView(view, s)) throw rejected("connection_response_invalid");
    const previous = viewRef.current;
    if (previous && previous.account.id === view.account.id && previous.connection.fence_revision > view.connection.fence_revision) return false;
    if (previous?.attempt?.id !== view.attempt?.id || previous?.connection.fence_revision !== view.connection.fence_revision) {
      releaseHelper(helperBinding.current); helperBinding.current = null;
      update(s, {preview: null, helper: "unknown"});
    }
    viewRef.current = view;
    update(s, {view});
    return true;
  }, [live, update]);

  const read = useCallback(async (s: Snapshot, manual: boolean) => {
    const serial = ++readSequence.current;
    if (manual) {failures.current = 0; update(s, {loading: true, error: ""});}
    try {
      // Explicit refresh discovers the server's current attempt, including replacement by another tab.
      const attemptId = manual ? undefined : viewRef.current?.attempt?.id;
      const view = await bounded(current.current.transport.read(s.accountId, attemptId));
      if (!live(s) || serial !== readSequence.current) return;
      accept(s, view); failures.current = 0; pollNotices.current.ok("connection-read");
      if (!manual) update(s, {error: ""});
    } catch (error) {
      if (live(s) && serial === readSequence.current) {failures.current += 1; update(s, {error: safeError(error, manual ? undefined : pollNotices.current)});}
    } finally {if (serial === readSequence.current) update(s, {loading: false});}
  }, [accept, live, update]);

  const inspectHelper = useCallback(async (s: Snapshot) => {
    const binding = helperBinding.current;
    if (!binding || binding.key !== s.key || binding.attemptId !== viewRef.current?.attempt?.id || !live(s)) return;
    try {
      const result = await bounded(current.current.transport.extension(binding.extensionId, {type: "GET_STATUS", protocol: CONNECTION_PROTOCOL, challenge: binding.challenge, attempt_id: binding.attemptId}));
      if (!live(s) || helperBinding.current !== binding) return;
      if (!result.ok || !("attempt_id" in result) || result.attempt_id !== binding.attemptId || !("state" in result)) {
        update(s, {helper: "unavailable", preview: null}); return;
      }
      if (result.error_code === "handle_conflict") update(s, {error: safeError({code: "connection_handle_conflict"})});
      if (result.state === "unavailable" || result.state === "expired") update(s, {helper: "unavailable", preview: null});
      else if (result.state === "cancelled") update(s, {helper: "cancelled", preview: null});
      else if (result.state === "submitted") update(s, {helper: "submitted"});
      else {
        update(s, {helper: "opened"});
        const preview = await bounded(current.current.transport.extension(binding.extensionId, {type: "GET_PREVIEW", protocol: CONNECTION_PROTOCOL, challenge: binding.challenge, attempt_id: binding.attemptId}));
        if (!live(s) || helperBinding.current !== binding) return;
        update(s, {preview: preview.ok && "attempt_id" in preview && preview.attempt_id === binding.attemptId && "preview_state" in preview && preview.preview_state === "ready" && validPreview(preview.preview) ? preview.preview : null});
      }
    } catch {if (live(s) && helperBinding.current === binding) update(s, {helper: "unavailable", preview: null});}
  }, [live, update]);

  useEffect(() => {
    mounted.current = true; ++sequence.current; ++readSequence.current; action.current = null; viewRef.current = null; helperBinding.current = null; failures.current = 0; pollNotices.current.ok("connection-read"); // 换账号不沿用上一个账号的追踪号
    setStored(empty(key));
    const s = snapshot(); if (s && canUse) void read(s, true);
    return () => {mounted.current = false; ++sequence.current; ++readSequence.current; releaseHelper(helperBinding.current); helperBinding.current = null; viewRef.current = null; action.current = null;};
  }, [key, canUse, read, snapshot]);

  useEffect(() => {
    if (!canUse || !unfinished(state.view?.attempt?.state) || action.current || state.loading || failures.current >= 3) return;
    let timer: ReturnType<typeof setTimeout> | undefined, disposed = false, running = false;
    const schedule = () => {if (!disposed && !document.hidden && failures.current < 3) timer = setTimeout(() => void tick(), 2000);};
    const tick = async () => {
      if (disposed || running || document.hidden || action.current) return;
      const s = snapshot(); if (!s) return;
      running = true;
      await read(s, false);
      if (live(s) && unfinished(viewRef.current?.attempt?.state)) await inspectHelper(s);
      running = false; schedule();
    };
    const visibility = () => {if (timer) clearTimeout(timer); if (!document.hidden) void tick();};
    document.addEventListener("visibilitychange", visibility); schedule();
    return () => {disposed = true; if (timer) clearTimeout(timer); document.removeEventListener("visibilitychange", visibility);};
  }, [canUse, state.view?.attempt?.id, state.view?.attempt?.state, state.loading, state.action, read, inspectHelper, live, snapshot]);

  const begin = useCallback((kind: Exclude<ConnectionAction, null>): Snapshot | null => {
    const s = snapshot(); if (!s || action.current) return null;
    action.current = kind; ++readSequence.current; update(s, {action: kind, error: "", checkMessage: ""}); return s;
  }, [snapshot, update]);
  const finish = useCallback((s: Snapshot) => {if (live(s)) {action.current = null; update(s, {action: null});}}, [live, update]);

  const start = useCallback(async () => {
    const view = viewRef.current;
    if (!current.current.enabled || !view?.enabled || !view.can_start || unfinished(view.attempt?.state) || view.attempt?.result_detail === "identity_verification_unavailable") return;
    const s = begin("start"); if (!s) return;
    try {
      if (!validView(view, s)) throw rejected("connection_account_changed");
      const extensionId = view.installation.extension_id;
      if (!extensionId) throw rejected("connection_disabled");
      update(s, {helper: "checking", preview: null});
      const helloChallenge = challenge();
      let hello: ConnectionExternalResponse;
      try {hello = await bounded(current.current.transport.extension(extensionId, {type: "HELLO", protocol: CONNECTION_PROTOCOL, challenge: helloChallenge}));}
      catch {throw rejected("extension_missing");}
      if (!live(s)) return;
      if (!hello.ok) {update(s, {helper: hello.error_code === "extension_missing" ? "missing" : "incompatible"}); throw rejected(hello.error_code === "extension_missing" ? "extension_missing" : "extension_incompatible");}
      if (!("protocol" in hello) || hello.protocol !== CONNECTION_PROTOCOL || hello.extension_id !== extensionId || hello.extension_version !== CONNECTION_EXTENSION_VERSION) {
        update(s, {helper: "incompatible"}); throw rejected("extension_incompatible");
      }
      const result = await bounded(current.current.transport.create(s.accountId, {expected_account_revision: s.accountRevision, expected_fence_revision: view.connection.id === null ? null : view.connection.fence_revision, extension_version: hello.extension_version}));
      if (!live(s)) return;
      if (!accept(s, result.view)) return;
      if (!result.submission) throw rejected("connection_disabled");
      if (!validSubmission(result.submission, result.view, hello.extension_version)) throw rejected("connection_response_invalid");
      const binding = {key: s.key, challenge: helloChallenge, attemptId: result.submission.attempt_id, extensionId, transport: current.current.transport};
      helperBinding.current = binding;
      let reply: ConnectionExternalResponse;
      try {reply = await bounded(current.current.transport.extension(extensionId, {type: "OPEN", protocol: CONNECTION_PROTOCOL, challenge: helloChallenge, submission: result.submission, target: result.view.account}));}
      catch {update(s, {helper: "unavailable", error: "连接助手的打开结果尚未确认。请查看助手窗口，或先取消本次验证后重试。"}); return;}
      if (!live(s) || helperBinding.current !== binding) return;
      if (!reply.ok || !("attempt_id" in reply) || reply.attempt_id !== binding.attemptId) {
        update(s, {helper: "unavailable", error: "连接助手没能确认本次操作。请点「刷新」，或取消本次验证后再试一次。"}); return;
      }
      update(s, {helper: "opened"}); await inspectHelper(s);
    } catch (error) {
      if (live(s)) {update(s, {error: safeError(error)}); if (error && typeof error === "object" && "code" in error && error.code === "extension_missing") update(s, {helper: "missing"});}
    } finally {finish(s);}
  }, [accept, begin, finish, inspectHelper, live, update]);

  const cancel = useCallback(async () => {
    const view = viewRef.current; if (!view?.attempt || !unfinished(view.attempt.state)) return;
    const s = begin("cancel"); if (!s) return;
    releaseHelper(helperBinding.current); helperBinding.current = null;
    try {
      if (!validView(view, s)) throw rejected("connection_account_changed");
      const next = await bounded(current.current.transport.cancel(s.accountId, view.attempt.id, {expected_fence_revision: view.connection.fence_revision}));
      if (live(s)) {accept(s, next); helperBinding.current = null; update(s, {preview: null, helper: "unknown"});}
    } catch (error) {update(s, {error: safeError(error)});} finally {finish(s);}
  }, [accept, begin, finish, live, update]);
  const disconnect = useCallback(async () => {
    const view = viewRef.current; if (!view) return;
    const s = begin("disconnect"); if (!s) return;
    releaseHelper(helperBinding.current); helperBinding.current = null;
    try {
      if (!validView(view, s)) throw rejected("connection_account_changed");
      const next = await bounded(current.current.transport.disconnect(s.accountId, {expected_connection_id: view.connection.id, expected_fence_revision: view.connection.id === null ? null : view.connection.fence_revision, expected_credential_revision: view.connection.id === null ? null : view.connection.credential_revision}));
      if (live(s)) {accept(s, next); helperBinding.current = null; update(s, {preview: null, helper: "unknown"});}
    } catch (error) {update(s, {error: safeError(error)});} finally {finish(s);}
  }, [accept, begin, finish, live, update]);
  const checkConnection = useCallback(async () => {
    const view = viewRef.current; const transport = current.current.transport;
    if (!view || !transport.check) return;
    const s = begin("check"); if (!s) return;
    try {
      const next = await bounded(transport.check(s.accountId, {expected_connection_id: view.connection.id, expected_fence_revision: view.connection.fence_revision, expected_credential_revision: view.connection.credential_revision}));
      if (live(s)) {accept(s, next.view); update(s, {checkMessage: next.valid ? "连接有效，已用加密保存的登录信息向官网核对。" : "连接状态待核对。"});}
    } catch (error) {await read(s, false); update(s, {error: safeError(error)});} finally {finish(s);}
  }, [accept,begin,finish,live,read,update]);

  const refresh = useCallback(async () => {
    const s = begin("refresh"); if (!s) return;
    try {await read(s, true); if (live(s) && unfinished(viewRef.current?.attempt?.state)) await inspectHelper(s);} finally {finish(s);}
  }, [begin, finish, inspectHelper, live, read]);

  return {...state, canUse, pending: unfinished(state.view?.attempt?.state), helperAttached: helperBinding.current?.key === key && helperBinding.current.attemptId === state.view?.attempt?.id, pollingPaused: failures.current >= 3, start, cancel, disconnect, refresh, checkConnection};
}
