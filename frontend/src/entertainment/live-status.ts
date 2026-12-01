/* Live-session status helper, kept outside LiveRoom so the app shell can use it without
   pulling the whole live page (and hls.js) into the first download. */
const activeStatuses = new Set(["starting", "running", "connecting", "reconnecting", "stopping"]);
export const isLiveActive = (session?: {status: string} | null) => !!session && activeStatuses.has(session.status);
