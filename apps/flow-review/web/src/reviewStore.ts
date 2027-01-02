// Review notes have an independent lifetime. Clearing them must not touch
// flow drafts, preferences, the HTTP cache or any other application data.
const DB = "trollm-review-notes";
const STORE = "revisions";
const MAX_REVIEWS = 128;
export const MAX_BYTES = 128 * 1024;

export class ChangedReview extends Error {}

function transaction<T>(
  mode: IDBTransactionMode,
  start: (
    store: IDBObjectStore,
    done: (value: T) => void,
    fail: (error: Error) => void,
  ) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    let blocked = false;
    request.onblocked = () => {
      blocked = true;
      reject(new Error("Review storage blocked"));
    };
    request.onerror = () => reject(request.error);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => {
      const db = request.result;
      try {
        if (blocked) return;
        const tx = db.transaction(STORE, mode);
        let result: T;
        let failure: Error | undefined;
        tx.oncomplete = () => resolve(result);
        tx.onabort = () => reject(failure ?? tx.error);
        start(
          tx.objectStore(STORE),
          (value) => {
            result = value;
          },
          (error) => {
            failure = error;
            tx.abort();
          },
        );
      } catch (error) {
        reject(error);
      } finally {
        db.close();
      }
    };
  });
}

export function readNotes(key: string) {
  return transaction<string | undefined>("readonly", (store, done) => {
    const get = store.get(key);
    get.onsuccess = () => done(get.result);
  });
}

// Compare the exact bytes read, in the same transaction as the write.
// A stale tab may still export its copy, but cannot resurrect a deleted note.
export function writeNotes(
  key: string,
  expected: string | undefined,
  value: string | undefined,
) {
  return transaction<void>("readwrite", (store, done, fail) => {
    const get = store.get(key);
    get.onsuccess = () => {
      done();
      if (get.result !== expected) return fail(new ChangedReview());
      if (value === undefined) {
        store.delete(key);
        return;
      }
      if (expected !== undefined) {
        store.put(value, key);
        return;
      }
      const count = store.count();
      count.onsuccess = () => {
        if (count.result >= MAX_REVIEWS)
          return fail(new Error("Review storage full"));
        store.add(value, key);
      };
    };
  });
}

export function clearNotes() {
  return transaction<void>("readwrite", (store) => {
    store.clear();
  });
}
