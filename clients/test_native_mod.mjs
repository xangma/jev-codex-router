import assert from 'node:assert/strict'
import test from 'node:test'
import { register } from './claude-effort/hooks/register.js'

function fixture() {
  const hooks = {}
  register((name, ...args) => { hooks[name] = args.at(-1) })
  const requests = []
  const api = {
    plugin: { root: '/fixture' },
    env: { get: async () => JSON.stringify({catalog: {model: ['a','b']}}) },
    process: { run: async (_, {stdin}) => {
      requests.push(JSON.parse(stdin))
      return {exitCode: 0, stdout: '"b"'}
    } },
    ui: { toast: async () => {} }
  }
  const call = (name, e) => hooks[name](api, e, async input => input)
  async function step(extra = {}) {
    const e = {model:'model', effort:'a', index:0, turnId:'one', ...extra}
    const stream = hooks['turn.step'](api, e, async function* (input) {
      yield 'chunk'
      return input
    })
    assert.deepEqual(await stream.next(), {done:false, value:'chunk'})
    return (await stream.next()).value
  }
  return {api, requests, call, step}
}

test('one decision across streamed tool steps, bounded to the selected model and main loop', async () => {
  const {requests, call, step} = fixture()
  await call('turn.start', {turnId:'one', text:'Review the evidence'})
  assert.equal((await step()).effort, 'b')
  assert.equal((await step({index:1})).effort, 'b')
  assert.equal((await step({index:2,model:'fallback'})).effort, 'a')
  assert.equal((await step({agentId:'child'})).effort, 'a')
  assert.equal(requests.length, 1)
  await call('turn.complete', {turnId:'one', reason:'answer', answer:'Review done.'})
  await call('turn.start', {turnId:'two', text:'Are you sure?'})
  await step({turnId:'two'})
  assert.equal(requests[1].history[1].content, 'Review done.')
  await call('command.run', {command:'effort', args:'low'})
  assert.equal((await step({turnId:'two'})).effort, 'a')
})

test('a broken helper never replays a request or changes the model', async () => {
  const {api, call, step} = fixture()
  api.process.run = async () => { throw Error('unavailable') }
  await call('turn.start', {turnId:'one', text:'hello'})
  assert.deepEqual(await step(), {model:'model', effort:'a', index:0, turnId:'one'})
})
