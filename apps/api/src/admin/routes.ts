// Every admin endpoint (SPEC-20), each change audited in its own transaction.
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";

import type { Config } from "../config.js";
import type { Database } from "../db/database.js";
import type { RpcClient } from "../rpc/client.js";
import type { CleanUrlSigner } from "../storage/signer.js";
import { clientSetupRoutes } from "./client-setup.js";
import { clientAdminRoutes } from "./clients.js";
import { knowledgeChatRoutes } from "./knowledge-chat.js";
import { knowledgeAdminRoutes } from "./knowledge.js";
import { mcpAdminRoutes } from "./mcp.js";
import { ruleDraftRoutes } from "./rule-drafts.js";
import { ruleAdminRoutes } from "./rules.js";
import { userAdminRoutes } from "./users.js";

export const adminRoutes: FastifyPluginAsyncZod<{
  db: Database;
  rpc: RpcClient;
  signer: CleanUrlSigner;
  mcp: Config["mcp"] & { secretsDir: string; production: boolean };
}> = async (app, { db, rpc, signer, mcp }) => {
  await app.register(clientAdminRoutes, { db });
  await app.register(clientSetupRoutes, { db, rpc });
  await app.register(ruleAdminRoutes, { db });
  await app.register(ruleDraftRoutes, { db });
  await app.register(knowledgeChatRoutes, { db });
  await app.register(userAdminRoutes, { db });
  await app.register(knowledgeAdminRoutes, { db, rpc, signer });
  await app.register(mcpAdminRoutes, { db, rpc, mcp });
};
