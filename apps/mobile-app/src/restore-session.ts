type RestoreResult<Value> =
  | { status: 'empty' }
  | { status: 'ready'; value: Value }
  | { status: 'expired' | 'retry'; error: unknown };

export function shouldForgetSession(status: number | undefined, checkedSavedOrActive: boolean) {
  return status === 401 && checkedSavedOrActive;
}

export async function checkSavedSession<Value>(
  read: () => Promise<string | null>,
  verify: (bearer: string) => Promise<Value>,
  statusOf: (error: unknown) => number | undefined,
): Promise<RestoreResult<Value>> {
  let bearer: string | null;
  try { bearer = await read(); }
  catch (error) { return { status: 'retry', error }; }
  if (bearer === null) return { status: 'empty' };

  try { return { status: 'ready', value: await verify(bearer) }; }
  catch (error) {
    return { status: shouldForgetSession(statusOf(error), true) ? 'expired' : 'retry', error };
  }
}
