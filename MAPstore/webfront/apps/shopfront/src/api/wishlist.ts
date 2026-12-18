import { session } from "./session";
import { STORE_SLUG } from "@/lib/single-store";

const legacyKey = "mapshop_wishlist";
const guestKey = `${legacyKey}:${STORE_SLUG}`;
const keyFor = (owner?: string, base = guestKey) => owner ? `${base}:pending:${owner}` : base;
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

function read(key: string): string[] {
  try {
    const values: unknown = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(values)
      ? [...new Set(values.filter((id): id is string => typeof id === "string" && !!id.trim()))]
      : [];
  } catch {
    return [];
  }
}

function get(owner?: string): string[] {
  return !owner && temporaryGuestIds ? temporaryGuestIds : read(keyFor(owner));
}

function write(key: string, ids: string[]) {
  if (ids.length) localStorage.setItem(key, JSON.stringify(ids));
  else localStorage.removeItem(key);
}

function set(ids: string[], owner?: string, requireStorage = false) {
  try {
    write(keyFor(owner), ids);
    if (!owner) temporaryGuestIds = undefined;
  } catch (error) {
    // Never clear durable guest items if persisting the account's retry queue failed.
    if (owner || requireStorage) throw error;
    temporaryGuestIds = ids;
  }
  listeners.forEach(notify => notify());
}

export const wishlistStore = {
  scope, get, set,
  hasLegacyGuest: () => read(legacyKey).length > 0,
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
type Lookup = (ids: string[]) => Promise<{ id: string }[]>;

// The old list mixes stores. Serialize claims on its guest IDs so a new login
// cannot upload the previous buyer's selection while a lookup is in flight.
let migration = Promise.resolve();
function migrateLegacy(login: number, owner: string | undefined, lookup: Lookup) {
  const task = migration.then(async () => {
    if (scope() !== login) return;
    const keys = owner ? [keyFor(owner, legacyKey), legacyKey] : [legacyKey];
    const ids = [...new Set(keys.flatMap(read))];
    if (!ids.length) return;
    const eligible = new Set((await lookup(ids)).map(product => product.id));
    if (!eligible.size || (!owner && scope() !== login)) return;
    // Commit to the original owner's queue before pruning the old lists.
    // Never discard unresolved entries, or resurrect entries removed during lookup.
    const current = keys.map(read);
    const accepted = current.flat().filter(id => eligible.has(id));
    if (!accepted.length) return;
    set([...new Set([...get(owner), ...accepted])], owner, true);
    keys.forEach((key, index) => {
      const remaining = current[index].filter(id => !eligible.has(id));
      if (remaining.length !== current[index].length) write(key, remaining);
    });
  });
  migration = task.catch(() => {});
  return task;
}

// Bind guest items to the verified buyer before making requests. A failed upload
// stays with that buyer across reloads, even if another account uses the device.
export function syncWishlist(
  login: number, owner: string | undefined, saved: string[], lookup: Lookup, add: (id: string) => Promise<{ ok: boolean }>,
) {
  const running = transfers.get(login);
  if (running) return running;
  const sync = async () => {
    if (scope() !== login || (login && !owner)) return false;
    const known = new Set(saved);
    const guest = get();
    if (owner && guest.length) {
      set([...new Set([...get(owner), ...guest])], owner);
      set([]);
    }
    await migrateLegacy(login, owner, lookup);
    if (!owner || scope() !== login) return false;
    const previous = get(owner);
    const pending = previous.filter(id => !known.has(id));
    if (pending.length !== previous.length) set(pending, owner);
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
