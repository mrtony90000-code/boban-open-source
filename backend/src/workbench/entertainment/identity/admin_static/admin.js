// 播伴AI 管理后台（/admin）。CSP 只允许同源脚本，所以这里不用内联脚本，也不用 HTML 字符串写数据；
// 一切显示都走 textContent。会话失效时后台接口一律 404，页面就回到登录。

export const STATUS_TEXT = {
  active: "正常", disabled: "已停用", deleting: "注销中", deleted: "已注销",
  unclaimed: "待认领", system: "系统", unregistered: "未登记",
};
export const ORIGIN_TEXT = {beta: "登录前创建", created: "新建"};
export const ACTION_TEXT = {
  admin_login: "登录", admin_login_failed: "登录失败", admin_locked: "锁定", admin_logout: "退出",
  admin_create: "创建管理员", admin_totp_reset: "重置动态码", admin_disable: "停用管理员", admin_enable: "启用管理员",
  user_disable: "停用用户", user_enable: "启用用户", user_sessions_revoke: "踢下线", phone_reveal: "查看完整手机号",
  workspace_bind: "绑定工作区", workspace_unbind: "解除绑定", audit_verify: "校验审计", user_search: "搜索用户",
  user_view: "查看用户", workspace_view: "查看工作区",
  deletion_view: "查看注销", deletion_list: "查看待删除", deletion_execute: "确认执行删除", deletion_retry: "重试删除", deletion_abort: "撤回删除",
  deletion_step: "删除步骤完成", deletion_completed: "删除完成", deletion_failed: "删除中断",
};
export const DELETION_STATE_TEXT = {
  deleting: "冷静期", cancelled: "已撤销", purging_business: "删除中：业务数据",
  purging_files: "删除中：文件", purging_identity: "删除中：身份信息", deleted: "已删除",
};
export class ApiError extends Error {
  constructor(status, body) {
    const error = (body && typeof body === "object" && body.error) || {};
    const text = typeof error === "object" ? error.message : "";
    super(text || "操作没有成功，请稍后再试。");
    this.status = status;
    this.code = typeof error === "object" ? error.code : error;
    this.publicCode = typeof error === "object" ? error.public_code : undefined;
  }
}

