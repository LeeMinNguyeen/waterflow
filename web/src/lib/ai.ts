import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, type Ai, type AiChoice } from './api'

export const aiKey = ['ai'] as const

export const useAi = () => useQuery({ queryKey: aiKey, queryFn: () => api<Ai>('/v1/ai') })

// A key or provider change also changes what every book's Assistant says it can do.
export function useAiChanged() {
  const qc = useQueryClient()
  return () => Promise.all([
    qc.invalidateQueries({ queryKey: aiKey }),
    qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'books' && q.queryKey[2] === 'assistant' }),
  ])
}

export const host = (url: string) => URL.parse(url)?.host ?? url

// A call, then fresh settings; the error stays with whoever made it.
export function useAiRun() {
  const changed = useAiChanged()
  const [state, setState] = useState<{ error?: unknown; busy?: boolean }>({})
  async function run(call: () => Promise<unknown>, done?: () => void) {
    setState({ busy: true })
    try {
      await call()
      await changed()
      setState({})
      done?.()
    } catch (error) {
      await changed()
      setState({ error })
    }
  }
  return { ...state, run }
}

// Every allowed model with each key this user may use for it: the server's rule (ai_choice.py).
export function aiOptions({ providers, own_keys, own_keys_allowed }: Ai) {
  return providers.flatMap((p) => {
    const key = own_keys.find((k) => k.provider_id === p.id)
    const own = own_keys_allowed && !!key && !(p.server_key && !p.server_key.has_key)
    // With no model ticked, only an own key offers any: what the provider listed for it.
    const models = p.models.length ? p.models : own ? key.models ?? [] : []
    return models.flatMap((model) => [...(p.server_key && p.models.length ? [false] : []), ...(own ? [true] : [])]
      .map((own_key) => ({ provider_id: p.id, provider: p.name, model, own_key })))
  })
}

export const sameChoice = (a: AiChoice | null | undefined, b: AiChoice | null | undefined) =>
  !!a && !!b && a.provider_id === b.provider_id && a.model === b.model && a.own_key === b.own_key
