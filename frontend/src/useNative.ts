import { useCallback, useEffect, useRef, useState } from 'react'
import { connectNative, type NativeBridge } from './bridge'
import type { State, Send } from './types'

export function useNative() {
  const [state, setState] = useState<State | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const reference = useRef<NativeBridge | null>(null)
  const send = useCallback<Send>((action, payload = {}) => new Promise<boolean>(resolve => {
    if (!reference.current) return resolve(false)
    reference.current.dispatch(action, JSON.stringify(payload), value => {
      try { resolve(JSON.parse(value).ok === true) } catch { resolve(false) }
    })
  }),[])
  useEffect(() => {
    const connected = connectNative(bridge => {
      reference.current = bridge
      bridge.changed.connect(value => {
        const event = JSON.parse(value) as { state?: State; patch?: Partial<State> }
        setState(previous => {
          if (event.state || !previous) return event.state ?? previous
          const next = { ...previous, ...event.patch }
          if (previous.library && event.patch?.library) {
            next.library = { ...previous.library, ...event.patch.library }
          }
          return next
        })
      })
      bridge.bootstrap(value => {
        setState(JSON.parse(value))
        window.__pysufler = { ready: true, dispatch: (action, payload = {}) => { void send(action, payload) } }
        void send('ui:ready')
        void send('devices:refresh')
      })
    })
    if (!connected) setUnavailable(true)
    return () => { reference.current = null }
  }, [])
  return { state, send, unavailable }
}
