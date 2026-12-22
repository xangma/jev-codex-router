// Session-local, main loop only. Never add text to a message or structured output.
export function register(on) {
  let current = null
  const history = []
  let manual = false
  on('command.run', { command: 'effort' }, async ($, e, next) => {
    const result = await next(e)
    if (e.args.trim()) manual = true
    return result
  })
  on('turn.start', async ($, e, next) => {
    if (!e.agentId) current = { id: e.turnId, text: e.text, effort: null }
    return next(e)
  })
  on('turn.step', async function* ($, e, next) {
    const turn = current
    if (manual || !turn || turn.id !== e.turnId || e.agentId || typeof e.effort !== 'string' || !turn.text)
      return yield* next(e)
    if (e.index === 0 && !turn.model) {
      turn.model = e.model
      try {
        const config = JSON.parse(await $.env.get('CLEF_NATIVE_CONFIG'))
        const levels = config.catalog[e.model]
        if (levels && levels.includes(e.effort)) {
          const stdin = JSON.stringify({ model: e.model, levels, default: e.effort,
            text: turn.text, history, minimum: config.minimum, maximum: config.maximum })
          const result = await $.process.run(/* installed helper */ [],
            { stdin, timeoutMs: 7000 })
          if (result.exitCode === 0) {
            const chosen = JSON.parse(result.stdout)
            if (levels.includes(chosen)) turn.effort = chosen
          }
        }
        await $.ui.toast(`Clef · ${e.model} · ${turn.effort || 'native'}`)
      } catch { /* Keep the native request on discovery or service failure. */ }
    }
    return yield* next(turn.effort && turn.model === e.model ? { ...e, effort: turn.effort } : e)
  })
  on('turn.complete', async ($, e, next) => {
    if (current && current.id === e.turnId && !e.agentId) {
      if (current.text && e.reason === 'answer') {
        const answer = e.answer.length <= 1600 ? e.answer : e.answer.slice(0, 1000) + ' … ' + e.answer.slice(-600)
        history.push({ role: 'user', content: current.text.slice(0, 1000) }, { role: 'assistant', content: answer })
        if (history.length > 6) history.splice(0, 2)
      }
      current = null
    }
    return next(e)
  })
}
