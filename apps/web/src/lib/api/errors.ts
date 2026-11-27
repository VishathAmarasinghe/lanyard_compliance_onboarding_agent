import { ProblemSchema, type Problem } from "@lanyard/ts-common/contracts";

/** A failed API call, carrying the API's problem+json body when there was one. */
export class ApiError extends Error {
  override readonly name = "ApiError";

  constructor(
    readonly status: number,
    readonly problem: Problem | null,
  ) {
    super(problem?.detail ?? problem?.title ?? `Request failed (${status})`);
  }

  static async from(response: Response): Promise<ApiError> {
    const body: unknown = await response.json().catch(() => null);
    const parsed = ProblemSchema.safeParse(body);
    return new ApiError(response.status, parsed.success ? parsed.data : null);
  }
}