export async function api(path, {method = "GET", body, confirm, fetchImpl = globalThis.fetch} = {}) {
  const headers = {Accept: "application/json"};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (confirm) headers["X-Admin-Confirm"] = confirm;
  const response = await fetchImpl(path, {
    method, headers, credentials: "same-origin", cache: "no-store",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  if (!response.ok) throw new ApiError(response.status, data);
  return data;
}

export function errorText(error) {
  if (!(error instanceof ApiError)) return "网络出了点问题，请重试。";
  return error.publicCode ? `${error.message}（${error.publicCode}）` : error.message;
}

export function fmtTime(seconds) {
  if (!seconds) return "—";
  const d = new Date(seconds * 1000);
  const pad = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} 小时 ${m} 分` : `${m} 分`;
}

export function short(id, n = 8) {
  return typeof id === "string" && id.length > n ? id.slice(0, n) + "…" : (id || "—");
}

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "title") node.title = String(value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function cell(value, cls) {
  return el("td", {class: cls, text: value === undefined || value === null || value === "" ? "—" : value});
}

export function userRow(user, onOpen) {
  return el("tr", {class: "clickable", onclick: () => onOpen(user.user_id)},
    cell(short(user.user_id), "mono"), cell(user.phone_masked), cell(user.wechat_bound ? "已绑定" : "—"),
    cell(fmtTime(user.created_at)), cell(fmtTime(user.last_login_at)),
    cell(STATUS_TEXT[user.status] || user.status), cell(user.workspace_count), cell(user.account_count));
}

export function workspaceRow(ws, onOpen) {
  const names = (ws.accounts || []).map(a => a.nickname).join("、");
  const more = ws.account_count > (ws.accounts || []).length ? ` 等 ${ws.account_count} 个` : "";
  return el("tr", {class: "clickable", onclick: () => onOpen(ws.workspace_id)},
    cell(short(ws.workspace_id, 12), "mono"), cell(STATUS_TEXT[ws.status] || ws.status),
    cell(ORIGIN_TEXT[ws.origin] || ws.origin), cell(names + more), cell(ws.live_count),
    cell(fmtTime(ws.last_used_at)), cell((ws.members || []).map(m => short(m)).join("、")));
}

export function auditRow(item) {
  const detail = item.detail && Object.keys(item.detail).length ? JSON.stringify(item.detail) : "";
  return el("tr", {},
    cell(item.id), cell(fmtTime(item.at)), cell(short(item.admin_id || item.user_id), "mono"),
    cell(ACTION_TEXT[item.action] || item.action), cell(item.target_id ? `${item.target_kind || ""} ${short(item.target_id, 12)}` : ""),
    cell(item.reason), cell(item.ip_prefix), cell(detail, "mono"));
}

export function usageRow(row) {
  return el("tr", {},
    cell(row.key === "unassigned" ? "未绑定用户" : short(row.key, 12), "mono"), cell(row.bucket),
    cell(row.live_count), cell(fmtDuration(row.live_seconds)), cell(row.trial_live_count ?? 0), cell(row.portrait_count), cell(row.ai_calls));
}

export function deletionState(item) {
  if (item.state === "deleting") return item.due ? "冷静期已满，待确认" : "冷静期";
  return DELETION_STATE_TEXT[item.state] || item.state;
}

export function deletionProgress(item) {
  const parts = (item.workspaces || []).map(w => {
    const p = w.progress;
    if (!p) return null;
    return p.files_total ? `文件 ${p.files_done}/${p.files_total}` : null;
  }).filter(Boolean);
  if (item.running) parts.unshift("正在执行");
  if (item.last_error) parts.push(`中断：${item.last_error}（第 ${item.attempts} 次）`);
  return parts.join("；");
}

export function deletionRow(item, actions) {
  return el("tr", {},
    cell(short(item.deletion_id, 8), "mono"), cell(short(item.user_id), "mono"), cell(item.phone_masked),
    cell(deletionState(item)), cell(fmtTime(item.requested_at)), cell(fmtTime(item.cooling_until)),
    cell((item.workspaces || []).length), cell(deletionProgress(item)),
    el("td", {}, ...actions.filter(Boolean)));
}

// ---------------------------------------------------------------- page controller

export function createAdminPage(doc = document, {fetchImpl = globalThis.fetch} = {}) {
  const $ = id => doc.getElementById(id);
  const call = (path, options = {}) => api(path, {...options, fetchImpl});
  const state = {me: null, challenge: null, usersCursor: null, wsCursor: null, auditCursor: null};

  function say(target, text, ok = false) {
    const node = $(target);
    node.textContent = text || "";
    node.classList.toggle("ok", ok);
  }

  function show(loggedIn) {
    $("login").hidden = loggedIn;
    $("app").hidden = !loggedIn;
    $("logout").hidden = !loggedIn;
    $("who").textContent = loggedIn && state.me ? `${state.me.phone_masked} · ${state.me.role === "super" ? "超级管理员" : "客服"}` : "";
  }

  async function guard(target, run) {
    try {
      return await run();
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && error.code === "not_found") {
        state.me = null; show(false); say("login-msg", "登录已过期，请重新登录。");
        return undefined;
      }
      say(target, errorText(error));
      return undefined;
    }
  }

  // -- confirm dialog: reason + fresh TOTP -> one-time token
  function askConfirm({title, text, reason = true, extra}) {
    const dialog = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text || "";
    $("confirm-reason-label").hidden = !reason;
    $("confirm-reason").value = "";
    $("confirm-totp").value = "";
    $("confirm-extra").replaceChildren(...(extra ? [extra] : []));
    say("confirm-msg", "");
    return new Promise(resolve => {
      const done = value => { $("confirm-ok").onclick = null; $("confirm-cancel").onclick = null; dialog.close?.(); dialog.removeAttribute("open"); resolve(value); };
      $("confirm-ok").onclick = async () => {
        const reasonText = $("confirm-reason").value.trim();
        if (reason && reasonText.length < 2) { say("confirm-msg", "请填写操作原因。"); return; }
        try {
          const issued = await call("/api/admin/confirm-token", {method: "POST", body: {totp: $("confirm-totp").value.trim()}});
          done({token: issued.token, reason: reasonText});
        } catch (error) { say("confirm-msg", errorText(error)); }
      };
      $("confirm-cancel").onclick = () => done(null);
      if (dialog.showModal) dialog.showModal(); else dialog.setAttribute("open", "");
    });
  }

  async function confirmed(target, options, path, body) {
    const ok = await askConfirm(options);
    if (!ok) return undefined;
    return guard(target, () => call(path, {method: "POST", confirm: ok.token, body: body(ok.reason)}));
  }

  // -- login
  async function sendCode() {
    const body = {phone: $("login-phone").value.trim()};
    if (!$("captcha-row").hidden) {
      body.captcha_id = state.captchaId;
      body.captcha_answer = $("captcha-answer").value.trim();
    }
    try {
      const result = await call("/api/admin/auth/sms/send", {method: "POST", body});
      state.challenge = result.challenge_id;
      $("captcha-row").hidden = true;
      say("login-msg", "如果这个号码是管理员，验证码已经发出。", true);
    } catch (error) {
      if (error instanceof ApiError && (error.code === "captcha_required" || error.code === "captcha_invalid")) await loadCaptcha();
      say("login-msg", errorText(error));
    }
  }

  async function loadCaptcha() {
    // 图形验证码与普通登录共用（/api/auth/captcha，不要求会话）。
    try {
      const result = await call("/api/auth/captcha");
      state.captchaId = result.captcha_id;
      $("captcha-img").src = result.image;
      $("captcha-answer").value = "";
      $("captcha-row").hidden = false;
    } catch (error) { say("login-msg", errorText(error)); }
  }

  async function login() {
    try {
      state.me = await call("/api/admin/auth/verify", {method: "POST", body: {
        challenge_id: state.challenge || "", phone: $("login-phone").value.trim(),
        code: $("login-code").value.trim(), totp: $("login-totp").value.trim(),
      }});
      $("login-code").value = ""; $("login-totp").value = "";
      say("login-msg", "");
      show(true);
      await loadUsers(true);
    } catch (error) { say("login-msg", errorText(error)); }
  }

  async function logout() {
    await guard("app-msg", () => call("/api/admin/auth/logout", {method: "POST", body: {}}));
    state.me = null; show(false);
  }

  // -- users
  async function loadUsers(reset) {
    if (reset) { state.usersCursor = null; $("users-body").replaceChildren(); }
    const params = new URLSearchParams({sort: $("user-sort").value});
    if ($("user-status").value) params.set("status", $("user-status").value);
    if (state.usersCursor) params.set("cursor", state.usersCursor);
    const result = await guard("app-msg", () => call(`/api/admin/users?${params}`));
    if (!result) return;
    $("users-body").append(...result.items.map(u => userRow(u, openUser)));
    state.usersCursor = result.next_cursor;
    $("users-more").hidden = !result.next_cursor;
  }

  async function search() {
    const kind = $("search-kind").value, text = $("search-text").value.trim();
    if (!text) return loadUsers(true);
    // POST: a full phone number never goes into a URL.
    const result = await guard("app-msg", () => call("/api/admin/users/search", {method: "POST", body: {[kind]: text}}));
    if (!result) return;
    $("users-body").replaceChildren(...result.users.map(u => userRow(u, openUser)));
    $("users-more").hidden = true;
    say("app-msg", result.workspaces.length ? `另有 ${result.workspaces.length} 个没有绑定用户的工作区匹配，请到「工作区」查看。` : (result.users.length ? "" : "没有找到。"), true);
  }

  async function openUser(userId) {
    const data = await guard("app-msg", () => call(`/api/admin/users/${encodeURIComponent(userId)}`));
    if (!data) return;
    const box = $("user-detail");
    const u = data.user;
    const super_ = state.me?.role === "super";
    const phone = el("span", {text: u.phone_masked});
    const actions = el("div", {class: "row"},
      super_ && el("button", {type: "button", text: "查看完整手机号", onclick: async () => {
        const r = await confirmed("app-msg", {title: "查看完整手机号", text: "每次查看都会记入审计。"}, `/api/admin/users/${userId}/phone/reveal`, reason => ({reason}));
        if (r) phone.textContent = r.phone;
      }}),
      super_ && (u.status === "active"
        ? el("button", {type: "button", class: "danger", text: "停用账号", onclick: async () => {
          const r = await confirmed("app-msg", {title: "停用账号", text: "会立即让这个用户所有设备下线，并优雅停止工作区里正在进行的任务；数据保留。"}, `/api/admin/users/${userId}/disable`, reason => ({reason}));
          if (r) { say("app-msg", "已停用。", true); openUser(userId); }
        }})
        : u.status === "disabled" && el("button", {type: "button", text: "启用账号", onclick: async () => {
          const r = await confirmed("app-msg", {title: "启用账号"}, `/api/admin/users/${userId}/enable`, reason => ({reason}));
          if (r) { say("app-msg", "已启用。", true); openUser(userId); }
        }})),
      el("button", {type: "button", text: "全部设备下线", onclick: async () => {
        const r = await confirmed("app-msg", {title: "全部设备下线"}, `/api/admin/users/${userId}/sessions/revoke`, reason => ({reason}));
        if (r) { say("app-msg", `已下线 ${r.revoked} 个会话。`, true); openUser(userId); }
      }}));
    const sessions = el("table", {}, el("thead", {}, el("tr", {}, ...["设备", "IP", "登录", "最近活动", "状态", ""].map(t => el("th", {text: t})))),
      el("tbody", {}, data.sessions.map(s => el("tr", {},
        cell(s.device), cell(s.ip_prefix), cell(fmtTime(s.created_at)), cell(fmtTime(s.last_seen_at)),
        cell(s.active ? "有效" : (s.revoked_reason ? `已失效（${s.revoked_reason}）` : "已过期")),
        el("td", {}, s.active && el("button", {type: "button", text: "下线", onclick: async () => {
          const r = await confirmed("app-msg", {title: "让这台设备下线"}, `/api/admin/users/${userId}/sessions/revoke`, reason => ({session_ref: s.session_ref, reason}));
          if (r) openUser(userId);
        }}))))));
    const workspaces = el("table", {}, el("thead", {}, el("tr", {}, ...["工作区", "状态", "来源", "主播号", "陪跑场次", "最近使用", "成员"].map(t => el("th", {text: t})))),
      el("tbody", {}, data.workspaces.map(w => workspaceRow(w, openWorkspace))));
    box.replaceChildren(
      el("h3", {text: "用户详情"}),
      el("p", {}, "用户 ID：", el("span", {class: "mono", text: u.user_id})),
      el("p", {}, "手机号：", phone, "　状态：", STATUS_TEXT[u.status] || u.status, u.disabled_reason ? `（${u.disabled_reason}）` : ""),
      el("p", {text: `登录方式：${data.login_methods.map(m => (m === "phone" ? "手机号" : "微信")).join("、")}　注册：${fmtTime(u.created_at)}　最近登录：${fmtTime(u.last_login_at)}`}),
      actions, el("h3", {text: "登录设备"}), sessions, el("h3", {text: "工作区"}), workspaces);
    box.hidden = false;
  }

  // -- workspaces
  async function loadWorkspaces(reset) {
    if (reset) { state.wsCursor = null; $("ws-body").replaceChildren(); }
    const params = new URLSearchParams();
    if ($("ws-status").value) params.set("status", $("ws-status").value);
    if (state.wsCursor) params.set("cursor", state.wsCursor);
    const result = await guard("app-msg", () => call(`/api/admin/workspaces?${params}`));
    if (!result) return;
    $("ws-body").append(...result.items.map(w => workspaceRow(w, openWorkspace)));
    state.wsCursor = result.next_cursor;
    $("ws-more").hidden = !result.next_cursor;
  }

  async function openWorkspace(workspaceId) {
    const data = await guard("app-msg", () => call(`/api/admin/workspaces/${encodeURIComponent(workspaceId)}`));
    if (!data) return;
    for (const view of doc.querySelectorAll("[data-view]")) view.hidden = view.dataset.view !== "workspaces";
    for (const tab of doc.querySelectorAll("[data-tab]")) tab.classList.toggle("on", tab.dataset.tab === "workspaces");
    const super_ = state.me?.role === "super";
    const canBind = super_ && (data.status === "unclaimed" || data.status === "system") && !(data.members || []).length;
    const canUnbind = super_ && (data.members || []).length > 0 && data.origin === "beta";
    const userInput = el("input", {maxlength: 32, placeholder: "要绑定的用户 ID（32 位）"});
    const basis = el("select", {}, el("option", {value: "admin_offline", text: "线下确认本人"}), el("option", {value: "admin_control_proof", text: "控制权证明（重新连接同一抖音号）"}));
    $("ws-detail").replaceChildren(
      el("h3", {text: "工作区详情（只显示元数据）"}),
      el("p", {}, "工作区：", el("span", {class: "mono", text: data.workspace_id})),
      el("p", {text: `状态：${STATUS_TEXT[data.status] || data.status}　来源：${ORIGIN_TEXT[data.origin] || "—"}　初始化轮次：${data.epoch ?? "—"}　归档次数：${data.archive_count}　陪跑场次：${data.live_count}`}),
      el("p", {text: `认领/绑定：${fmtTime(data.claimed_at)}　依据：${data.claim_basis || "—"}　成员：${(data.members || []).join("、") || "—"}`}),
      el("table", {}, el("thead", {}, el("tr", {}, ...["主播号", "抖音号", "平台", "当前号", "抖音登录"].map(t => el("th", {text: t})))),
        el("tbody", {}, (data.accounts || []).map(a => el("tr", {}, cell(a.nickname), cell(a.handle), cell(a.platform === "douyin" ? "抖音" : a.platform), cell(a.current ? "是" : ""), cell(a.douyin_login_connected ? "已连接" : "未连接"))))),
      el("div", {class: "row"},
        canBind && el("button", {type: "button", text: "绑定到用户", onclick: async () => {
          const extra = el("div", {}, el("label", {}, "用户 ID ", userInput), el("label", {}, "核实依据 ", basis));
          const r = await confirmed("app-msg", {title: "人工绑定工作区", text: "只有在线下确认本人或证明控制同一抖音号后才能绑定。原因里写清核实经过。", extra}, `/api/admin/workspaces/${workspaceId}/bind`, note => ({user_id: userInput.value.trim(), basis: basis.value, note}));
          if (r) { say("app-msg", "已绑定。", true); openWorkspace(workspaceId); }
        }}),
        canUnbind && el("button", {type: "button", class: "danger", text: "解除认领/绑定", onclick: async () => {
          const r = await confirmed("app-msg", {title: "解除认领/绑定", text: "只在认领或绑定后 7 天内可以解除；只改成员关系，不动数据。"}, `/api/admin/workspaces/${workspaceId}/unbind`, reason => ({reason}));
          if (r) { say("app-msg", "已解除。", true); openWorkspace(workspaceId); }
        }})));
    $("ws-detail").hidden = false;
  }

  // -- usage / sms / audit
  async function loadUsage() {
    const params = new URLSearchParams({group: $("usage-group").value, period: $("usage-period").value});
    if ($("usage-from").value) params.set("from", $("usage-from").value);
    if ($("usage-to").value) params.set("to", $("usage-to").value);
    const result = await guard("app-msg", () => call(`/api/admin/usage?${params}`));
    if (result) $("usage-body").replaceChildren(...result.rows.map(usageRow));
  }

  async function loadSms() {
    const params = new URLSearchParams();
    if ($("sms-date").value) params.set("date", $("sms-date").value);
    const result = await guard("app-msg", () => call(`/api/admin/sms/stats?${params}`));
    if (result) $("sms-out").textContent = JSON.stringify(result, null, 2);
  }

  async function loadAudit(reset) {
    if (reset) { state.auditCursor = null; $("audit-body").replaceChildren(); }
    const params = new URLSearchParams({table: $("audit-table").value});
    if ($("audit-from").value) params.set("from", $("audit-from").value);
    if ($("audit-to").value) params.set("to", $("audit-to").value);
    if (state.auditCursor) params.set("cursor", state.auditCursor);
    const result = await guard("app-msg", () => call(`/api/admin/audit?${params}`));
    if (!result) return;
    $("audit-body").append(...result.items.map(auditRow));
    state.auditCursor = result.next_cursor;
    $("audit-more").hidden = !result.next_cursor;
  }

  async function verifyAudit() {
    const table = $("audit-table").value;
    const r = await guard("app-msg", () => call(`/api/admin/audit/verify?table=${table}`));
    if (r) $("audit-verify-out").textContent = r.ok ? `完整（${r.rows} 行）` : `第 ${r.first_bad_id} 行起不一致，请立即上报`;
  }

  // -- 待删除: super confirms with reason + typed id + dynamic code
  async function loadDeletions() {
    const state_ = $("del-state").value || "open";
    const result = await guard("app-msg", () => call(`/api/admin/deletions?state=${encodeURIComponent(state_)}`));
    if (result) renderDeletions(result);
  }

  function renderDeletions(result) {
    const super_ = state.me?.role === "super";
    const execute = item => {
      const typed = el("input", {maxlength: 16, autocomplete: "off", placeholder: item.deletion_id.slice(0, 8)});
      const extra = el("div", {}, el("p", {class: "danger-text", text: `将永久删除用户 ${short(item.user_id)}（${item.phone_masked || "—"}）的 ${(item.workspaces || []).length} 个工作区的全部数据、档案和文件，以及手机号等身份信息，不能恢复。`}), el("label", {}, "输入注销编号前 8 位确认 ", typed));
      return el("button", {type: "button", class: "danger", text: "确认执行删除", onclick: async () => {
        const r = await confirmed("app-msg", {title: "确认执行删除", text: "冷静期已满。执行后立即开始删除，进度在本页查看。", extra}, `/api/admin/deletions/${item.deletion_id}/execute`, reason => ({reason, confirm_text: typed.value.trim()}));
        if (r) { say("app-msg", "已开始删除。", true); loadDeletions(); }
      }});
    };
    const retry = item => el("button", {type: "button", text: "从中断处重试", onclick: async () => {
      const r = await confirmed("app-msg", {title: "重试删除", text: "从上次中断的那一步接着删，已删完的步骤不会重复。"}, `/api/admin/deletions/${item.deletion_id}/retry`, reason => ({reason}));
      if (r) { say("app-msg", "已重新开始。", true); loadDeletions(); }
    }});
    const abort = item => el("button", {type: "button", text: "撤回到待确认", onclick: async () => {
      const r = await confirmed("app-msg", {title: "撤回到待确认", text: "只在还没删掉任何数据时可以撤回：解除对工作区的封锁，这条注销回到「冷静期已满，待确认」。"}, `/api/admin/deletions/${item.deletion_id}/abort`, reason => ({reason}));
      if (r) { say("app-msg", "已撤回。", true); loadDeletions(); }
    }});
    $("del-body").replaceChildren(...result.deletions.map(item => deletionRow(item, [
      super_ && item.can_execute && execute(item),
      super_ && item.can_retry && retry(item),
      super_ && item.can_abort && abort(item),
    ])));
    if (!result.deletions.length) $("del-body").append(el("tr", {}, el("td", {colspan: 9, class: "muted", text: "没有记录。"})));
  }

  function switchTab(name) {
    for (const tab of doc.querySelectorAll("[data-tab]")) tab.classList.toggle("on", tab.dataset.tab === name);
    for (const view of doc.querySelectorAll("[data-view]")) view.hidden = view.dataset.view !== name;
    say("app-msg", "");
    if (name === "users") loadUsers(true);
    if (name === "workspaces") loadWorkspaces(true);
    if (name === "deletions") loadDeletions();
    if (name === "usage") loadUsage();
    if (name === "sms") loadSms();
    if (name === "audit") loadAudit(true);
  }

  function wire() {
    $("send-code").addEventListener("click", sendCode);
    $("login-submit").addEventListener("click", login);
    $("logout").addEventListener("click", logout);
    for (const tab of doc.querySelectorAll("[data-tab]")) tab.addEventListener("click", () => switchTab(tab.dataset.tab));
    $("user-refresh").addEventListener("click", () => loadUsers(true));
    $("user-sort").addEventListener("change", () => loadUsers(true));
    $("user-status").addEventListener("change", () => loadUsers(true));
    $("users-more").addEventListener("click", () => loadUsers(false));
    $("search-go").addEventListener("click", search);
    $("ws-refresh").addEventListener("click", () => loadWorkspaces(true));
    $("ws-status").addEventListener("change", () => loadWorkspaces(true));
    $("ws-more").addEventListener("click", () => loadWorkspaces(false));
    $("del-refresh").addEventListener("click", loadDeletions);
    $("del-state").addEventListener("change", loadDeletions);
    $("usage-go").addEventListener("click", loadUsage);
    $("sms-go").addEventListener("click", loadSms);
    $("audit-go").addEventListener("click", () => loadAudit(true));
    $("audit-more").addEventListener("click", () => loadAudit(false));
    $("audit-verify").addEventListener("click", verifyAudit);
  }

  async function start() {
    wire();
    try {
      state.me = await call("/api/admin/me");
      show(true);
      await loadUsers(true);
    } catch {
      show(false);
    }
  }

  return {start, state, openUser, openWorkspace, sendCode, login, switchTab, askConfirm, loadUsers, search, loadDeletions};
}

if (typeof document !== "undefined" && document.body && document.body.hasAttribute("data-admin-page")) {
  createAdminPage().start();
}
