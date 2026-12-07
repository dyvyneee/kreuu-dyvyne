# KREUU website

One self-contained file: `index.html`. Open it in a browser to preview.

To connect it to the API, edit `window.KREUU_CONFIG` near the bottom of the file:

```js
window.KREUU_CONFIG = {
  API_BASE: 'https://api.kreuu.org',   // '' = demo mode (no data is sent)
  CONTACT_EMAIL: 'dyvyddiva@gmail.com' // switch to hello@kreuu.org when the mailbox is ready
};
```

The API it talks to is this repo's FastAPI app (see the main README, "Run the API").
