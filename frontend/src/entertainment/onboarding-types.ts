import type { Persona, PersonaEdit, PersonaOperation } from "./profile-draft";
export interface CalibrationView {
  id: string;
  account_id?: string;
  revision: number;
  status: "draft" | "running" | "failed" | "confirmed" | "stale";
  draft: Persona;
  proposed_operations?: PersonaOperation[];
  last_request_id?: string | null;
  request_receipts?: Record<string, { status: string; sent: boolean }>;
  confirmation_request_id?: string | null;
  messages: { id: string; role: "user" | "assistant"; text: string }[];
  last_diff: PersonaOperation[];
  error?: string | null;
  saved_profile_revision?: number | null;
}
export interface OnboardingWizardProps {
  open: boolean;
  /** Workspace epoch and flow identity. Change when the active workspace changes. */
  flowKey: string;
  mode: "new" | "resume" | "calibrate";
  account: any | null;
  profile: any | null;
  calibration: CalibrationView | null;
  recoveredConfirmation?: boolean;
  candidates: any[];
  busy: boolean;
  error: string;
  lookupNotice?: string;
  onQuery(platform: string, query: string): Promise<void>;
  /** Resolves with the confirmed account id (W-1: it differs from the candidate id), or void. */
  onConfirm(candidateId: string, platform: string): Promise<string | void>;
  onContinueAnalysis(): Promise<void>;
  onReload(): Promise<void>;
  onBeginCalibration(): Promise<void>;
  onMessage(text: string, requestId: string): Promise<void>;
  /** Resolves only after the server CAS save and fresh profile reload succeed. */
  onConfirmProfile(edit?: PersonaEdit): Promise<void>;
  onClose(): void;
  onNavigate(target: "profile" | "prep" | "live"): void;
  /** D8: live may start before the portrait; the wizard then offers a way to the live page. */
  pendingLiveAllowed?: boolean;
  /** 新用户引导：让系统帮我找一个正在开播的主播（系统帮找的体验账号）。 */
  onTryOthers?: () => void;
  /** D4：工作区里已有自己的（不是系统帮找的）账号：标题改「再添加一个账号」，不显示「让系统帮我找」入口。 */
  hasOwnAccount?: boolean;
  /** D6：接入成功、向导离开「确认账号」之后调用，由页面清空查到的候选。 */
  onCandidatesConsumed?: () => void;
}
