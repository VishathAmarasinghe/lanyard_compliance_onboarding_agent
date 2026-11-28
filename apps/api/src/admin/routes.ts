// Every admin endpoint (SPEC-20), each change audited in its own transaction.
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";

import type { Database } from "../db/database.js";
import type { RpcClient } from "../rpc/client.js";
import { clientAdminRoutes } from "./clients.js";
import { knowledgeAdminRoutes } from "./knowledge.js";
import { mcpAdminRoutes } from "./mcp.js";
import { userAdminRoutes } from "./users.js";

export const adminRoutes: FastifyPluginAsyncZod<{ db: Database; rpc: RpcClient }> = async (
  app,
  { db, rpc },
) => {
  await app.register(clientAdminRoutes, { db });
  await app.register(userAdminRoutes, { db });
  await app.register(knowledgeAdminRoutes, { db, rpc });
  await app.register(mcpAdminRoutes, { db, rpc });
};
