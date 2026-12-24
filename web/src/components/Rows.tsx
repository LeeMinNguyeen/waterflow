import Box from '@mui/material/Box'
import Stack from '@mui/material/Stack'
import Typography from '@mui/material/Typography'
import type { ReactNode } from 'react'

export function Rows({ children }: { children: ReactNode }) {
  return <Box component="ul" sx={{ listStyle: 'none', m: 0, p: 0, '& > :last-child': { borderBottom: 0 } }}>{children}</Box>
}

export function Row({ title, detail, children }: { title: ReactNode; detail: ReactNode; children?: ReactNode }) {
  return (
    <Stack component="li" direction="row" sx={{ flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 1, py: 1.25,
      borderBottom: 1, borderColor: 'divider' }}>
      <Box sx={{ minWidth: 0 }}>
        <Typography variant="body2" sx={{ wordBreak: 'break-word' }}>{title}</Typography>
        <Typography variant="body2" color="textSecondary" sx={{ fontSize: 13 }}>{detail}</Typography>
      </Box>
      <Stack direction="row" spacing={1} sx={{ ml: 'auto' }}>{children}</Stack>
    </Stack>
  )
}
