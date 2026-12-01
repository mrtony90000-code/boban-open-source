export type PreparationState = {
 account_id: string;
 status: "missing" | "stale" | "ready";
 reason: string;
 message: string;
 ready_session_id: string | null;
 profile_revision: number | null;
 plan_revision: number | null;
 /** Only with reason profile_not_confirmed: the AI draft could carry a live session. */
 profile_draft_usable?: boolean;
 /** 画像任务此刻的状态（running / failed / paused …）；画像没在生成时页面不说「还在生成」。 */
 profile_job_status?: string | null;
 session_plan?: {status: "confirmed" | "used"; confirmed_at?: string; summary?: string} | null;
};
