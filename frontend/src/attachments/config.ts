import { useEffect, useState } from 'react'
import { api } from '../api'
import type { AttachmentConfig } from '../api'

let config: Promise<AttachmentConfig | null> | null = null

/** Whether photos can be attached here (storage is set up on the server). */
export function useAttachmentsOn(): boolean {
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (!config) config = api<AttachmentConfig>('/attachments/config').catch(() => ((config = null), null))
    let live = true
    void config.then((c) => live && setOn(!!c?.enabled))
    return () => {
      live = false
    }
  }, [])
  return on
}
