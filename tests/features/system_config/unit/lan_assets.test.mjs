import assert from 'node:assert/strict'
import test from 'node:test'
import config from '../../../../comic_frontend/vite.config.js'

test('production HTML only removes anonymous CORS from bundled CSS', () => {
  const plugin = config.plugins.find(entry => entry.name === 'ultimate-local-styles')
  assert.equal(plugin.apply, 'build')
  const transform = plugin.transformIndexHtml.handler
  const local = '<link rel="stylesheet" crossorigin href="/assets/index-hash.css">'
  const untouched = [
    '<script type="module" crossorigin src="/assets/index.js"></script>',
    '<link rel="modulepreload" crossorigin href="/assets/request.js">',
    '<link rel="stylesheet" crossorigin href="https://cdn.example.org/assets/theme.css">',
    '<link rel="stylesheet" crossorigin href="//cdn.example.org/assets/theme.css">',
    '<link rel="stylesheet" crossorigin="use-credentials" href="/assets/theme.css">'
  ].join('\n')
  assert.equal(transform(local + untouched), local.replace(' crossorigin', '') + untouched)
})

test('only initial HTML preloads are limited, not dynamic imports', () => {
  const resolve = config.build.modulePreload.resolveDependencies
  const deps = ['es.js', 'request.js', 'api.js', 'stores.js']
  assert.deepEqual(resolve('entry.js', deps, { hostType: 'html' }), deps.slice(0, 2))
  assert.deepEqual(resolve('detail.js', deps, { hostType: 'js' }), deps)
})
