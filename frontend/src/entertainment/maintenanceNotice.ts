/** 发布维护阻断停下的场次（后端 stop_reason=system_maintenance）给主播看的提示。
 *  后端在停场时写入 maintenance_until（升级预计结束时间）；按当前时间算剩余分钟，过时后改说已完成。 */
export type MaintenanceSession = {stop_reason?: string | null; maintenance_until?: string | null; maintenance_minutes?: number | null};

export function maintenanceNotice(session: MaintenanceSession | null | undefined, now = Date.now()): {title: string; message: string} | null {
 if (session?.stop_reason !== "system_maintenance") return null;
 const until = session.maintenance_until ? Date.parse(session.maintenance_until) : Number.NaN;
 const minutes = Number.isFinite(until) ? Math.ceil((until - now) / 60000) : Number(session.maintenance_minutes) || 0;
 if (minutes > 0) return {title: "系统升级中", message: `系统升级中，约 ${minutes} 分钟后可重新开始。已保存的记录仍可查看。`};
 return {title: "系统升级已完成", message: "系统升级已完成，可以重新开始陪跑。已保存的记录仍可查看。"};
}
