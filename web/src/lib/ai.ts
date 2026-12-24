import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, type Ai } from './api'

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
