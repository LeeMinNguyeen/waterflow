import { useQuery } from '@tanstack/react-query'
import { api, type Mcp, type McpBook } from './api'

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

// What a person ticks for an app: the books it reads and, where `prepare`, the ones it may draft changes in: all that
// allow it, less `not`.
export type McpAccess = { books: string[]; prepare: boolean; not: string[] }

export const mayPrepare = (b: McpBook) => b.allowed && b.changes && b.role !== 'viewer'

export function access(books: McpBook[], a: McpAccess) {
  const read = books.filter((b) => b.allowed && a.books.includes(b.id))
  return { books: read.map((b) => b.id), write: a.prepare ? read.filter((b) => mayPrepare(b) && !a.not.includes(b.id)).map((b) => b.id) : [] }
}

// Chosen books none of which take changes mean the app only reads, whatever was picked.
export const abilities = (prepare: boolean, chosen: { books: string[]; write: string[] }) =>
  prepare && (!chosen.books.length || chosen.write.length) ? 'prepare' : 'read'
