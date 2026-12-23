import { useTranslation } from 'react-i18next'
import type { AiMarked } from './api'

export function useAiMark() {
  const { t } = useTranslation()
  return (r: AiMarked) => [
    r.ai_added_for && t('assistant.addedByAi', { name: r.ai_added_for }),
    r.ai_edited_for && t('assistant.editedByAi', { name: r.ai_edited_for }),
  ].filter(Boolean).join(' · ')
}
