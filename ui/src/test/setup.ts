import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Node's native Web Storage can shadow the browser environment on Node 25+.
// Vitest aliases `window` to globalThis, so read the actual jsdom window instead.
const browserWindow = (globalThis as typeof globalThis & { jsdom?: { window: Window } }).jsdom?.window;
if (browserWindow) {
  for (const name of ["localStorage", "sessionStorage"] as const) {
    Object.defineProperty(globalThis, name, {
      configurable: true,
      enumerable: true,
      get: () => browserWindow[name],
    });
  }
}

afterEach(() => {
  cleanup();
  browserWindow?.localStorage.clear();
  browserWindow?.sessionStorage.clear();
});
