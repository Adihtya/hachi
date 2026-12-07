import React from 'react';
import ReactDOM from 'react-dom/client';
import { RouterProvider, createRouter } from '@tanstack/react-router';

// Import the generated route tree
import { routeTree } from './routeTree.gen';

import { captureTokenFromUrlHash } from './lib/data/client';

import './styles/index.css';

// `hachi serve` opens the UI with the gateway token in the URL fragment. Read it
// before the first request goes out, so every call carries the bearer header.
captureTokenFromUrlHash();

// Create a new router instance
const router = createRouter({ routeTree });

// Register the router instance for type safety
declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>,
);
