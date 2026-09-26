import type { ApplicationRef } from "@thor/shared";

/** Never reuse a stale application ID after the active catalog changes. */
export function chooseApplicationId(
  currentId: string | null,
  applications: readonly ApplicationRef[],
): string | null {
  if (currentId && applications.some((app) => app.application_id === currentId)) {
    return currentId;
  }
  return applications[0]?.application_id ?? null;
}
