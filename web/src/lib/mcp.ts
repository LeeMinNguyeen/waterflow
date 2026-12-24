import { useQuery } from '@tanstack/react-query'
import { api, type Mcp } from './api'

export const mcpKey = ['mcp'] as const
export const useMcp = () => useQuery({ queryKey: mcpKey, queryFn: () => api<Mcp>('/v1/me/mcp') })
