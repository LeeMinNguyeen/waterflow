import Box from '@mui/material/Box'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import { memo, type ReactNode } from 'react'

// Builds elements from text only: no HTML, and never a link or an image, which could carry data out.
// A * or _ touching a letter or digit outside, or a space inside, is arithmetic or a name, not emphasis.
const INLINE = /`([^`]+)`|!?\[([^\]]*)\]\((?:[^()\s]|\([^()\s]*\))*(?:\s+"[^"]*")?\)|(?<![\p{L}\p{N}*])\*\*(?![\s*])([^*]+(?:\*(?!\*)[^*]+)*)(?<!\s)\*\*|(?<![\p{L}\p{N}*])\*(?![\s*])([^*\n]*?[^\s*])\*(?![\p{L}\p{N}*])|(?<![\p{L}\p{N}_])_(?![\s_])([^_\n]*?[^\s_])_(?![\p{L}\p{N}_])/u

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = []
  let rest = text
  for (let m; (m = INLINE.exec(rest));) {
    const [all, code, label, bold, star, under] = m
    const key = out.length
    out.push(rest.slice(0, m.index),
      code !== undefined ? <Box key={key} component="code" sx={{ fontFamily: 'monospace', bgcolor: 'background.subtle', borderRadius: 0.5, px: 0.5 }}>{code}</Box>
        : label !== undefined ? <span key={key}>{inline(label)}</span>
          : bold !== undefined ? <strong key={key}>{inline(bold)}</strong> : <em key={key}>{inline(star ?? under)}</em>)
    rest = rest.slice(m.index + all.length)
  }
  out.push(rest)
  return out
}

const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/
const HEADING = /^#{1,6}\s+(.*)$/
const FENCE = /^\s*```[\w+-]*\s*$/
const CLOSE = /^\s*```\s*$/
const DIVIDER = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/
const cells = (line: string) => line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replaceAll('\\|', '|'))
const isTable = (lines: string[], i: number) => lines[i].includes('|') && !!lines[i + 1]?.includes('|') && DIVIDER.test(lines[i + 1])
const startsBlock = (lines: string[], i: number) =>
  !lines[i].trim() || FENCE.test(lines[i]) || HEADING.test(lines[i]) || ITEM.test(lines[i]) || isTable(lines, i)

function blocks(source: string): ReactNode[] {
  const lines = source.split('\n')
  const out: ReactNode[] = []
  for (let i = 0; i < lines.length;) {
    const key = out.length
    const line = lines[i]
    const heading = HEADING.exec(line)
    if (!line.trim()) i++
    else if (FENCE.test(line)) {
      let end = i + 1
      while (end < lines.length && !CLOSE.test(lines[end])) end++
      out.push(<Box key={key} component="pre" sx={{ m: 0, p: 1.5, overflowX: 'auto', bgcolor: 'background.subtle', borderRadius: 1, fontSize: 13 }}>
        {lines.slice(i + 1, end).join('\n')}
      </Box>)
      i = end + 1
    } else if (heading) {
      out.push(<Typography key={key} variant="h2" component="h3">{inline(heading[1])}</Typography>)
      i++
    } else if (isTable(lines, i)) {
      const align = cells(lines[i + 1]).map((c) => (c.endsWith(':') ? (c.startsWith(':') ? 'center' : 'right') : 'left'))
      const rows = [cells(line)]
      for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]))
      const row = (values: string[], Cell: 'th' | 'td', r: number) => (
        <tr key={r}>{values.map((c, n) => <Box key={n} component={Cell} sx={{ textAlign: align[n] }}>{inline(c)}</Box>)}</tr>
      )
      out.push(<Box key={key} sx={{ overflowX: 'auto' }}>
        <Box component="table" sx={{ borderCollapse: 'collapse', minWidth: { xs: '100%', md: 560 }, fontVariantNumeric: 'tabular-nums',
          '& th, & td': { py: 0.75, px: 1, borderBottom: 1, borderColor: 'divider' }, '& th': { color: 'text.secondary', fontWeight: 500, fontSize: 13 },
          '& tr > :first-of-type': { pl: 0 }, '& tr > :last-of-type': { pr: 0 } }}>
          <thead>{row(rows[0], 'th', 0)}</thead>
          <tbody>{rows.slice(1).map((r, n) => row(r, 'td', n))}</tbody>
        </Box>
      </Box>)
    } else if (ITEM.test(line)) {
      const items: RegExpExecArray[] = []
      const ordered = /\d/.test(ITEM.exec(line)![2])
      for (let m; i < lines.length && (m = ITEM.exec(lines[i])) && (m[1] !== '' || /\d/.test(m[2]) === ordered); i++) items.push(m)
      out.push(<Box key={key} component={ordered ? 'ol' : 'ul'} start={ordered ? parseInt(items[0][2]) : undefined} sx={{ m: 0, pl: 3 }}>
        {items.map((m, n) => {
          const numbered = /\d/.test(m[2])
          return (
            <Box key={n} component="li" value={ordered && numbered ? parseInt(m[2]) : undefined}
              sx={{ ml: Math.min(m[1].length, 8), listStyleType: numbered ? 'decimal' : 'disc' }}>{inline(m[3])}</Box>
          )
        })}
      </Box>)
    } else {
      let end = i + 1
      while (end < lines.length && !startsBlock(lines, end)) end++
      out.push(<Typography key={key} sx={{ whiteSpace: 'pre-wrap' }}>{inline(lines.slice(i, end).join('\n'))}</Typography>)
      i = end
    }
  }
  return out
}

export const Markdown = memo(({ text }: { text: string }) => (
  <Stack spacing={1} sx={{ overflowWrap: 'anywhere', typography: 'body1' }}>{blocks(text)}</Stack>
))
