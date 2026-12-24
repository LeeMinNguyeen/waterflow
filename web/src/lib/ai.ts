import { useQuery, useQueryClient } from '@tanstack/react-query'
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
