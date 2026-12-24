import { OwnAiKey } from '../components/OwnAiKey'
import { useMcp } from '../lib/mcp'
import { AiApps } from './AiApps'

export function AiKeyAndApps({ bookId }: { bookId?: string }) {
  const apps = !!useMcp().data?.on
  return (
    <>
      <OwnAiKey bookId={bookId} />
      {apps && <AiApps />}
    </>
  )
}
