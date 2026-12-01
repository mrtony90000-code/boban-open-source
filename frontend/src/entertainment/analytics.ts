/* Usage hooks. The open edition sends no statistics: every function does nothing. */
export type PageKey = "tonight" | "account" | "profile" | "prep" | "live" | "review";

export function track(_kind: string, _props?: Record<string, unknown>, _page?: string) {}
export function pageView(_page: PageKey) {}
export function helpOpened(_which: "changelog" | "privacy" | "feedback" | "welcome" | "try") {}
export function startAnalytics() {}
