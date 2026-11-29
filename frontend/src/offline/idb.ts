// A tiny key-value store in IndexedDB: survives reloads and closing the browser, and holds
// far more than localStorage. If IndexedDB is blocked (private window), everything still
// works for the session from memory; it just is not kept.

const DB_NAME = 'banahaw-offline'
const STORE = 'kv'

let opening: Promise<IDBDatabase | null> | null = null
const memory = new Map<string, unknown>()

function open(): Promise<IDBDatabase | null> {
  if (!opening) {
    opening = new Promise((resolve) => {
      try {
        const req = indexedDB.open(DB_NAME, 1)
        req.onupgradeneeded = () => req.result.createObjectStore(STORE)
        req.onsuccess = () => resolve(req.result)
        req.onerror = () => resolve(null)
        req.onblocked = () => resolve(null)
      } catch {
        resolve(null)
      }
    })
  }
  return opening
}

function run<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T>): Promise<T | undefined> {
  return open().then(
    (db) =>
      new Promise((resolve) => {
        if (!db) return resolve(undefined)
        try {
          const req = fn(db.transaction(STORE, mode).objectStore(STORE))
          req.onsuccess = () => resolve(req.result)
          req.onerror = () => resolve(undefined)
        } catch {
          resolve(undefined)
        }
      }),
  )
}

export async function get<T>(key: string): Promise<T | undefined> {
  if (memory.has(key)) return memory.get(key) as T
  const v = await run<T>('readonly', (s) => s.get(key) as IDBRequest<T>)
  if (v !== undefined) memory.set(key, v)
  return v
}

export async function set(key: string, value: unknown): Promise<void> {
  memory.set(key, value)
  await run('readwrite', (s) => s.put(value, key))
}

export async function del(key: string): Promise<void> {
  memory.delete(key)
  await run('readwrite', (s) => s.delete(key))
}

/** Every key starting with `prefix`. */
export async function keys(prefix: string): Promise<string[]> {
  const all = (await run<IDBValidKey[]>('readonly', (s) => s.getAllKeys())) ?? []
  const found = new Set([...all.map(String), ...memory.keys()])
  return [...found].filter((k) => k.startsWith(prefix))
}

/** Remove everything starting with `prefix`. */
export async function clear(prefix: string): Promise<void> {
  for (const k of await keys(prefix)) await del(k)
}
