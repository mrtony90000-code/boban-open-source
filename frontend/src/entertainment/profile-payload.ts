/* GET /accounts/{key}/profile answers in a compact form (
   backend `profile_payload.py`). Restore it here so every page keeps reading the shape it
   always read. Older servers' full answers pass through unchanged.
   compact-1: the portrait is sent once as `persona`; `confirmation` arrives as
     {same_as: "persona"} and `analysis` is left out, both being that same portrait.
   compact-2 adds: `persona.entries` as {columns, rows, absent, enums, refs} and citations as
     {ids, columns, rows, …} (see `rows`/`keyed`); citations without their
     empty `transcript` / `by_author` (`"~"` bit 1 / bit 2 says which); the parts every portrait shares (`tag_library`,
     `persona.slot_titles`, `persona.module_titles`) come once from GET /profile-static. */
/** Sent as X-Profile-Payload on profile reads; servers without it, or older ones, answer compact-1. */
export const PROFILE_PAYLOAD = "compact-2";
const profileRead = /^\/accounts\/[^/?]+\/(?:profile|persona)$/;
const CITATION_DEFAULTS = {transcript: "", by_author: null};

export type ProfileStatic = {version: string; tag_library: Record<string, unknown>; slot_titles: Record<string, string>; module_titles: Record<string, string>};

export function isProfileRead(path: string, method: string, data: any): boolean {
 return method === "GET" && profileRead.test(path) && !!data && typeof data === "object";
}

/** The compact answer leans on /profile-static: its version, or "" when it does not. */
export function profileStaticRef(path: string, method: string, data: any): string {
 return isProfileRead(path, method, data) && data.payload === "compact-2" && typeof data.static_ref === "string" && (data.tag_library_omitted || data.persona?.static_omitted?.length) ? data.static_ref : "";
}

/** {columns, rows, absent, enums, refs} → the list of objects it came from (backend `_columns`). */
function rows(entries: any, refIds?: string[]): any {
 if (!entries || typeof entries !== "object" || Array.isArray(entries) || !Array.isArray(entries.columns) || !Array.isArray(entries.rows)) return entries;
 const columns: string[] = entries.columns, absent: Record<string, number[]> = entries.absent || {}, enums: Record<string, unknown[]> = entries.enums || {}, refs: Record<string, string> = entries.refs || {};
 return entries.rows.map((row: unknown[], index: number) => {
  const skip = new Set(absent[String(index)] || []);
  return Object.fromEntries(columns.flatMap((key, column) => {
   if (skip.has(column)) return [];
   let value = row[column];
   const values = enums[String(column)];
   if (values && typeof value === "number") value = values[value];
   if (refs[String(column)] && refIds && Array.isArray(value)) value = value.map(ref => typeof ref === "number" ? refIds[ref] : ref);
   return [[key, value]];
  }));
 });
}

/** Citations as {ids, ...columns} → the id-keyed object. */
function keyed(value: any): any {
 if (!value || typeof value !== "object" || !Array.isArray(value.ids) || !Array.isArray(value.rows)) return value;
 const list = rows(value);
 return Object.fromEntries(value.ids.map((id: string, index: number) => [id, list[index]]));
}

function citations(value: any): any {
 if (!value || typeof value !== "object") return value;
 return Object.fromEntries(Object.entries(value).map(([key, item]: [string, any]) => {
  if (!item || typeof item !== "object" || Array.isArray(item) || typeof item["~"] !== "number") return [key, item];
  const {"~": mask, ...rest} = item;
  return [key, {...rest, ...(mask & 1 ? {transcript: CITATION_DEFAULTS.transcript} : {}), ...(mask & 2 ? {by_author: CITATION_DEFAULTS.by_author} : {})}];
 }));
}

export function expandProfilePayload(path: string, method: string, data: any, shared?: ProfileStatic): any {
 if (!isProfileRead(path, method, data)) return data;
 if (data.payload !== "compact-1" && data.payload !== "compact-2") return data;
 let persona = data.persona ?? null;
 let next = data;
 if (data.payload === "compact-2") {
  const {static_ref: _ref, tag_library_omitted: omittedLibrary, ...rest} = data;
  if (persona && typeof persona === "object") {
   const {static_omitted: omitted = [], ...own} = persona;
   const refIds: string[] | undefined = Array.isArray(own.citations?.ids) ? own.citations.ids : undefined;
   persona = {...own, ...("entries" in own ? {entries: rows(own.entries, refIds)} : {}), ...(own.citations ? {citations: citations(keyed(own.citations))} : {})};
   for (const key of omitted as string[]) if (shared && (key === "slot_titles" || key === "module_titles")) persona[key] = shared[key];
  }
  next = {...rest, persona, ...(omittedLibrary && shared ? {tag_library: shared.tag_library} : {})};
 }
 const confirmation = data.confirmation?.same_as === "persona" && persona ? persona : data.confirmation;
 return {...next, analysis: data.analysis ?? persona, confirmation};
}
