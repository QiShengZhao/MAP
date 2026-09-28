/** Live Commerce ERP identity, never Thor padm or a manager's tenant membership. */
export function canEditOwnStorefront(session: {
  accountType?: string; storeAccess?: boolean; role: string; isPlatformAdmin: boolean;
} | null | undefined): boolean {
  return !!session && !session.isPlatformAdmin && session.storeAccess === true
    && (session.accountType === "self_operated" || session.accountType === "merchant")
    && ["owner", "admin", "operator", "manager"].includes(session.role);
}
