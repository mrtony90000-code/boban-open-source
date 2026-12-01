import { useEffect, useRef, useState } from "react";
import { api, APIError, workspaceEpoch, workspaceIdentity } from "./client";
import { personaOf, profileConfirmed, type PersonaEdit } from "./profile-draft";
import type { CalibrationView } from "./onboarding-types";

/** Reads never send a model request. Unknown writes retain their original receipt key. */
export function useOnboarding(id: string, accept: (value: any) => void) {
  const [settled, setSettled] = useState(false);
  const [open, setOpen] = useState(false),
    [mode, setMode] = useState<"new" | "resume" | "calibrate">("resume"),
    [flow, setFlow] = useState(0);
  const [recoveredConfirmation, setRecoveredConfirmation] = useState(false);
  const [calibration, setCalibration] = useState<CalibrationView | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const readSequence = useRef(0);
  const active = useRef(id);
  active.current = id;
  const seen = useRef(false),
    gate = useRef(false);
  const realm = () =>
    `${workspaceIdentity()}:${workspaceEpoch()}:${active.current}`;
  const storage = () => `boban.onboarding.pending:${realm()}`;
  function pending() {
    try {
      return JSON.parse(sessionStorage.getItem(storage()) || "null");
    } catch {
      return null;
    }
  }
  function keep(value: any) {
    sessionStorage.setItem(storage(), JSON.stringify(value));
  }
  function clear() {
    sessionStorage.removeItem(storage());
  }
  function show(next: "new" | "resume" | "calibrate") {
    setRecoveredConfirmation(false);
    setMode(next);
    setFlow((v) => v + 1);
    setOpen(true);
    setError("");
  }
  function auto(accounts: any[], loadedProfile: any) {
    if (seen.current) return;
    if (!accounts.length) {
      seen.current = true;
      setSettled(true);
      show("new");
    } else if (loadedProfile) {
      seen.current = true;
      setSettled(true);
      if (!profileConfirmed(loadedProfile)) show("resume");
    }
  }
  async function read() {
    const sequence = ++readSequence.current,
      key = active.current,
      scope = realm();
    if (!key) return null;
    const [p, c] = await Promise.all([
      api(`/accounts/${key}/profile`),
      api<CalibrationView | null>(`/accounts/${key}/profile-calibration`),
    ]);
    if (scope !== realm()) throw new Error("账号已变化，请读取当前账号。");
    if (sequence !== readSequence.current)
      throw new Error("状态已更新，请读取最新结果。");
    accept(p);
    setCalibration(c);
    const waiting = pending();
    if (waiting) {
      const receipt =
        waiting.kind === "message"
          ? c?.request_receipts?.[waiting.request_id]
          : c?.confirmation_request_id === waiting.request_id;
      if (receipt) {
        if (
          waiting.kind === "confirm" &&
          c?.status === "confirmed" &&
          c.saved_profile_revision === p.confirmation?.revision
        )
          setRecoveredConfirmation(true);
        clear();
        setError("");
      } else
        setError(
          "上次操作结果尚未确认，输入已保留；稍后点「刷新状态」就能看到，不会再次发送。",
        );
    }
    return { p, c };
  }
  async function action(fn: () => Promise<void>) {
    if (gate.current) throw new Error("请等待当前操作完成。");
    gate.current = true;
    const scope = realm();
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      if (scope === realm())
        setError(
          e instanceof Error ? e.message : "操作未完成，已保存的资料不受影响；可以稍后点「刷新状态」。",
        );
      throw e;
    } finally {
      gate.current = false;
      setBusy(false);
    }
  }
  async function begin(expectedRevision?: number) {
    const state = await read();
    if (!state) throw new Error("请先确认账号。");
    const currentDraft =
      state.c && ["draft", "running", "failed"].includes(state.c.status)
        ? state.c.draft
        : personaOf(state.p);
    if (
      expectedRevision !== undefined &&
      expectedRevision !== currentDraft?.revision
    )
      throw new Error("画像刚更新过，请点「刷新状态」，再看一下保留的修改。");
    if (state.c && ["draft", "running", "failed"].includes(state.c.status))
      return state.c;
    const key = active.current,
      scope = realm();
    const c = await api<CalibrationView>(
      `/accounts/${key}/profile-calibration`,
      "POST",
      {
        request_id: crypto.randomUUID(),
        expected_profile_revision: personaOf(state.p)?.revision || 0,
      },
    );
    if (scope !== realm()) throw new Error("账号刚换过，这一步没有执行。");
    ++readSequence.current;
    setCalibration(c);
    return c;
  }
  async function message(text: string, requestId: string) {
    await action(async () => {
      if (pending()) {
        await read();
        throw new Error("请先核对上次操作结果，再继续输入。");
      }
      const c = await begin();
      const key = active.current,
        scope = realm(),
        body = { request_id: requestId, expected_revision: c.revision, text };
      keep({ kind: "message", ...body });
      try {
        const value = await api<CalibrationView>(
          `/accounts/${key}/profile-calibration/messages`,
          "POST",
          body,
        );
        if (scope !== realm()) return;
        ++readSequence.current;
        setCalibration(value);
        clear();
      } catch (e) {
        if (
          scope === realm() &&
          e instanceof APIError &&
          e.outcome === "rejected"
        )
          clear();
        throw e;
      }
    });
  }
  async function confirm(edit?: PersonaEdit) {
    await action(async () => {
      if (pending()) {
        const recovered = await read();
        if (
          recovered?.c?.status === "confirmed" &&
          recovered.c.saved_profile_revision ===
            recovered.p.confirmation?.revision
        )
          return;
        throw new Error("请先核对上次保存结果。");
      }
      const c = await begin(edit?.revision),
        scope = realm(),
        key = active.current,
        body = {
          request_id: crypto.randomUUID(),
          expected_revision: c.revision,
          ...(edit
            ? {
                operations: edit.operations,
                goal: edit.goal,
                boundaries: edit.boundaries,
                ...(edit.accepted_controversy_ids?.length ? {accepted_controversy_ids: edit.accepted_controversy_ids} : {}),
              }
            : {}),
        };
      keep({ kind: "confirm", ...body });
      try {
        await api(`/accounts/${key}/profile-calibration/confirm`, "POST", body);
        const state = await read();
        if (scope !== realm()) return;
        if (
          !state?.c ||
          state.c.status !== "confirmed" ||
          state.c.saved_profile_revision !== state.p.confirmation?.revision
        )
          throw new Error("还没确认保存上了，稍后点「刷新状态」就能看到。");
        clear();
      } catch (e) {
        if (
          scope === realm() &&
          e instanceof APIError &&
          e.outcome === "rejected"
        )
          clear();
        throw e;
      }
    });
  }
  useEffect(() => {
    setCalibration(null);
    setError("");
    if (id && open)
      void read().catch(() => {
        if (active.current === id)
          setError("画像状态暂未读到，稍后点「刷新状态」；不会重复发送。");
      });
  }, [id, open]);
  useEffect(() => {
    if (!open || !id || calibration?.status !== "running") return;
    const timer = setInterval(
      () =>
        void read().catch(() =>
          setError("结果暂未读到，输入已保留；稍后点「刷新状态」，不会重复发送。"),
        ),
      1200,
    );
    return () => clearInterval(timer);
  }, [open, id, calibration?.status]);
  return {
    open,
    settled,
    mode,
    flow,
    calibration,
    recoveredConfirmation,
    busy,
    error,
    show,
    auto,
    close: () => setOpen(false),
    read: () =>
      action(async () => {
        await read();
      }),
    begin: () =>
      action(async () => {
        await begin();
      }),
    message,
    confirm,
  };
}
