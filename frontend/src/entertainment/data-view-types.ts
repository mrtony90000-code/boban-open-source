/** Read-only projections. A missing value is never an observed zero. */
export type DataCounts = {works: number | null; comments: number | null; replies: number | null};
export type DataTextCoverage = {known: boolean; truncated_fields: number | null; provided_chars: number | null; available_chars: number | null};
export type DataCollectionChain = {
  attempted_pages: number | null;
  successful_pages: number | null;
  failed_pages: number | null;
  returned_items: number | null;
  new_items: number | null;
  refreshed_items: number | null;
  updated_items: number | null;
  duplicate_items: number | null;
  excluded_items: number | null;
  last_attempt_at: string | null;
  scope: "since_index_minimum_fair_v1" | null;
};

export interface DataProgressV1 {
  version: 1;
  account_id?: string;
  collection: {
    revision: number | null;
    updated_at: string | null;
    declared_works: number | null;
    declared_works_source: string | null;
    declared_works_at?: string | null;
    counts: DataCounts;
    index: {status: string; complete: boolean | null; pages: number | null; stop_reason: string | null};
    chains?: {index: DataCollectionChain; comment: DataCollectionChain; reply: DataCollectionChain};
  };
  published_analysis: null | {
    revision: number | null;
    created_at: string | null;
    source_collection_revision: number | null;
    input_counts: DataCounts | null;
    read_count: number | null;
    snapshot_id: string | null;
    known: boolean;
    text_coverage?: DataTextCoverage;
  };
  latest_attempt: null | {
    status: string;
    started_at: string | null;
    finished_at: string | null;
    error: string | null;
    message: string | null;
  };
  gap: {known: boolean; unread_counts: DataCounts | null; added_since_success_counts: DataCounts | null};
}

export type EvidenceKind = "work" | "comment" | "reply";
export type EvidenceSort = "likes_desc" | "recent_desc" | "source_order";
export type EvidenceLikesStatus = "observed" | "legacy_reported" | "unavailable" | "legacy_unverified";

export interface EvidenceItem {
  id: string;
  kind: EvidenceKind;
  text?: string | null;
  work_id?: string | null;
  comment_id?: string | null;
  root_comment_id?: string | null;
  parent_comment_id?: string | null;
  likes?: number | null;
  likes_status?: EvidenceLikesStatus;
  created_at?: string | null;
  created_at_status?: string;
  sampled_at?: string | null;
  source?: string;
  url?: string | null;
  historical?: boolean;
  frozen_snapshot?: boolean;
  duration_seconds?: number | null;
  visual_status?: string;
  asr_status?: string;
  audio_complete?: boolean;
  audio_covered_seconds?: number | null;
  transcript?: string | null;
  transcript_merge_note?: string | null;
  visual_observation?: string | null;
}

export interface EvidencePage {
  items: EvidenceItem[];
  total?: number | null;
  page?: number;
  next_cursor: string | null;
  has_more: boolean;
  dataset_revision: string;
  total_saved_by_kind: Partial<Record<EvidenceKind, number | null>>;
  source_collection_complete: boolean | null;
}

export type EvidencePageQuery = {kinds: EvidenceKind[]; sort: EvidenceSort; cursor?: string};
export type EvidencePageLoader = (query: EvidencePageQuery, signal: AbortSignal) => Promise<EvidencePage>;

export function dataNumber(value: unknown): string {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString("zh-CN") : "未知";
}

export function dataTime(value: string | null | undefined): string {
  if (!value) return "时间未记录";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "时间未记录" : parsed.toLocaleString("zh-CN", {hour12: false});
}
