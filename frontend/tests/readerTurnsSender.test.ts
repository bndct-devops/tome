// Unit tests for the sending of page turns (src/lib/readerTurnsSender.ts).
import { test, mock } from 'node:test'
import assert from 'node:assert/strict'
import { TurnSender, type PostResult } from '../src/lib/readerTurnsSender.ts'

const turn = (at: number) => ({ at, seconds: 20, fraction: 0.1, screen: 0.01 })
const tick = () => new Promise<void>(r => setImmediate(r))
function setup(answers: PostResult[] = [], stored: Record<string, string> = {}) {
  const calls: { book: number; ats: number[]; keepalive: boolean }[] = []
  const storage = {
    getItem: (k: string) => stored[k] ?? null,
    setItem: (k: string, v: string) => { stored[k] = v },
    removeItem: (k: string) => { delete stored[k] },
  }
  const make = () => new TurnSender({
    storage, storageKey: 'k',
    post: async (book, turns, keepalive) => { calls.push({ book, ats: turns.map(t => t.at), keepalive }); return answers.shift() ?? 'ok' },
  })
  return { calls, stored, make }
}

test('goes out every ten turns', async () => {
  const { calls, stored, make } = setup()
  const sender = make()
  for (let i = 0; i < 9; i++) sender.add(5, turn(i))
  assert.equal(calls.length, 0)
  sender.add(5, turn(9))
  await tick()
  assert.deepEqual(calls.map(c => [c.book, c.ats.length]), [[5, 10]])
  assert.equal(sender.waiting, 0)
  assert.deepEqual(stored, {})
  sender.stop()
})

test('goes out after a minute', async () => {
  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const { calls, make } = setup()
    make().add(5, turn(1))
    mock.timers.tick(59_000)
    assert.equal(calls.length, 0)
    mock.timers.tick(1_000)
    assert.equal(calls.length, 1)
  } finally { mock.timers.reset() }
})

test('a failed batch is kept, survives a reload and goes with the next', async () => {
  const { calls, stored, make } = setup(['failed'])
  const sender = make()
  sender.add(5, turn(1))
  await sender.flush()
  assert.equal(sender.waiting, 1)
  assert.ok(stored.k)
  sender.stop()
  const after = make()
  after.add(5, turn(2))
  await after.flush()
  assert.deepEqual(calls.map(c => c.ats), [[1], [1, 2]])
  assert.equal(after.waiting, 0)
  after.stop()
})

test('a refused batch does not block what follows', async () => {
  const { calls, make } = setup(['refused'])
  const sender = make()
  sender.add(5, turn(1))
  sender.add(6, turn(2))
  await sender.flush()
  assert.deepEqual(calls.map(c => c.book), [5, 6])
  assert.equal(sender.waiting, 0)
  sender.stop()
})

test('closing sends everything at once and may outlive the page', async () => {
  const { calls, make } = setup()
  const sender = make()
  sender.add(5, turn(1))
  sender.add(6, turn(2))
  void sender.flush(true)
  assert.deepEqual(calls.map(c => [c.book, c.keepalive]), [[5, true], [6, true]])
  await tick()
  sender.stop()
})

test('broken storage is no reason to fail', () => {
  const { make } = setup([], { k: '{"not":"a list"' })
  assert.equal(make().waiting, 0)
})
