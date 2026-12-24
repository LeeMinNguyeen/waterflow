import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { fakeApi } from '../test/fakeApi'
import { renderApp } from '../test/render'
import { BookAssistant } from './AssistantSwitch'

function server(on: boolean) {
  let now = on
  return fakeApi({
    'GET /v1/books/b1/assistant': () => ({ on: now, key: null, questions_used: 0, monthly_limit: 100, auto_save: false }),
    'PUT /v1/books/b1/assistant/switch': ({ body }: { body: unknown }) => { now = (body as { on: boolean }).on; return undefined },
  })
}
const toggle = () => screen.findByRole('switch', { name: /^Assistant/ })

describe("the book's Assistant switch", () => {
  it('warns first, and turns on only once the box is ticked', async () => {
    const api = server(false)
    await renderApp(<BookAssistant bookId="b1" />)
    await userEvent.click(await toggle())
    expect(screen.getByText(/other members' records included/)).toBeInTheDocument()
    expect(api.writes()).toHaveLength(0)
    const turnOn = screen.getByRole('button', { name: 'Turn on the Assistant' })
    expect(turnOn).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(turnOn)
    await waitFor(async () => expect(await toggle()).toBeChecked())
    expect(api.writes().map((c) => c.body)).toEqual([{ on: true, confirmed: true }])
    expect(screen.queryByText(/other members' records included/)).toBeNull()
  })

  it('forgets the tick when cancelled', async () => {
    server(false)
    await renderApp(<BookAssistant bookId="b1" />)
    await userEvent.click(await toggle())
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await userEvent.click(await toggle())
    expect(screen.getByRole('checkbox')).not.toBeChecked()
  })

  it('closes the warning when the switch is clicked again', async () => {
    const api = server(false)
    await renderApp(<BookAssistant bookId="b1" />)
    await userEvent.click(await toggle())
    await userEvent.click(await toggle())
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(api.writes()).toHaveLength(0)
  })

  it('turns off at once', async () => {
    const api = server(true)
    await renderApp(<BookAssistant bookId="b1" />)
    await userEvent.click(await toggle())
    await waitFor(async () => expect(await toggle()).not.toBeChecked())
    expect(api.writes().map((c) => c.body)).toEqual([{ on: false, confirmed: false }])
  })
})
