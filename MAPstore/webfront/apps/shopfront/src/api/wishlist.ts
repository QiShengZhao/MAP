import { session } from "./session";

const guestKey = "mapshop_wishlist";
const keyFor = (owner?: string) => owner ? `${guestKey}:pending:${owner}` : guestKey;
const listeners = new Set<() => void>();
let temporaryGuestIds: string[] | undefined;
let lastToken = "";
let revision = 0;

// Give each login its own query keys without putting credentials in the cache.
function scope() {
  const token = session.token;
  if (lastToken !== token) {
    lastToken = token;
    revision++;
  }
  return token ? revision : 0;
}

function get(owner?: string): string[] {
  if (!owner && temporaryGuestIds) return temporaryGuestIds;
  try {
    const values: unknown = JSON.parse(localStorage.getItem(keyFor(owner)) || "[]");
    return Array.isArray(values)
      ? [...new Set(values.filter((id): id is string => typeof id === "string" && !!id.trim()))]
      : [];
  } catch {
    return [];
  }
}

function set(ids: string[], owner?: string) {
  try {
    if (ids.length) localStorage.setItem(keyFor(owner), JSON.stringify(ids));
    else localStorage.removeItem(keyFor(owner));
    if (!owner) temporaryGuestIds = undefined;
  } catch (error) {
    // Never clear durable guest items if persisting the account's retry queue failed.
    if (owner) throw error;
    temporaryGuestIds = ids;
  }
  listeners.forEach(notify => notify());
}

export const wishlistStore = {
  scope, get, set,
  subscribe(notify: () => void) {
    const stop = session.subscribe(notify);
    listeners.add(notify);
    window.addEventListener("storage", notify);
    return () => {
      stop();
      listeners.delete(notify);
      window.removeEventListener("storage", notify);
    };
  },
  toggle(id: string) {
    const ids = get();
    const next = ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id];
    set(next);
    return next;
  },
  has: (id: string) => get().includes(id),
  clear: () => set([]),
};

const transfers = new Map<number, Promise<boolean>>();

// Bind guest items to the verified buyer before making requests. A failed upload
// stays with that buyer across reloads, even if another account uses the device.
export function syncWishlist(
  login: number, owner: string, saved: string[], add: (id: string) => Promise<{ ok: boolean }>,
) {
  const running = transfers.get(login);
  if (running) return running;
  const sync = async () => {
    if (!login || scope() !== login) return false;
    const known = new Set(saved);
    const guest = get();
    const previous = get(owner);
    if (!guest.length && !previous.length) return false;
    const pending = [...new Set([...previous, ...guest])].filter(id => !known.has(id));
    set(pending, owner);
    if (guest.length) set([]);
    let changed = false;
    // Bound concurrency even for large lists. Recheck identity before starting each batch.
    for (let i = 0; i < pending.length && scope() === login; i += 5) {
      const batch = pending.slice(i, i + 5);
      const results = await Promise.allSettled(batch.map(add));
      const accepted = new Set(batch.filter((_, index) => {
        const result = results[index];
        return result.status === "fulfilled" && result.value?.ok === true;
      }));
      if (accepted.size) {
        changed = true;
        set(get(owner).filter(id => !accepted.has(id)), owner);
      }
    }
    return changed;
  };
  const transfer = sync().finally(() => transfers.delete(login));
  transfers.set(login, transfer);
  return transfer;
}
