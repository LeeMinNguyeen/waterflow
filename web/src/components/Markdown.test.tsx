import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Markdown } from './Markdown'

const show = (text: string) => render(<Markdown text={text} />).container

describe('Markdown', () => {
  it('shows headings, emphasis, lists, code and tables', () => {
    const page = show('# Title\n**bold** and *it* but a_b_c\n\n3. one\n4. two\n\n```\n**raw**\n```\n\n| Month | Spent |\n|---|--:|\n| July | `5` |')
    expect(page.querySelector('h3')).toHaveTextContent('Title')
    expect(page.querySelector('strong')).toHaveTextContent('bold')
    expect(page.querySelector('em')).toHaveTextContent('it')
    expect(page).toHaveTextContent('a_b_c')
    expect(page.querySelector('ol')).toHaveAttribute('start', '3')
    expect(page.querySelectorAll('li')).toHaveLength(2)
    expect(page.querySelector('pre')).toHaveTextContent('**raw**')
    expect(page.querySelectorAll('td')).toHaveLength(2)
    expect(page.querySelector('td code')).toHaveTextContent('5')
  })

  it('never makes a link, an image or HTML', () => {
    const page = show([
      '[the **report**](https://example.invalid/(a)?d=1) https://example.invalid <https://example.invalid>',
      '![chart](https://example.invalid/x.png)',
      '<img src="https://example.invalid/y"><a href="https://example.invalid">click</a><script>alert(1)</script>',
      '- [item](javascript:alert(1))',
      '| [cell](https://example.invalid) |\n|---|',
    ].join('\n\n'))
    expect(page.querySelector('a, img, script, iframe')).toBeNull()
    expect(page).toHaveTextContent('the report https://example.invalid')
    expect(page).toHaveTextContent('chart')
    expect(page).not.toHaveTextContent('javascript:')
    expect(page).toHaveTextContent('<img src=')
  })
})
