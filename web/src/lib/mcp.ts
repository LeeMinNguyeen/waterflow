import { useQuery } from '@tanstack/react-query'
import { api, type Mcp } from './api'

export const mcpKey = ['mcp'] as const
export const useMcp = () => useQuery({ queryKey: mcpKey, queryFn: () => api<Mcp>('/v1/me/mcp') })

// Whether an AI service on the internet could reach the address: https, and not a name or number of a home network.
export function isPublicAddress(address: string): boolean {
  const { protocol, hostname } = new URL(address)
  const homeNumber = /^\d+(\.\d+){3}$/.test(hostname)
    && /^(10|127)\.|^192\.168\.|^169\.254\.|^172\.(1[6-9]|2\d|3[01])\.|^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(hostname)
  return protocol === 'https:' && hostname.includes('.') && !/\.(local|lan|home|internal|home\.arpa)$/.test(hostname)
    && !homeNumber && !hostname.startsWith('[')
}
