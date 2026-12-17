export class HttpError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export function errorResponse(err: unknown): Response {
  if (err instanceof HttpError) return Response.json({ error: err.message }, { status: err.status });
  if (err && typeof err === "object" && "name" in err && err.name === "ContractError")
    return Response.json({ error: (err as Error).message }, { status: 400 });
  console.error(err);
  return Response.json({ error: "internal error" }, { status: 500 });
}
