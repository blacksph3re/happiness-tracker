// The appearance, before anything paints. The bundle loads after the stylesheet
// and a light device would flash dark for that long, so the stored choice is
// read here and `lib/theme.svelte.js` takes over once it runs. The key and the
// two grounds must agree with that module and with `app.css`;
// `e2e/appearance.spec.js` and `lib/theme.test.js` hold both.
//
// Its own file because the site's content security policy runs no inline
// script, and a classic script, not a module, because a module would wait for
// the whole document.
try {
  var choice = localStorage.getItem('ht.appearance')
  var light =
    choice === 'light' ||
    (choice === 'system' && matchMedia('(prefers-color-scheme: light)').matches)
  document.documentElement.dataset.theme = light ? 'light' : 'dark'
  if (light) {
    document.querySelector('meta[name="theme-color"]').setAttribute('content', '#f9f8fc')
  }
} catch (error) {}
