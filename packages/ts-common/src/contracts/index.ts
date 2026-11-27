// Shared contracts for the API and the web app: a type and a Zod schema for every shape that
// crosses a boundary. Both are generated from packages/contracts; run `make gen` after a change.
export * from "./generated/types.js";
export * from "./generated/zod.js";
