import { setupServer } from "msw/node";

/** Network boundary for tests: each test declares the responses it needs with server.use(). */
export const server = setupServer();
