import ChevronLeftIcon from '@mui/icons-material/ChevronLeft'
import Box from '@mui/material/Box'
import Link from '@mui/material/Link'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link as RouterLink } from 'react-router'
import { BookInvites } from './BookInvites'
import { UpdatingNotice } from './UpdatingNotice'

export function NoBookFrame({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  return (
    <Box component="main" sx={{ p: { xs: 2, md: 4 }, maxWidth: 1100, mx: 'auto' }}>
      <Link component={RouterLink} to="/books/new" variant="body2" color="textSecondary" underline="hover"
        sx={{ display: 'inline-flex', alignItems: 'center', minHeight: 36, mb: 1 }}>
        <ChevronLeftIcon fontSize="small" />{t('book.createTitle')}
      </Link>
      <UpdatingNotice />
      <BookInvites />
      {children}
    </Box>
  )
}
