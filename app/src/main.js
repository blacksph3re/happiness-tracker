import { mount } from 'svelte'
import './app.css'
// Keeps `data-theme` in step with the chosen appearance once the bundle runs.
import './lib/theme.svelte.js'
import App from './App.svelte'

const app = mount(App, {
  target: document.getElementById('app'),
})

export default app
