# OSBench pages

The home, demo and methods pages, in React. The server in [`../server`](../server) serves the built
pages from `dist/` and the API they call.

```sh
npm ci
npm run dev      # http://localhost:5173, forwarding /api to the server on :8000
npm run build    # type check, then build into dist/
```

- `src/pages/Demo.tsx`: the chat-style composer, the two agent columns fed by server-sent events, the
  verdict card, live or replay mode, and the budget line.
- `src/Tour.tsx`: the guided tour, shown once per browser, again from the header or with `#tour`.
- `src/api.ts`: the API's types and calls.

The page loads the Cloudflare Turnstile script only when the server has a site key set.
