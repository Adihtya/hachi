# TypeScript and the web UI

This page says how the web UI in `frontend/` is organized and written.
The UI is React with TypeScript in strict mode, TanStack Router for routes, Zustand for state, and Vite for the build.
[ADR-0006](../architecture/adr/0006-lock-the-tech-stack.md) lists the approved libraries.

## Layout

Code is grouped by feature, so everything one screen needs sits in one folder.

```
frontend/src/
  routes/              thin route files: layout and wiring only
  features/<feature>/  one folder per feature
    components/        components only this feature uses
    data.ts            the feature's API calls and loaders, built on lib/data
    store.ts           the feature's UI state, if it has any
    <Name>.test.tsx    tests next to the code they test
  components/ui/       shared primitives: Button, Input, Modal, Switch
  lib/data/            the API foundation: client, streams, cache, generated types
  lib/hooks/           hooks that several features share
  styles/tokens/       the design tokens
```

- A route file imports a feature and places it on the page.
  It holds no data logic and no large markup.
- A feature never imports from another feature's folder.
  When two features need the same thing, move it to `components/ui`, `lib/hooks`, or `lib/data`.
- `components/ui` holds primitives with no knowledge of Hachi's domain.
- A file has at most 600 lines, and a component file should stay under 250.

Today the features live in route files (`frontend/src/routes/integrations.tsx` has 2,188 lines) and in `frontend/src/components`.
The frontend cleanup issues under #238 move them into feature folders one feature at a time.

## Components

- Write function components with typed props.
  Declare the props type next to the component and name it `<Component>Props`.
- One exported component per file, named like the file.
  Small helper components used only in that file may stay in it.
- Keep rendering separate from data work.
  A component receives data through props or reads it from a hook; it doesn't build requests.
- Derive values during render instead of copying props into state.
- Use `useEffect` only to sync with something outside React, such as a subscription or the DOM.
  Don't use it to compute values or to chain state updates.
- Interactive elements are real buttons, links, and inputs, with labels, so the UI works from the keyboard and with screen readers.

## Data from the gateway

`frontend/src/lib/data` is the only path to the gateway.

- Only `client.ts` and `sse.ts` call `fetch` or open streams.
  Feature code calls `apiGet`, `apiSend`, and `streamSSE`.
- Request and response types come from `frontend/src/lib/data/schema.d.ts`, which `npm run generate:api` builds from the OpenAPI file.
  Don't write a type by hand for something the schema describes.
- A feature's `data.ts` holds its loaders.
  A loader fetches, adapts the response to the UI type, and calls `hydrate` on the store.
- Today the loaders live in `frontend/src/lib/data/domains`, one module per domain.
  They move to feature folders with each feature's cleanup, and new loaders go in the feature's `data.ts`.
- When a gateway route changes, regenerate the OpenAPI file and `schema.d.ts` in the same pull request (BB-4).

## State

- The Zustand store in `frontend/src/lib/store/store.ts` holds UI state and the server data that loaders put there.
  Only loaders in `lib/data` and the features' `data.ts` files write server data, through `hydrate`.
  Components read it and never write it.
- `store.ts` is over the size limit.
  For new server data, define the slice's type and initial value in the feature's `store.ts`, and add only the slice itself to `State` in `lib/store`.
- UI state that one component needs stays in that component.
- UI state that one feature needs goes in that feature's `store.ts`, not in the global store.
- Read from the store with a selector, such as `useStore((s) => s.approvals)`, so a component renders again only when its slice changes.

## Styling

- Each component has a CSS Module next to it, `<Component>.module.css`.
- Use only design tokens from `frontend/src/styles/tokens` for colors, spacing, type, radii, and shadows.
  Don't write a raw color or pixel value.
- Global CSS holds only the tokens, the reset, and base element styles.
- Use an inline `style` only for a value computed at runtime, such as a progress width.

Today most styles are global `hachi-*` classes, and 53 files use inline styles.
They move to CSS Modules with each feature's cleanup.

## Types

- `tsc` runs in strict mode.
- Don't use `any`.
  Use `unknown` and narrow it, or write the real type.
- Don't use non-null assertions (`value!`) or `as` casts to quiet the compiler.
  Fix the type, or check the value.
- Use a union of string literals for a closed set of values.
- Export types with `export type`, and import them with `import type`.

## Lint and format

Biome lints and formats the frontend, configured in `frontend/biome.json`: single quotes, semicolons, and 100 columns, with Biome's recommended lint rules, including its React and test rules.

- Run `npm run --prefix frontend format` before you commit; CI fails on any unformatted file.
  Biome sometimes moves a trailing comment on the first run, so if the check still fails, run it again.
- Run `npm run --prefix frontend lint` to see lint findings.
  `scripts/check_standard.py` fails when a change adds findings to the files it touches, and existing findings are cleaned up area by area.
- Frontend files are checked out with LF line endings on every platform (`.gitattributes`), which is what Biome writes.
  A Windows clone made before that rule keeps CRLF in files that haven't changed since, and the format check fails on them.
  Run `npm run --prefix frontend format` once: it rewrites them with LF, which is what git already stores, so nothing shows as changed.

## Naming

- Components and their files use PascalCase: `ApprovalCard.tsx`.
- Hooks start with `use`: `useCountdown.ts`.
- Other modules use camelCase: `format.ts`, `data.ts`.
- Booleans read as questions: `isOpen`, `hasError`.
- The grab-bag ban from [the structure page](structure.md#naming) applies here too: no `utils.ts`, `helpers.ts`, or `shared.tsx`.

## Tests

Tests use Vitest and Testing Library, and sit next to the code they test.
Test what the user sees and does: find elements by role and label, not by class name or test id.
Mock the network at `lib/data`, never a component's internals.
