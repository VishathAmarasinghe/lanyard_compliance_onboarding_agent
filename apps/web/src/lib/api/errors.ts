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

/** A one-line message for a toast or an inline error, naming the fields the API complained of. */
export function problemText(error: unknown): string {
  if (error instanceof ApiError) {
    const details = error.problem?.errors?.map((e) => e.message).join("; ");
    return details ? `${error.message} (${details})` : error.message;
  }
  return "Something went wrong; try again.";
}
