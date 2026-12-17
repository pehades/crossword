import type { ChatModelAdapter } from '@assistant-ui/react'
import { fetchEventSource } from '@microsoft/fetch-event-source'
import type { ChatStreamEvent, Crossword } from './types'

// set at build time; falls back to the local backend for npm run dev
const BACKEND_URL = import.meta.env.VITE_BACKEND_URL ?? 'http://localhost:8000'

export function createAdapter(onCrossword: (crossword: Crossword) => void): ChatModelAdapter {
  let threadId: string | null = null

  return {
    async *run({ messages, abortSignal }) {
      const last = messages[messages.length - 1]
      const message = last.content.map((part) => (part.type === 'text' ? part.text : '')).join('')

      // fetchEventSource uses callbacks, so we push events into a queue and the generator pulls from it
      const queue: ChatStreamEvent[] = []
      let done = false
      let failure: unknown = null
      let wake: () => void = () => {}

      fetchEventSource(`${BACKEND_URL}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message, thread_id: threadId }),
        signal: abortSignal,
        openWhenHidden: true,
        async onopen(response) {
          if (response.status === 429) throw new Error('You reached the request limit, try again later.')
          if (!response.ok) throw new Error(`Request failed (${response.status})`)
        },
        onmessage(ev) {
          if (!ev.data) return
          queue.push(JSON.parse(ev.data))
          wake()
        },
        onclose() {
          done = true
          wake()
        },
        onerror(err) {
          failure = err
          done = true
          wake()
          throw err // stop fetchEventSource from retrying
        },
      }).catch(() => {})

      let text = ''
      let status = 'Thinking...'
      // the latest status is shown under the text, until new text arrives
      const render = () => [text, status && `_${status}_`].filter(Boolean).join('\n\n')
      yield { content: [{ type: 'text', text: render() }] }
      while (true) {
        while (queue.length) {
          const event = queue.shift()!
          if (event.thread_id) threadId = event.thread_id
          if (event.crossword) onCrossword(event.crossword)
          if (event.error) throw new Error(event.error)
          if (event.status) status = event.status
          if (event.message) {
            text += event.message
            status = ''
          }
          yield { content: [{ type: 'text', text: render() }] }
        }
        if (failure) throw failure
        if (done) {
          if (status) yield { content: [{ type: 'text', text }] }
          return
        }
        await new Promise<void>((resolve) => (wake = resolve))
      }
    },
  }
}
