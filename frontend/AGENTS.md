# Rules for the web UI

These rules add to the root `AGENTS.md` and the code standard in `docs/engineering/`, especially `docs/engineering/typescript.md`.
They cover the React app in `frontend`.

## Commands

```bash
npm ci                 # install from the lockfile
npm run dev            # dev server, proxying /api to the gateway
npm run typecheck      # tsc in strict mode
npm test               # Vitest
npm run build          # typecheck and production build
npm run format         # format with Biome; CI fails on unformatted files
npm run lint           # Biome lint; a change must not add findings
npm run generate:api   # regenerate the API types from the OpenAPI file
```

Node 22.13 or later is required.

## Where code goes

- Each feature has its own folder, `features/<name>/` under `src`, with its components, its `data.ts`, and its tests.
  Route files in `src/routes` only place a feature on the page.
- Several files are over the 600-line limit, including the route files `integrations.tsx`, `work.tsx`, `og.tsx`, and `memory.tsx`, the store in `src/lib/store/store.ts`, the chat loader in `src/lib/data/domains/chat.ts`, and `src/components/ui/Markdown.tsx`.
  Don't make them bigger, except for up to 10 lines for an import, a call into new code, or a registration line.
  Put new code in the feature's folder and import it.
- A feature doesn't import from another feature.
  Shared primitives go in `src/components/ui`, and shared hooks in `src/lib/hooks`.
- Don't create `utils.ts`, `helpers.ts`, or `shared.tsx` files.

## Data and state

- Only `src/lib/data/client.ts` and `src/lib/data/sse.ts` call `fetch` or open streams.
- Use the generated types in `src/lib/data/schema.d.ts` for gateway data.
  Never edit that file by hand; regenerate it.
- Loaders write server data into the store through `hydrate`.
  Components read the store with a selector and never write server data.
- Existing loaders live in `src/lib/data/domains`; new ones go in the feature's `data.ts`.
- For new server data, define the slice in the feature's `store.ts` and add only the slice to `State` in `src/lib/store/store.ts`.
- A component's own state stays in the component, and a feature's state stays in the feature.

## Styling and copy

- Style each component with a CSS Module next to it, using only the design tokens in `src/styles/tokens`.
  No raw colors or pixel values, and inline styles only for values computed at runtime.
- UI text follows `docs/style-guide.md` and the voice in `design-system/readme.md`: sentence case, calm and plain, and Hachi refers to itself by name, never as "I".
- Show an empty value with the `EMPTY_VALUE` constant from `src/lib/ui/format.ts`.

## Types and tests

- No `any`, no non-null assertions, and no `as` casts to quiet the compiler.
- Tests use Vitest and Testing Library, sit next to the code, and find elements by role and label.
- Mock the network at `src/lib/data`, not inside components.
