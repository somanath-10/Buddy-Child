type RestoreResult<Value> =
  | { status: 'empty' }
  | { status: 'ready'; value: Value }
  | { status: 'expired' | 'retry'; error: unknown };

type SessionFailure = { status: number; identityDenied?: boolean };

export function shouldForgetSession(failure: SessionFailure | undefined, checkedSavedOrActive: boolean) {
  return checkedSavedOrActive && (failure?.status === 401
    || (failure?.status === 403 && failure.identityDenied === true));
}

export async function checkSavedSession<Value>(
  read: () => Promise<string | null>,
  verify: (bearer: string) => Promise<Value>,
  apiFailure: (error: unknown) => SessionFailure | undefined,
): Promise<RestoreResult<Value>> {
  let bearer: string | null;
  try { bearer = await read(); }
  catch (error) { return { status: 'retry', error }; }
  if (bearer === null) return { status: 'empty' };

  try { return { status: 'ready', value: await verify(bearer) }; }
  catch (error) {
    return { status: shouldForgetSession(apiFailure(error), true) ? 'expired' : 'retry', error };
  }
}
