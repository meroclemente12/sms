// The last answer the server gave for each page of data (GET request), kept on this
// computer so the desk can still see it offline.

import * as idb from './idb'

export interface Cached<T> {
  at: number
  data: T
}

const PREFIX = 'get:'

export function getCached<T>(path: string): Promise<Cached<T> | undefined> {
  return idb.get<Cached<T>>(PREFIX + path)
}

export function setCached(path: string, data: unknown, at = Date.now()): Promise<void> {
  return idb.set(PREFIX + path, { at, data })
}

/** Forget every saved page (on sign-out, so the next person does not see them). */
export async function clearCache(): Promise<void> {
  await idb.clear(PREFIX)
  await idb.clear('pack:')
}
